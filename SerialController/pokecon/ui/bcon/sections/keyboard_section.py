"""BCON キーボード入力検証セクション。"""

from __future__ import annotations

import threading
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from pokecon.domain.procon_color import is_bcon_transport
from pokecon.domain.serial import bcon_keyboard
from pokecon.ui.widgets.collapsible import CollapsibleSection
from pokecon.ui.widgets.spacing import GAP_GROUP, px


def build_keyboard_group(self: Any, col_info: Any) -> None:
    """キーボード入力検証用の折りたたみ枠を作る。"""
    grp_keyboard = CollapsibleSection(
        col_info, "キーボード入力（検証）", on_toggle=self._reflow_columns
    )
    self._grp_keyboard = grp_keyboard
    grp_keyboard.pack(fill=tk.X, pady=(px(self.window, GAP_GROUP), 0))
    kb_body = grp_keyboard.body
    for column in range(2):
        kb_body.columnconfigure(column, weight=1, uniform="kb")
    self._kb_text = ttk.Entry(kb_body)
    self._kb_text.grid(row=0, column=0, columnspan=2, sticky=tk.EW, pady=2)
    interval_row = ttk.Frame(kb_body)
    interval_row.grid(row=1, column=0, columnspan=2, sticky=tk.W, pady=2)
    ttk.Label(interval_row, text="間隔(ms)").pack(side=tk.LEFT)
    self._kb_interval = tk.IntVar(value=50)
    self._kb_interval_input = ttk.Spinbox(
        interval_row,
        from_=20,
        to=200,
        increment=10,
        textvariable=self._kb_interval,
        width=5,
    )
    self._kb_interval_input.pack(side=tk.LEFT, padx=2)
    self._btn_kb_send = ttk.Button(
        kb_body, text="入力して送信", command=self._on_keyboard_send
    )
    self._btn_kb_send.grid(row=2, column=0, sticky=tk.EW, padx=2, pady=2)
    self._btn_kb_release = ttk.Button(
        kb_body, text="キー解放", command=self._on_keyboard_release
    )
    self._btn_kb_release.grid(row=2, column=1, sticky=tk.EW, padx=2, pady=2)
    self._kb_note = ttk.Label(
        kb_body,
        text="US 配列の ASCII のみ。有線モード専用。日本語は送れません。",
        wraplength=250,
        justify=tk.LEFT,
    )
    self._kb_note.grid(row=3, column=0, columnspan=2, sticky=tk.W)
    self._kb_focus_note = ttk.Label(kb_body, wraplength=250, justify=tk.LEFT)
    self._kb_focus_note.grid(row=4, column=0, columnspan=2, sticky=tk.W)
    self._kb_mode_note = ttk.Label(kb_body, wraplength=250, justify=tk.LEFT)
    self._kb_mode_note.grid(row=5, column=0, columnspan=2, sticky=tk.W)


def keyboard_sender(
    self: Any, transport: Any, log: Callable[[str], None]
) -> Callable[[bytes], bool] | None:
    if not is_bcon_transport(transport) or not callable(
        getattr(transport, "send_keyboard", None)
    ):
        log("この通信方式はキーボード入力に対応していません。")
        return None
    snapshot = self._service.connection_snapshot()
    if not transport.hello_established() or snapshot.hello_ack is None:
        log("先に接続（HELLO→開始）を実行してください")
        return None
    minor = snapshot.hello_ack[2]
    if minor < 13:
        log("PicoのFWが古い（0.13未満）。書き込んでください")
        return None
    if minor < 15:
        log("FW15未満はキーボード取りこぼし対策前です。")
    return lambda body: bool(transport.send_keyboard(body))


def on_keyboard_send(self: Any) -> None:
    if not self._admit():
        return
    # Entry の読取りと操作世代の固定は GUI スレッドで済ませる。
    text = self._kb_text.get()
    interval_s = self._keyboard_interval_s()
    if interval_s is None:
        return
    generation = self._service.connection_snapshot().generation
    log = self._operation_log()
    cancel = threading.Event()
    self._kb_cancel = cancel

    def cancelled() -> bool:
        snapshot = self._service.connection_snapshot()
        return (
            cancel.is_set()
            or snapshot.generation != generation
            or not snapshot.opened
            or snapshot.phase != "ready"
        )

    def work(transport: Any) -> bool:
        try:
            send = self._keyboard_sender(transport, log)
            if send is None:
                return False
            try:
                result = bcon_keyboard.send_text(
                    send, text, interval_s=interval_s, cancelled=cancelled
                )
            except ValueError as exc:
                log(str(exc))
                return False
            log(
                f"キーボード送信: {result.sent}/{len(text)}文字を通信へ書き込みました。"
                + (result.error or "")
            )
            return result.error is None
        finally:
            self._kb_pending.clear()

    self._kb_pending.set()
    if not self._run(work, "キーボード送信"):
        self._kb_pending.clear()


def release_keyboard(
    self: Any, transport: Any, interval_s: float = bcon_keyboard.KEY_INTERVAL_S
) -> bool:
    log = self._operation_log()
    send = self._keyboard_sender(transport, log)
    if send is None:
        return False
    error = bcon_keyboard.release_keys(send, interval_s=interval_s)
    log(
        f"キー解放に失敗しました: {error}"
        if error
        else "キー解放を通信へ書き込みました。"
    )
    return error is None


def keyboard_interval_s(self: Any) -> float | None:
    try:
        interval_ms = self._kb_interval.get()
        if 20 <= interval_ms <= 200:
            return interval_ms / 1000
    except (tk.TclError, ValueError):
        pass
    self._queue.put(("log", "間隔は20〜200msで入力してください。"))
    return None


def on_keyboard_release(self: Any) -> None:
    if not self._admit():
        return
    interval_s = self._keyboard_interval_s()
    if interval_s is not None:
        self._run(
            lambda transport: self._release_keyboard(transport, interval_s),
            "キー解放",
        )

