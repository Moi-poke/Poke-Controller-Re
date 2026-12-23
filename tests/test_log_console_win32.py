"""Win32 GDI 仮想コンソールと LogView 統合のヘッドレス単体・契約テスト。"""

from __future__ import annotations

import sys
import tkinter as tk
from typing import Any

import pytest
from pokecon.domain.log_model import LogEntry
from pokecon.ui.log_console_win32 import _wrap_text_spans
from pokecon.ui.log_view import LogView
from pokecon.ui.shell.tokens import palette_for


def _new_hidden_root() -> tk.Tk:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk が使えません: {exc}")
    root.withdraw()
    return root


def test_wrap_text_spans_respects_cjk_double_width() -> None:
    # Given: 全角（2桁）と半角（1桁）が混在した文字列
    text = "あいうえお12345"
    # When: 8桁幅で折り返す
    spans = _wrap_text_spans(text, 8)
    # Then: 先頭行は全角4文字（8桁）で収まり、欠落や重複なく全体へ戻る
    assert "".join(text[s:e] for s, e in spans) == text
    assert text[spans[0][0] : spans[0][1]] == "あいうえ"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 専用バックエンド")
def test_log_view_uses_win32_console_and_respects_env_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _new_hidden_root()
    try:
        monkeypatch.delenv("POKECON_LOG_BACKEND", raising=False)
        win_view = LogView(root, empty_hint="ログなし")
        assert win_view.using_win32_console is True

        monkeypatch.setenv("POKECON_LOG_BACKEND", "tk")
        tk_view = LogView(root, empty_hint="ログなし")
        assert tk_view.using_win32_console is False
        assert isinstance(tk_view.text, tk.Text)
    finally:
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 専用バックエンド")
def test_win32_log_view_append_group_trim_and_anchors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POKECON_LOG_BACKEND", raising=False)
    root = _new_hidden_root()
    try:
        view = LogView(root, max_lines=5, group_similar=True, show_time=False)
        assert view.using_win32_console is True

        # 重複行は 1 行へまとまり、同じ通し行番号を返す
        abs_lines = view.append(
            [
                LogEntry("同じ行", "info", 1.0),
                LogEntry("同じ行", "info", 2.0),
                LogEntry("エラー行", "error", 3.0),
            ],
            anchors=[10, 10, 20],
        )
        assert view.line_count() == 2
        assert abs_lines[0] == abs_lines[1]
        assert view.line_text(1) == "同じ行"
        assert "×2" in view.all_text()
        assert view.anchors[abs_lines[2]] == 20
        assert view.text.tag_names("2.0 lineend") == ("lv_error",)

        # 上限（5行）を超えたら先頭から捨て、abs_of / line_of が整合する
        view.append([LogEntry(f"row-{i}", "info", float(i)) for i in range(6)])
        assert view.line_count() == 5
        assert view.line_of(abs_lines[0]) is None
        assert view.line_text(5) == "row-5"

        # clear 後も通し行番号が巻き戻らない
        old_last_abs = view.abs_of(view.line_count())
        view.clear()
        assert view.is_empty()
        new_abs = view.append([LogEntry("after-clear", "info", 99.0)])
        assert new_abs[0] > old_last_abs
    finally:
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 専用バックエンド")
def test_win32_log_view_find_filter_selection_theme_and_zoom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POKECON_LOG_BACKEND", raising=False)
    root = _new_hidden_root()
    try:
        view = LogView(root, show_time=True, wrap=True, group_similar=False)
        view.append(
            [
                LogEntry("alpha debug", "debug", 1.0),
                LogEntry("ALPHA info", "info", 2.0),
                LogEntry("beta warn", "warning", 3.0),
                LogEntry("alpha error", "error", 4.0),
            ]
        )

        # debug を隠すと検索からも除外される（可視先頭行 = line 2 から検索）
        view.set_hidden_levels({"debug"})
        assert view.is_line_hidden(1) is True
        assert view._console is not None
        view._console.scroll_to_line(2)
        assert view.find("alpha") == (1, 2)
        assert view.find("alpha") == (2, 2)
        assert view.find("alpha", backwards=True) == (1, 2)
        view.clear_find()

        # 時刻表示切替と全テキスト取得（Window.py 互換の get("1.0", "end-1c")）
        view.set_show_time(False)
        assert "alpha debug" in view.text.get("1.0", "end-1c")

        # 選択範囲の互換 API（log_panel.py の右クリックコピー向け）
        console = view._console
        assert console is not None
        console._sel_anchor = (1, 0)
        console._sel_active = (1, 5)
        assert view.text.tag_ranges("sel") == ("2.0", "2.5")
        assert view.text.get("sel.first", "sel.last") == "ALPHA"

        # 次/前の水準ジャンプ
        jumped = view.next_tagged("lv_error")
        assert jumped == 4

        # テーマ切替・折り返し切替・フォントサイズクランプ
        view.apply_theme(palette_for("dark"), "dark")
        view.apply_theme(palette_for("light"), "light")
        view.set_wrap(False)
        view.set_wrap(True)
        assert view.set_font_size(2) == 6
        assert view.set_font_size(99) == 24
        assert view.font_size == 24
    finally:
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 専用バックエンド")
def test_win32_log_view_handles_50k_lines_and_proxy_binds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POKECON_LOG_BACKEND", raising=False)
    root = _new_hidden_root()
    try:
        activated: list[int] = []
        view = LogView(
            root,
            max_lines=50000,
            group_similar=False,
            show_time=False,
            on_activate=activated.append,
        )
        seen_events: list[Any] = []
        view.text.bind("<Button-3>", lambda e: seen_events.append(e))
        view.text.configure(cursor="hand2", height=4, width=60)

        # 50,000 行を追記しても上限・検索が正常に機能する
        view.append([LogEntry(f"msg-{i}", "info", float(i)) for i in range(50000)])
        assert view.line_count() == 50000
        assert view.find("msg-49999") == (1, 1)

        # 右クリックイベント転送（WNDPROC ではキューに積み、Tk 側で排出）
        console = view._console
        assert console is not None
        console._handle_message(0x0205, 0, (10 << 16) | 12)  # WM_RBUTTONUP
        assert len(seen_events) == 0
        console._drain_ui_queue()
        assert len(seen_events) == 1
        assert seen_events[0].x == 12
        assert seen_events[0].y == 10
    finally:
        root.destroy()
