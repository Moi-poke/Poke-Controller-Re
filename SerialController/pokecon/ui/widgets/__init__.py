#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pokecon.ui.widgets - 汎用 Tk ウィジェット・レイアウト補助部品群。"""

from pokecon.ui.widgets.collapsible import CollapsibleSection, SectionFrame
from pokecon.ui.widgets.combo_fit import combo_font, fit_combo_width
from pokecon.ui.widgets.notebook_fit import POLL_MS, SelectedTabHeight
from pokecon.ui.widgets.pane_layout import (
    SASH_COLOR,
    SASH_THICKNESS,
    STYLE,
    PaneArranger,
)
from pokecon.ui.widgets.scroll_host import ScrollHost
from pokecon.ui.widgets.spacing import (
    GAP_GROUP,
    GAP_HEADER,
    GAP_ITEM,
    PAD_BUTTON,
    TAB_PAD_X,
    TAB_PAD_Y,
    dpi_factor,
    px,
    set_label_wrap,
)
from pokecon.ui.widgets.tab_fit import MIN_TAB_HEIGHT, TabFit
from pokecon.ui.widgets.tooltip import DEFAULT_DELAY_MS, Tooltip

__all__ = [
    "CollapsibleSection",
    "DEFAULT_DELAY_MS",
    "GAP_GROUP",
    "GAP_HEADER",
    "GAP_ITEM",
    "MIN_TAB_HEIGHT",
    "PAD_BUTTON",
    "POLL_MS",
    "PaneArranger",
    "SASH_COLOR",
    "SASH_THICKNESS",
    "STYLE",
    "ScrollHost",
    "SectionFrame",
    "SelectedTabHeight",
    "TAB_PAD_X",
    "TAB_PAD_Y",
    "TabFit",
    "Tooltip",
    "combo_font",
    "dpi_factor",
    "fit_combo_width",
    "px",
    "set_label_wrap",
]
