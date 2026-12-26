#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_adapter.py - PokeControllerApp を ControlReadProvider / ControlWriteProvider へ橋渡しするアダプタ。

HTTP サーバスレッドから Tk ウィジェット・Tk 変数を一切触らない。
読み取りはスレッドセーフなスナップショット（ConnectionSnapshot / threading.Event /
Camera.readFrame / CONTROL_LOG_RING / 読込済みクラス一覧）のみを参照し、
コマンド実行・停止・一時停止・リロード等の制御操作はすべて `UiInbox` 経由で
GUI スレッドへ安全に委譲する。
"""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any, TypeVar

from loguru import logger
from pokecon.domain import CommandTags, inputs as input_specs
from pokecon.domain.Keys import Button, Hat
from pokecon.domain.control_protocol import (
    AI_CONTROL_SOURCE,
    CONTROL_LOG_RING,
    DEFAULT_LOG_LIMIT,
    EXPECT_RECHECK_SETTLE_MS,
    EXPECT_RETRY_BACKOFF_MS,
    HOLD_DEADMAN_REFRESH_MS,
    HOLD_DEADMAN_TTL_MS,
    STICK_CENTER,
    ControlLogRing,
    ControlOperationError,
    InputActionStep,
    InputActionsRequest,
    InputHoldRequest,
    InputNeutralRequest,
    InputPostureRequest,
    InputTrajectoryRequest,
    RunCommandRequest,
    normalize_profile_key,
)
from pokecon.paths import BASE_DIR
from pokecon.runtime.control_server import (
    frame_gray_small,
    signature_changed,
    wait_for_signature_change,
)
from pokecon.runtime.run_store import RunStore

_T = TypeVar("_T")
GUI_DISPATCH_TIMEOUT_S = 5.0


def _command_file_rel(cmd_cls: type, base_dir: Path) -> tuple[str, bool]:
    """コマンドクラスの相対ファイルパスと Blockly 由来フラグを返す。"""
    try:
        src_file = inspect.getsourcefile(cmd_cls)
        if src_file:
            p = Path(src_file).resolve()
            try:
                file_rel = p.relative_to(base_dir.resolve()).as_posix()
            except ValueError:
                file_rel = str(p)
            return file_rel, p.with_suffix(".blockly.json").is_file()
    except (OSError, TypeError):
        pass
    return "", False


def _serialize_command_class(
    cmd_cls: type,
    kind: str,
    base_dir: Path,
    tag_overrides: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """コマンドクラス 1 件を JSON 化可能な辞書へ変換する。"""
    name = CommandTags.commandName(cmd_cls)
    tags = list(CommandTags.collectTags(cmd_cls, name, tag_overrides or {}))
    file_rel, is_blockly = _command_file_rel(cmd_cls, base_dir)
    actual_kind = "blockly" if kind == "python" and is_blockly else kind

    inputs_list: list[dict[str, Any]] = []
    raw_spec = getattr(cmd_cls, "POKECON_INPUTS", None)
    if raw_spec is not None:
        try:
            specs, _errs = input_specs.parse_spec(raw_spec, str(base_dir))
            for field in specs:
                inputs_list.append(
                    {
                        "key": field.key,
                        "kind": field.kind,
                        "title": field.title,
                        "required": not field.default_set,
                        "default": field.default,
                    }
                )
        except Exception:
            pass

    return {
        "name": name,
        "class_name": cmd_cls.__name__,
        "kind": actual_kind,
        "tags": tags,
        "inputs": inputs_list,
        "file": file_rel,
    }


class AppControlAdapter:
    """PokeControllerApp に対する読み取り＋安全コマンド制御アダプタ。"""

    #: expect_change 検証をステップ実行中（保持中・解放前＋frame_seq 待ち）に自前で行う。
    supports_step_verify: bool = True

    def __init__(
        self,
        app: Any,
        *,
        base_dir: str | Path = BASE_DIR,
        log_ring: ControlLogRing = CONTROL_LOG_RING,
        gui_timeout: float = GUI_DISPATCH_TIMEOUT_S,
    ) -> None:
        self._app = app
        self._base_dir = Path(base_dir)
        self._log_ring = log_ring
        self._gui_timeout = float(gui_timeout)
        self._gui_thread_id: int = threading.get_ident()
        self._timer_lock = threading.Lock()
        self._deadline_timer: threading.Timer | None = None
        self._input_lock = threading.Lock()
        self._deadman_timer: threading.Timer | None = None
        self._posture_gen: int = 0
        self._active_op_gen: int = 0
        self._active_abort: threading.Event | None = None
        self._ai_holding: bool = False
        self._blockly_stack: Any = None
        self._run_store = RunStore(self._base_dir)
        runner = getattr(self._app, "runner", None)
        set_store = getattr(runner, "set_run_store", None)
        if callable(set_store):
            set_store(self._run_store)

    def set_blockly_stack(self, stack: Any) -> None:
        """共有 Blockly スタックを注入し、ui 層へ依存せず録画中状態を判定する。"""
        self._blockly_stack = stack

    def _is_blockly_recording(self) -> bool:
        stack = self._blockly_stack
        if stack is not None:
            rec_mgr = getattr(stack, "record_manager", None)
            if rec_mgr is not None:
                return bool(getattr(rec_mgr, "recording", False))
        from pokecon.ui.blockly import launcher as blockly_launcher

        return bool(blockly_launcher.is_blockly_recording())

    def is_direct_input_active(self) -> bool:
        """Control API の直接入力（保持・タイマー・連続操作）が稼働中かを返す。"""
        with self._input_lock:
            with self._timer_lock:
                return bool(
                    self._ai_holding
                    or self._active_abort is not None
                    or self._deadman_timer is not None
                )

    def get_app_dir(self) -> str:
        return str(self._base_dir)

    def _call_on_gui(self, fn: Callable[[], _T]) -> _T:
        """GUI スレッド上で fn を実行し結果を待つ。inbox 不在・同一スレッドでは直接呼ぶ。"""
        if threading.get_ident() == self._gui_thread_id:
            return fn()
        inbox = getattr(self._app, "inbox", None)
        if inbox is None:
            return fn()
        fut: Future[_T] = Future()

        def _run() -> None:
            if fut.done():
                return
            try:
                fut.set_result(fn())
            except BaseException as exc:
                fut.set_exception(exc)

        def _on_drop() -> None:
            if not fut.done():
                fut.set_exception(
                    ControlOperationError(
                        "app_closing",
                        "アプリ終了処理中のため操作を受け付けられません",
                        status=503,
                    )
                )

        inbox.post(_run, on_drop=_on_drop)
        try:
            return fut.result(timeout=self._gui_timeout)
        except FutureTimeoutError:
            raise ControlOperationError(
                "gui_timeout",
                "GUI スレッドの応答がタイムアウトしました",
                status=504,
            ) from None

    def cancel_timers(self) -> None:
        """稼働中の上限時間・デッドマンタイマーおよび進行中入力を取り消し、AI 押下状態を安全に解放する。"""
        with self._timer_lock:
            timer = self._deadline_timer
            self._deadline_timer = None
            deadman = self._deadman_timer
            self._deadman_timer = None
            self._posture_gen += 1
            active_abort = self._active_abort
            self._active_abort = None
            self._active_op_gen += 1
        if active_abort is not None:
            active_abort.set()
        if timer is not None:
            timer.cancel()
        if deadman is not None:
            deadman.cancel()
        try:
            with self._input_lock:
                sender = self._get_sender_optional()
                if sender is not None and self._ai_holding:
                    self._release_ai_owner(sender)
        except Exception:
            pass

    def _arm_deadline_timer(self, launched_cmd: Any, max_seconds: float) -> None:
        """max_seconds 経過時に該当コマンドがまだ実行中なら協調停止を要求する。"""

        def _on_deadline() -> None:
            logger.info(
                f"Control API 実行上限（{max_seconds:.1f} 秒）に到達したため停止を要求します"
            )
            try:
                self._call_on_gui(lambda: self._stop_if_same_command(launched_cmd))
            except Exception as exc:
                logger.warning(f"上限時間到達時の停止要求に失敗しました: {exc}")

        timer = threading.Timer(max_seconds, _on_deadline)
        timer.daemon = True
        with self._timer_lock:
            prev = self._deadline_timer
            self._deadline_timer = timer
        if prev is not None:
            prev.cancel()
        timer.start()

    def _stop_if_same_command(self, launched_cmd: Any) -> bool:
        runner = getattr(self._app, "runner", None)
        panel = getattr(self._app, "command_panel", None)
        if runner is None or panel is None:
            return False
        if (
            getattr(runner, "running_command", None) is launched_cmd
            and getattr(runner, "state", "idle") == "running"
        ):
            panel.stopPlay()
            return True
        return False

    # -- ControlReadProvider -----------------------------------------------

    def get_state(self) -> dict[str, Any]:
        app = self._app
        serial = getattr(app, "serial", None)
        snap: Any = None
        if serial is not None:
            if hasattr(serial, "connection_snapshot"):
                snap = serial.connection_snapshot()
            elif hasattr(serial, "snapshot"):
                snap = serial.snapshot()

        player_info = getattr(snap, "player_info", b"")
        player_led = getattr(snap, "player_led", None)
        if (
            player_led is None
            and isinstance(player_info, (bytes, bytearray))
            and player_info
        ):
            player_led = player_info.hex()

        connection: dict[str, Any] = {
            "phase": getattr(snap, "phase", "disconnected"),
            "opened": bool(getattr(snap, "opened", False)),
            "port": str(getattr(snap, "port_name", "")),
            "transport": str(getattr(snap, "transport_name", "")),
            "bcon_player_led": player_led,
        }

        cam = getattr(app, "camera", None)
        cam_opened = False
        cam_size: list[int] | None = None
        if cam is not None:
            try:
                cam_opened = bool(cam.isOpened())
            except Exception:
                cam_opened = False
            try:
                frame = cam.readFrame()
                if (
                    frame is not None
                    and hasattr(frame, "shape")
                    and len(frame.shape) >= 2
                ):
                    cam_size = [int(frame.shape[1]), int(frame.shape[0])]
            except Exception:
                pass

        controller = getattr(app, "controller", None)
        kb_active = False
        pad_active = False
        if controller is not None:
            kb_ev = getattr(controller, "kb_window_active", None)
            pad_ev = getattr(controller, "gamepad_active", None)
            kb_active = bool(kb_ev.is_set()) if kb_ev is not None else False
            pad_active = bool(pad_ev.is_set()) if pad_ev is not None else False

        runner = getattr(app, "runner", None)
        runner_state = (
            str(getattr(runner, "state", "idle")) if runner is not None else "idle"
        )
        runner_busy = bool(runner.is_busy()) if runner is not None else False

        return {
            "app_name": str(getattr(app, "app_name", "Poke-Controller Re:")),
            "app_version": str(getattr(app, "app_version", "")),
            "profile": normalize_profile_key(getattr(app, "profile", "")),
            "connection": connection,
            "camera": {
                "opened": cam_opened,
                "resolution": cam_size,
            },
            "execution": {
                "running_command": str(getattr(app, "_running_command", "")),
                "paused": bool(getattr(app, "_paused", False)),
                "runner_state": runner_state,
                "busy": runner_busy,
            },
            "manual_input": {
                "keyboard_window_active": kb_active,
                "gamepad_active": pad_active,
            },
        }

    def list_commands(
        self, *, tag: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        panel = getattr(self._app, "command_panel", None)
        if panel is None:
            return []
        py_classes = list(getattr(panel, "py_classes", ()))
        mcu_classes = list(getattr(panel, "mcu_classes", ()))
        overrides = getattr(panel, "tag_overrides", None)
        tag_overrides: dict[str, list[str]] = (
            overrides if isinstance(overrides, dict) else {}
        )

        items: list[dict[str, Any]] = []
        for cls in py_classes:
            items.append(
                _serialize_command_class(cls, "python", self._base_dir, tag_overrides)
            )
        for cls in mcu_classes:
            items.append(
                _serialize_command_class(cls, "mcu", self._base_dir, tag_overrides)
            )

        if tag:
            t_low = tag.lower()
            items = [
                it
                for it in items
                if any(t.lower() == t_low for t in it.get("tags", []))
            ]
        if query:
            q_low = query.lower()
            items = [
                it
                for it in items
                if q_low in str(it.get("name", "")).lower()
                or q_low in str(it.get("file", "")).lower()
                or q_low in str(it.get("class_name", "")).lower()
            ]
        return items

    def get_logs(
        self, *, tab: str = "main", since: int = 0, limit: int = DEFAULT_LOG_LIMIT
    ) -> dict[str, Any]:
        return self._log_ring.read(tab=tab, since=since, limit=limit)

    def get_latest_frame(self) -> tuple[Any | None, float]:
        frame, ts, _seq = self.get_latest_frame_with_seq(copy=False)
        return frame, ts

    def get_latest_frame_with_seq(
        self, *, copy: bool = False
    ) -> tuple[Any | None, float, int | None]:
        """最新フレーム・時刻・フレーム世代番号を返す（copy=True で共有メモリ上書きを防ぐ）。"""
        cam = getattr(self._app, "camera", None)
        if cam is None:
            return None, 0.0, None
        frame: Any = None
        seq: int | None = None
        read_with_seq = getattr(cam, "readFrameWithSeq", None)
        if callable(read_with_seq):
            try:
                frame, raw_seq = read_with_seq(copy=copy)
                seq = int(raw_seq) if raw_seq is not None else None
            except TypeError:
                try:
                    frame, raw_seq = read_with_seq()
                    seq = int(raw_seq) if raw_seq is not None else None
                    if copy and frame is not None and hasattr(frame, "copy"):
                        frame = frame.copy()
                except Exception:
                    return None, 0.0, None
            except Exception:
                return None, 0.0, None
        else:
            try:
                frame = cam.readFrame(copy=copy)
            except TypeError:
                try:
                    frame = cam.readFrame()
                    if copy and frame is not None and hasattr(frame, "copy"):
                        frame = frame.copy()
                except Exception:
                    return None, 0.0, None
            except Exception:
                return None, 0.0, None
            seq_fn = getattr(cam, "frame_seq", None)
            if callable(seq_fn):
                try:
                    raw_seq = seq_fn()
                    seq = int(raw_seq) if raw_seq is not None else None
                except Exception:
                    seq = None
        if frame is None:
            return None, 0.0, seq
        return frame, time.time(), seq

    def wait_for_frame(
        self, after_seq: int, timeout_s: float
    ) -> tuple[Any | None, float, int | None]:
        """after_seq より新しいフレーム世代が公開されるまで待機して返す。

        camera_thread は wait_for_frame() へ委譲し、camera_process は
        frame_seq() を短周期でポーリングする。
        """
        cam = getattr(self._app, "camera", None)
        if cam is None:
            return None, 0.0, None
        timeout = max(0.0, float(timeout_s))
        if timeout > 0.0:
            wait_fn = getattr(cam, "wait_for_frame", None)
            if callable(wait_fn):
                try:
                    wait_fn(after_seq, timeout)
                except Exception:
                    pass
            elif callable(getattr(cam, "frame_seq", None)):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    try:
                        cur = int(cam.frame_seq())
                    except Exception:
                        break
                    if cur != after_seq:
                        break
                    remain = deadline - time.monotonic()
                    if remain <= 0.0:
                        break
                    time.sleep(min(0.008, remain))
            else:
                time.sleep(timeout)
        return self.get_latest_frame_with_seq(copy=True)

    # -- ControlWriteProvider ----------------------------------------------

    def _resolve_command_class(self, target: str) -> tuple[type, str]:
        """target（NAME / class_name / 相対 file パス）から一意のコマンドクラスを解決する。"""
        panel = getattr(self._app, "command_panel", None)
        if panel is None:
            raise ControlOperationError(
                "panel_unavailable", "コマンドパネルが利用できません", status=503
            )
        candidates: list[tuple[type, str]] = [
            (cls, "python") for cls in list(getattr(panel, "py_classes", ()))
        ] + [(cls, "mcu") for cls in list(getattr(panel, "mcu_classes", ()))]

        norm_target = target.replace("\\", "/")

        def _match_by(
            pred: Callable[[type, str], bool],
        ) -> list[tuple[type, str]]:
            return [(cls, kind) for cls, kind in candidates if pred(cls, kind)]

        # 優先順: NAME 完全一致 -> class_name 完全一致 -> 相対ファイルパス完全一致
        for matches in (
            _match_by(lambda c, _k: str(getattr(c, "NAME", "")) == target),
            _match_by(lambda c, _k: c.__name__ == target),
            _match_by(
                lambda c, _k: _command_file_rel(c, self._base_dir)[0] == norm_target
            ),
        ):
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                overrides = getattr(panel, "tag_overrides", None)
                tag_overrides: dict[str, list[str]] = (
                    overrides if isinstance(overrides, dict) else {}
                )
                raise ControlOperationError(
                    "ambiguous_command",
                    f"'{target}' に一致するコマンドが複数あります。class_name または file で指定してください",
                    status=409,
                    details={
                        "matches": [
                            _serialize_command_class(
                                c, k, self._base_dir, tag_overrides
                            )
                            for c, k in matches
                        ]
                    },
                )

        raise ControlOperationError(
            "command_not_found",
            f"コマンド '{target}' が見つかりません（新規追加後は control reload を実行してください）",
            status=404,
        )

    def _resolve_inputs(
        self, cmd_cls: type, request: RunCommandRequest
    ) -> dict[str, Any]:
        raw_spec = getattr(cmd_cls, "POKECON_INPUTS", None)
        if not raw_spec:
            if request.answers:
                raise ControlOperationError(
                    "invalid_inputs",
                    "このコマンドは POKECON_INPUTS を宣言していません",
                    status=400,
                )
            return {}
        specs, parse_errors = input_specs.parse_spec(raw_spec, str(self._base_dir))
        if parse_errors:
            raise ControlOperationError(
                "invalid_inputs",
                "コマンドの POKECON_INPUTS 宣言に誤りがあります",
                status=400,
                details={"errors": parse_errors},
            )
        resolution = input_specs.resolve(
            specs,
            request.answers,
            request.input_policy,
            str(self._base_dir),
        )
        if resolution.errors:
            raise ControlOperationError(
                "invalid_inputs",
                "実行時引数の値が不正です",
                status=400,
                details={"errors": resolution.errors},
            )
        if resolution.missing:
            raise ControlOperationError(
                "input_required",
                "実行時引数（POKECON_INPUTS）が不足しています",
                status=400,
                details={"missing": resolution.missing},
            )
        return dict(resolution.values)

    def run_command(self, request: RunCommandRequest) -> dict[str, Any]:
        cmd_cls, kind = self._resolve_command_class(request.target)
        resolved_inputs = self._resolve_inputs(cmd_cls, request)

        def _start_on_gui() -> tuple[Any, dict[str, Any]]:
            runner = getattr(self._app, "runner", None)
            panel = getattr(self._app, "command_panel", None)
            if runner is None or panel is None:
                raise ControlOperationError(
                    "runner_unavailable",
                    "コマンド実行器が利用できません",
                    status=503,
                )
            if runner.is_busy():
                raise ControlOperationError(
                    "busy",
                    "別のコマンドが実行中または停止処理中です（先に control stop を実行してください）",
                    status=409,
                )
            if self._is_blockly_recording():
                raise ControlOperationError(
                    "recording_busy",
                    "Blockly で操作を記録中のためコマンドを実行できません（先に記録を終了してください）",
                    status=409,
                )
            set_resume = getattr(runner, "set_next_resume_from", None)
            if callable(set_resume):
                set_resume(request.resume_from)
            bus = getattr(runner, "event_bus", None)
            init_cursor = int(bus.latest_cursor()) if bus is not None else 0
            err = panel.start_external_command(cmd_cls, resolved_inputs)
            if err is not None:
                # 起動失敗時は予約した resume_from をクリアして後続手動実行への残留を防ぐ
                if callable(set_resume):
                    set_resume(None)
                raise ControlOperationError("start_failed", str(err), status=409)
            launched = getattr(runner, "running_command", None)
            job_id = getattr(runner, "current_job_id", None) or getattr(
                runner, "last_job_id", None
            )
            overrides = getattr(panel, "tag_overrides", None)
            tag_overrides: dict[str, list[str]] = (
                overrides if isinstance(overrides, dict) else {}
            )
            meta = _serialize_command_class(
                cmd_cls, kind, self._base_dir, tag_overrides
            )
            return launched, {**meta, "job_id": job_id, "cursor": init_cursor}

        launched_cmd, meta = self._call_on_gui(_start_on_gui)
        self._arm_deadline_timer(launched_cmd, request.max_seconds)
        return {
            "status": "started",
            "job_id": meta.get("job_id"),
            "cursor": meta.get("cursor", 0),
            "name": meta["name"],
            "class_name": meta["class_name"],
            "kind": meta["kind"],
            "file": meta["file"],
            "max_seconds": request.max_seconds,
            "resume_from": request.resume_from,
            "inputs": resolved_inputs,
        }

    def wait_events(
        self,
        *,
        job_id: str | None = None,
        cursor: int = 0,
        kinds: tuple[str, ...] | None = None,
        timeout_s: float = 25.0,
    ) -> dict[str, Any]:
        """EventBus で状態遷移を待つ（終端済み・溢れ時は即時返却）。"""
        runner = getattr(self._app, "runner", None)
        bus = getattr(runner, "event_bus", None)
        if bus is None:
            return {
                "matched": False,
                "timed_out": True,
                "overflow": False,
                "cursor": cursor,
                "runner_state": str(getattr(runner, "state", "idle")),
                "events": [],
            }

        def _terminal_check() -> dict[str, Any] | None:
            if not job_id:
                return None
            getter = getattr(runner, "get_terminal_event", None)
            return getter(job_id) if callable(getter) else None

        res = dict(
            bus.wait(
                after_cursor=cursor,
                job_id=job_id,
                kinds=kinds,
                timeout_s=timeout_s,
                terminal_check=_terminal_check,
            )
        )
        res["runner_state"] = str(getattr(runner, "state", "idle"))
        return res

    def get_report(
        self,
        *,
        run_id: str | None = None,
        sections: tuple[str, ...] | None = None,
        table_name: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """runs/<run_id>/ のレポートまたは一覧を返す。"""
        if not run_id:
            return {"runs": self._run_store.list_runs(limit=limit)}
        data = self._run_store.read_report(
            run_id, sections=sections, table_name=table_name
        )
        if data is None:
            raise ControlOperationError(
                "report_not_found",
                f"レポートが見つかりません: {run_id}",
                status=404,
            )
        return data

    def describe(
        self,
        *,
        pack: str | None = None,
        regions: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """最新フレームに対する scenes/regions/OCR 構造化サマリを返す。"""
        from pokecon.runtime.scene_evaluator import describe_frame

        frame, frame_ts, _seq = self.get_latest_frame_with_seq(copy=True)
        if frame is None:
            raise ControlOperationError(
                "no_frame",
                "最新フレームを取得できません（カメラ未接続または停止中）",
                status=404,
            )
        runner = getattr(self._app, "runner", None)
        res = describe_frame(
            frame,
            frame_ts=frame_ts,
            app_dir=self._base_dir,
            pack=pack,
            include_regions=regions,
        )
        res["runner_state"] = str(getattr(runner, "state", "idle"))
        res["job_id"] = getattr(runner, "current_job_id", None)
        return res

    def add_template(
        self,
        *,
        pack: str | None = None,
        name: str,
        crop: tuple[int, int, int, int] | None = None,
    ) -> dict[str, Any]:
        """最新フレーム（または crop）を Packs/<pack or _draft>/Template/ へ登録する。"""
        from pokecon.runtime.scene_evaluator import save_template

        frame, _ts, _seq = self.get_latest_frame_with_seq(copy=True)
        if frame is None:
            raise ControlOperationError(
                "no_frame",
                "最新フレームを取得できません（カメラ未接続または停止中）",
                status=404,
            )
        try:
            return save_template(
                self._base_dir, pack=pack, name=name, frame=frame, crop=crop
            )
        except ValueError as exc:
            raise ControlOperationError(
                "invalid_request", str(exc), status=400
            ) from None

    def add_region(
        self,
        *,
        pack: str | None = None,
        name: str,
        rect: tuple[int, int, int, int],
        ocr: bool = False,
        ocr_opts: dict[str, Any] | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Packs/<pack or _draft>/regions.yaml へ領域定義を登録する。"""
        from pokecon.domain.scene_spec import parse_ocr_opts_dict
        from pokecon.runtime.scene_evaluator import save_region

        try:
            parsed_opts = (
                parse_ocr_opts_dict(ocr_opts) if ocr_opts is not None else None
            )
            return save_region(
                self._base_dir,
                pack=pack,
                name=name,
                rect=rect,
                ocr=ocr,
                ocr_opts=parsed_opts,
                note=note,
            )
        except (ValueError, TypeError) as exc:
            raise ControlOperationError(
                "invalid_request", str(exc), status=400
            ) from None

    def queue_list(self) -> dict[str, Any]:
        runner = getattr(self._app, "runner", None)
        jq = getattr(runner, "job_queue", None)
        if jq is None:
            return {"paused": False, "pause_reason": "", "count": 0, "items": []}
        return dict(jq.snapshot())

    def queue_op(self, parsed: dict[str, Any]) -> dict[str, Any]:
        runner = getattr(self._app, "runner", None)
        jq = getattr(runner, "job_queue", None)
        if jq is None:
            raise ControlOperationError(
                "runner_unavailable", "ジョブキューが利用できません", status=503
            )
        action = str(parsed["action"])
        if action == "clear":
            removed = jq.clear()
            return {"action": "clear", "removed": removed, **jq.snapshot()}
        if action == "resume":
            jq.resume()
            return {"action": "resume", **jq.snapshot()}

        def _resolve_on_gui() -> tuple[str, dict[str, Any]]:
            cmd_cls, _kind = self._resolve_command_class(str(parsed["target"]))
            req_inner = RunCommandRequest(
                target=str(parsed["target"]),
                max_seconds=float(parsed["max_seconds"]),
                answers=dict(parsed.get("answers") or {}),
                input_policy=str(parsed.get("input_policy", "fail")),
                resume_from=parsed.get("resume_from"),
            )
            return req_inner.target, self._resolve_inputs(cmd_cls, req_inner)

        target_name, resolved = self._call_on_gui(_resolve_on_gui)
        try:
            job = jq.enqueue(
                target_name,
                max_seconds=float(parsed["max_seconds"]),
                answers=resolved,
                input_policy=str(parsed.get("input_policy", "fail")),
                resume_from=parsed.get("resume_from"),
            )
        except ValueError as exc:
            raise ControlOperationError("queue_full", str(exc), status=409) from None
        return {"action": "add", "job": job.to_dict(), **jq.snapshot()}

    def promote(self, parsed: dict[str, Any]) -> dict[str, Any]:
        from pokecon.runtime.pack_promote import promote_pack

        try:
            res = promote_pack(self._base_dir, **parsed)
        except FileExistsError as exc:
            raise ControlOperationError("pack_exists", str(exc), status=409) from None
        except ValueError as exc:
            raise ControlOperationError(
                "invalid_request", str(exc), status=400
            ) from None
        if res.get("status") != "ok":
            raise ControlOperationError(
                "promote_failed",
                "パック昇格後の検証に失敗しました",
                status=400,
                details={"errors": res.get("errors", [])},
            )
        return res

    def control_command(self, action: str) -> dict[str, Any]:
        if action == "stop":
            self.cancel_timers()

            def _stop() -> dict[str, Any]:
                runner = getattr(self._app, "runner", None)
                panel = getattr(self._app, "command_panel", None)
                if runner is None or panel is None:
                    raise ControlOperationError(
                        "runner_unavailable",
                        "コマンド実行器が利用できません",
                        status=503,
                    )
                was_running = getattr(runner, "state", "idle") == "running"
                if was_running:
                    panel.StopCommandWithEsc()
                return {
                    "action": "stop",
                    "was_running": was_running,
                    "runner_state": str(getattr(runner, "state", "idle")),
                }

            return self._call_on_gui(_stop)

        if action in ("pause", "resume"):
            want_paused = action == "pause"

            def _pause_or_resume() -> dict[str, Any]:
                runner = getattr(self._app, "runner", None)
                panel = getattr(self._app, "command_panel", None)
                if runner is None or panel is None:
                    raise ControlOperationError(
                        "runner_unavailable",
                        "コマンド実行器が利用できません",
                        status=503,
                    )
                if getattr(runner, "state", "idle") != "running":
                    raise ControlOperationError(
                        "not_running",
                        "実行中のコマンドがありません",
                        status=409,
                    )
                panel.set_running_paused(want_paused)
                return {
                    "action": action,
                    "paused": bool(getattr(self._app, "_paused", False)),
                }

            return self._call_on_gui(_pause_or_resume)

        if action == "reload":

            def _reload() -> dict[str, Any]:
                runner = getattr(self._app, "runner", None)
                panel = getattr(self._app, "command_panel", None)
                if runner is None or panel is None:
                    raise ControlOperationError(
                        "runner_unavailable",
                        "コマンド実行器が利用できません",
                        status=503,
                    )
                if runner.is_busy():
                    raise ControlOperationError(
                        "busy",
                        "コマンド実行中は再ロードできません（先に control stop を実行してください）",
                        status=409,
                    )
                panel.reloadCommands()
                return {
                    "action": "reload",
                    "python_count": len(getattr(panel, "py_classes", ())),
                    "mcu_count": len(getattr(panel, "mcu_classes", ())),
                }

            return self._call_on_gui(_reload)

        raise ControlOperationError(
            "invalid_request", f"未対応の action です: {action}", status=400
        )

    def reload_commands(self) -> None:
        """Blockly 保存・削除・リネーム後にコマンド一覧を安全に再読込する（busy 時はスキップ）。"""

        def _do_reload() -> None:
            runner = getattr(self._app, "runner", None)
            panel = getattr(self._app, "command_panel", None)
            if runner is None or panel is None:
                return
            if runner.is_busy():
                return
            panel.reloadCommands()

        try:
            self._call_on_gui(_do_reload)
        except Exception as exc:
            logger.debug(f"Blockly 後の reload_commands をスキップ: {exc}")

    def make_blockly_trial_bridge(self) -> Any:
        """Control API 経由の Blockly 試し実行を本体 GUI スレッドへ橋渡しする。"""
        from pokecon.runtime.blockly.trial import TrialRunnerBridge

        def _is_busy() -> bool:
            runner = getattr(self._app, "runner", None)
            return bool(runner.is_busy()) if runner is not None else False

        def _start_cmd(cls: type, inputs: dict[str, Any]) -> str | None:
            def _run() -> str | None:
                panel = getattr(self._app, "command_panel", None) or self._app
                fn = getattr(panel, "start_external_command", None)
                if not callable(fn):
                    return "本体が外部コマンド起動に対応していません。"
                return fn(cls, inputs)

            return self._call_on_gui(_run)

        def _stop_cmd() -> None:
            def _stop() -> None:
                panel = getattr(self._app, "command_panel", None) or self._app
                fn = getattr(panel, "stopPlay", None)
                if callable(fn):
                    fn()

            try:
                self._call_on_gui(_stop)
            except Exception as exc:
                logger.debug(f"Blockly stopPlay 呼び出し失敗: {exc}")

        def _get_running() -> Any | None:
            runner = getattr(self._app, "runner", None)
            return (
                getattr(runner, "running_command", None) if runner is not None else None
            )

        def _release_neutral() -> None:
            sender = self._get_sender_optional()
            fn = getattr(sender, "sendNeutralAll", None)
            if not callable(fn):
                return
            try:
                self._call_on_gui(fn)
                return
            except Exception as exc:
                logger.debug(
                    f"Blockly sendNeutralAll GUI 呼び出し失敗（直接実行へ）: {exc}"
                )
            try:
                fn()
            except Exception as exc:
                logger.debug(f"Blockly sendNeutralAll 直接実行失敗: {exc}")

        return TrialRunnerBridge(
            is_busy=_is_busy,
            start_command=_start_cmd,
            stop_command=_stop_cmd,
            get_running_command=_get_running,
            release_neutral=_release_neutral,
        )

    # -- 直接リアルタイム入力（source="ai_control"） ----------------------

    def _get_sender_optional(self) -> Any | None:
        serial = getattr(self._app, "serial", None)
        if serial is None:
            return None
        return getattr(serial, "sender", None)

    def _require_connected_sender(self) -> Any:
        serial = getattr(self._app, "serial", None)
        sender = getattr(serial, "sender", None) if serial is not None else None
        if serial is None or sender is None:
            raise ControlOperationError(
                "not_connected",
                "シリアル/BCON が未接続です（接続してから操作してください）",
                status=409,
            )
        opened = False
        if callable(getattr(serial, "is_open", None)):
            opened = bool(serial.is_open())
        if not opened and callable(getattr(serial, "connection_snapshot", None)):
            try:
                opened = bool(serial.connection_snapshot().opened)
            except Exception:
                opened = False
        if not opened and callable(getattr(sender, "isOpened", None)):
            try:
                opened = bool(sender.isOpened())
            except Exception:
                opened = False
        if not opened:
            raise ControlOperationError(
                "not_connected",
                "シリアル/BCON が未接続です（接続してから操作してください）",
                status=409,
            )
        return sender

    def _require_runner_idle(self) -> None:
        runner = getattr(self._app, "runner", None)
        if runner is not None and runner.is_busy():
            raise ControlOperationError(
                "busy",
                "コマンド実行中は直接入力できません（先に control stop を実行してください）",
                status=409,
            )
        if self._is_blockly_recording():
            raise ControlOperationError(
                "recording_busy",
                "Blockly で操作を記録中のため直接入力できません（先に記録を終了してください）",
                status=409,
            )

    def _is_runner_busy(self) -> bool:
        runner = getattr(self._app, "runner", None)
        return runner is not None and bool(runner.is_busy())

    def _begin_input_op(self) -> tuple[int, threading.Event]:
        """排他的な時間付き直接入力操作（actions / hold / trajectory）を開始する。"""
        with self._timer_lock:
            if self._active_abort is not None and not self._active_abort.is_set():
                raise ControlOperationError(
                    "busy",
                    "別の直接入力操作を実行中です（中断するには neutral を実行してください）",
                    status=409,
                )
            prev_deadman = self._deadman_timer
            self._deadman_timer = None
            self._posture_gen += 1
            self._active_op_gen += 1
            gen = self._active_op_gen
            abort = threading.Event()
            self._active_abort = abort
        if prev_deadman is not None:
            prev_deadman.cancel()
        return gen, abort

    def _abort_active_op(self) -> tuple[bool, bool]:
        """進行中の時間付き直接入力操作とデッドマンを即時中断する。

        戻り値: (interrupted_active, deadman_cancelled)
        """
        with self._timer_lock:
            deadman = self._deadman_timer
            self._deadman_timer = None
            self._posture_gen += 1
            active = self._active_abort
            self._active_abort = None
            interrupted = active is not None and not active.is_set()
            self._active_op_gen += 1
        if active is not None:
            active.set()
        if deadman is not None:
            deadman.cancel()
        return interrupted, deadman is not None

    def _is_current_op(self, gen: int) -> bool:
        with self._timer_lock:
            return gen == self._active_op_gen

    def _arm_deadman_if_op(self, op_gen: int, ttl_ms: int) -> bool:
        """op_gen がまだアクティブなときだけデッドマンを更新する（neutral 後の誤再武装防止）。"""
        with self._timer_lock:
            if op_gen != self._active_op_gen:
                return False
            prev = self._deadman_timer
            self._posture_gen += 1
            dgen = self._posture_gen
            timer = threading.Timer(
                ttl_ms / 1000.0, self._on_deadman_expired, args=(dgen,)
            )
            timer.daemon = True
            self._deadman_timer = timer
        if prev is not None:
            prev.cancel()
        timer.start()
        return True

    def _finish_input_op(self, op_gen: int, sender: Any) -> None:
        """時間付き直接入力操作の終了時に、自分が現所有者であればデッドマン解除・解放を行う。"""
        deadman: threading.Timer | None = None
        with self._input_lock:
            with self._timer_lock:
                is_current = op_gen == self._active_op_gen
                if is_current:
                    self._active_abort = None
                    deadman = self._deadman_timer
                    self._deadman_timer = None
                    self._posture_gen += 1
            if is_current:
                self._release_ai_owner(sender)
        if deadman is not None:
            deadman.cancel()

    def _apply_if_current(
        self,
        sender: Any,
        op_gen: int,
        *,
        buttons: tuple[Button, ...],
        hat: Hat | None,
        left_stick: tuple[int, int] | None,
        right_stick: tuple[int, int] | None,
        replace: bool = True,
    ) -> bool:
        """op_gen がアクティブな間だけ _input_lock を短時間保持して Sender へ反映する。"""
        with self._input_lock:
            if not self._is_current_op(op_gen):
                return False
            self._require_runner_idle()
            self._apply_ai_posture(
                sender,
                buttons=buttons,
                hat=hat,
                left_stick=left_stick,
                right_stick=right_stick,
                replace=replace,
            )
            return True

    def _release_if_current(self, sender: Any, op_gen: int) -> bool:
        with self._input_lock:
            if not self._is_current_op(op_gen):
                return False
            self._release_ai_owner(sender)
            return True

    def _cancel_deadman(self) -> bool:
        with self._timer_lock:
            deadman = self._deadman_timer
            self._deadman_timer = None
            self._posture_gen += 1
        if deadman is not None:
            deadman.cancel()
            return True
        return False

    def _arm_deadman(self, ttl_ms: int) -> int:
        with self._timer_lock:
            prev = self._deadman_timer
            self._posture_gen += 1
            gen = self._posture_gen
            timer = threading.Timer(
                ttl_ms / 1000.0, self._on_deadman_expired, args=(gen,)
            )
            timer.daemon = True
            self._deadman_timer = timer
        if prev is not None:
            prev.cancel()
        timer.start()
        return gen

    def _on_deadman_expired(self, gen: int) -> None:
        with self._timer_lock:
            if gen != self._posture_gen:
                return
            self._deadman_timer = None
        logger.debug(
            f"Control API posture デッドマン満了（gen={gen}）: ai_control 入力を自動解放します"
        )
        with self._input_lock:
            with self._timer_lock:
                if gen != self._posture_gen:
                    return
            sender = self._get_sender_optional()
            if sender is not None:
                self._release_ai_owner(sender)

    def _is_live_sender(self, sender: Any) -> bool:
        fn = getattr(sender, "_liveCapable", None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except Exception:
            return False

    def _owners_empty(self, sender: Any) -> bool:
        get_owners = getattr(sender, "getOwners", None)
        if not callable(get_owners):
            return True
        try:
            owners = get_owners()
            return (
                not owners.get("btn")
                and not owners.get("hat")
                and not owners.get("stick")
            )
        except Exception:
            return False

    def _release_ai_owner(self, sender: Any, *, clear_all: bool = False) -> bool:
        had = self._ai_holding
        try:
            if clear_all and callable(getattr(sender, "sendNeutralAll", None)):
                sender.sendNeutralAll(source=AI_CONTROL_SOURCE)
                self._ai_holding = False
                return had
            drop_fn = getattr(sender, "dropOwner", None)
            if callable(drop_fn):
                had = bool(drop_fn(source=AI_CONTROL_SOURCE)) or had
            if not self._is_live_sender(sender):
                if self._owners_empty(sender) and callable(
                    getattr(sender, "sendNeutralAll", None)
                ):
                    sender.sendNeutralAll(source=AI_CONTROL_SOURCE)
                elif callable(getattr(sender, "sendPosture", None)):
                    sender.sendPosture(source=AI_CONTROL_SOURCE)
        finally:
            self._ai_holding = False
        return had

    def _apply_ai_posture(
        self,
        sender: Any,
        *,
        buttons: tuple[Button, ...],
        hat: Hat | None,
        left_stick: tuple[int, int] | None,
        right_stick: tuple[int, int] | None,
        replace: bool,
    ) -> None:
        """source='ai_control' として Sender 姿勢を差分適用する。"""
        target_bits = 0
        for b in buttons:
            target_bits |= int(b)

        current_bits = 0
        get_owners = getattr(sender, "getOwners", None)
        if callable(get_owners):
            try:
                current_bits = int(
                    get_owners().get("btn", {}).get(AI_CONTROL_SOURCE, 0)
                )
            except Exception:
                current_bits = 0

        to_press = [b for b in buttons if not (current_bits & int(b))]
        to_release: list[Button] = []
        if replace:
            removed_mask = current_bits & ~target_bits
            if removed_mask:
                to_release = [b for b in Button if removed_mask & int(b)]

        if to_press and not sender.pressButtons(to_press, source=AI_CONTROL_SOURCE):
            raise ControlOperationError(
                "arbitration_rejected",
                "入力調停により AI のボタン入力が拒否されました（人の操作優先中）",
                status=409,
            )
        if to_release:
            sender.releaseButtons(to_release, source=AI_CONTROL_SOURCE)

        if hat is not None:
            hat_arg = None if hat == Hat.CENTER else hat
            if not sender.setHat(hat_arg, source=AI_CONTROL_SOURCE):
                raise ControlOperationError(
                    "arbitration_rejected",
                    "入力調停により AI の十字キー入力が拒否されました（人の操作優先中）",
                    status=409,
                )
        elif replace:
            sender.setHat(None, source=AI_CONTROL_SOURCE)

        if left_stick is not None:
            # protocol 層は Y 上向き正（UP=255, CENTER=128）、Sender/HID は Y 下向き正（UP=0, CENTER=128）。
            ly = (
                STICK_CENTER
                if left_stick[1] == STICK_CENTER
                else max(0, min(255, 255 - int(left_stick[1])))
            )
            sender.setStick("L", left_stick[0], ly, source=AI_CONTROL_SOURCE)
        if right_stick is not None:
            ry = (
                STICK_CENTER
                if right_stick[1] == STICK_CENTER
                else max(0, min(255, 255 - int(right_stick[1])))
            )
            sender.setStick("R", right_stick[0], ry, source=AI_CONTROL_SOURCE)

        self._ai_holding = (
            bool(buttons)
            or (hat is not None and hat != Hat.CENTER)
            or (left_stick is not None and left_stick != (STICK_CENTER, STICK_CENTER))
            or (right_stick is not None and right_stick != (STICK_CENTER, STICK_CENTER))
        )

        if not self._is_live_sender(sender):
            if not sender.sendPosture(source=AI_CONTROL_SOURCE):
                raise ControlOperationError(
                    "arbitration_rejected",
                    "入力調停により AI の姿勢送信が拒否されました（人の操作優先中）",
                    status=409,
                )

    def _sender_snapshot(self, sender: Any) -> dict[str, Any]:
        snap_fn = getattr(sender, "snapshot", None)
        if callable(snap_fn):
            try:
                return dict(snap_fn())
            except Exception:
                pass
        return {}

    def _execute_step_once(
        self,
        sender: Any,
        step: InputActionStep,
        op_gen: int,
        abort: threading.Event,
    ) -> bool:
        """ステップを 1 回実行する。中断時は False を返す（_input_lock は反映瞬間のみ保持）。"""
        if abort.is_set():
            return False
        has_input = (
            bool(step.buttons)
            or step.hat is not None
            or step.left_stick is not None
            or step.right_stick is not None
        )
        if has_input:
            if not self._apply_if_current(
                sender,
                op_gen,
                buttons=step.buttons,
                hat=step.hat,
                left_stick=step.left_stick,
                right_stick=step.right_stick,
                replace=True,
            ):
                return False
            if step.duration_ms > 0:
                if abort.wait(step.duration_ms / 1000.0):
                    return False
            if not self._release_if_current(sender, op_gen):
                return False
        if step.wait_ms > 0:
            if abort.wait(step.wait_ms / 1000.0):
                return False
        return not abort.is_set()

    def _hold_and_check_change(
        self,
        sender: Any,
        step: InputActionStep,
        before_sig: Any,
        cur_seq: int | None,
        op_gen: int,
        abort: threading.Event,
    ) -> tuple[bool, int | None, bool, bool]:
        """姿勢を適用して保持中（解放前）に画面変化を監視し、指定時間満了後に解放する。

        戻り値: (held_changed, latest_seq, saw_hold_new, interrupted)
        """
        if abort.is_set():
            return False, cur_seq, False, True
        if not self._apply_if_current(
            sender,
            op_gen,
            buttons=step.buttons,
            hat=step.hat,
            left_stick=step.left_stick,
            right_stick=step.right_stick,
            replace=True,
        ):
            return False, cur_seq, False, True
        hold_s = step.duration_ms / 1000.0
        hold_deadline = time.monotonic() + hold_s
        held_changed = False
        saw_hold_new = False
        interrupted = False
        try:
            if hold_s > 0.0:
                held_changed, cur_seq, saw_hold_new = wait_for_signature_change(
                    self, before_sig, cur_seq, hold_s, abort_event=abort
                )
                if abort.is_set():
                    interrupted = True
                else:
                    remain = hold_deadline - time.monotonic()
                    if remain > 0.0 and abort.wait(remain):
                        interrupted = True
            if not interrupted and not held_changed:
                frame, _ts, seq = self.get_latest_frame_with_seq(copy=True)
                if seq is not None and cur_seq is not None and seq != cur_seq:
                    saw_hold_new = True
                    cur_seq = seq
                sig = frame_gray_small(frame)
                if sig is not None and signature_changed(before_sig, sig):
                    held_changed = True
        finally:
            if not interrupted and self._is_current_op(op_gen):
                self._release_if_current(sender, op_gen)
        return held_changed, cur_seq, saw_hold_new, interrupted

    def _execute_step_verified(
        self,
        sender: Any,
        step: InputActionStep,
        op_gen: int,
        abort: threading.Event,
    ) -> tuple[int, bool | None, bool]:
        """保持中検証（解放前）＋解放後検証＋frame_seq 待ちで expect_change ステップを実行する。"""
        base_frame, _ts, cur_seq = self.get_latest_frame_with_seq(copy=True)
        before_sig = frame_gray_small(base_frame)
        if before_sig is None:
            ok = self._execute_step_once(sender, step, op_gen, abort)
            return 1, None, not ok

        attempts = 0
        changed = False
        while True:
            if abort.is_set():
                return attempts, None, True
            attempts += 1
            held_changed, cur_seq, saw_hold_new, interrupted = (
                self._hold_and_check_change(
                    sender, step, before_sig, cur_seq, op_gen, abort
                )
            )
            if interrupted:
                return attempts, (True if held_changed else None), True
            if step.wait_ms > 0 and abort.wait(step.wait_ms / 1000.0):
                return attempts, (True if held_changed else None), True
            if held_changed:
                return attempts, True, False

            changed, cur_seq, saw_post_new = wait_for_signature_change(
                self,
                before_sig,
                cur_seq,
                step.verify_settle_ms / 1000.0,
                check_immediate=True,
                abort_event=abort,
            )
            if abort.is_set():
                return attempts, (True if changed else None), True
            if changed:
                return attempts, True, False

            saw_any_new = saw_hold_new or saw_post_new
            if attempts <= step.expect_retries or (
                cur_seq is not None and not saw_any_new
            ):
                changed, cur_seq, _saw_re = wait_for_signature_change(
                    self,
                    before_sig,
                    cur_seq,
                    EXPECT_RECHECK_SETTLE_MS / 1000.0,
                    check_immediate=True,
                    abort_event=abort,
                )
                if abort.is_set():
                    return attempts, (True if changed else None), True
                if changed:
                    return attempts, True, False

            if attempts > step.expect_retries:
                return attempts, False, False

            if abort.wait(EXPECT_RETRY_BACKOFF_MS * attempts / 1000.0):
                return attempts, None, True
            fresh_frame, _ts, fresh_seq = self.get_latest_frame_with_seq(copy=True)
            fresh_sig = frame_gray_small(fresh_frame)
            if fresh_sig is not None and signature_changed(before_sig, fresh_sig):
                return attempts, True, False
            if fresh_seq is not None:
                cur_seq = fresh_seq

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        self._require_runner_idle()
        sender = self._require_connected_sender()
        op_gen, abort = self._begin_input_op()
        t0 = time.monotonic()
        executed = 0
        interrupted = False
        has_verify = any(step.expect_change for step in request.steps)
        step_results: list[dict[str, Any]] = []
        try:
            for idx, step in enumerate(request.steps):
                if abort.is_set():
                    interrupted = True
                    break
                if step.expect_change:
                    attempts, changed, step_interrupted = self._execute_step_verified(
                        sender, step, op_gen, abort
                    )
                    step_results.append(
                        {
                            "index": idx,
                            "expect_change": True,
                            "attempts": attempts,
                            "changed": changed,
                        }
                    )
                    if step_interrupted:
                        interrupted = True
                        break
                else:
                    if not self._execute_step_once(sender, step, op_gen, abort):
                        interrupted = True
                        break
                    if has_verify:
                        step_results.append(
                            {
                                "index": idx,
                                "expect_change": False,
                                "attempts": 1,
                                "changed": None,
                            }
                        )
                executed += 1
        finally:
            self._finish_input_op(op_gen, sender)

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        result: dict[str, Any] = {
            "status": "interrupted" if interrupted else "ok",
            "interrupted": interrupted,
            "source": AI_CONTROL_SOURCE,
            "steps_executed": executed,
            "elapsed_ms": elapsed_ms,
            "posture": self._sender_snapshot(sender),
        }
        if has_verify:
            result["steps"] = step_results
        return result

    def set_input_posture(self, request: InputPostureRequest) -> dict[str, Any]:
        self._require_runner_idle()
        sender = self._require_connected_sender()
        self._abort_active_op()
        with self._input_lock:
            self._require_runner_idle()
            try:
                is_neutral = (
                    not request.buttons
                    and (request.hat is None or request.hat == Hat.CENTER)
                    and request.left_stick == (STICK_CENTER, STICK_CENTER)
                    and request.right_stick == (STICK_CENTER, STICK_CENTER)
                )
                if is_neutral:
                    self._cancel_deadman()
                    self._release_ai_owner(sender)
                    return {
                        "status": "neutral",
                        "source": AI_CONTROL_SOURCE,
                        "ttl_ms": request.ttl_ms,
                        "deadman_armed": False,
                        "posture": self._sender_snapshot(sender),
                    }
                self._apply_ai_posture(
                    sender,
                    buttons=request.buttons,
                    hat=request.hat,
                    left_stick=request.left_stick,
                    right_stick=request.right_stick,
                    replace=True,
                )
                self._arm_deadman(request.ttl_ms)
            except ControlOperationError:
                self._cancel_deadman()
                self._release_ai_owner(sender)
                raise
            except Exception:
                self._cancel_deadman()
                self._release_ai_owner(sender)
                raise

        return {
            "status": "active",
            "source": AI_CONTROL_SOURCE,
            "ttl_ms": request.ttl_ms,
            "deadman_armed": True,
            "posture": self._sender_snapshot(sender),
        }

    def input_hold(self, request: InputHoldRequest) -> dict[str, Any]:
        """指定姿勢を最大 60 秒保持し、内部でデッドマンを自動更新してから解放する。"""
        self._require_runner_idle()
        sender = self._require_connected_sender()
        op_gen, abort = self._begin_input_op()
        t0 = time.monotonic()
        deadline = t0 + request.duration_ms / 1000.0
        refresh_s = HOLD_DEADMAN_REFRESH_MS / 1000.0
        refreshes = 0
        interrupted = False
        try:
            is_neutral = (
                not request.buttons
                and (request.hat is None or request.hat == Hat.CENTER)
                and request.left_stick == (STICK_CENTER, STICK_CENTER)
                and request.right_stick == (STICK_CENTER, STICK_CENTER)
            )
            if not is_neutral:
                if not self._apply_if_current(
                    sender,
                    op_gen,
                    buttons=request.buttons,
                    hat=request.hat,
                    left_stick=request.left_stick,
                    right_stick=request.right_stick,
                    replace=True,
                ):
                    interrupted = True
                elif not self._arm_deadman_if_op(op_gen, HOLD_DEADMAN_TTL_MS):
                    interrupted = True
            while not interrupted:
                remain = deadline - time.monotonic()
                if remain <= 0.0:
                    break
                if abort.wait(min(remain, refresh_s)):
                    interrupted = True
                    break
                if self._is_runner_busy():
                    raise ControlOperationError(
                        "busy",
                        "コマンド実行が開始されたため長時間保持を中断しました",
                        status=409,
                    )
                if not is_neutral and time.monotonic() < deadline:
                    if not self._arm_deadman_if_op(op_gen, HOLD_DEADMAN_TTL_MS):
                        interrupted = True
                        break
                    refreshes += 1
        finally:
            self._finish_input_op(op_gen, sender)

        held_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            "status": "interrupted" if interrupted else "ok",
            "interrupted": interrupted,
            "source": AI_CONTROL_SOURCE,
            "duration_ms": request.duration_ms,
            "held_ms": held_ms,
            "deadman_refreshes": refreshes,
            "posture": self._sender_snapshot(sender),
        }

    def input_trajectory(self, request: InputTrajectoryRequest) -> dict[str, Any]:
        """ウェイポイント列をサーバ側で連続再生し（任意線形補間・デッドマン更新付き）、終了後に解放する。"""
        self._require_runner_idle()
        sender = self._require_connected_sender()
        op_gen, abort = self._begin_input_op()
        t0 = time.monotonic()
        interval_s = request.interval_ms / 1000.0
        refresh_s = HOLD_DEADMAN_REFRESH_MS / 1000.0
        next_refresh = t0 + refresh_s
        refreshes = 0
        samples_sent = 0
        completed = 0
        interrupted = False
        last_sent: (
            tuple[tuple[Button, ...], Hat | None, tuple[int, int], tuple[int, int]]
            | None
        ) = None
        try:
            if not self._arm_deadman_if_op(op_gen, HOLD_DEADMAN_TTL_MS):
                interrupted = True
            for idx, wp in enumerate(request.waypoints):
                if interrupted or abort.is_set():
                    interrupted = True
                    break
                if self._is_runner_busy():
                    raise ControlOperationError(
                        "busy",
                        "コマンド実行が開始されたため連続軌跡を中断しました",
                        status=409,
                    )
                cur_state = (wp.buttons, wp.hat, wp.left_stick, wp.right_stick)
                if cur_state != last_sent:
                    if not self._apply_if_current(
                        sender,
                        op_gen,
                        buttons=wp.buttons,
                        hat=wp.hat,
                        left_stick=wp.left_stick,
                        right_stick=wp.right_stick,
                        replace=True,
                    ):
                        interrupted = True
                        break
                    last_sent = cur_state
                    samples_sent += 1
                if wp.duration_ms <= 0:
                    completed += 1
                    continue

                seg_start = time.monotonic()
                seg_dur_s = wp.duration_ms / 1000.0
                seg_end = seg_start + seg_dur_s
                next_wp = (
                    request.waypoints[idx + 1]
                    if request.interpolate and idx + 1 < len(request.waypoints)
                    else None
                )
                while True:
                    now = time.monotonic()
                    remain = seg_end - now
                    if remain <= 0.0:
                        break
                    tick = min(remain, interval_s)
                    if next_refresh - now > 0:
                        tick = min(tick, next_refresh - now)
                    if abort.wait(max(0.0, tick)):
                        interrupted = True
                        break
                    if self._is_runner_busy():
                        raise ControlOperationError(
                            "busy",
                            "コマンド実行が開始されたため連続軌跡を中断しました",
                            status=409,
                        )
                    now = time.monotonic()
                    if now >= next_refresh:
                        if not self._arm_deadman_if_op(op_gen, HOLD_DEADMAN_TTL_MS):
                            interrupted = True
                            break
                        refreshes += 1
                        next_refresh = now + refresh_s
                    if next_wp is not None:
                        alpha = min(1.0, max(0.0, (now - seg_start) / seg_dur_s))
                        ls = (
                            int(
                                round(
                                    wp.left_stick[0]
                                    + (next_wp.left_stick[0] - wp.left_stick[0]) * alpha
                                )
                            ),
                            int(
                                round(
                                    wp.left_stick[1]
                                    + (next_wp.left_stick[1] - wp.left_stick[1]) * alpha
                                )
                            ),
                        )
                        rs = (
                            int(
                                round(
                                    wp.right_stick[0]
                                    + (next_wp.right_stick[0] - wp.right_stick[0])
                                    * alpha
                                )
                            ),
                            int(
                                round(
                                    wp.right_stick[1]
                                    + (next_wp.right_stick[1] - wp.right_stick[1])
                                    * alpha
                                )
                            ),
                        )
                        interp_state = (wp.buttons, wp.hat, ls, rs)
                        if interp_state != last_sent:
                            if not self._apply_if_current(
                                sender,
                                op_gen,
                                buttons=wp.buttons,
                                hat=wp.hat,
                                left_stick=ls,
                                right_stick=rs,
                                replace=True,
                            ):
                                interrupted = True
                                break
                            last_sent = interp_state
                            samples_sent += 1
                if interrupted:
                    break
                completed += 1
        finally:
            self._finish_input_op(op_gen, sender)

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            "status": "interrupted" if interrupted else "ok",
            "interrupted": interrupted,
            "source": AI_CONTROL_SOURCE,
            "waypoints_total": len(request.waypoints),
            "waypoints_completed": completed,
            "samples_sent": samples_sent,
            "deadman_refreshes": refreshes,
            "elapsed_ms": elapsed_ms,
            "posture": self._sender_snapshot(sender),
        }

    def input_neutral(self, request: InputNeutralRequest) -> dict[str, Any]:
        interrupted_active, deadman_cancelled = self._abort_active_op()
        sender = self._get_sender_optional()
        if sender is None:
            self._ai_holding = False
            return {
                "status": "neutral",
                "source": AI_CONTROL_SOURCE,
                "scope": "all" if request.clear_all else AI_CONTROL_SOURCE,
                "was_holding": False,
                "deadman_cancelled": deadman_cancelled,
                "interrupted_active": interrupted_active,
                "posture": {},
            }
        with self._input_lock:
            was_holding = self._release_ai_owner(sender, clear_all=request.clear_all)
        return {
            "status": "neutral",
            "source": AI_CONTROL_SOURCE,
            "scope": "all" if request.clear_all else AI_CONTROL_SOURCE,
            "was_holding": was_holding,
            "deadman_cancelled": deadman_cancelled,
            "interrupted_active": interrupted_active,
            "posture": self._sender_snapshot(sender),
        }

    def write_log(
        self,
        message: str,
        *,
        level: str = "info",
        source: str = AI_CONTROL_SOURCE,
    ) -> dict[str, Any]:
        """LogPane.sub_log_queue 経由で GUI ログ欄（結果＋時系列）とリングへ書き込む。"""
        text = str(message).strip()
        if not text:
            raise ControlOperationError(
                "invalid_request", "message は空でない文字列にしてください", status=400
            )
        prefix = f"[{source}] " if source else ""
        line = f"{prefix}{text}"
        from pokecon.ui import LogPane

        LogPane.sub_log_queue.put(line)
        return {
            "status": "ok",
            "source": source,
            "level": level,
            "text": line,
        }
