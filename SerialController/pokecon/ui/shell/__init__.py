"""クリーンルーム設計 UI シェル部品パッケージ.

ライト既定・ダーク対応のデザイントークン、カード/チップ/スクロール容器、
単一コマンドヘッダ、カスタム 4 タブドック、コンパクトバーを提供する。
"""

from pokecon.ui.shell.chrome import (
    HeaderBar as HeaderBar,
    RightDockShell as RightDockShell,
    StatusBar as StatusBar,
)
from pokecon.ui.shell.tokens import (
    DEFAULT_THEME as DEFAULT_THEME,
    FONT_MONO_SM as FONT_MONO_SM,
    FONT_UI as FONT_UI,
    FONT_UI_BOLD as FONT_UI_BOLD,
    FONT_UI_LG as FONT_UI_LG,
    FONT_UI_SM as FONT_UI_SM,
    PROFILE_COLORS as PROFILE_COLORS,
    SHELL_THEMES as SHELL_THEMES,
    apply_shell_styles as apply_shell_styles,
    normalize_theme as normalize_theme,
    palette_for as palette_for,
)
from pokecon.ui.shell.widgets import (
    ScrollableFrame as ScrollableFrame,
    SegmentedLevelMeter as SegmentedLevelMeter,
    WrapChipFrame as WrapChipFrame,
    apply_btn_variant as apply_btn_variant,
    attach_placeholder as attach_placeholder,
    mk_btn as mk_btn,
    mk_card as mk_card,
    mk_check as mk_check,
    retheme_tree as retheme_tree,
)
