#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""theme.py - アプリ全体のライト／ダークテーマ定義と ttk スタイル適用。

Windows 標準（vista）テーマは背景色・タブ・ボタン色の上書きを無視するため、
`clam` テーマをベースに全ウィジェットの配色・余白・フォーカス表示を統一する。
`tk.Canvas` / `tk.Text` など ttk 非対応の部品は `subscribe()` で変更通知を受けて更新する。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any, Final

from loguru import logger

DEFAULT_THEME: Final[str] = "light"
THEME_NAMES: Final[tuple[str, str]] = ("light", "dark")

THEMES: Final[dict[str, dict[str, str]]] = {
    "light": {
        "bg_root": "#E9EEF5",
        "bg_panel": "#F4F6FA",
        "bg_card": "#FFFFFF",
        "bg_card_alt": "#EBF0F6",
        "bg_input": "#FFFFFF",
        "bg_inset": "#F1F5F9",
        "bg_hover": "#DCE4EE",
        "bg_selected": "#DBEAFE",
        "fg_selected": "#1E3A8A",
        "border": "#CFD8E3",
        "border_strong": "#B2C0D2",
        "text_primary": "#1B2330",
        "text_secondary": "#4B586B",
        "text_muted": "#64748B",
        "accent": "#2563EB",
        "accent_hover": "#1D4ED8",
        "success": "#15803D",
        "success_bg": "#DCFCE7",
        "success_fg": "#166534",
        "warn": "#B45309",
        "warn_bg": "#FEF3C7",
        "warn_fg": "#92400E",
        "danger": "#DC2626",
        "danger_bg": "#FEE2E2",
        "danger_fg": "#991B1B",
        "filter": "#7C3AED",
        "filter_bg": "#F3E8FF",
        "filter_fg": "#5B21B6",
        "info": "#0369A1",
        "info_bg": "#E0F2FE",
        "log_bg": "#FFFFFF",
        "log_time": "#64748B",
        "log_info": "#1E293B",
        "log_ok": "#15803D",
        "log_warn": "#B45309",
        "log_warn_bg": "#FFFBEB",
        "log_err": "#B91C1C",
        "log_err_bg": "#FEF2F2",
        "log_pin": "#1D4ED8",
        "log_pin_bg": "#EFF6FF",
        "log_input": "#4338CA",
        "log_hi_bg": "#BFDBFE",
        "log_hi_fg": "#1E3A8A",
        "vcon_bg": "#F1F5F9",
        "vcon_body": "#DCE3EC",
        "vcon_grip": "#CBD5E1",
        "vcon_outline": "#64748B",
        "vcon_btn": "#FFFFFF",
        "vcon_btn_alt": "#E2E8F0",
        "vcon_btn_outline": "#64748B",
        "vcon_btn_fg": "#1B2330",
        "vcon_a_bg": "#DBEAFE",
        "joyl_fill": "#E0F2FE",
        "joyl_out": "#0284C7",
        "joyr_fill": "#FFE4E6",
        "joyr_out": "#E11D48",
        "preview_backdrop": "#1E242E",
        "meter_bg": "#E2E8F0",
        "meter_empty": "#CBD5E1",
        "check_select": "#FFFFFF",
        "scroll_trough": "#EDF1F7",
        "scroll_thumb": "#C2CDD9",
        "scroll_active": "#94A3B8",
    },
    "dark": {
        "bg_root": "#14171D",
        "bg_panel": "#1B2028",
        "bg_card": "#232934",
        "bg_card_alt": "#2A3240",
        "bg_input": "#151921",
        "bg_inset": "#171C24",
        "bg_hover": "#323C4C",
        "bg_selected": "#263B59",
        "fg_selected": "#FFFFFF",
        "border": "#313A49",
        "border_strong": "#435066",
        "text_primary": "#EEF2F7",
        "text_secondary": "#A0AEC0",
        "text_muted": "#7A879C",
        "accent": "#3B82F6",
        "accent_hover": "#5294FF",
        "success": "#10B981",
        "success_bg": "#113229",
        "success_fg": "#A7F3D0",
        "warn": "#F59E0B",
        "warn_bg": "#382A12",
        "warn_fg": "#FDE68A",
        "danger": "#EF4444",
        "danger_bg": "#3B181C",
        "danger_fg": "#FECACA",
        "filter": "#9333EA",
        "filter_bg": "#2E1A47",
        "filter_fg": "#F3E8FF",
        "info": "#38BDF8",
        "info_bg": "#152C40",
        "log_bg": "#151921",
        "log_time": "#7A879C",
        "log_info": "#EEF2F7",
        "log_ok": "#34D399",
        "log_warn": "#FBBF24",
        "log_warn_bg": "#151921",
        "log_err": "#FCA5A5",
        "log_err_bg": "#2F1519",
        "log_pin": "#7DD3FC",
        "log_pin_bg": "#14293B",
        "log_input": "#C4B5FD",
        "log_hi_bg": "#3B4D70",
        "log_hi_fg": "#FFFFFF",
        "vcon_bg": "#151921",
        "vcon_body": "#222833",
        "vcon_grip": "#1E242E",
        "vcon_outline": "#414E66",
        "vcon_btn": "#2C3444",
        "vcon_btn_alt": "#323C4E",
        "vcon_btn_outline": "#52607A",
        "vcon_btn_fg": "#EEF2F7",
        "vcon_a_bg": "#29466E",
        "joyl_fill": "#114C66",
        "joyl_out": "#38BDF8",
        "joyr_fill": "#63202B",
        "joyr_out": "#FB7185",
        "preview_backdrop": "#0B0D12",
        "meter_bg": "#0F131A",
        "meter_empty": "#222936",
        "check_select": "#151921",
        "scroll_trough": "#151921",
        "scroll_thumb": "#2E3746",
        "scroll_active": "#475569",
    },
}

FONT_UI: Final[tuple[str, int]] = ("Yu Gothic UI", 9)
FONT_UI_SM: Final[tuple[str, int]] = ("Yu Gothic UI", 8)
FONT_UI_BOLD: Final[tuple[str, int, str]] = ("Yu Gothic UI", 9, "bold")
FONT_MONO: Final[tuple[str, int]] = ("Consolas", 9)


def normalize_theme(value: str | None) -> str:
    """有効なテーマ名へ正規化する（不明値は light）。"""
    key = (value or "").strip().lower()
    return key if key in THEMES else DEFAULT_THEME


def palette_for(mode: str | None) -> dict[str, str]:
    """テーマ名に対応するパレット辞書を返す。"""
    return dict(THEMES[normalize_theme(mode)])


def apply_ttk_styles(root: Any, mode: str) -> dict[str, str]:
    """Tk ルートへ `clam` テーマベースのカスタムスタイルを適用する。"""
    p = palette_for(mode)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError as exc:
        logger.warning(f"clam テーマの適用に失敗しました: {exc}")

    try:
        root.configure(background=p["bg_root"])
    except tk.TclError:
        pass

    try:
        root.option_add("*TCombobox*Listbox*Background", p["bg_card"])
        root.option_add("*TCombobox*Listbox*Foreground", p["text_primary"])
        root.option_add("*TCombobox*Listbox*selectBackground", p["accent"])
        root.option_add("*TCombobox*Listbox*selectForeground", "#FFFFFF")
        root.option_add("*TCombobox*Listbox*Font", FONT_UI)
    except tk.TclError:
        pass

    style.configure(
        ".",
        background=p["bg_panel"],
        foreground=p["text_primary"],
        font=FONT_UI,
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
    )
    style.configure("TFrame", background=p["bg_panel"])
    style.configure("App.TFrame", background=p["bg_panel"])
    style.configure("Root.TFrame", background=p["bg_root"])
    style.configure("Header.TFrame", background=p["bg_card"])
    style.configure("Card.TFrame", background=p["bg_card"])
    style.configure("CardAlt.TFrame", background=p["bg_card_alt"])
    style.configure("Status.TFrame", background=p["bg_card"])

    style.configure("TLabel", background=p["bg_panel"], foreground=p["text_primary"])
    style.configure(
        "App.TLabel", background=p["bg_panel"], foreground=p["text_primary"]
    )
    style.configure(
        "Muted.TLabel", background=p["bg_panel"], foreground=p["text_secondary"]
    )
    style.configure(
        "Title.TLabel",
        background=p["bg_panel"],
        foreground=p["text_primary"],
        font=FONT_UI_BOLD,
    )
    style.configure(
        "Card.TLabel", background=p["bg_card"], foreground=p["text_primary"]
    )
    style.configure(
        "CardTitle.TLabel",
        background=p["bg_card"],
        foreground=p["text_primary"],
        font=FONT_UI_BOLD,
    )
    style.configure(
        "CardMuted.TLabel", background=p["bg_card"], foreground=p["text_secondary"]
    )
    style.configure(
        "Status.TLabel",
        background=p["bg_card"],
        foreground=p["text_secondary"],
        font=FONT_UI_SM,
    )
    style.configure(
        "FilterBanner.TLabel",
        background=p["filter_bg"],
        foreground=p["filter_fg"],
        font=FONT_UI_SM,
    )
    style.configure(
        "DangerBanner.TLabel",
        background=p["danger_bg"],
        foreground=p["danger_fg"],
        font=FONT_UI_SM,
    )
    style.configure(
        "WarnBanner.TLabel",
        background=p["warn_bg"],
        foreground=p["warn_fg"],
        font=FONT_UI_SM,
    )
    style.configure(
        "OkBanner.TLabel",
        background=p["success_bg"],
        foreground=p["success_fg"],
        font=FONT_UI_SM,
    )

    style.configure(
        "TNotebook",
        background=p["bg_root"],
        bordercolor=p["border"],
        tabmargins=(0, 0, 0, 0),
    )
    style.configure(
        "TNotebook.Tab",
        background=p["bg_card_alt"],
        foreground=p["text_secondary"],
        padding=(10, 5),
        bordercolor=p["border"],
        font=FONT_UI_BOLD,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", p["bg_panel"]), ("active", p["bg_hover"])],
        foreground=[("selected", p["accent"]), ("active", p["text_primary"])],
    )

    style.configure(
        "TButton",
        background=p["bg_card_alt"],
        foreground=p["text_primary"],
        bordercolor=p["border_strong"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        padding=(8, 3),
        relief="flat",
        font=FONT_UI,
    )
    style.map(
        "TButton",
        background=[("disabled", p["bg_inset"]), ("active", p["bg_hover"])],
        foreground=[("disabled", p["text_muted"])],
    )

    style.configure(
        "Toolbutton",
        background=p["bg_panel"],
        foreground=p["text_primary"],
        borderwidth=0,
        padding=(4, 2),
        font=FONT_UI,
    )
    style.map(
        "Toolbutton",
        background=[("active", p["bg_hover"]), ("selected", p["bg_selected"])],
        foreground=[("selected", p["fg_selected"])],
    )

    style.configure(
        "Primary.TButton",
        background=p["accent"],
        foreground="#FFFFFF",
        bordercolor=p["accent"],
        padding=(10, 4),
        font=FONT_UI_BOLD,
    )
    style.map(
        "Primary.TButton",
        background=[("disabled", p["border"]), ("active", p["accent_hover"])],
        foreground=[("disabled", p["text_muted"])],
    )

    style.configure(
        "Accent.TButton",
        background=p["accent"],
        foreground="#FFFFFF",
        bordercolor=p["accent"],
        padding=(10, 3),
        font=FONT_UI_BOLD,
    )
    style.map(
        "Accent.TButton",
        background=[("disabled", p["border"]), ("active", p["accent_hover"])],
        foreground=[("disabled", p["text_muted"])],
    )

    style.configure(
        "Danger.TButton",
        background=p["danger"],
        foreground="#FFFFFF",
        bordercolor=p["danger"],
        padding=(10, 4),
        font=FONT_UI_BOLD,
    )
    style.map(
        "Danger.TButton",
        background=[("disabled", p["border"]), ("active", "#B91C1C")],
        foreground=[("disabled", p["text_muted"])],
    )

    style.configure(
        "FilterActive.TButton",
        background=p["filter_bg"],
        foreground=p["filter_fg"],
        bordercolor=p["filter"],
        padding=(8, 3),
        font=FONT_UI_BOLD,
    )
    style.map(
        "FilterActive.TButton",
        background=[("active", p["filter_bg"])],
        foreground=[("active", p["filter_fg"])],
    )

    style.configure(
        "Chip.TButton",
        background=p["bg_card_alt"],
        foreground=p["text_secondary"],
        bordercolor=p["border"],
        padding=(5, 1),
        font=FONT_UI_SM,
    )
    style.map(
        "Chip.TButton",
        background=[("active", p["bg_hover"])],
        foreground=[("active", p["text_primary"])],
    )

    style.configure(
        "ChipActive.TButton",
        background=p["bg_selected"],
        foreground=p["fg_selected"],
        bordercolor=p["accent"],
        padding=(5, 1),
        font=FONT_UI_SM,
    )
    style.map(
        "ChipActive.TButton",
        background=[("active", p["bg_selected"])],
        foreground=[("active", p["fg_selected"])],
    )

    style.configure(
        "TCheckbutton",
        background=p["bg_panel"],
        foreground=p["text_primary"],
        indicatorbackground=p["bg_input"],
        indicatorforeground="#FFFFFF",
        upperbordercolor=p["border_strong"],
        lowerbordercolor=p["border_strong"],
        font=FONT_UI,
    )
    style.map(
        "TCheckbutton",
        background=[("active", p["bg_panel"])],
        foreground=[("disabled", p["text_muted"])],
        indicatorbackground=[("selected", p["accent"]), ("disabled", p["bg_inset"])],
        indicatorforeground=[("selected", "#FFFFFF"), ("disabled", p["text_muted"])],
    )
    style.configure(
        "Card.TCheckbutton",
        background=p["bg_card"],
        foreground=p["text_primary"],
        indicatorbackground=p["bg_input"],
        indicatorforeground="#FFFFFF",
        upperbordercolor=p["border_strong"],
        lowerbordercolor=p["border_strong"],
        font=FONT_UI,
    )
    style.map(
        "Card.TCheckbutton",
        background=[("active", p["bg_card"])],
        foreground=[("disabled", p["text_muted"])],
        indicatorbackground=[("selected", p["accent"]), ("disabled", p["bg_inset"])],
        indicatorforeground=[("selected", "#FFFFFF"), ("disabled", p["text_muted"])],
    )

    style.configure(
        "TRadiobutton",
        background=p["bg_panel"],
        foreground=p["text_primary"],
        indicatorbackground=p["bg_input"],
        indicatorforeground="#FFFFFF",
        upperbordercolor=p["border_strong"],
        lowerbordercolor=p["border_strong"],
        font=FONT_UI,
    )
    style.map(
        "TRadiobutton",
        background=[("active", p["bg_panel"])],
        indicatorbackground=[("selected", p["accent"])],
        indicatorforeground=[("selected", "#FFFFFF")],
    )

    style.configure(
        "TMenubutton",
        background=p["bg_card_alt"],
        foreground=p["text_primary"],
        bordercolor=p["border_strong"],
        arrowcolor=p["text_secondary"],
        padding=(8, 3),
        font=FONT_UI,
    )
    style.map(
        "TMenubutton",
        background=[("active", p["bg_hover"])],
    )

    style.configure(
        "TCombobox",
        fieldbackground=p["bg_input"],
        background=p["bg_card_alt"],
        foreground=p["text_primary"],
        arrowcolor=p["text_secondary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        padding=(6, 2),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", p["bg_input"]), ("disabled", p["bg_inset"])],
        foreground=[("disabled", p["text_muted"])],
        selectbackground=[("readonly", p["bg_input"])],
        selectforeground=[("readonly", p["text_primary"])],
        background=[("active", p["bg_hover"])],
    )

    style.configure(
        "TEntry",
        fieldbackground=p["bg_input"],
        foreground=p["text_primary"],
        insertcolor=p["text_primary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        padding=(6, 2),
    )
    style.configure(
        "TSpinbox",
        fieldbackground=p["bg_input"],
        foreground=p["text_primary"],
        background=p["bg_card_alt"],
        arrowcolor=p["text_secondary"],
        bordercolor=p["border"],
        padding=(4, 2),
    )

    style.configure(
        "Vertical.TScrollbar",
        background=p["scroll_thumb"],
        troughcolor=p["scroll_trough"],
        bordercolor=p["scroll_trough"],
        lightcolor=p["scroll_thumb"],
        darkcolor=p["scroll_thumb"],
        arrowcolor=p["text_secondary"],
        relief="flat",
        width=10,
    )
    style.map("Vertical.TScrollbar", background=[("active", p["scroll_active"])])
    style.configure(
        "Horizontal.TScrollbar",
        background=p["scroll_thumb"],
        troughcolor=p["scroll_trough"],
        bordercolor=p["scroll_trough"],
        lightcolor=p["scroll_thumb"],
        darkcolor=p["scroll_thumb"],
        arrowcolor=p["text_secondary"],
        relief="flat",
        width=10,
    )
    style.map("Horizontal.TScrollbar", background=[("active", p["scroll_active"])])

    style.configure(
        "App.Vertical.TScrollbar",
        background=p["scroll_thumb"],
        troughcolor=p["scroll_trough"],
        bordercolor=p["scroll_trough"],
        lightcolor=p["scroll_thumb"],
        darkcolor=p["scroll_thumb"],
        arrowcolor=p["text_secondary"],
        relief="flat",
        width=10,
    )
    style.map("App.Vertical.TScrollbar", background=[("active", p["scroll_active"])])
    style.configure(
        "App.TPanedwindow",
        background=p["bg_root"],
        sashwidth=5,
        sashrelief="flat",
    )
    style.configure(
        "App.TCombobox",
        fieldbackground=p["bg_input"],
        background=p["bg_card_alt"],
        foreground=p["text_primary"],
        arrowcolor=p["text_secondary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        padding=(6, 3),
    )
    style.map(
        "App.TCombobox",
        fieldbackground=[("readonly", p["bg_input"]), ("disabled", p["bg_inset"])],
        foreground=[("disabled", p["text_muted"])],
        background=[("active", p["bg_hover"])],
        bordercolor=[("focus", p["accent"])],
    )
    style.configure(
        "App.TEntry",
        fieldbackground=p["bg_input"],
        foreground=p["text_primary"],
        insertcolor=p["text_primary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        padding=(6, 3),
    )
    style.configure(
        "Placeholder.TEntry",
        fieldbackground=p["bg_input"],
        foreground=p["text_muted"],
        insertcolor=p["text_primary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        padding=(6, 3),
    )
    style.configure(
        "App.Treeview",
        background=p["bg_input"],
        fieldbackground=p["bg_input"],
        foreground=p["text_primary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        rowheight=26,
        font=FONT_UI,
    )
    style.configure(
        "App.Treeview.Heading",
        background=p["bg_card_alt"],
        foreground=p["text_secondary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        relief="flat",
        font=FONT_UI_SM,
        padding=(6, 4),
    )
    style.map(
        "App.Treeview",
        background=[("selected", p["bg_selected"])],
        foreground=[("selected", p["fg_selected"])],
    )
    style.map("App.Treeview.Heading", background=[("active", p["bg_hover"])])
    style.configure(
        "CleanLog.TNotebook",
        background=p["log_bg"],
        borderwidth=0,
        tabmargins=(0, 0, 0, 0),
    )
    style.layout("CleanLog.TNotebook.Tab", [])
    style.configure("CleanLog.TNotebook", borderwidth=0)
    style.configure(
        "Flat.TFrame", background=p["bg_card"], borderwidth=0, relief="flat"
    )
    style.configure(
        "Panel.TFrame", background=p["bg_panel"], borderwidth=0, relief="flat"
    )
    style.configure(
        "PreviewHost.TFrame", background=p["preview_backdrop"], borderwidth=0
    )
    style.configure(
        "CleanPreview.TLabelframe",
        background=p["preview_backdrop"],
        bordercolor=p["preview_backdrop"],
        lightcolor=p["preview_backdrop"],
        darkcolor=p["preview_backdrop"],
        borderwidth=0,
        relief="flat",
        padding=0,
    )
    style.layout("CleanPreview.TLabelframe.Label", [])
    style.configure(
        "Card.TLabelframe",
        background=p["bg_card"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        relief="solid",
        borderwidth=1,
    )
    style.configure(
        "Card.TLabelframe.Label",
        background=p["bg_card"],
        foreground=p["text_primary"],
        font=FONT_UI_BOLD,
    )
    style.configure(
        "CardTitle.TLabel",
        background=p["bg_card"],
        foreground=p["text_primary"],
        font=FONT_UI_BOLD,
    )
    style.configure(
        "CardMuted.TLabel",
        background=p["bg_card"],
        foreground=p["text_muted"],
        font=FONT_UI_SM,
    )
    style.configure(
        "Card.TLabel",
        background=p["bg_card"],
        foreground=p["text_primary"],
        font=FONT_UI,
    )
    style.configure("Card.TFrame", background=p["bg_card"])
    style.configure(
        "App.Horizontal.TScale",
        background=p["bg_card"],
        troughcolor=p["bg_card_alt"],
        bordercolor=p["border"],
    )
    style.configure(
        "Card.Horizontal.TScale",
        background=p["bg_card"],
        troughcolor=p["bg_card_alt"],
        bordercolor=p["border"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
    )
    style.configure(
        "Card.TRadiobutton",
        background=p["bg_card"],
        foreground=p["text_primary"],
        indicatorbackground=p["bg_input"],
        indicatorforeground="#FFFFFF",
        upperbordercolor=p["border_strong"],
        lowerbordercolor=p["border_strong"],
        font=FONT_UI_SM,
    )
    style.map(
        "Card.TRadiobutton",
        background=[("active", p["bg_card"])],
        indicatorbackground=[("selected", p["accent"])],
        indicatorforeground=[("selected", "#FFFFFF")],
    )
    # 既定の TLableframe / TNotebook にもダーク対応ボーダーを適用
    style.configure(
        "TLabelframe",
        background=p["bg_card"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        relief="solid",
        borderwidth=1,
    )
    style.configure(
        "TLabelframe.Label",
        background=p["bg_card"],
        foreground=p["text_primary"],
        font=FONT_UI_BOLD,
    )
    style.configure(
        "TNotebook",
        background=p["bg_panel"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
    )

    style.configure(
        "Horizontal.TScale",
        background=p["bg_panel"],
        troughcolor=p["bg_card_alt"],
        bordercolor=p["border"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
    )

    style.configure(
        "Treeview",
        background=p["bg_input"],
        fieldbackground=p["bg_input"],
        foreground=p["text_primary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        rowheight=24,
        font=FONT_UI,
    )
    style.configure(
        "Treeview.Heading",
        background=p["bg_card_alt"],
        foreground=p["text_secondary"],
        bordercolor=p["border"],
        relief="flat",
        font=FONT_UI_SM,
        padding=(6, 3),
    )
    style.map(
        "Treeview",
        background=[("selected", p["bg_selected"])],
        foreground=[("selected", p["fg_selected"])],
    )
    style.map("Treeview.Heading", background=[("active", p["bg_hover"])])

    style.configure(
        "PokeCon.TPanedwindow",
        background=p["bg_root"],
        sashwidth=5,
        sashrelief="flat",
    )
    style.configure("Sash", sashthickness=5, gripcount=0)

    return p


class ThemeManager:
    """実行中のテーマ状態と変更購読を管理する。"""

    def __init__(self, root: Any, mode: str = DEFAULT_THEME) -> None:
        self._root = root
        self._mode = normalize_theme(mode)
        self._palette = palette_for(self._mode)
        self._listeners: list[Callable[[dict[str, str], str], None]] = []

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def palette(self) -> dict[str, str]:
        return self._palette

    def apply(self, mode: str | None = None) -> dict[str, str]:
        """テーマを適用し、購読中の各パネルへ通知する。"""
        if mode is not None:
            self._mode = normalize_theme(mode)
        self._palette = apply_ttk_styles(self._root, self._mode)
        for listener in list(self._listeners):
            try:
                listener(self._palette, self._mode)
            except Exception as exc:
                logger.debug(f"テーマ変更通知で例外: {exc}")
        return self._palette

    def toggle(self) -> str:
        """light <-> dark を切り替えて新しいテーマ名を返す。"""
        next_mode = "dark" if self._mode == "light" else "light"
        self.apply(next_mode)
        return next_mode

    def subscribe(
        self, callback: Callable[[dict[str, str], str], None]
    ) -> Callable[[], None]:
        """テーマ変更時のコールバックを登録する（即時初回適用はしない）。"""
        self._listeners.append(callback)

        def _unsub() -> None:
            try:
                self._listeners.remove(callback)
            except ValueError:
                pass

        return _unsub
