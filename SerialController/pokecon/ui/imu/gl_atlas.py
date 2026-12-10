#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gl_atlas.py - IMU 3D プレビュー用のボタン刻印デカールアトラス生成。"""

from __future__ import annotations

from typing import Any

from pokecon.domain.imu import (
    ATLAS_CELL as _ATLAS_CELL,
    ATLAS_COLUMNS as _ATLAS_COLUMNS,
    ATLAS_LABELS as _ATLAS_LABELS,
    ATLAS_SIZE as _ATLAS_SIZE,
)
from pokecon.ui.imu.preview_fonts import DECAL_FONT_CANDIDATES, find_font_path


def _find_font_path(pygame: Any) -> str | None:
    return find_font_path(pygame, DECAL_FONT_CANDIDATES)


def _cell_rect(index: int, pygame: Any) -> Any:
    column = index % _ATLAS_COLUMNS
    row = index // _ATLAS_COLUMNS
    return pygame.Rect(
        column * _ATLAS_CELL,
        row * _ATLAS_CELL,
        _ATLAS_CELL,
        _ATLAS_CELL,
    )



def _make_icon(pygame: Any, kind: str) -> Any:
    """HOME / CAP の単純な白いアイコン。2 倍で描いて縮小する。"""
    size = _ATLAS_CELL * 2
    icon = pygame.Surface((size, size), pygame.SRCALPHA)
    # 透明部分も白にしておく。ミップマップで縁が黒ずまない。
    icon.fill((255, 255, 255, 0))
    white = (255, 255, 255, 255)
    if kind == "HOME":
        pygame.draw.polygon(
            icon,
            white,
            [(64, 14), (14, 56), (24, 70), (64, 38), (104, 70), (114, 56)],
        )
        pygame.draw.rect(icon, white, (34, 56, 60, 56), border_radius=10)
        # ドアは透明に抜く。RGB は白のまま残す。
        pygame.draw.rect(icon, (255, 255, 255, 0), (55, 80, 18, 32), border_radius=4)
    else:
        pygame.draw.rect(icon, white, (28, 28, 72, 72), width=9, border_radius=20)
        pygame.draw.circle(icon, white, (64, 64), 19, width=9)
    return pygame.transform.smoothscale(icon, (_ATLAS_CELL - 8, _ATLAS_CELL - 8))


def _render_atlas(pygame: Any) -> Any:
    if not pygame.font.get_init():
        # フォントモジュールだけを用意する。ディスプレイやハードウェアは触らない。
        pygame.font.init()

    atlas = pygame.Surface((_ATLAS_SIZE, _ATLAS_SIZE), pygame.SRCALPHA)
    # 透明部分の RGB も白に統一する。alpha 合成時に暗いフリンジを出さない。
    atlas.fill((255, 255, 255, 0))

    path = _find_font_path(pygame)
    large = pygame.font.Font(path, 42) if path else pygame.font.Font(None, 50)
    small = pygame.font.Font(path, 22) if path else pygame.font.Font(None, 28)
    large.set_bold(True)
    small.set_bold(True)

    for index, label in enumerate(_ATLAS_LABELS):
        rect = _cell_rect(index, pygame)
        if label in ("HOME", "CAP"):
            image = _make_icon(pygame, label)
        elif label in ("SL", "SR"):
            image = small.render(label, True, (255, 255, 255))
        else:
            image = large.render(label, True, (255, 255, 255))
        atlas.blit(image, image.get_rect(center=rect.center))
    return atlas


