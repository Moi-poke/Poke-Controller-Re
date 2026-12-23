"""クリーンルーム UI 共通ウィジェット部品.

モックのカード階層・折返しピルチップ・横溢れゼロのスクロール容器・
色分けレベルメーターを提供し、HWND を壊さず in-place テーマ更新できる。
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import Any

from pokecon.ui.shell.tokens import FONT_UI, FONT_UI_BOLD, FONT_UI_SM


def _btn_colors(pal: dict[str, str], variant: str) -> tuple[str, str, str, str, str]:
    """ボタンの (bg, fg, active_bg, active_fg, border) を返す。"""
    table = {
        "default": (
            pal["bg_card_alt"],
            pal["text_primary"],
            pal["bg_hover"],
            pal["border"],
        ),
        "ghost": (
            pal["bg_panel"],
            pal["text_secondary"],
            pal["bg_hover"],
            pal["bg_panel"],
        ),
        "ghost_card": (
            pal["bg_card"],
            pal["text_secondary"],
            pal["bg_hover"],
            pal["bg_card"],
        ),
        "primary": (
            pal["accent"],
            "#FFFFFF",
            pal["accent_hover"],
            pal["accent"],
        ),
        "success": (
            pal["success"],
            "#FFFFFF",
            pal["success"],
            pal["success"],
        ),
        "danger": (
            pal["danger"],
            "#FFFFFF",
            "#B91C1C",
            pal["danger"],
        ),
        "warn_outline": (
            pal["warn_bg"],
            pal["warn_fg"],
            pal["warn_bg"],
            pal["warn"],
        ),
        "filter_on": (
            pal["filter"],
            "#FFFFFF",
            pal["filter"],
            pal["filter"],
        ),
        "chip": (
            pal["bg_card"],
            pal["text_secondary"],
            pal["bg_hover"],
            pal["border"],
        ),
        "chip_on": (
            pal["bg_selected"],
            pal["fg_selected"],
            pal["bg_selected"],
            pal["accent"],
        ),
    }
    bg, fg, active_bg, bd = table.get(variant, table["default"])
    active_fg = (
        "#FFFFFF"
        if variant in ("primary", "success", "danger", "filter_on")
        else pal["text_primary"]
    )
    return bg, fg, active_bg, active_fg, bd


def apply_btn_variant(btn: tk.Button, pal: dict[str, str], variant: str) -> None:
    """既存ボタンへバリアント配色を再適用する。"""
    bg, fg, active_bg, active_fg, bd = _btn_colors(pal, variant)
    btn.configure(
        bg=bg,
        fg=fg,
        activebackground=active_bg,
        activeforeground=active_fg,
        disabledforeground=pal["text_muted"],
        highlightbackground=bd,
        highlightcolor=pal["accent"],
    )
    btn._clean_variant = variant  # type: ignore[attr-defined]  # テーマ切替時の再配色用


def mk_btn(
    parent: tk.Misc,
    text: str,
    command: Callable[[], Any],
    pal: dict[str, str],
    *,
    variant: str = "default",
    padx: int = 8,
    pady: int = 3,
    font: tuple[Any, ...] = FONT_UI,
    width: int | None = None,
) -> tk.Button:
    """クリーンルーム準拠のフラット1px枠ボタンを作る。"""
    bg, fg, active_bg, active_fg, bd = _btn_colors(pal, variant)
    btn = tk.Button(
        parent,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=active_bg,
        activeforeground=active_fg,
        disabledforeground=pal["text_muted"],
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=bd,
        highlightcolor=pal["accent"],
        padx=padx,
        pady=pady,
        font=font,
        cursor="hand2",
    )
    if width is not None:
        btn.configure(width=width)
    btn._clean_variant = variant  # type: ignore[attr-defined]  # テーマ切替時の再配色用
    return btn


def mk_card(
    parent: tk.Misc,
    title: str,
    pal: dict[str, str],
    *,
    right_text: str = "",
    pady: tuple[int, int] = (0, 8),
    padx: int = 8,
) -> tuple[tk.Frame, tk.Frame]:
    """薄い境界線付きの白カード（ダーク時はスレートカード）を作る。"""
    outer = tk.Frame(
        parent,
        bg=pal["bg_card"],
        highlightthickness=1,
        highlightbackground=pal["border"],
    )
    outer.pack(fill="x", padx=padx, pady=pady)
    outer._clean_role = "card"  # type: ignore[attr-defined]  # in-place テーマ更新の印

    head = tk.Frame(outer, bg=pal["bg_card"])
    head.pack(fill="x", padx=10, pady=(7, 4))
    head._clean_role = "card_bg"  # type: ignore[attr-defined]  # in-place テーマ更新の印

    title_lbl = tk.Label(
        head,
        text=title,
        bg=pal["bg_card"],
        fg=pal["text_primary"],
        font=FONT_UI_BOLD,
    )
    title_lbl.pack(side="left")
    title_lbl._clean_role = "card_title"  # type: ignore[attr-defined]  # in-place テーマ更新の印

    if right_text:
        rt_lbl = tk.Label(
            head,
            text=right_text,
            bg=pal["bg_card"],
            fg=pal["text_muted"],
            font=FONT_UI_SM,
        )
        rt_lbl.pack(side="right")
        rt_lbl._clean_role = "card_muted"  # type: ignore[attr-defined]  # in-place テーマ更新の印

    body = tk.Frame(outer, bg=pal["bg_card"])
    body.pack(fill="x", padx=10, pady=(0, 8))
    body._clean_role = "card_bg"  # type: ignore[attr-defined]  # in-place テーマ更新の印
    return outer, body


def mk_check(
    parent: tk.Misc,
    text: str,
    variable: tk.BooleanVar,
    pal: dict[str, str],
    *,
    command: Callable[[], Any] | None = None,
    bg_key: str = "bg_card",
    fg_key: str = "text_primary",
    font: tuple[Any, ...] = FONT_UI_SM,
) -> tk.Checkbutton:
    """テーマ追従の tk.Checkbutton を作る。"""
    kwargs: dict[str, Any] = {}
    if command is not None:
        kwargs["command"] = command
    chk = tk.Checkbutton(
        parent,
        text=text,
        variable=variable,
        bg=pal[bg_key],
        fg=pal[fg_key],
        selectcolor=pal["check_select"],
        activebackground=pal[bg_key],
        activeforeground=pal["text_primary"],
        font=font,
        bd=0,
        highlightthickness=0,
        **kwargs,
    )
    chk._clean_bg_key = bg_key  # type: ignore[attr-defined]  # in-place テーマ更新の印
    chk._clean_fg_key = fg_key  # type: ignore[attr-defined]  # in-place テーマ更新の印
    return chk


def attach_placeholder(entry: ttk.Entry, var: tk.StringVar, placeholder: str) -> None:
    """ttk.Entry へプレースホルダ表示を付与する。"""
    if not var.get() or var.get() == placeholder:
        var.set(placeholder)
        entry.configure(style="Placeholder.TEntry")

    def on_in(_event: Any) -> None:
        if var.get() == placeholder:
            var.set("")
            entry.configure(style="App.TEntry")

    def on_out(_event: Any) -> None:
        if not var.get().strip():
            var.set(placeholder)
            entry.configure(style="Placeholder.TEntry")

    entry.bind("<FocusIn>", on_in, add="+")
    entry.bind("<FocusOut>", on_out, add="+")


def retheme_tree(root_widget: tk.Misc, pal: dict[str, str]) -> None:
    """``_clean_*`` 属性で印を付けたウィジェット群を破壊せず再配色する。"""
    stack: list[tk.Misc] = [root_widget]
    while stack:
        w = stack.pop()
        try:
            role = getattr(w, "_clean_role", None)
            variant = getattr(w, "_clean_variant", None)
            if variant is not None and isinstance(w, tk.Button):
                apply_btn_variant(w, pal, str(variant))
            elif role == "card":
                w.configure(bg=pal["bg_card"], highlightbackground=pal["border"])  # type: ignore[call-arg]
            elif role == "card_bg":
                w.configure(bg=pal["bg_card"])  # type: ignore[call-arg]
            elif role == "panel_bg":
                w.configure(bg=pal["bg_panel"])  # type: ignore[call-arg]
            elif role == "inset":
                w.configure(bg=pal["bg_inset"], highlightbackground=pal["border"])  # type: ignore[call-arg]
            elif role == "inset_bg":
                w.configure(bg=pal["bg_inset"])  # type: ignore[call-arg]
            elif role == "divider":
                w.configure(bg=pal["border"])  # type: ignore[call-arg]
            elif role == "card_title":
                w.configure(bg=pal["bg_card"], fg=pal["text_primary"])  # type: ignore[call-arg]
            elif role == "card_secondary":
                w.configure(bg=pal["bg_card"], fg=pal["text_secondary"])  # type: ignore[call-arg]
            elif role == "card_muted":
                w.configure(bg=pal["bg_card"], fg=pal["text_muted"])  # type: ignore[call-arg]
            elif role == "inset_secondary":
                w.configure(bg=pal["bg_inset"], fg=pal["text_secondary"])  # type: ignore[call-arg]
            elif role == "inset_muted":
                w.configure(bg=pal["bg_inset"], fg=pal["text_muted"])  # type: ignore[call-arg]
            elif role == "list_wrap":
                w.configure(bg=pal["bg_input"], highlightbackground=pal["border"])  # type: ignore[call-arg]
            elif isinstance(w, tk.Checkbutton) and hasattr(w, "_clean_bg_key"):
                bg_k = str(w._clean_bg_key)
                fg_k = str(getattr(w, "_clean_fg_key", "text_primary"))
                w.configure(
                    bg=pal[bg_k],
                    fg=pal[fg_k],
                    selectcolor=pal["check_select"],
                    activebackground=pal[bg_k],
                    activeforeground=pal["text_primary"],
                )
        except tk.TclError:
            pass
        try:
            stack.extend(w.winfo_children())
        except tk.TclError:
            pass


class ScrollableFrame(tk.Frame):
    """子幅をビューポート幅に一致させ、横溢れを許さない縦スクロール容器。"""

    def __init__(self, parent: tk.Misc, pal: dict[str, str]) -> None:
        bg = pal["bg_panel"]
        super().__init__(parent, bg=bg, bd=0, highlightthickness=0)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self._pal = pal

        self.canvas = tk.Canvas(
            self,
            bg=bg,
            bd=0,
            highlightthickness=0,
            xscrollincrement=1,
            yscrollincrement=16,
        )
        self.vbar = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self.canvas.yview,
            style="App.Vertical.TScrollbar",
        )
        self.canvas.configure(yscrollcommand=self._on_yscroll)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")

        self.body = tk.Frame(self.canvas, bg=bg, bd=0, highlightthickness=0)
        self._win_id = self.canvas.create_window((0, 0), window=self.body, anchor="nw")

        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def _on_yscroll(self, first: str | float, last: str | float) -> None:
        self.vbar.set(first, last)
        try:
            need = float(first) > 0.001 or float(last) < 0.999
        except ValueError:
            need = True
        if need:
            if not self.vbar.winfo_ismapped():
                self.vbar.grid(row=0, column=1, sticky="ns")
        elif self.vbar.winfo_ismapped():
            self.vbar.grid_remove()

    def _on_body_configure(self, _event: Any) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.after_idle(self._sync_vbar)

    def _sync_vbar(self) -> None:
        try:
            first, last = self.canvas.yview()
            self._on_yscroll(str(first), str(last))
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event: Any) -> None:
        if event.width > 1:
            self.canvas.itemconfigure(self._win_id, width=event.width)
        self.after_idle(self._sync_vbar)

    def _on_mousewheel(self, event: Any) -> None:
        if self.canvas.bbox("all") is None:
            return
        if self.body.winfo_reqheight() <= self.canvas.winfo_height():
            return
        delta = int(-1 * (event.delta / 120))
        self.canvas.yview_scroll(delta, "units")

    def _bind_wheel(self, _event: Any) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

    def _unbind_wheel(self, _event: Any) -> None:
        self.canvas.unbind_all("<MouseWheel>")

    def apply_theme(self, pal: dict[str, str]) -> None:
        """背景色と配下カードのテーマを更新する。"""
        self._pal = pal
        bg = pal["bg_panel"]
        self.configure(bg=bg)
        self.canvas.configure(bg=bg)
        self.body.configure(bg=bg)
        retheme_tree(self.body, pal)


class WrapChipFrame(tk.Frame):
    """利用可能幅に応じてコンパクトなタグチップを自動折返し配置する容器。"""

    def __init__(self, parent: tk.Misc, bg: str) -> None:
        super().__init__(parent, bg=bg, bd=0, highlightthickness=0)
        self._widgets: list[tk.Widget] = []
        self._last_width = -1
        self.bind("<Configure>", self._on_configure)

    def set_widgets(self, widgets: list[tk.Widget]) -> None:
        for w in self._widgets:
            w.destroy()
        self._widgets = widgets
        self._last_width = -1
        self.after_idle(self.reflow)

    def _on_configure(self, event: Any) -> None:
        if abs(event.width - self._last_width) >= 4:
            self.reflow(event.width)

    def reflow(self, avail_width: int | None = None) -> None:
        width = avail_width if avail_width is not None else self.winfo_width()
        if width <= 20:
            width = 300
        self._last_width = width
        for w in self._widgets:
            w.place_forget()

        x = 0
        y = 0
        row_h = 0
        gap_x = 4
        gap_y = 4
        for w in self._widgets:
            req_w = w.winfo_reqwidth()
            req_h = w.winfo_reqheight()
            if x > 0 and x + req_w > width:
                x = 0
                y += row_h + gap_y
                row_h = 0
            w.place(x=x, y=y, width=min(req_w, width), height=req_h)
            x += req_w + gap_x
            row_h = max(row_h, req_h)
        total_h = y + row_h + 2 if self._widgets else 0
        self.configure(height=max(22, total_h))


class SegmentedLevelMeter(tk.Canvas):
    """緑・橙・赤のセグメント表示による音声レベルメーター。"""

    def __init__(
        self, parent: tk.Misc, pal: dict[str, str], *, height: int = 12
    ) -> None:
        super().__init__(
            parent,
            bg=pal["meter_bg"],
            height=height,
            width=120,
            bd=0,
            highlightthickness=0,
        )
        self._pal = pal
        self._ratio = 0.0
        self.bind("<Configure>", lambda _e: self._draw())

    def set_ratio(self, ratio: float) -> None:
        """0.0〜1.0 のレベル比を設定して再描画する。"""
        self._ratio = max(0.0, min(1.0, float(ratio)))
        self._draw()

    def apply_theme(self, pal: dict[str, str]) -> None:
        self._pal = pal
        self.configure(bg=pal["meter_bg"])
        self._draw()

    def _draw(self) -> None:
        p = self._pal
        self.delete("all")
        w = max(40, self.winfo_width())
        h = max(8, self.winfo_height())
        fill_w = int(w * self._ratio)
        seg_w = 5
        gap = 2
        x = 0
        while x < w - 2:
            if x < fill_w:
                frac = x / max(1, w)
                col = (
                    p["danger"]
                    if frac > 0.85
                    else (p["warn"] if frac > 0.65 else p["success"])
                )
            else:
                col = p["meter_empty"]
            self.create_rectangle(x, 1, min(x + seg_w, w), h - 1, fill=col, outline="")
            x += seg_w + gap
