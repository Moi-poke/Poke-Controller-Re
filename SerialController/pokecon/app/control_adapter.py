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
    STICK_CENTER,
    ControlLogRing,
    ControlOperationError,
    InputActionsRequest,
    InputNeutralRequest,
    InputPostureRequest,
    RunCommandRequest,
    normalize_profile_key,
)
from pokecon.paths import BASE_DIR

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
        self._timer_lock = threading.Lock()
        self._deadline_timer: threading.Timer | None = None
        self._input_lock = threading.Lock()
        self._deadman_timer: threading.Timer | None = None
        self._posture_gen: int = 0
        self._ai_holding: bool = False

    def get_app_dir(self) -> str:
        return str(self._base_dir)

    def _call_on_gui(self, fn: Callable[[], _T]) -> _T:
        """GUI スレッド上で fn を実行し結果を待つ。inbox 不在のテスト環境では直接呼ぶ。"""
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
        """稼働中の上限時間・デッドマンタイマーを取り消し、AI 押下状態を安全に解放する。"""
        with self._timer_lock:
            timer = self._deadline_timer
            self._deadline_timer = None
            deadman = self._deadman_timer
            self._deadman_timer = None
            self._posture_gen += 1
        if timer is not None:
            timer.cancel()
        if deadman is not None:
            deadman.cancel()
        try:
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
        cam = getattr(self._app, "camera", None)
        if cam is None:
            return None, 0.0
        try:
            frame = cam.readFrame()
        except Exception:
            return None, 0.0
        if frame is None:
            return None, 0.0
        return frame, time.time()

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
            err = panel.start_external_command(cmd_cls, resolved_inputs)
            if err is not None:
                raise ControlOperationError("start_failed", str(err), status=409)
            launched = getattr(runner, "running_command", None)
            overrides = getattr(panel, "tag_overrides", None)
            tag_overrides: dict[str, list[str]] = (
                overrides if isinstance(overrides, dict) else {}
            )
            meta = _serialize_command_class(
                cmd_cls, kind, self._base_dir, tag_overrides
            )
            return launched, meta

        launched_cmd, meta = self._call_on_gui(_start_on_gui)
        self._arm_deadline_timer(launched_cmd, request.max_seconds)
        return {
            "status": "started",
            "name": meta["name"],
            "class_name": meta["class_name"],
            "kind": meta["kind"],
            "file": meta["file"],
            "max_seconds": request.max_seconds,
            "inputs": resolved_inputs,
        }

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
            sender.setStick("L", left_stick[0], left_stick[1], source=AI_CONTROL_SOURCE)
        if right_stick is not None:
            sender.setStick(
                "R", right_stick[0], right_stick[1], source=AI_CONTROL_SOURCE
            )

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

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        self._require_runner_idle()
        sender = self._require_connected_sender()
        self._cancel_deadman()
        t0 = time.monotonic()
        executed = 0
        with self._input_lock:
            self._require_runner_idle()
            try:
                for step in request.steps:
                    has_input = (
                        bool(step.buttons)
                        or step.hat is not None
                        or step.left_stick is not None
                        or step.right_stick is not None
                    )
                    if has_input:
                        self._apply_ai_posture(
                            sender,
                            buttons=step.buttons,
                            hat=step.hat,
                            left_stick=step.left_stick,
                            right_stick=step.right_stick,
                            replace=True,
                        )
                        if step.duration_ms > 0:
                            time.sleep(step.duration_ms / 1000.0)
                        self._release_ai_owner(sender)
                    executed += 1
                    if step.wait_ms > 0:
                        time.sleep(step.wait_ms / 1000.0)
            finally:
                self._release_ai_owner(sender)

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            "status": "ok",
            "source": AI_CONTROL_SOURCE,
            "steps_executed": executed,
            "elapsed_ms": elapsed_ms,
            "posture": self._sender_snapshot(sender),
        }

    def set_input_posture(self, request: InputPostureRequest) -> dict[str, Any]:
        self._require_runner_idle()
        sender = self._require_connected_sender()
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

    def input_neutral(self, request: InputNeutralRequest) -> dict[str, Any]:
        deadman_cancelled = self._cancel_deadman()
        sender = self._get_sender_optional()
        if sender is None:
            self._ai_holding = False
            return {
                "status": "neutral",
                "source": AI_CONTROL_SOURCE,
                "scope": "all" if request.clear_all else AI_CONTROL_SOURCE,
                "was_holding": False,
                "deadman_cancelled": deadman_cancelled,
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
            "posture": self._sender_snapshot(sender),
        }
