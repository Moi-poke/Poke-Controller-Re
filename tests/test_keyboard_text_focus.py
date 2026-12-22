"""文字入力欄にフォーカスがある間、キーボード操作を Switch へ送らないことの検証。

ログ欄に検索欄を足したことで、打った検索語がコントローラーの操作として
送られる経路ができた。打鍵の門（_kb_window_active）が入力欄で下りることを
実 Tk の部品で確かめる。
"""

from __future__ import annotations

import threading
import tkinter as tk
import tkinter.ttk as ttk
from types import SimpleNamespace

from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.ui.controller_panel import ControllerPanel, _is_text_input


def _host(root: tk.Misc) -> SimpleNamespace:
    host = SimpleNamespace(
        root=root,
        _kb_window_active=threading.Event(),
        serial=SimpleNamespace(
            keyboard=object(),
            connection_snapshot=lambda: ConnectionSnapshot(phase="ready", opened=True),
        ),
    )
    return host


def test_editable_entries_are_text_inputs_but_readonly_ones_are_not(
    tk_root: tk.Tk,
) -> None:
    # Given: 打てる欄・読み取り専用・ボタン
    top = tk.Toplevel(tk_root)
    try:
        entry = ttk.Entry(top)
        readonly = ttk.Combobox(top, state="readonly")
        log_text = tk.Text(top, state="disabled")
        button = ttk.Button(top)
        # Then: 文字を打てる物だけが入力欄
        assert _is_text_input(entry)
        assert not _is_text_input(readonly)
        assert not _is_text_input(log_text)
        assert not _is_text_input(button)
        assert not _is_text_input(None)
    finally:
        top.destroy()


def test_focus_into_search_entry_closes_the_keyboard_gate(tk_root: tk.Tk) -> None:
    top = tk.Toplevel(tk_root)
    try:
        entry = ttk.Entry(top)
        button = ttk.Button(top)
        host = _host(top)
        # When: ボタンにフォーカスが入る
        ControllerPanel.onFocusInController(host, SimpleNamespace(widget=button))
        # Then: 打鍵はコントローラーへ送られる
        assert host._kb_window_active.is_set()
        # When: 検索欄にフォーカスが入る
        ControllerPanel.onFocusInController(host, SimpleNamespace(widget=entry))
        # Then: 打鍵は送られない（検索語が Switch へ届かない）
        assert not host._kb_window_active.is_set()
    finally:
        top.destroy()


def _hook_host(
    focus: object, *, enabled: bool = True, keyboard: object = object()
) -> tuple[ControllerPanel, list[str]]:
    """フォーカス判定とフック停止だけを持つ最小のホスト。"""
    calls: list[str] = []
    root = SimpleNamespace(focus_get=lambda: focus)
    serial = SimpleNamespace(
        keyboard=keyboard,
        stop_keyboard=lambda: calls.append("stop"),
    )
    host = ControllerPanel(
        root_provider=lambda: root,
        serial_provider=lambda: serial,
        kb_window_active=threading.Event(),
    )
    host.is_use_keyboard = SimpleNamespace(get=lambda: enabled)
    return host, calls


def test_focus_out_stops_the_system_wide_keyboard_hook() -> None:
    # Given: 窓外（どの部品にもフォーカスが無い）
    host, calls = _hook_host(None)
    # When: 遅延判定が走る
    ControllerPanel._syncKeyboardFocus(host)
    # Then: 打鍵の門が下り、OS 全体のフックも外れる
    assert not host._kb_window_active.is_set()
    assert calls == ["stop"]


def test_focus_inside_keeps_the_keyboard_hook() -> None:
    # Given: 窓内の部品にフォーカスがある
    host, calls = _hook_host(object())
    # When: 遅延判定が走る
    ControllerPanel._syncKeyboardFocus(host)
    # Then: フックは外さない
    assert host._kb_window_active.is_set()
    assert calls == []


def test_bind_sync_does_not_stop_the_hook_when_no_widget_has_focus() -> None:
    # Given: 有効化直後で、まだどの部品にもフォーカスが無い
    host, calls = _hook_host(None)
    # When: 結線直後の同期が走る
    ControllerPanel._syncKeyboardFocus(host, stop_hook=False)
    # Then: 門だけ下ろし、フックは残す（直後の FocusIn で使う）
    assert not host._kb_window_active.is_set()
    assert calls == []


def test_unfocused_with_keyboard_control_off_does_not_touch_the_hook() -> None:
    host, calls = _hook_host(None, enabled=False)
    ControllerPanel._syncKeyboardFocus(host)
    assert calls == []
