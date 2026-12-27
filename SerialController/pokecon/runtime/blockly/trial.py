#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""trial.py - Blockly v2 試し実行＆デバッガバックエンド（GUI 非依存）。

旧 `runtime/blockly_run.py` に依存せず、以下を保証する:
- 一時停止／ブレークポイント／停止／例外／タイムアウトの全経路でコントローラを中立化
- `paused_total` を用いたポーズ時間補正付きのタイムアウト判定
- `doc.workspace.variables` 由来のユーザー変数のみを型制限・200文字上限でウォッチ
- SSE `trial_state` 配信は通常実行中 ~18 Hz（55 ms 間隔）で間引き、状態遷移時は即時配信
- 未保存の Pack コマンドにも `_pokecon_pack_name` / `_pokecon_pack_requires` / `lib/` を注入
- 完了後も直近 16 件の `runId` スナップショットを保持し再接続ポーリングに対応
"""

from __future__ import annotations

import ast
import inspect
import itertools
import keyword
import math
import re
import sys
import threading
import time
import traceback
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger
from pokecon.domain.blockly.codegen import generate_python
from pokecon.domain.blockly.schema import BlocklyDocument, ScopeSpec
from pokecon.domain.blockly.validator import (
    validate_document,
    validate_generated_code,
)
from pokecon.domain.scene_spec import PACKS_DIRNAME, sanitize_pack_name
from pokecon.runtime.blockly.live_hub import LiveHub
from pokecon.runtime.blockly.service import BlocklyService

MAX_LOG_LINES = 500
MAX_WATCH_REPR = 200
MAX_RETAINED_RUNS = 16
SSE_THROTTLE_S = 0.055  # ~18 Hz
_IDENT_RE = re.compile(r"[^A-Za-z0-9_]")
_LIB_PATH_LOCK = threading.RLock()
_LIB_PATH_REFS: dict[str, int] = {}
_LIB_PATH_OWNED: set[str] = set()


def _acquire_lib_dirs(lib_dirs: Sequence[Path]) -> list[str]:
    """Pack lib/ を優先順（自 Pack が requires より先）で参照カウント付き追加する。"""
    acquired: list[str] = []
    with _LIB_PATH_LOCK:
        for ldir in reversed(lib_dirs):
            sdir = str(ldir)
            if _LIB_PATH_REFS.get(sdir, 0) == 0 and sdir not in sys.path:
                sys.path.insert(0, sdir)
                _LIB_PATH_OWNED.add(sdir)
            _LIB_PATH_REFS[sdir] = _LIB_PATH_REFS.get(sdir, 0) + 1
            acquired.append(sdir)
    return acquired


def _release_lib_dirs(acquired: Sequence[str]) -> None:
    """参照カウントが 0 になった自前追加パスのみ sys.path から外す。"""
    with _LIB_PATH_LOCK:
        for sdir in acquired:
            ref = _LIB_PATH_REFS.get(sdir, 0) - 1
            if ref <= 0:
                _LIB_PATH_REFS.pop(sdir, None)
                if sdir in _LIB_PATH_OWNED:
                    _LIB_PATH_OWNED.discard(sdir)
                    if sdir in sys.path:
                        sys.path.remove(sdir)
            else:
                _LIB_PATH_REFS[sdir] = ref


class _TrialStopError(RuntimeError):
    """試し実行を即時停止・タイムアウト終了させる内部例外。"""


@dataclass
class TrialRunnerBridge:
    """実機／テスト実行器への橋渡しコールバック集合。"""

    is_busy: Callable[[], bool] = lambda: False
    start_command: Callable[[type, dict[str, Any]], str | None] = (
        lambda _cls, _inputs: "本体と未接続のため試し実行できません。"
    )
    stop_command: Callable[[], None] = lambda: None
    get_running_command: Callable[[], Any | None] = lambda: None
    release_neutral: Callable[[], None] = lambda: None


@dataclass
class TrialSession:
    """1 回の試し実行の状態とログ・変数ウォッチを保持する。"""

    run_id: int
    scope: ScopeSpec
    stem: str
    max_seconds: float = 0.0
    breakpoints: set[str] = field(default_factory=set)
    run_to: str = ""
    user_vars: dict[str, str] = field(default_factory=dict)  # py_name -> display_name
    status: str = "starting"  # starting|running|paused|finished|stopped|timeout|error
    running: bool = True
    paused: bool = False
    step_mode: bool = False
    pause_requested: bool = False
    stop_requested: bool = False
    timed_out: bool = False
    block_id: str = ""
    result: str = ""
    error: str = ""
    error_block: str = ""
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float = 0.0
    logs: list[dict[str, Any]] = field(default_factory=list)
    vars_state: list[dict[str, Any]] = field(default_factory=list)
    wait_progress: dict[str, Any] | None = None
    _prev_vars: dict[str, str] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _cmd_lock: threading.Lock = field(default_factory=threading.Lock)
    _wake: threading.Event = field(default_factory=threading.Event)
    _done_event: threading.Event = field(default_factory=threading.Event)
    _paused_accum: float = 0.0
    _paused_since: float | None = None
    _last_sse_emit: float = 0.0
    _last_emitted_seq: int = 0
    _log_seq: int = 0
    _cmd_ref: Any = None
    _cmd_cls: type | None = None

    def paused_total(self) -> float:
        with self._lock:
            total = self._paused_accum
            if self._paused_since is not None:
                total += max(0.0, time.monotonic() - self._paused_since)
            return total

    def append_log(self, text: str, kind: str = "info") -> None:
        with self._lock:
            self._log_seq += 1
            self.logs.append(
                {
                    "seq": self._log_seq,
                    "text": str(text)[:400],
                    "kind": kind,
                    "ts": time.time(),
                }
            )
            if len(self.logs) > MAX_LOG_LINES:
                self.logs = self.logs[-MAX_LOG_LINES:]

    def update_vars(self, frame_locals: Mapping[str, Any]) -> None:
        if not self.user_vars:
            return
        next_list: list[dict[str, Any]] = []
        with self._lock:
            for py_name, disp_name in self.user_vars.items():
                if py_name not in frame_locals:
                    continue
                formatted = _safe_format_var(frame_locals[py_name])
                if formatted is None:
                    continue
                changed = (
                    py_name in self._prev_vars and self._prev_vars[py_name] != formatted
                )
                self._prev_vars[py_name] = formatted
                next_list.append(
                    {"name": disp_name, "value": formatted, "changed": changed}
                )
            if next_list:
                self.vars_state = next_list

    def finish(
        self,
        status: str,
        result_label: str,
        *,
        error: str = "",
        error_block: str = "",
    ) -> None:
        with self._lock:
            if not self.running:
                return
            if self._paused_since is not None:
                self._paused_accum += max(0.0, time.monotonic() - self._paused_since)
                self._paused_since = None
            self.running = False
            self.paused = False
            self.status = status
            self.result = result_label
            self.error = error
            self.error_block = error_block
            self.wait_progress = None
            self.finished_at = time.monotonic()
            self._wake.set()

    def snapshot(self, since: int = 0) -> dict[str, Any]:
        with self._lock:
            logs_slice = [item for item in self.logs if item["seq"] > since]
            cursor = self.logs[-1]["seq"] if self.logs else since
            return {
                "runId": self.run_id,
                "scope": self.scope.to_dict(),
                "stem": self.stem,
                "status": self.status,
                "running": self.running,
                "paused": self.paused,
                "blockId": self.block_id,
                "result": self.result,
                "error": self.error,
                "errorBlock": self.error_block,
                "timedOut": self.timed_out,
                "maxSeconds": self.max_seconds,
                "breakpoints": sorted(self.breakpoints),
                "runTo": self.run_to,
                "vars": list(self.vars_state),
                "waitProgress": dict(self.wait_progress)
                if self.wait_progress is not None
                else None,
                "logs": logs_slice,
                "cursor": cursor,
            }


def _safe_format_var(val: Any) -> str | None:
    """ウォッチ対象として安全な値のみ短く文字列化する（ndarray 等の巨大物を除外）。"""
    if val is None or isinstance(val, (bool, int, float)):
        try:
            text = repr(val)
        except Exception:
            return None
        return text if len(text) <= MAX_WATCH_REPR else text[: MAX_WATCH_REPR - 1] + "…"
    if isinstance(val, str):
        text = repr(val)
        return text if len(text) <= MAX_WATCH_REPR else text[: MAX_WATCH_REPR - 1] + "…"
    # numpy.ndarray / torch.Tensor / 画像バッファ等はモジュール名・属性で除外
    cls_mod = type(val).__module__ or ""
    if cls_mod.startswith(("numpy", "cv2", "PIL", "torch")):
        return None
    if isinstance(val, (list, tuple, dict, set)) and len(val) <= 32:
        try:
            text = repr(val)
        except Exception:
            return None
        return text if len(text) <= MAX_WATCH_REPR else text[: MAX_WATCH_REPR - 1] + "…"
    return None


def _build_user_var_map(doc: BlocklyDocument) -> dict[str, str]:
    """`doc.workspace.variables` を codegen と同じ写像規則で `{py_name: display_name}` にする。"""
    raw_vars = doc.workspace.get("variables")
    if not isinstance(raw_vars, list):
        return {}
    used: set[str] = set()
    mapping: dict[str, str] = {}
    counter = 0
    for entry in raw_vars:
        if isinstance(entry, Mapping):
            display = str(entry.get("name", "") or entry.get("id", "") or "").strip()
        else:
            display = str(entry or "").strip()
        if not display:
            continue
        candidate = _IDENT_RE.sub("_", display)
        if not candidate or candidate[0].isdigit():
            counter += 1
            candidate = f"var_{counter}"
        if keyword.iskeyword(candidate) or candidate.startswith("_loop_"):
            candidate = f"v_{candidate}"
        base = candidate
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate)
        mapping[candidate] = display
    return mapping


def _check_debug_steps_only_literals(code: str) -> list[str]:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"構文エラー（行 {exc.lineno}）: {exc.msg}"]
    errors: list[str] = []
    allowed_func_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "_pokecon_step":
                allowed_func_ids.add(id(node.func))
                if (
                    node.keywords
                    or len(node.args) != 1
                    or not isinstance(node.args[0], ast.Constant)
                    or not isinstance(node.args[0].value, str)
                ):
                    errors.append(
                        "_pokecon_step の引数は位置引数の文字列リテラルのみ許可されます。"
                    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "_pokecon_step":
            if id(node) not in allowed_func_ids:
                errors.append("_pokecon_step は直接呼び出し以外では参照できません。")
    return errors


def _collect_pack_lib_dirs(
    app_dir: Path, scope: ScopeSpec, requires: Sequence[str]
) -> list[Path]:
    dirs: list[Path] = []
    packs_root = app_dir / PACKS_DIRNAME
    names: list[str] = []
    if scope.kind == "pack" and scope.pack:
        names.append(scope.pack)
    for req in requires:
        rname = str(req).strip().split(">=", 1)[0].split("==", 1)[0].strip()
        if rname:
            try:
                names.append(sanitize_pack_name(rname, allow_empty_as_draft=False))
            except ValueError:
                continue
    seen: set[str] = set()
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        lib_dir = packs_root / name / "lib"
        if lib_dir.is_dir() and not lib_dir.is_symlink():
            dirs.append(lib_dir.resolve())
    return dirs


def _resume_cmd_if_paused(cmd: Any | None) -> None:
    """本体コマンドが一時停止中であれば即座に resume() してデッドロックを防ぐ。"""
    if cmd is None:
        return
    is_paused_fn = getattr(cmd, "isPaused", None)
    resume_fn = getattr(cmd, "resume", None)
    if not callable(resume_fn):
        return
    try:
        if not callable(is_paused_fn) or bool(is_paused_fn()):
            resume_fn()
    except Exception as exc:
        logger.debug(f"resume時の cmd.resume() 失敗: {exc}")


class TrialManager:
    """Blockly v2 の試し実行＆デバッガを統括するクラス。"""

    def __init__(
        self,
        service: BlocklyService,
        *,
        live_hub: LiveHub | None = None,
        runner_bridge: TrialRunnerBridge | None = None,
    ) -> None:
        self._service = service
        self._live_hub = live_hub if live_hub is not None else service.live_hub
        self._bridge = (
            runner_bridge if runner_bridge is not None else TrialRunnerBridge()
        )
        self._lock = threading.RLock()
        self._run_ids = itertools.count(1)
        self._current: TrialSession | None = None
        self._history: OrderedDict[int, TrialSession] = OrderedDict()
        self._default_breakpoints: set[str] = set()

    def set_bridge(self, bridge: TrialRunnerBridge) -> None:
        with self._lock:
            self._bridge = bridge

    def is_running(self) -> bool:
        with self._lock:
            return self._current is not None and self._current.running

    def _emit_state(self, session: TrialSession, *, force: bool = False) -> None:
        if self._live_hub is None:
            return
        with self._lock:
            if self._current is not None and self._current is not session:
                return
        now = time.monotonic()
        if not force and (now - session._last_sse_emit) < SSE_THROTTLE_S:
            return
        session._last_sse_emit = now
        snap = session.snapshot(session._last_emitted_seq)
        session._last_emitted_seq = int(snap["cursor"])
        self._live_hub.publish("trial_state", snap)

    def _safe_release_neutral(self, cmd: Any | None = None) -> None:
        if cmd is not None:
            suspend = getattr(cmd, "_suspendPosture", None)
            if callable(suspend):
                try:
                    suspend()
                except Exception:
                    pass
        try:
            self._bridge.release_neutral()
        except Exception as exc:
            logger.debug(f"release_neutral で例外（無視して継続）: {exc}")

    def _safe_release_neutral_if_current(
        self, session: TrialSession, cmd: Any | None = None
    ) -> None:
        with self._lock:
            is_current = self._current is session
        if is_current:
            self._safe_release_neutral(cmd)

    def _check_timeout(self, session: TrialSession, cmd: Any | None) -> bool:
        if session.max_seconds <= 0.0:
            return False
        with session._lock:
            if session.status == "starting" or session.paused:
                return False
        cmd_paused = 0.0
        if cmd is not None:
            try:
                cmd_paused = float(getattr(cmd, "paused_total", 0.0) or 0.0)
            except (TypeError, ValueError):
                cmd_paused = 0.0
        paused_total = max(cmd_paused, session.paused_total())
        elapsed = (time.monotonic() - session.started_at) - paused_total
        if elapsed >= session.max_seconds:
            session.timed_out = True
            session.stop_requested = True
            return True
        return False

    def _wait_while_paused(
        self,
        session: TrialSession,
        cmd: Any,
        block_id: str,
        reason: str,
    ) -> None:
        with session._lock:
            session.paused = True
            session.pause_requested = False
            session.status = "paused"
            session.block_id = block_id
            if session._paused_since is None:
                session._paused_since = time.monotonic()
            session._wake.clear()
        session.append_log(f"一時停止: {reason}", "warn")
        pause_fn = getattr(cmd, "pause", None)
        if callable(pause_fn):
            try:
                pause_fn()
            except Exception as exc:
                logger.debug(f"cmd.pause() 失敗: {exc}")
        self._safe_release_neutral(cmd)
        self._emit_state(session, force=True)

        is_paused_fn = getattr(cmd, "isPaused", None)
        cmd_paused_on_entry = False
        if callable(is_paused_fn):
            try:
                cmd_paused_on_entry = bool(is_paused_fn())
            except Exception:
                cmd_paused_on_entry = False
        while True:
            if session.stop_requested or not getattr(cmd, "alive", True):
                break
            if cmd_paused_on_entry and callable(is_paused_fn):
                try:
                    # 本体 GUI（F7 / 一時停止ボタン / Control API）からの再開も取りこぼさない
                    if not is_paused_fn():
                        break
                except Exception:
                    pass
            if session._wake.wait(timeout=0.05):
                session._wake.clear()
                if not session.paused or session.stop_requested:
                    break

        with session._lock:
            if session._paused_since is not None:
                session._paused_accum += max(
                    0.0, time.monotonic() - session._paused_since
                )
                session._paused_since = None
            session.paused = False
            if not session.stop_requested and session.running:
                session.status = "running"
        if not session.stop_requested and getattr(cmd, "alive", True):
            resume_fn = getattr(cmd, "resume", None)
            if callable(resume_fn):
                try:
                    resume_fn()
                except Exception as exc:
                    logger.debug(f"cmd.resume() 失敗: {exc}")
            self._emit_state(session, force=True)

    def _build_trial_class(
        self,
        doc: BlocklyDocument,
        session: TrialSession,
    ) -> tuple[type | None, list[str]]:
        ext_map = self._service.extensions.get_extensions_for(
            doc.meta.scope, doc.meta.requires
        )
        gen = generate_python(doc, extensions=ext_map, debug=True)
        doc_diags = validate_document(doc, extensions=ext_map)
        code_diags = (
            validate_generated_code(gen.code, allow_debug_step=True) if gen.code else []
        )
        errors = [
            d.message
            for d in (*doc_diags, *gen.diagnostics, *code_diags)
            if d.level == "error"
        ]
        if errors:
            return None, errors
        errors.extend(_check_debug_steps_only_literals(gen.code))
        if errors:
            return None, errors

        lib_dirs = _collect_pack_lib_dirs(
            self._service.app_dir, doc.meta.scope, doc.meta.requires
        )
        ns: dict[str, Any] = {"__name__": f"pokecon_blockly_trial_{session.run_id}"}
        added_paths = _acquire_lib_dirs(lib_dirs)
        try:
            exec(compile(gen.code, f"<blockly_trial_{session.run_id}>", "exec"), ns)
        except Exception as exc:
            return None, [f"試し実行クラスの構築に失敗しました: {exc}"]
        finally:
            _release_lib_dirs(added_paths)

        classes = [
            obj
            for obj in ns.values()
            if isinstance(obj, type) and obj.__module__ == ns["__name__"]
        ]
        if len(classes) != 1:
            return None, ["試し実行コマンドクラスを一意に特定できませんでした。"]
        raw_cls: Any = classes[0]
        orig_do = raw_cls.do
        orig_check = getattr(raw_cls, "checkIfAlive", None)
        self._install_trial_hooks(raw_cls, doc, session, lib_dirs, orig_do, orig_check)
        return raw_cls, []

    def _install_trial_hooks(
        self,
        raw_cls: Any,
        doc: BlocklyDocument,
        session: TrialSession,
        lib_dirs: list[Path],
        orig_do: Any,
        orig_check: Any,
    ) -> None:
        manager = self

        def _stop_flag() -> bool:
            with session._lock:
                return bool(session.stop_requested)

        def _wrapped_check(self_cmd: Any) -> bool:
            if _stop_flag():
                manager._safe_release_neutral_if_current(session, self_cmd)
                raise _TrialStopError("停止しました")
            if manager._check_timeout(session, self_cmd):
                manager._safe_release_neutral_if_current(session, self_cmd)
                raise _TrialStopError("制限時間に達したため停止しました")
            if session.pause_requested and not session.paused:
                manager._wait_while_paused(
                    session, self_cmd, session.block_id, "一時停止要求"
                )
                if _stop_flag():
                    manager._safe_release_neutral_if_current(session, self_cmd)
                    raise _TrialStopError("停止しました")
            if callable(orig_check):
                return bool(orig_check(self_cmd))
            if not getattr(self_cmd, "alive", True):
                raise _TrialStopError("停止しました")
            return True

        def _pokecon_step(self_cmd: Any, block_id: str) -> None:
            _wrapped_check(self_cmd)
            with session._lock:
                session.block_id = str(block_id)
                hit_run_to = bool(session.run_to and session.run_to == block_id)
                hit_bp = block_id in session.breakpoints
                hit_step = session.step_mode
                if hit_run_to:
                    session.run_to = ""
                if hit_step:
                    session.step_mode = False
            caller = inspect.currentframe()
            try:
                if caller is not None and caller.f_back is not None:
                    session.update_vars(caller.f_back.f_locals)
            finally:
                del caller
            if hit_run_to or hit_bp or hit_step:
                reason = (
                    "ここまで実行で停止"
                    if hit_run_to
                    else ("ブレークポイント" if hit_bp else "1 ブロック進む")
                )
                manager._wait_while_paused(session, self_cmd, block_id, reason)
                if session.stop_requested:
                    manager._safe_release_neutral_if_current(session, self_cmd)
                    raise _TrialStopError("停止しました")
            else:
                manager._emit_state(session, force=False)

        def _wrapped_do(self_cmd: Any) -> None:
            session._cmd_ref = self_cmd
            session.started_at = time.monotonic()
            with session._lock:
                if session.stop_requested or not session.running:
                    session._done_event.set()
                    return
                session.status = "running"
                session.running = True
            session.append_log("試し実行を開始しました。", "ok")
            manager._emit_state(session, force=True)

            exec_added_paths = _acquire_lib_dirs(lib_dirs)
            try:
                orig_do(self_cmd)
                self._finalize_trial_normal(session)
            except _TrialStopError as exc:
                if session.timed_out:
                    session.finish("timeout", "時間制限で停止", error=str(exc))
                    session.append_log(str(exc), "warn")
                else:
                    session.finish("stopped", "停止")
                    session.append_log("試し実行を停止しました。", "warn")
            except BaseException as exc:
                self._finalize_trial_exception(session, exc)
            finally:
                _release_lib_dirs(exec_added_paths)
                session._done_event.set()
                manager._safe_release_neutral_if_current(session, self_cmd)
                with manager._lock:
                    is_current = manager._current is session
                # 旧スレッドの遅延終了が後続の新規実行を上書きしないよう現行セッションのみ配信
                if is_current:
                    manager._emit_state(session, force=True)

        def _pokecon_wait_progress(
            self_cmd: Any, payload: dict[str, Any] | None
        ) -> None:
            with session._lock:
                session.wait_progress = dict(payload) if payload is not None else None
            manager._emit_state(session, force=(payload is None))

        raw_cls.POKECON_TRIAL = True
        if doc.meta.scope.kind == "pack" and doc.meta.scope.pack:
            raw_cls._pokecon_pack_name = doc.meta.scope.pack
        if doc.meta.requires:
            raw_cls._pokecon_pack_requires = tuple(doc.meta.requires)
        raw_cls.checkIfAlive = _wrapped_check
        raw_cls._pokecon_step = _pokecon_step
        raw_cls._pokecon_wait_progress = _pokecon_wait_progress
        raw_cls.do = _wrapped_do

    @staticmethod
    def _finalize_trial_normal(session: TrialSession) -> None:
        if session.timed_out:
            session.finish("timeout", "時間制限で停止")
            session.append_log("制限時間に達したため停止しました。", "warn")
        elif session.stop_requested:
            session.finish("stopped", "停止")
            session.append_log("試し実行を停止しました。", "warn")
        else:
            session.finish("finished", "完了")
            session.append_log("試し実行が完了しました。", "ok")

    @staticmethod
    def _finalize_trial_exception(session: TrialSession, exc: BaseException) -> None:
        if type(exc).__name__ == "StopThread" or session.stop_requested:
            if session.timed_out:
                session.finish("timeout", "時間制限で停止")
            else:
                session.finish("stopped", "停止")
            session.append_log("試し実行を停止しました。", "warn")
        else:
            tb = traceback.format_exc()
            logger.warning(f"Blockly v2 試し実行で例外: {tb}")
            session.finish(
                "error",
                "エラー",
                error=f"{type(exc).__name__}: {exc}",
                error_block=session.block_id,
            )
            session.append_log(f"エラー: {exc}", "warn")

    def start(
        self,
        doc: BlocklyDocument,
        *,
        inputs: Mapping[str, Any] | None = None,
        breakpoints: Sequence[str] | None = None,
        run_to: str = "",
        max_seconds: float = 0.0,
    ) -> dict[str, Any]:
        """試し実行を開始して `runId` 付き初期スナップショットを返す。"""
        try:
            ms = float(max_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError("maxSeconds は 0 以上の数値にしてください。") from exc
        if not math.isfinite(ms) or ms < 0.0:
            raise ValueError("maxSeconds は 0 以上の有限数値にしてください。")

        with self._lock:
            if self._current is not None and self._current.running:
                raise RuntimeError("すでに試し実行が動作中です。先に停止してください。")
            if self._bridge.is_busy():
                raise RuntimeError("本体で別のコマンドが実行中です。")
            if breakpoints is not None:
                self._default_breakpoints = {
                    str(b) for b in breakpoints if isinstance(b, str) and b.strip()
                }
            run_id = next(self._run_ids)
            session = TrialSession(
                run_id=run_id,
                scope=doc.meta.scope,
                stem=doc.meta.stem,
                max_seconds=ms,
                breakpoints=set(self._default_breakpoints),
                run_to=str(run_to or "").strip(),
                user_vars=_build_user_var_map(doc),
            )
            cls, errors = self._build_trial_class(doc, session)
            if cls is None:
                raise ValueError("実行できません: " + " / ".join(errors))
            session._cmd_cls = cls
            self._current = session
            self._history[run_id] = session
            while len(self._history) > MAX_RETAINED_RUNS:
                self._history.popitem(last=False)

        resolved_inputs = dict(inputs) if isinstance(inputs, Mapping) else {}
        err_msg = self._bridge.start_command(cls, resolved_inputs)
        if err_msg:
            session.finish("error", "開始失敗", error=str(err_msg))
            session._done_event.set()
            self._emit_state(session, force=True)
            raise RuntimeError(str(err_msg))
        self._emit_state(session, force=True)
        if ms > 0.0:

            def _watch_deadline() -> None:
                while session.running:
                    time.sleep(0.25)
                    self.enforce_deadline()

            threading.Thread(
                target=_watch_deadline,
                name=f"blockly-trial-deadline-{session.run_id}",
                daemon=True,
            ).start()
        return session.snapshot(0)

    def control(
        self,
        *,
        action: str,
        run_id: int | None = None,
        breakpoints: Sequence[str] | None = None,
        run_to: str | None = None,
    ) -> dict[str, Any]:
        """pause / resume / step / stop / breakpoints / run_to を制御する。"""
        act = str(action or "").strip().lower()
        if act not in {"pause", "resume", "step", "stop", "breakpoints", "run_to"}:
            raise ValueError(f"不明な制御アクションです: {act!r}")

        with self._lock:
            if breakpoints is not None and act == "breakpoints":
                bp_set = {
                    str(b) for b in breakpoints if isinstance(b, str) and b.strip()
                }
                self._default_breakpoints = bp_set
                if self._current is not None:
                    self._current.breakpoints = set(bp_set)
                    self._emit_state(self._current, force=True)
                    return self._current.snapshot(0)
                return {
                    "runId": 0,
                    "running": False,
                    "breakpoints": sorted(bp_set),
                }

            session = self._current
            if run_id is not None and run_id > 0:
                session = self._history.get(int(run_id))
            if session is None:
                if act == "stop":
                    self._safe_release_neutral(None)
                    return {"runId": 0, "running": False, "status": "stopped"}
                raise FileNotFoundError("対象の試し実行が見つかりません。")

        if act == "stop":
            with session._cmd_lock:
                with session._lock:
                    session.stop_requested = True
                    session.paused = False
                    cmd = session._cmd_ref
                    session._wake.set()
                try:
                    self._bridge.stop_command()
                except Exception as exc:
                    logger.debug(f"stop_command 例外: {exc}")
                self._safe_release_neutral(cmd)
                if session.running:
                    session.finish("stopped", "停止")
            self._emit_state(session, force=True)
            return session.snapshot(0)

        if act == "pause":
            with session._cmd_lock:
                with session._lock:
                    should_pause = (
                        session.running
                        and not session.paused
                        and not session.stop_requested
                    )
                    cmd = session._cmd_ref
                paused_now = False
                if should_pause and cmd is not None:
                    is_paused_fn = getattr(cmd, "isPaused", None)
                    pause_fn = getattr(cmd, "pause", None)
                    if callable(pause_fn):
                        try:
                            if callable(is_paused_fn) and bool(is_paused_fn()):
                                paused_now = True
                            else:
                                pause_fn()
                                paused_now = (
                                    bool(is_paused_fn())
                                    if callable(is_paused_fn)
                                    else True
                                )
                        except Exception as exc:
                            logger.debug(f"pause時の cmd.pause() 失敗: {exc}")
                with session._lock:
                    if (
                        session.running
                        and not session.paused
                        and not session.stop_requested
                    ):
                        if paused_now:
                            session.paused = True
                            session.pause_requested = False
                            session.status = "paused"
                            if session._paused_since is None:
                                session._paused_since = time.monotonic()
                        else:
                            session.pause_requested = True
            self._emit_state(session, force=True)
            return session.snapshot(0)

        if act == "resume":
            with session._cmd_lock:
                with session._lock:
                    session.step_mode = False
                    session.pause_requested = False
                    session.paused = False
                    if session._paused_since is not None:
                        session._paused_accum += max(
                            0.0, time.monotonic() - session._paused_since
                        )
                        session._paused_since = None
                    if not session.stop_requested and session.running:
                        session.status = "running"
                    cmd = session._cmd_ref
                    session._wake.set()
                _resume_cmd_if_paused(cmd)
            self._emit_state(session, force=True)
            return session.snapshot(0)

        if act == "step":
            with session._cmd_lock:
                with session._lock:
                    session.step_mode = True
                    session.pause_requested = False
                    session.paused = False
                    if session._paused_since is not None:
                        session._paused_accum += max(
                            0.0, time.monotonic() - session._paused_since
                        )
                        session._paused_since = None
                    if not session.stop_requested and session.running:
                        session.status = "running"
                    cmd = session._cmd_ref
                    session._wake.set()
                _resume_cmd_if_paused(cmd)
            self._emit_state(session, force=True)
            return session.snapshot(0)

        if act == "run_to":
            with session._cmd_lock:
                resumed = False
                with session._lock:
                    session.run_to = str(run_to or "").strip()
                    cmd = session._cmd_ref
                    if session.paused:
                        session.pause_requested = False
                        session.paused = False
                        if session._paused_since is not None:
                            session._paused_accum += max(
                                0.0, time.monotonic() - session._paused_since
                            )
                            session._paused_since = None
                        if not session.stop_requested and session.running:
                            session.status = "running"
                        session._wake.set()
                        resumed = True
                if resumed:
                    _resume_cmd_if_paused(cmd)
            self._emit_state(session, force=True)
            return session.snapshot(0)

        return session.snapshot(0)

    def sync_host_pause(self) -> None:
        """本体 GUI 側の一時停止／再開状態を試し実行セッションへ双方向同期する。"""
        with self._lock:
            session = self._current
        if session is None or not session.running:
            return
        if not session._cmd_lock.acquire(blocking=False):
            return
        changed = False
        try:
            with session._lock:
                cmd = session._cmd_ref
            is_paused_fn = getattr(cmd, "isPaused", None)
            if cmd is None or not callable(is_paused_fn):
                return
            try:
                host_paused = bool(is_paused_fn())
            except Exception:
                return
            with session._lock:
                if host_paused and not session.paused and not session.stop_requested:
                    session.paused = True
                    session.pause_requested = False
                    session.status = "paused"
                    if session._paused_since is None:
                        session._paused_since = time.monotonic()
                    changed = True
                elif not host_paused and session.paused:
                    if session._paused_since is not None:
                        session._paused_accum += max(
                            0.0, time.monotonic() - session._paused_since
                        )
                        session._paused_since = None
                    session.paused = False
                    if not session.stop_requested and session.running:
                        session.status = "running"
                    session._wake.set()
                    changed = True
        finally:
            session._cmd_lock.release()
        if changed:
            self._emit_state(session, force=True)

    def enforce_deadline(self) -> None:
        """定期監視（`root.after` 等）から呼ばれ、期限超過の試し実行を強制停止する。"""
        with self._lock:
            session = self._current
        if session is None or not session.running or session.max_seconds <= 0.0:
            return
        if self._check_timeout(session, session._cmd_ref):
            session._wake.set()
            try:
                self._bridge.stop_command()
            except Exception:
                pass
            self._safe_release_neutral(session._cmd_ref)
            session.finish("timeout", "時間制限で停止")
            self._emit_state(session, force=True)

    def stop_active(self) -> None:
        """実行中・一時停止中の試し実行を無制限を含め停止する（アプリ終了時用）。"""
        with self._lock:
            session = self._current
        if session is None or not session.running:
            return
        self.control(action="stop", run_id=session.run_id)

    def stop_if_bounded(self) -> None:
        """時間制限付きの試し実行が動いていれば停止する（サーバ終了時用）。"""
        with self._lock:
            session = self._current
        if session is None or not session.running or session.max_seconds <= 0.0:
            return
        self.control(action="stop", run_id=session.run_id)

    def status(self, *, run_id: int | None = None, since: int = 0) -> dict[str, Any]:
        """現在の（または指定 `runId` の）スナップショットを返す。"""
        with self._lock:
            session = (
                self._history.get(int(run_id))
                if run_id is not None and run_id > 0
                else self._current
            )
            bps = sorted(self._default_breakpoints)
        if session is None:
            return {
                "runId": 0,
                "status": "idle",
                "running": False,
                "paused": False,
                "blockId": "",
                "result": "",
                "error": "",
                "errorBlock": "",
                "timedOut": False,
                "breakpoints": bps,
                "vars": [],
                "logs": [],
                "cursor": since,
            }
        return session.snapshot(since)
