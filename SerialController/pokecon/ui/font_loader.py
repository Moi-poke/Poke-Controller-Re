"""同梱フォント（UDEV Gothic / SIL OFL 1.1）をプロセス限定で読み込む部品.

OS へインストールせず、Windows では ``AddFontResourceExW(..., FR_PRIVATE, 0)``
で現在のプロセス内だけに登録する。未対応 OS や読み込み失敗時は
``TkFixedFont`` へフォールバックする。
"""

from __future__ import annotations

import os
import tkinter as tk
import tkinter.font as tkfont
from typing import Any

from loguru import logger
from pokecon.paths import BASE_DIR

_FR_PRIVATE = 0x10
_BUNDLED_FONT_FILE = "UDEVGothic-Regular.ttf"
_BUNDLED_FONT_FAMILY = "UDEV Gothic"
_registered = False


def _bundled_font_path() -> str:
    return os.path.normpath(
        os.path.join(BASE_DIR, "assets", "fonts", _BUNDLED_FONT_FILE)
    )


def register_bundled_fonts() -> bool:
    """同梱フォントをプロセス内へ登録する（二重呼び出し安全）。"""
    global _registered
    if _registered:
        return True
    path = _bundled_font_path()
    if not os.path.isfile(path):
        logger.debug(f"同梱フォントが見つかりません: {path}")
        return False
    if os.name == "nt":
        try:
            import ctypes

            added = int(ctypes.windll.gdi32.AddFontResourceExW(path, _FR_PRIVATE, 0))
            if added > 0:
                _registered = True
                logger.debug(
                    f"同梱フォントを登録しました: {_BUNDLED_FONT_FAMILY} ({added})"
                )
                return True
        except Exception as exc:
            logger.debug(f"同梱フォントの登録に失敗しました: {exc}")
            return False
    return False


def resolve_log_font_family(root: Any) -> str:
    """ログ表示に使う等幅フォントファミリー名を返す。"""
    register_bundled_fonts()
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        families = set()
    if _BUNDLED_FONT_FAMILY in families:
        return _BUNDLED_FONT_FAMILY
    try:
        return str(tkfont.nametofont("TkFixedFont").cget("family"))
    except tk.TclError:
        return "Consolas"
