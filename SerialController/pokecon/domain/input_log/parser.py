"""Serial row parsing for InputLog (Pico S-row and legacy variable-length row)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pokecon.domain.input_log.models import (
    BUTTON_SHIFT,
    FLAG_L_STICK,
    FLAG_R_STICK,
    HAT_CENTER,
    HAT_NAMES,
    NEUTRAL,
)


def parse_s_row(row: str) -> tuple[int, int, int, int, int, int] | None:
    """Pico式S行（`S btn hat lx ly rx ry`・姿勢空間）を解釈する。"""
    token = row.split()
    if len(token) != 7 or token[0].upper() != "S":
        return None
    try:
        btn = int(token[1], 16)
        hat = int(token[2], 16)
        lx, ly, rx, ry = (int(token[i], 16) for i in range(3, 7))
    except ValueError:
        return None
    if not 0 <= btn <= 0xFFFF:
        return None
    if not 0 <= hat <= 8:
        hat = HAT_CENTER
    for value in (lx, ly, rx, ry):
        if not 0 <= value <= 0xFF:
            return None
    return btn, hat, lx, ly, rx, ry


def parse_legacy_row(
    row: str,
    current_sticks: Mapping[str, tuple[int, int]] | None = None,
) -> tuple[int, int, int, int, int, int] | None:
    """legacy可変長行を解釈する。"""
    token = row.split()
    if len(token) < 2:
        return None
    flags = int(token[0], 16)
    hat = int(token[1])
    if not 0 <= hat < len(HAT_NAMES):
        hat = HAT_CENTER
    if current_sticks is not None:
        lx, ly = current_sticks["Stick.LEFT"]
        rx, ry = current_sticks["Stick.RIGHT"]
    else:
        lx, ly = NEUTRAL, NEUTRAL
        rx, ry = NEUTRAL, NEUTRAL
    i = 2
    if flags & FLAG_L_STICK and len(token) >= i + 2:
        lx, ly = int(token[i], 16), int(token[i + 1], 16)
        i += 2
    if flags & FLAG_R_STICK and len(token) >= i + 2:
        rx, ry = int(token[i], 16), int(token[i + 1], 16)
        i += 2
    return flags >> BUTTON_SHIFT, hat, lx, ly, rx, ry


def parse_input_row(
    row: Any,
    current_sticks: Mapping[str, tuple[int, int]] | None = None,
) -> tuple[int, int, int, int, int, int] | None:
    """送信1行を (btn, hat, lx, ly, rx, ry) にする。"""
    text = row.strip() if isinstance(row, str) else ""
    if not text:
        return None
    head = text.split(None, 1)[0].upper()
    if head == "S":
        return parse_s_row(text)
    try:
        return parse_legacy_row(text, current_sticks)
    except ValueError:
        return None
