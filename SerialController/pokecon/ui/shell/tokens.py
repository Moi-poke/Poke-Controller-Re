"""クリーンルーム UI のデザイントークン再公開（SSOT は pokecon.ui.theme）.

パレット辞書・ttk スタイル適用の二重管理を避けるため、色定義と
``normalize_theme`` / ``palette_for`` は ``pokecon.ui.theme`` を正本にする。
"""

from __future__ import annotations

from typing import Final

from pokecon.ui.theme import (
    DEFAULT_THEME as DEFAULT_THEME,
    FONT_UI as FONT_UI,
    FONT_UI_BOLD as FONT_UI_BOLD,
    FONT_UI_SM as FONT_UI_SM,
    THEMES as SHELL_THEMES,
    normalize_theme as normalize_theme,
    palette_for as palette_for,
)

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

__all__ = [
    "DEFAULT_THEME",
    "FONT_MONO_SM",
    "FONT_UI",
    "FONT_UI_BOLD",
    "FONT_UI_LG",
    "FONT_UI_SM",
    "PROFILE_COLORS",
    "SHELL_THEMES",
    "normalize_theme",
    "palette_for",
]
