#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""command_dialog.py - 入力ダイアログ（DialogMixin / GUI スレッド委譲）.

PythonCommandBase から対話部を切り出した UI モジュール。
ウィジェット実体は ``dialog_widgets.py``、回復ダイアログ UI は
``recovery_dialog.py`` へ分離し、ここは GUI スレッド委譲・共通待機
（``_await_gui_dialog``）と ``DialogMixin`` 入口・互換再公開を担う。

互換:
  Commands/PythonCommandBase.py が PokeConDialogue を再公開するため、
      from Commands.PythonCommandBase import PokeConDialogue
  と書いている既存の利用者スクリプトはそのまま動く。
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import tkinter.ttk as ttk
import traceback
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain.recovery import RecoveryAdvice
from pokecon.ui.dialog_widgets import (
    PokeConDialogue,
    _ChoiceGrid,
    _ChoiceValue,
    _IntLimitValue,
)
from pokecon.ui.recovery_dialog import (
    _copy_to_clipboard,
    _open_folder,
    build_recovery_panel,
)

__all__ = [
    "DialogMixin",
    "PokeConDialogue",
    "_ChoiceGrid",
    "_ChoiceValue",
    "_IntLimitValue",
    "_copy_to_clipboard",
    "_ensure_gui_poll",
    "_open_folder",
    "_post_gui_task",
    "_purge_gui_tasks",
    "_take_gui_dropped",
    "build_recovery_panel",
]

# 作業側→GUI側の委譲待ち行列。作業スレッドはTkを触らず積むだけにし、
# GUI側がafterで取り出して走らせる（LogPane式）。root.afterを
# 作業側から呼ぶのは公式に非対応で、終了時に壊れる。
_GUI_TASKS_MAX = 64
_GUI_TASKS: queue.Queue[tuple[Any, Callable[[], None]]] = queue.Queue(
    maxsize=_GUI_TASKS_MAX
)
_GUI_POLL_STARTED: set[int] = set()
_GUI_POLL_LOCK = threading.Lock()
_GUI_POLL_MS = 120
_GUI_DROPPED = 0
_GUI_DROPPED_LOCK = threading.Lock()


def _ensure_gui_poll(root: Any) -> None:
    """対話委譲の取り出し輪を回す。必ずGUIスレッドから呼ぶこと。"""
    if root is None or not hasattr(root, "after"):
        return
    key = id(root)
    with _GUI_POLL_LOCK:
        if key in _GUI_POLL_STARTED:
            return
        _GUI_POLL_STARTED.add(key)

    def _drain() -> None:
        try:
            while True:
                try:
                    _, fn = _GUI_TASKS.get_nowait()
                except queue.Empty:
                    break
                try:
                    fn()
                except Exception:
                    logger.debug("対話委譲の実行で例外を握りました")
        finally:
            try:
                root.after(_GUI_POLL_MS, _drain)
            except Exception:
                with _GUI_POLL_LOCK:
                    _GUI_POLL_STARTED.discard(key)
                _purge_gui_tasks(root)

    try:
        root.after(_GUI_POLL_MS, _drain)
    except Exception:
        with _GUI_POLL_LOCK:
            _GUI_POLL_STARTED.discard(key)


def _post_gui_task(root: Any, fn: Callable[[], None]) -> bool:
    """GUI側で走らせる callable を積む。作業側から呼ぶ想定でTkを触らない。"""
    global _GUI_DROPPED
    try:
        try:
            _GUI_TASKS.put_nowait((root, fn))
        except queue.Full:
            try:
                _GUI_TASKS.get_nowait()
            except queue.Empty:
                pass
            with _GUI_DROPPED_LOCK:
                _GUI_DROPPED += 1
            _GUI_TASKS.put_nowait((root, fn))
        return True
    except Exception:
        logger.debug("対話委譲を積めませんでした")
        return False


def _take_gui_dropped() -> int:
    """前回の呼び出し以降に捨てた委譲の件数を返して 0 に戻す。"""
    global _GUI_DROPPED
    with _GUI_DROPPED_LOCK:
        dropped, _GUI_DROPPED = _GUI_DROPPED, 0
    return dropped


def _purge_gui_tasks(root: Any) -> int:
    """待ち行列から指定 root の委譲を取り除く。root=None なら全部捨てる。"""
    global _GUI_DROPPED
    removed = 0
    kept: list[tuple[Any, Callable[[], None]]] = []
    try:
        while True:
            try:
                item = _GUI_TASKS.get_nowait()
            except queue.Empty:
                break
            if root is None or item[0] is root:
                removed += 1
            else:
                kept.append(item)
    except Exception:
        logger.debug("対話委譲の掃除で例外を握りました")
    for item in kept:
        try:
            _GUI_TASKS.put_nowait(item)
        except queue.Full:
            with _GUI_DROPPED_LOCK:
                _GUI_DROPPED += 1
        except Exception:
            logger.debug("対話委譲を戻せませんでした")
    return removed


class DialogMixin:
    """入力ダイアログの入口。PythonCommand へ重ねて使う。

    外向きの API（dialogue / dialogue6widget / ask_recovery）は互換維持。
    """

    message_dialogue: Any
    _stop_event: threading.Event
    checkIfAlive: Callable[[], bool]

    _DIALOGUE_CLOSE_WAIT = 1.0
    _DIALOGUE_OPEN_TIMEOUT = 30.0
    _DIALOGUE_WAIT_SLICE = 0.05
    _RECOVERY_OPEN_TIMEOUT = 300.0

    def dialogue(
        self,
        title: str,
        message: int | str | list,
        desc: Any = None,
        need: type = list,
    ) -> list | dict | None:
        """入力ダイアログを出し、閉じられるまで待って結果を返す。Cancel は None。

        ext 互換の ``desc`` 引数を受理する。既存の Re: 位置引数呼び出し
        ``dialogue(title, message, dict)`` を壊さないよう、第3引数が ``type``
        のときは ``need`` として解釈する。
        """
        if isinstance(desc, type):
            need = desc
            desc = None
        desc_text = None if desc is None else str(desc)
        return self._runDialogue(title, message, need, mode=0, desc=desc_text)

    def dialogue6widget(
        self,
        title: str,
        dialogue_list: list,
        desc: Any = None,
        need: type = list,
    ) -> list | dict | None:
        """7種のウィジェットに対応した入力ダイアログ版。Cancel は None。

        ext 互換の ``desc`` 引数を受理する。第3引数が ``type`` のときは
        既存位置引数互換として ``need`` へ振り替える。
        """
        if isinstance(desc, type):
            need = desc
            desc = None
        desc_text = None if desc is None else str(desc)
        return self._runDialogue(title, dialogue_list, need, mode=1, desc=desc_text)

    def _await_gui_dialog(
        self,
        *,
        done: threading.Event,
        root: Any | None,
        timeout_s: float,
        on_stop: Callable[[], None],
        on_timeout: Callable[[], None],
    ) -> str:
        """作業スレッドから done を待ち、完了 / 停止 / タイムアウトを返す。

        戻り値:
          "done"    … ダイアログ側で完了した
          "stopped" … _stop_event による停止要求
          "timeout" … timeout_s 超過（root がある経路のみ）
        """
        slice_s = float(getattr(self, "_DIALOGUE_WAIT_SLICE", 0.05))
        waited = 0.0
        while not done.wait(slice_s):
            waited += slice_s
            if self._stop_event.is_set():
                on_stop()
                return "stopped"
            if root is not None and waited >= timeout_s:
                on_timeout()
                return "timeout"
        return "done"

    def _runDialogue(
        self,
        title: str,
        message: Any,
        need: type,
        mode: int,
        desc: str | None = None,
    ) -> Any:
        """ダイアログの生成を GUI スレッドへ委譲し、結果を受け取る。"""
        done = threading.Event()
        box: dict[str, Any] = {}
        holder: dict[str, Any] = {}

        def build() -> None:
            try:
                self.message_dialogue = tk.Toplevel(root)
                holder["top"] = self.message_dialogue
                if desc is not None:
                    dlg = PokeConDialogue(
                        self.message_dialogue, title, message, mode=mode, desc=desc
                    )
                else:
                    dlg = PokeConDialogue(
                        self.message_dialogue, title, message, mode=mode
                    )
                box["value"] = dlg.ret_value(need)
            except Exception:
                box["error"] = traceback.format_exc()
            finally:
                top = holder.pop("top", None)
                if top is not None:
                    try:
                        if bool(top.winfo_exists()):
                            top.destroy()
                    except Exception:
                        logger.debug("対話の後始末で例外を握りました")
                self.message_dialogue = None
                done.set()

        def closeOnGui() -> None:
            top = holder.get("top")
            if top is None:
                return
            try:
                exists = bool(top.winfo_exists())
            except Exception:
                holder.pop("top", None)
                return
            try:
                if exists:
                    top.destroy()
            except tk.TclError:
                logger.debug("dialogue was already destroyed")
            except Exception:
                logger.debug("対話の破棄で例外を握りました")

        def _request_close_and_wait() -> None:
            _post_gui_task(root, closeOnGui)
            done.wait(self._DIALOGUE_CLOSE_WAIT)

        root = self._guiRoot()
        if self._stop_event.is_set():
            self.checkIfAlive()

        if root is None:
            builder = threading.Thread(target=build, daemon=True)
            builder.start()
        else:
            try:
                is_gui = threading.current_thread() is threading.main_thread()
            except Exception:
                is_gui = False
            if is_gui:
                try:
                    _ensure_gui_poll(root)
                except Exception:
                    pass
            _post_gui_task(root, build)

        def _on_stop() -> None:
            logger.warning("Stop requested while a dialogue is open")
            if root is not None:
                _request_close_and_wait()
            else:
                try:
                    closeOnGui()
                except Exception:
                    pass
            self.checkIfAlive()

        def _on_timeout() -> None:
            logger.warning(
                f"dialogue timed out after {self._DIALOGUE_OPEN_TIMEOUT}s"
                f" (title={title}); treating as Cancel"
            )
            try:
                _request_close_and_wait()
            except Exception:
                pass
            _purge_gui_tasks(root)
            holder.pop("top", None)
            self.message_dialogue = None
            if self._stop_event.is_set():
                self.checkIfAlive()

        outcome = self._await_gui_dialog(
            done=done,
            root=root,
            timeout_s=float(self._DIALOGUE_OPEN_TIMEOUT),
            on_stop=_on_stop,
            on_timeout=_on_timeout,
        )
        if outcome in ("stopped", "timeout"):
            return [] if need is list else {}

        if "error" in box:
            raise RuntimeError(f"dialogue failed:\n{box['error']}")
        return box.get("value")

    def ask_recovery(self, advice: RecoveryAdvice) -> bool | None:
        """回復可能なエラーで、人が直してから再試行するかを尋ねる。"""
        root = self._guiRoot()
        if root is None:
            return None

        done = threading.Event()
        box: dict[str, Any] = {}
        holder: dict[str, Any] = {}
        close_wait = float(getattr(self, "_DIALOGUE_CLOSE_WAIT", 1.0))
        timeout_s = float(getattr(self, "_RECOVERY_OPEN_TIMEOUT", 300.0))

        def close(retry: bool) -> None:
            box["retry"] = bool(retry)
            self.message_dialogue = None
            top = holder.pop("top", None)
            if top is not None:
                try:
                    if bool(top.winfo_exists()):
                        top.destroy()
                except Exception:
                    logger.debug("回復ダイアログの破棄で例外を握りました")
            done.set()

        def build() -> None:
            try:
                top = tk.Toplevel(root)
                holder["top"] = top
                self.message_dialogue = top
                top.title(advice.title)
                try:
                    top.transient(root)
                    top.attributes("-topmost", True)
                except Exception:
                    logger.debug("回復ダイアログの属性設定で例外を握りました")
                top.protocol("WM_DELETE_WINDOW", lambda: close(False))
                top.resizable(False, False)

                frame = ttk.Frame(top)
                frame.pack(fill="both", expand=True, padx=14, pady=12)

                def copy_report() -> None:
                    try:
                        _copy_to_clipboard(top, advice.copy_text)
                        panel["copy_button"].configure(text="コピーしました")
                        top.after(
                            1500,
                            lambda: panel["copy_button"].configure(
                                text="エラー内容をコピー"
                            ),
                        )
                    except Exception:
                        logger.warning("診断テキストをコピーできませんでした")

                def open_folder() -> None:
                    if not _open_folder(advice.open_path):
                        logger.warning(
                            f"フォルダを開けませんでした: {advice.open_path}"
                        )

                panel = build_recovery_panel(
                    frame,
                    advice,
                    on_retry=lambda: close(True),
                    on_abort=lambda: close(False),
                    on_copy=copy_report,
                    on_open=open_folder,
                )

                top.update_idletasks()
                try:
                    x = root.winfo_rootx() + max(
                        0, (root.winfo_width() - top.winfo_width()) // 2
                    )
                    y = root.winfo_rooty() + max(
                        0, (root.winfo_height() - top.winfo_height()) // 2
                    )
                    top.geometry(f"+{int(x)}+{int(y)}")
                except Exception:
                    logger.debug("回復ダイアログの位置決めで例外を握りました")
            except Exception:
                box["error"] = traceback.format_exc()
                self.message_dialogue = None
                done.set()

        try:
            is_gui = threading.current_thread() is threading.main_thread()
        except Exception:
            is_gui = False
        if is_gui:
            build()
            top = holder.get("top")
            if top is not None:

                def poll_stop() -> None:
                    if self._stop_event.is_set():
                        close(False)
                        return
                    try:
                        if top.winfo_exists():
                            root.after(100, poll_stop)
                    except Exception:
                        logger.debug("回復ダイアログの停止監視で例外を握りました")

                root.after(100, poll_stop)
                try:
                    root.wait_window(top)
                except Exception:
                    logger.debug("回復ダイアログの待機で例外を握りました")
            if "error" in box:
                logger.error(f"回復ダイアログを開けませんでした:\n{box['error']}")
                return None
            return bool(box["retry"]) if "retry" in box else None

        if not _post_gui_task(root, build):
            logger.warning("回復ダイアログを GUI スレッドへ渡せませんでした")
            return None

        def _on_stop() -> None:
            logger.warning("回復ダイアログを開いている間に停止要求が来ました")
            _post_gui_task(root, lambda: close(False))
            done.wait(close_wait)
            self.checkIfAlive()

        def _on_timeout() -> None:
            logger.warning(
                f"回復ダイアログが {timeout_s} 秒でタイムアウトしました"
                f"（{advice.title}）。中止として扱います"
            )
            _post_gui_task(root, lambda: close(False))
            done.wait(close_wait)

        outcome = self._await_gui_dialog(
            done=done,
            root=root,
            timeout_s=timeout_s,
            on_stop=_on_stop,
            on_timeout=_on_timeout,
        )
        if outcome == "stopped":
            return None
        if outcome == "timeout":
            return False

        if "error" in box:
            logger.error(f"回復ダイアログを開けませんでした:\n{box['error']}")
            return None
        if "retry" not in box:
            return None
        return bool(box["retry"])

    def _guiRoot(self) -> Any | None:
        """ダイアログを載せる tk のルートを返す。無ければ None。"""
        root = getattr(self, "gui_root", None)
        if root is not None and hasattr(root, "after"):
            return root

        gui = getattr(self, "gui", None)
        for obj in (gui, getattr(gui, "master", None)):
            if obj is not None and hasattr(obj, "after"):
                return obj
        return None
