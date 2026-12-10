#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preview_fonts.py - IMU 3D プレビュー用の共通フォント解決・描画ヘルパ。

imu_preview.py（HUD）と imu_preview_gpu.py（デカールアトラス）で
重複していたフォント探索を共通化する。
"""

from __future__ import annotations

from typing import Any, Final

# 日本語 HUD 用フォント候補
UI_FONT_CANDIDATES: Final = (
    "meiryo",
    "yugothic",
    "msgothic",
    "notosanscjkjp",
    "dejavusans",
)

# デカール（A/B/X/Y/+/-）用サンセリフフォント候補
DECAL_FONT_CANDIDATES: Final = (
    "segoeui",
    "arial",
    "meiryo",
    "dejavusans",
    "liberation sans",
)


def find_font_path(
    pygame: Any,
    candidates: tuple[str, ...] = UI_FONT_CANDIDATES,
) -> str | None:
    """最初に見つかったシステムフォントのパスを返す。無ければ None。"""
    for name in candidates:
        try:
            path = pygame.font.match_font(name)
        except Exception:
            path = None
        if path:
            return str(path)
    return None


class PreviewFonts:
    """日本語フォントを 1 度だけ探してサイズ別に保持する。"""

    def __init__(self, pygame: Any) -> None:
        self._pygame = pygame
        self._path = find_font_path(pygame, UI_FONT_CANDIDATES)
        self.title = self._load(22, bold=True)
        self.subtitle = self._load(12)
        self.tab = self._load(16)
        self.status = self._load(15)
        self.hint = self._load(13)
        self.q = self._load(12)

    def _load(self, size: int, bold: bool = False) -> Any:
        if self._path:
            font = self._pygame.font.Font(self._path, size)
        else:
            font = self._pygame.font.Font(None, size)
        font.set_bold(bold)
        return font


def draw_text(
    surface: Any,
    font: Any,
    text: str,
    position: tuple[int, int],
    color: tuple[int, int, int],
    anchor: str = "topleft",
) -> None:
    """テキストをレンダリングして指定アンカー位置へ描画する。"""
    image = font.render(text, True, color)
    rect = image.get_rect()
    setattr(rect, anchor, position)
    surface.blit(image, rect)
