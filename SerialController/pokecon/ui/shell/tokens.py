"""クリーンルーム UI のデザイントークンと ttk スタイル定義.

ライト既定・ダーク両対応。モック（clean_room_ui/mock_app.py）と同一の
カラー階層・フォント・ボーダー・スクロールバー配色を提供する。
"""

from __future__ import annotations

from tkinter import ttk
from typing import Any, Final

DEFAULT_THEME: Final[str] = "light"

FONT_UI: Final[tuple[str, int]] = ("Yu Gothic UI", 9)
FONT_UI_SM: Final[tuple[str, int]] = ("Yu Gothic UI", 8)
FONT_UI_BOLD: Final[tuple[str, int, str]] = ("Yu Gothic UI", 9, "bold")
FONT_UI_LG: Final[tuple[str, int, str]] = ("Yu Gothic UI", 10, "bold")
FONT_MONO_SM: Final[tuple[str, int]] = ("Consolas", 8)

PROFILE_COLORS: Final[tuple[tuple[str, str], ...]] = (
    ("コバルト", "#2563EB"),
    ("エメラルド", "#059669"),
    ("アンバー", "#D97706"),
    ("ローズ", "#E11D48"),
    ("バイオレット", "#7C3AED"),
    ("シアン", "#0891B2"),
)

SHELL_THEMES: Final[dict[str, dict[str, str]]] = {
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


def normalize_theme(value: str | None) -> str:
    """テーマ文字列を ``light`` / ``dark`` に正規化する。"""
    key = str(value or "").strip().lower()
    return key if key in SHELL_THEMES else DEFAULT_THEME


def palette_for(mode: str | None) -> dict[str, str]:
    """指定テーマ名のパレット辞書（コピー）を返す。"""
    return dict(SHELL_THEMES[normalize_theme(mode)])


def apply_shell_styles(root: Any, pal: dict[str, str]) -> None:
    """clam ベースでクリーンルーム UI の ttk スタイルを一括適用する。"""
    style = ttk.Style(root)
    style.theme_use("clam")

    root.option_add("*TCombobox*Listbox*Background", pal["bg_card"])
    root.option_add("*TCombobox*Listbox*Foreground", pal["text_primary"])
    root.option_add("*TCombobox*Listbox*selectBackground", pal["accent"])
    root.option_add("*TCombobox*Listbox*selectForeground", "#FFFFFF")
    root.option_add("*TCombobox*Listbox*Font", FONT_UI)

    style.configure(
        ".", background=pal["bg_panel"], foreground=pal["text_primary"], font=FONT_UI
    )
    style.configure("App.TFrame", background=pal["bg_panel"])
    style.configure("Card.TFrame", background=pal["bg_card"])
    style.configure("Root.TFrame", background=pal["bg_root"])
    style.configure("Inset.TFrame", background=pal["bg_inset"])

    style.configure(
        "App.TPanedwindow",
        background=pal["bg_root"],
        sashwidth=5,
        sashrelief="flat",
    )
    style.configure("Sash", sashthickness=5, gripcount=0)

    style.configure(
        "App.TCombobox",
        fieldbackground=pal["bg_input"],
        background=pal["bg_card_alt"],
        foreground=pal["text_primary"],
        arrowcolor=pal["text_secondary"],
        bordercolor=pal["border"],
        lightcolor=pal["border"],
        darkcolor=pal["border"],
        padding=(6, 3),
    )
    style.map(
        "App.TCombobox",
        fieldbackground=[
            ("readonly", pal["bg_input"]),
            ("disabled", pal["bg_panel"]),
        ],
        foreground=[("disabled", pal["text_muted"])],
        background=[("active", pal["bg_hover"])],
        bordercolor=[("focus", pal["accent"])],
    )

    style.configure(
        "App.TEntry",
        fieldbackground=pal["bg_input"],
        foreground=pal["text_primary"],
        insertcolor=pal["text_primary"],
        bordercolor=pal["border"],
        lightcolor=pal["border"],
        darkcolor=pal["border"],
        padding=(6, 3),
    )
    style.map("App.TEntry", bordercolor=[("focus", pal["accent"])])

    style.configure(
        "Placeholder.TEntry",
        fieldbackground=pal["bg_input"],
        foreground=pal["text_muted"],
        insertcolor=pal["text_primary"],
        bordercolor=pal["border"],
        lightcolor=pal["border"],
        darkcolor=pal["border"],
        padding=(6, 3),
    )

    for orient in ("Vertical", "Horizontal"):
        style.configure(
            f"App.{orient}.TScrollbar",
            background=pal["scroll_thumb"],
            troughcolor=pal["scroll_trough"],
            bordercolor=pal["scroll_trough"],
            lightcolor=pal["scroll_thumb"],
            darkcolor=pal["scroll_thumb"],
            arrowcolor=pal["text_secondary"],
            relief="flat",
            width=10,
        )
        style.map(
            f"App.{orient}.TScrollbar",
            background=[("active", pal["scroll_active"])],
        )

    style.configure(
        "App.Horizontal.TScale",
        background=pal["bg_card"],
        troughcolor=pal["bg_card_alt"],
        bordercolor=pal["border"],
        lightcolor=pal["accent"],
        darkcolor=pal["accent"],
    )

    style.configure(
        "App.Treeview",
        background=pal["bg_input"],
        fieldbackground=pal["bg_input"],
        foreground=pal["text_primary"],
        bordercolor=pal["border"],
        lightcolor=pal["border"],
        darkcolor=pal["border"],
        rowheight=26,
        font=FONT_UI,
    )
    style.configure(
        "App.Treeview.Heading",
        background=pal["bg_card_alt"],
        foreground=pal["text_secondary"],
        bordercolor=pal["border"],
        lightcolor=pal["border"],
        darkcolor=pal["border"],
        relief="flat",
        font=FONT_UI_SM,
        padding=(6, 4),
    )
    style.map(
        "App.Treeview",
        background=[("selected", pal["bg_selected"])],
        foreground=[("selected", pal["fg_selected"])],
    )
    style.map("App.Treeview.Heading", background=[("active", pal["bg_hover"])])

    # カード内チェックボタン・ラジオボタン（レガシー暗色枠の抑制）
    for style_name, bg_key in (
        ("Card.TCheckbutton", "bg_card"),
        ("App.TCheckbutton", "bg_panel"),
    ):
        style.configure(
            style_name,
            background=pal[bg_key],
            foreground=pal["text_primary"],
            indicatorbackground=pal["bg_input"],
            indicatorcolor=pal["accent"],
            indicatormargin=2,
            bordercolor=pal["border_strong"],
            font=FONT_UI_SM,
        )
        style.map(
            style_name,
            background=[("active", pal[bg_key])],
            indicatorbackground=[
                ("selected", pal["accent"]),
                ("disabled", pal["bg_inset"]),
                ("!selected", pal["bg_input"]),
            ],
            indicatorforeground=[("selected", "#FFFFFF")],
        )
