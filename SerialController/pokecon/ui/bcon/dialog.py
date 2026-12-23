"""BCON 設定ダイアログ／埋め込みタブ本体（ライフサイクルと組み立て）。"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from collections.abc import Callable
from typing import Any

from pokecon.domain.bounded_queue import DropOldestQueue
from pokecon.domain.ui_inbox import UiInbox
from pokecon.runtime.serial_service import SerialService
from pokecon.ui.bcon.controller import BconController
from pokecon.ui.bcon.helpers import BCON_QUEUE_MAX, BCON_WINDOW_TITLE


class BconSetup(BconController):
    """bcon 設定の小窓／埋め込みタブ。1 つだけ開く前提で使う。"""

    def __init__(
        self,
        master: Any,
        service: SerialService,
        *,
        embedded: bool = False,
        command_busy: Callable[[], bool] | None = None,
        keyboard_enabled: Callable[[], bool] | None = None,
        on_show_serial: Callable[[], None] | None = None,
        on_emulate_role: Callable[[int], None] | None = None,
        success_dispatch: Callable[[Callable[[], None]], None] | None = None,
        viewport: Any = None,
    ) -> None:
        self._service = service
        self._command_busy = command_busy or (lambda: False)
        self._keyboard_enabled = keyboard_enabled or (lambda: True)
        self._kb_cancel = threading.Event()
        self._kb_pending = threading.Event()
        self._show_serial = on_show_serial
        self._on_emulate_role = on_emulate_role
        self._success_dispatch = success_dispatch
        self._viewport = viewport
        self._snapshot = service.connection_snapshot()
        self._unsupported: set[str] = set()
        self._color_loaded = False
        self.inbox = UiInbox()
        self._visible = False
        self._visibility_revision = 0
        self._poll_id: Any = None
        self._connection_unsub: Callable[[], None] | None = None
        self._log_unsub: Callable[[], None] | None = None
        self._embedded = embedded
        self._queue: DropOldestQueue = DropOldestQueue(maxsize=BCON_QUEUE_MAX)
        self._queue_dropped_total = 0
        self._busy = False
        self._stop = False
        self._closed = False
        self._poll_ticks = 0
        self._poll_drained_total = 0
        self._poll_last_drained = 0
        self._poll_last_ms = 0.0
        self._poll_max_ms = 0.0
        self._queue_max_qsize = 0
        self._counters_log_t = 0.0
        self._capture_saved_seen = False
        self._capture_deadline_id: Any = None
        self._last_controls_key: Any = None
        self._last_reason_key: Any = None

        if embedded:
            self.window = master
        else:
            self.window = tk.Toplevel(master)
            self.window.title(BCON_WINDOW_TITLE)
            self.window.protocol("WM_DELETE_WINDOW", self.close)

        self._build_ui(embedded)
        self.set_visible(True)

    def close(self) -> None:
        """窓を閉じる。二重に呼ばれても安全にする。"""
        if getattr(self, "_closed", False):
            return
        self._kb_cancel.set()
        if not self._kb_pending.is_set():
            self._service.run_bcon_operation("キー解放", self._release_keyboard)
        self.set_visible(False)
        self.inbox.close()
        self._closed = True
        self._stop = True
        self._cancel_capture_deadline()
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass
        except Exception:
            pass
        self._busy = False
        for dlg in getattr(self, "_detail_dialogs", {}).values():
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass
        self._detail_dialogs: dict[str, tk.Toplevel] = {}
        target = self._body if getattr(self, "_embedded", False) else self.window
        try:
            if target.winfo_exists():
                target.destroy()
        except Exception:
            pass

    def set_visible(self, visible: bool) -> None:
        """非表示時は購読と予約を外し、下書きと表示済みログを保持する。"""
        if self._closed or self._visible == visible:
            return
        self._visible = visible
        self._visibility_revision += 1
        if not visible:
            self._kb_cancel.set()
            for name in ("_connection_unsub", "_log_unsub"):
                unsubscribe = getattr(self, name)
                setattr(self, name, None)
                if unsubscribe is not None:
                    unsubscribe()
            self._cancel_capture_deadline()
            if self._poll_id is not None:
                self.window.after_cancel(self._poll_id)
                self._poll_id = None
            return
        self._connection_unsub = self._service.subscribe_connection(
            self._receive_snapshot
        )
        self._log_unsub = self._service.subscribe_connection_log(self._receive_log)
        self._poll()
