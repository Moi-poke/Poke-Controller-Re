#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""launcher.py - Blockly v2 バックグラウンド起動ランチャー（Tk 子ウィンドウなし）。

メニュー／ボタン押下で `:51793` サーバをバックグラウンド起動し、ブラウザを直接開く。
既に起動中ならサーバを再起動せずタブを再オープンする。保存・削除による
コマンド一覧再読込はスレッドセーフなフラグを `root.after` で回収して実行する。
"""

from __future__ import annotations

import queue
import threading
import webbrowser
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from loguru import logger
from pokecon.runtime.blockly import (
    BlocklyService,
    TrialRunnerBridge,
    get_shared_blockly_stack,
)
from pokecon.ui import WindowUtils
from pokecon.ui.blockly.server import BlocklyServer

_LOCK = threading.RLock()
_SERVER: BlocklyServer | None = None
_RUN_HOST: Any = None
_RELOAD_PENDING = threading.Event()
_GUI_CALLS: queue.Queue[tuple[Callable[[], Any], Future[Any]]] = queue.Queue()
_POLL_ACTIVE = False
_GUI_THREAD_ID: int | None = None
_POLL_INTERVAL_MS = 200
_GUI_CALL_TIMEOUT_S = 5.0


def _call_on_gui(fn: Callable[[], Any]) -> Any:
    if _GUI_THREAD_ID is not None and threading.get_ident() == _GUI_THREAD_ID:
        return fn()
    with _LOCK:
        poll_active = _POLL_ACTIVE
    if not poll_active:
        raise RuntimeError(
            "GUI ポーリングが停止しているためメインスレッド呼び出しを実行できません。"
        )
    fut: Future[Any] = Future()
    _GUI_CALLS.put((fn, fut))
    try:
        return fut.result(timeout=_GUI_CALL_TIMEOUT_S)
    except TimeoutError:
        if fut.cancel():
            raise
        return fut.result()


def _make_host_bridge(host: Any) -> TrialRunnerBridge:
    def _is_busy() -> bool:
        runner = getattr(host, "runner", None)
        return bool(runner.is_busy()) if runner is not None else False

    def _start_cmd(cls: type, inputs: dict[str, Any]) -> str | None:
        def _run() -> str | None:
            panel = getattr(host, "command_panel", None) or host
            fn = getattr(panel, "start_external_command", None)
            if not callable(fn):
                return "本体が外部コマンド起動に対応していません。"
            return fn(cls, inputs)

        return _call_on_gui(_run)

    def _stop_cmd() -> None:
        def _stop() -> None:
            panel = getattr(host, "command_panel", None) or host
            fn = getattr(panel, "stopPlay", None)
            if callable(fn):
                fn()

        try:
            _call_on_gui(_stop)
        except Exception as exc:
            logger.debug(f"stopPlay 呼び出し失敗: {exc}")

    def _get_running() -> Any | None:
        runner = getattr(host, "runner", None)
        return getattr(runner, "running_command", None) if runner is not None else None

    def _release_neutral() -> None:
        sender = getattr(getattr(host, "serial", None), "sender", None)
        fn = getattr(sender, "sendNeutralAll", None)
        if not callable(fn):
            return
        if _GUI_THREAD_ID is not None and threading.get_ident() == _GUI_THREAD_ID:
            try:
                fn()
            except Exception as exc:
                logger.debug(f"sendNeutralAll 呼び出し失敗: {exc}")
            return
        with _LOCK:
            poll_active = _POLL_ACTIVE
        if poll_active:
            try:
                _call_on_gui(fn)
                return
            except Exception as exc:
                logger.debug(f"sendNeutralAll GUI 呼び出し失敗（直接実行へ）: {exc}")
        try:
            fn()
        except Exception as exc:
            logger.debug(f"sendNeutralAll 直接実行失敗: {exc}")

    return TrialRunnerBridge(
        is_busy=_is_busy,
        start_command=_start_cmd,
        stop_command=_stop_cmd,
        get_running_command=_get_running,
        release_neutral=_release_neutral,
    )


def _drain_gui_calls() -> None:
    while True:
        try:
            fn, fut = _GUI_CALLS.get_nowait()
        except queue.Empty:
            break
        if not fut.set_running_or_notify_cancel():
            continue
        try:
            fut.set_result(fn())
        except Exception as exc:
            fut.set_exception(exc)


def _get_host_transport(host: Any) -> Any | None:
    sender = getattr(getattr(host, "serial", None), "sender", None)
    return getattr(sender, "transport", None)


def _tick_host_integration(srv: BlocklyServer, host: Any) -> None:
    if host is None:
        return
    if srv.record_manager.recording:
        tr = _get_host_transport(host)
        if tr is not None:
            srv.record_manager.follow(tr)
        sender = getattr(getattr(host, "serial", None), "sender", None)
        get_owners = getattr(sender, "getOwners", None)
        get_arb = getattr(sender, "getArbitration", None)
        owners = get_owners() if callable(get_owners) else None
        arb = get_arb() if callable(get_arb) else None
        srv.record_manager.observe_owners(
            owners if isinstance(owners, dict) else None,
            arb if isinstance(arb, dict) else None,
        )
    srv.trial_manager.sync_host_pause()
    panel = getattr(host, "command_panel", None) or host
    sync_ui = getattr(panel, "syncPauseState", None)
    if callable(sync_ui):
        try:
            sync_ui()
        except Exception as exc:
            logger.debug(f"syncPauseState 失敗: {exc}")
    srv.trial_manager.enforce_deadline()


def _schedule_poll(
    root: Any,
    *,
    is_busy: Callable[[], bool] | None,
    reload_commands: Callable[[], None],
) -> None:
    global _POLL_ACTIVE

    def _tick() -> None:
        global _POLL_ACTIVE
        _drain_gui_calls()
        with _LOCK:
            srv = _SERVER
            host = _RUN_HOST
            running = srv is not None and srv.is_running
        if not running or srv is None:
            _POLL_ACTIVE = False
            return
        _tick_host_integration(srv, host)
        if _RELOAD_PENDING.is_set():
            busy = False
            if is_busy is not None:
                try:
                    busy = bool(is_busy())
                except Exception:
                    busy = False
            if not busy:
                _RELOAD_PENDING.clear()
                try:
                    reload_commands()
                except Exception as exc:
                    logger.warning(f"Blockly v2 保存後の再読込に失敗: {exc}")
        try:
            if root is not None and callable(getattr(root, "after", None)):
                root.after(_POLL_INTERVAL_MS, _tick)
            else:
                _POLL_ACTIVE = False
        except Exception:
            _POLL_ACTIVE = False

    with _LOCK:
        if _POLL_ACTIVE:
            return
        _POLL_ACTIVE = True
    try:
        if root is not None and callable(getattr(root, "after", None)):
            root.after(_POLL_INTERVAL_MS, _tick)
        else:
            _POLL_ACTIVE = False
    except Exception:
        _POLL_ACTIVE = False


def _copy_url_to_clipboard(url: str, root: Any) -> bool:
    if root is None:
        return False
    clip_clear = getattr(root, "clipboard_clear", None)
    clip_append = getattr(root, "clipboard_append", None)
    if not (callable(clip_clear) and callable(clip_append)):
        return False
    try:
        clip_clear()
        clip_append(url)
        return True
    except Exception as exc:
        logger.debug(f"URL のクリップボードコピーに失敗: {exc}")
        return False


def _open_browser_url(url: str, root: Any) -> bool:
    """ブラウザを開き、開けない環境では URL をクリップボードとログへ案内する。"""
    if WindowUtils.is_windows_low_integrity():
        # Low IL では os.startfile が例外を出さずブラウザ側が 0x80000003 で落ちるため事前検知する。
        logger.warning(
            f"Windows の整合性レベルが Low のためブラウザを自動起動できません: {url}"
        )
        if _copy_url_to_clipboard(url, root):
            print(
                f"整合性レベル Low のためブラウザを自動起動できません。"
                f"URL をコピーしました: {url}"
                "（手動で開くかフォルダの整合性レベルを確認してください）"
            )
        else:
            print(
                "整合性レベル Low のためブラウザを自動起動できません。"
                f"手動で開くかフォルダの整合性レベルを確認してください: {url}"
            )
        return False
    err: Exception | None = None
    try:
        opened = bool(webbrowser.open(url))
    except Exception as exc:
        opened = False
        err = exc
    if opened:
        return True
    logger.warning(
        f"ブラウザ自動起動に失敗しました: {url}" + (f" ({err})" if err else "")
    )
    if _copy_url_to_clipboard(url, root):
        print(
            f"Blockly エディタを起動しました: {url}"
            "（ブラウザが自動で開かないため URL をクリップボードへコピーしました）"
        )
    else:
        print(
            f"Blockly エディタを起動しました: {url}"
            "（ブラウザが自動で開かない場合はこの URL を開いてください）"
        )
    return False


def open_blockly(
    root: Any,
    *,
    app_dir: str | Path,
    reload_commands: Callable[[], None],
    is_busy: Callable[[], bool] | None = None,
    get_frame: Callable[[], bytes | None] | None = None,
    is_connected: Callable[[], bool] | None = None,
    run_host: Any = None,
    is_record_blocked: Callable[[], str | None] | None = None,
    service: BlocklyService | None = None,
    open_browser: bool = True,
) -> str:
    """Blockly v2 を起動してブラウザを開く（Tk 子ウィンドウは作らない）。"""
    global _SERVER, _RUN_HOST, _GUI_THREAD_ID
    _GUI_THREAD_ID = threading.get_ident()
    with _LOCK:
        if run_host is not None:
            _RUN_HOST = run_host
        if _SERVER is not None and _SERVER.is_running:
            if run_host is not None:
                _SERVER.trial_manager.set_bridge(_make_host_bridge(run_host))
                _SERVER.get_transport = lambda: _get_host_transport(run_host)
            url = _SERVER.url
        else:
            stack = get_shared_blockly_stack(app_dir)
            share_stack = service is None or service is stack.service
            bridge = _make_host_bridge(run_host) if run_host is not None else None
            if share_stack and bridge is not None:
                stack.trial_manager.set_bridge(bridge)
            srv = BlocklyServer(
                app_dir,
                service=stack.service if share_stack else service,
                trial_manager=stack.trial_manager if share_stack else None,
                record_manager=stack.record_manager if share_stack else None,
                runner_bridge=bridge,
                get_frame=get_frame,
                get_transport=(
                    (lambda: _get_host_transport(run_host))
                    if run_host is not None
                    else None
                ),
                is_connected=is_connected,
                is_record_blocked=is_record_blocked,
                on_commands_changed=_RELOAD_PENDING.set,
            )
            url = srv.start()
            _SERVER = srv
    _schedule_poll(root, is_busy=is_busy, reload_commands=reload_commands)
    if open_browser:
        _open_browser_url(url, root)
    return url


def stop_blockly() -> None:
    """バックグラウンドの Blockly v2 サーバを安全停止する。"""
    global _SERVER, _RUN_HOST, _POLL_ACTIVE, _GUI_THREAD_ID
    with _LOCK:
        srv = _SERVER
    if srv is not None:
        try:
            srv.trial_manager.stop_active()
        except Exception as exc:
            logger.debug(f"stop_blockly 時の試し実行停止に失敗: {exc}")
    with _LOCK:
        srv = _SERVER
        _SERVER = None
        _RUN_HOST = None
        _POLL_ACTIVE = False
        _GUI_THREAD_ID = None
    _RELOAD_PENDING.clear()
    if srv is not None:
        srv.stop()


def is_blockly_recording() -> bool:
    """Blockly v2 で操作記録中かを返す（通常コマンド実行の排他制御用）。"""
    with _LOCK:
        if _SERVER is None or not _SERVER.is_running:
            return False
        return bool(_SERVER.record_manager.recording)


def is_blockly_running() -> bool:
    with _LOCK:
        return _SERVER is not None and _SERVER.is_running


def get_blockly_url() -> str | None:
    with _LOCK:
        if _SERVER is None or not _SERVER.is_running:
            return None
        return _SERVER.url


def get_blockly_service() -> BlocklyService | None:
    with _LOCK:
        return _SERVER.service if _SERVER is not None else None
