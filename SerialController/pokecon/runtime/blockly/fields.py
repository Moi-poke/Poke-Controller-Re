"""Blockly フィールド検証・変換の共通ルール（builder / patch 共通の正）。"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from pokecon.runtime.blockly.models import _CROP_RE

_STICKPAD_RE = re.compile(r"^\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*$")


def extract_option_values(spec: Mapping[str, Any]) -> list[str]:
    """カタログの field spec から有効な選択肢値リストを取り出す。"""
    options = spec.get("options")
    if not isinstance(options, list):
        return []
    return [
        str(option[1])
        for option in options
        if isinstance(option, (list, tuple)) and len(option) > 1
    ]


def parse_checkbox(value: Any) -> str | None:
    """真偽値または 'true'/'false' 文字列を Blockly の 'TRUE'/'FALSE' へ揃える。"""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, str):
        upper = value.strip().upper()
        if upper in ("TRUE", "FALSE"):
            return upper
    return None


def validate_crop_text(text: str) -> str | None:
    """CROP 文字列（空または 'x1,y1,x2,y2'）を検証し、不正なら理由を返す。"""
    stripped = text.strip()
    if not stripped:
        return None
    match = _CROP_RE.fullmatch(stripped)
    if match is None:
        return f"CROP は空か `x1,y1,x2,y2` で書いてください: {text!r}"
    x1, y1, x2, y2 = (int(match.group(i)) for i in range(1, 5))
    if x2 <= x1 or y2 <= y1:
        return f"CROP は x2>x1 かつ y2>y1 にしてください: {text!r}"
    return None


def resolve_controller_value(text: str, allowed: Sequence[str]) -> str | None:
    """コントローラ選択肢を正規化する（Button. 接頭辞の補完・省略を許容）。"""
    if not allowed:
        return text
    if text in allowed:
        return text
    if not text.startswith(("Button.", "Hat.", "Direction.")):
        candidate = "Button." + text
        if candidate in allowed:
            return candidate
    else:
        bare = text.split(".", 1)[1]
        if bare in allowed:
            return bare
    return None


def is_valid_stickpad(text: str) -> bool:
    """stickpad 値（`角度,強さ`）が妥当な形式かを返す。"""
    return _STICKPAD_RE.fullmatch(text) is not None


def parse_finite_number(value: Any, *, allow_str: bool = False) -> int | float | None:
    """有限な数値へ変換する（bool は除外）。不正なら None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    elif allow_str and isinstance(value, str):
        try:
            num = float(value)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(num):
        return None
    if isinstance(value, int) and not allow_str:
        return value
    if allow_str and num.is_integer():
        return int(num)
    return value if isinstance(value, (int, float)) else num
