"""UI修正・性能改善・テーマ整合の回帰テスト（ヘッドレス・実機不要）。"""

from __future__ import annotations

import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any
from unittest.mock import patch

import pytest
from pokecon.runtime.serial_service import SerialService
from pokecon.ui.shell.chrome import StatusBar
from pokecon.ui.shell.clean_cards import PreviewCard
from pokecon.ui.shell.tokens import palette_for
from pokecon.ui.shell.widgets import mk_card, register_role, retheme_tree
from pokecon.ui.theme import apply_ttk_styles
from pokecon.ui.widgets.tab_fit import TabFit


class _FakeWidget:
    """TabFit.available_width の計算を検証する最小ウィジェット二重。"""

    def __init__(
        self,
        *,
        width: int,
        rootx: int = 0,
        mapped: bool = True,
        cls: str = "TFrame",
        master: Any = None,
    ) -> None:
        self._width = width
        self._rootx = rootx
        self._mapped = mapped
        self._cls = cls
        self.master = master

    def winfo_width(self) -> int:
        return self._width

    def winfo_rootx(self) -> int:
        return self._rootx

    def winfo_ismapped(self) -> bool:
        return self._mapped

    def winfo_class(self) -> str:
        return self._cls

    def bind(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def after_idle(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def place(self, **_kwargs: Any) -> None:
        return None


class _FakeViewport:
    def __init__(self, width: int, rootx: int = 0) -> None:
        self.canvas = _FakeWidget(width=width, rootx=rootx, cls="Canvas")


def _new_hidden_root() -> tk.Tk:
    """表示しない Tk ルートを作る（使えない環境ではスキップ）。"""
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk が使えません: {exc}")
    root.withdraw()
    return root


def test_tab_fit_clamps_width_to_card_body_parent_when_embedded() -> None:
    # Given: カード内余白により parent 幅が canvas より狭い構成
    viewport = _FakeViewport(width=400, rootx=100)
    card_body = _FakeWidget(width=362, rootx=119, cls="Frame")
    tab = _FakeWidget(width=400, rootx=119, mapped=True, cls="TFrame", master=card_body)
    content = _FakeWidget(width=362, rootx=119, cls="TFrame", master=tab)
    fit = TabFit(tab, content, viewport, padding=8)

    # When: 可用幅を測る
    got = fit.available_width()

    # Then: canvas - padding (373) ではなく card_body 実幅 (362) へ収まる
    assert got == 362


def test_tab_fit_ignores_notebook_parent_width() -> None:
    # Given: Notebook 直下のタブ（従来配置）
    viewport = _FakeViewport(width=400, rootx=100)
    notebook = _FakeWidget(width=300, rootx=100, cls="TNotebook")
    tab = _FakeWidget(width=300, rootx=100, mapped=True, cls="TFrame", master=notebook)
    content = _FakeWidget(width=300, rootx=100, cls="TFrame", master=tab)
    fit = TabFit(tab, content, viewport, padding=8)

    # When: 可用幅を測る
    got = fit.available_width()

    # Then: TNotebook の幅ではなく canvas 基準（392）を使う
    assert got == 392


def test_serial_service_code_version_does_not_block_during_prefetch() -> None:
    # Given: 先読みスレッドが git 待ちで止まっている状態
    service = SerialService(
        notify_user=lambda _m: None,
        base_dir=".",
        input_log_emit=lambda *_a, **_kw: None,
    )
    started = threading.Event()
    release = threading.Event()

    def _slow_fetch() -> str:
        started.set()
        release.wait(timeout=2.0)
        service._code_version_cache = "abc1234"
        return "abc1234"

    with patch.object(service, "_fetch_code_version", side_effect=_slow_fetch):
        service.prefetch_code_version()
        assert started.wait(timeout=1.0)

        # When: 先読み完了前に code_version を呼ぶ
        t0 = time.monotonic()
        first = service.code_version()
        elapsed = time.monotonic() - t0

        # Then: 待たずに空文字が返る
        assert first == ""
        assert elapsed < 0.2

        release.set()

    # 完了後はキャッシュ値を返す
    deadline = time.monotonic() + 1.0
    while service._code_version_prefetching and time.monotonic() < deadline:
        time.sleep(0.01)
    assert service.code_version() == "abc1234"


def test_status_bar_displays_and_truncates_selected_command() -> None:
    root = _new_hidden_root()
    try:
        pal = palette_for("light")
        sb = StatusBar(root, pal)

        # When: 長いコマンド名を設定する
        full = "A" * 30
        sb.set_selected_command(full)

        # Then: 短縮表示され、全文はツールチップへ入る
        shown = str(sb.sb_script.cget("text"))
        assert shown.startswith("次: ")
        assert shown.endswith("…")
        assert sb._sb_script_tip.text == full

        # When: 空文字へ戻す
        sb.set_selected_command("")

        # Then: 表示もツールチップも空になる
        assert str(sb.sb_script.cget("text")) == ""
        assert sb._sb_script_tip.text == ""
    finally:
        root.destroy()


def test_preview_card_has_no_mouse_stick_combobox() -> None:
    root = _new_hidden_root()
    try:
        pal = palette_for("light")

        def noop(*_a: Any) -> None:
            return None

        card = PreviewCard(
            root,
            pal,
            profile_name="既定",
            profile_color=pal["accent"],
            on_toggle_render=noop,
            on_size_selected=noop,
            on_open_filter=noop,
            on_disable_filter=noop,
            on_save_capture=noop,
            on_open_capture_dir=noop,
            on_exit_compact=noop,
            on_compact_start_stop=noop,
            on_compact_pause=noop,
            on_compact_toggle_mute=noop,
        )
        assert not hasattr(card, "mouse_combo")
        assert not hasattr(card, "mouse_lbl")
    finally:
        root.destroy()


def test_retheme_tree_applies_card_styles_and_canvas_background() -> None:
    root = _new_hidden_root()
    try:
        pal = palette_for("dark")
        apply_ttk_styles(root, "dark")
        _outer, body = mk_card(root, "テスト", pal)
        frame = ttk.Frame(body)
        lbl = ttk.Label(frame, text="項目")
        chk = ttk.Checkbutton(frame, text="有効")
        canvas = tk.Canvas(frame, width=20, height=10)
        register_role(canvas, "card_bg")
        banner = tk.Label(body, text="エラー")
        register_role(banner, "danger_banner")

        # When: カード配下を再配色する
        retheme_tree(body, pal)

        # Then: 既定 ttk 部品は Card.* に揃い、Canvas と警告バナーもパレット色になる
        assert str(frame.cget("style")) == "Card.TFrame"
        assert str(lbl.cget("style")) == "Card.TLabel"
        assert str(chk.cget("style")) == "Card.TCheckbutton"
        assert str(canvas.cget("bg")) == pal["bg_card"]
        assert str(banner.cget("bg")) == pal["danger_bg"]
    finally:
        root.destroy()
