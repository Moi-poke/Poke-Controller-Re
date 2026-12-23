"""crop_fmt 座標正規化・BGR 色抽出・二値化・枠色解決（ext 互換前処理ユーティリティ）.

Poke-Controller-Modified-Extension の公開仕様に基づくクリーンルーム実装。
tkinter に依存せず、domain 層内で完結する。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import cv2
import numpy as np

# サポートする crop_fmt 値（文字列正規化後）
_VALID_CROP_FMTS = frozenset({"", "1", "2", "3", "4", "11", "12", "13", "14"})


def normalize_crop(crop: Any, crop_fmt: Any = "") -> list[int]:
    """ext 互換の ``crop_fmt`` に従って ``crop`` を ``[x1, y1, x2, y2]`` へ正規化する.

    ``crop`` が None または空シーケンスなら ``[]``（全画面）を返す。
    ``crop_fmt`` の定義:
      - ``""`` / ``None`` / ``1`` / ``"1"``: ``[x1, y1, x2, y2]``
      - ``2`` / ``"2"``: ``[x, y, w, h]``
      - ``3`` / ``"3"``: ``[x1, x2, y1, y2]``
      - ``4`` / ``"4"``: ``[x, w, y, h]``
      - ``11`` / ``"11"``: ``[y1, x1, y2, x2]``
      - ``12`` / ``"12"``: ``[y, x, h, w]``
      - ``13`` / ``"13"``: ``[y1, y2, x1, x2]``
      - ``14`` / ``"14"``: ``[y, h, x, w]``
    """
    fmt = "" if crop_fmt is None else str(crop_fmt).strip()
    if fmt not in _VALID_CROP_FMTS:
        raise ValueError(
            f"未対応の crop_fmt です: {crop_fmt!r}"
            "（1〜4, 11〜14 または空文字を指定してください）"
        )

    if crop is None:
        return []
    if isinstance(crop, (str, bytes)) or not isinstance(crop, Sequence):
        raise ValueError(f"crop は4要素の数値シーケンスです: {crop!r}")
    if len(crop) == 0:
        return []
    if len(crop) != 4:
        raise ValueError(f"crop は [x1, y1, x2, y2] 等の4要素です: {crop!r}")

    try:
        a, b, c, d = (int(v) for v in crop)
    except (TypeError, ValueError):
        raise ValueError(f"crop の要素は数値で指定してください: {crop!r}") from None

    if fmt in ("", "1"):
        return [a, b, c, d]
    if fmt == "2":
        return [a, b, a + c, b + d]
    if fmt == "3":
        return [a, c, b, d]
    if fmt == "4":
        return [a, c, a + b, c + d]
    if fmt == "11":
        return [b, a, d, c]
    if fmt == "12":
        return [b, a, b + d, a + c]
    if fmt == "13":
        return [c, a, d, b]
    # fmt == "14"
    return [c, a, c + d, a + b]


def _parse_bgr_triplet(values: Any, label: str) -> np.ndarray:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError(f"BGR_range の {label} は [B, G, R] の3要素です: {values!r}")
    if len(values) != 3:
        raise ValueError(f"BGR_range の {label} は [B, G, R] の3要素です: {values!r}")
    channels: list[int] = []
    for item in values:
        try:
            num = int(item)
        except (TypeError, ValueError):
            raise ValueError(
                f"BGR_range の {label} は 0〜255 の数値です: {values!r}"
            ) from None
        if not 0 <= num <= 255:
            raise ValueError(f"BGR_range の {label} は 0〜255 の範囲です: {values!r}")
        channels.append(num)
    return np.array(channels, dtype=np.uint8)


def parse_bgr_range(bgr_range: Any) -> tuple[np.ndarray, np.ndarray] | None:
    """``BGR_range`` を ``(lower_uint8, upper_uint8)`` へ検証・正規化する.

    受け付ける形式:
      - ``None`` / 空 dict・空シーケンス → ``None``（無効）
      - ``{"lower": [b, g, r], "upper": [b, g, r]}``（キー大文字小文字不問）
      - ``([b, g, r], [b, g, r])`` の 2 要素シーケンス
    """
    if bgr_range is None:
        return None
    if isinstance(bgr_range, Mapping):
        if len(bgr_range) == 0:
            return None
        lowered = {str(k).lower(): v for k, v in bgr_range.items()}
        if "lower" not in lowered or "upper" not in lowered:
            raise ValueError(
                f"BGR_range には 'lower' と 'upper' キーが必要です: {bgr_range!r}"
            )
        lower = _parse_bgr_triplet(lowered["lower"], "lower")
        upper = _parse_bgr_triplet(lowered["upper"], "upper")
    elif not isinstance(bgr_range, (str, bytes)) and isinstance(bgr_range, Sequence):
        if len(bgr_range) == 0:
            return None
        if len(bgr_range) != 2:
            raise ValueError(
                f"BGR_range は (lower, upper) の2要素または辞書で指定してください: {bgr_range!r}"
            )
        lower = _parse_bgr_triplet(bgr_range[0], "lower")
        upper = _parse_bgr_triplet(bgr_range[1], "upper")
    else:
        raise ValueError(
            f"BGR_range は辞書または (lower, upper) シーケンスです: {bgr_range!r}"
        )

    if bool(np.any(lower > upper)):
        raise ValueError(
            f"BGR_range の lower({lower.tolist()}) が upper({upper.tolist()}) を超えています。"
        )
    return lower, upper


def apply_bgr_range(
    image: np.ndarray,
    bounds: tuple[np.ndarray, np.ndarray],
    *,
    as_gray: bool,
) -> np.ndarray:
    """BGR 画像に色範囲抽出を適用する.

    - ``as_gray=True``: 範囲内を 255、範囲外を 0 にした 1ch マスク画像を返す。
    - ``as_gray=False``: 範囲外を (0, 0, 0) で落とした 3ch BGR 画像を返す。
    """
    if image.ndim != 3 or image.shape[2] != 3:
        raise ValueError(
            f"BGR_range には 3ch BGR 画像が必要です（実際: shape={image.shape}）。"
        )
    lower, upper = bounds
    mask = cv2.inRange(image, lower, upper)
    if as_gray:
        return mask
    return cv2.bitwise_and(image, image, mask=mask)


def parse_binary_threshold(threshold_binary: Any) -> tuple[float, float] | None:
    """``threshold_binary`` を ``(thresh, maxval)`` へ検証・正規化する.

    - ``None`` / ``False`` → ``None``（無効）
    - 数値（0〜255） → ``(float(v), 255.0)``
    - 2 要素シーケンス ``[thresh, maxval]`` → それぞれの数値（0〜255）
    """
    if threshold_binary is None or threshold_binary is False:
        return None
    if isinstance(threshold_binary, bool):
        raise ValueError(
            f"threshold_binary は 0〜255 の数値で指定してください: {threshold_binary!r}"
        )
    if isinstance(threshold_binary, (int, float)):
        val = float(threshold_binary)
        if not 0.0 <= val <= 255.0:
            raise ValueError(
                f"threshold_binary は 0〜255 の範囲です: {threshold_binary!r}"
            )
        return val, 255.0
    if not isinstance(threshold_binary, (str, bytes)) and isinstance(
        threshold_binary, Sequence
    ):
        if len(threshold_binary) != 2:
            raise ValueError(
                f"threshold_binary は数値または [thresh, maxval] の2要素です: {threshold_binary!r}"
            )
        try:
            t = float(threshold_binary[0])
            m = float(threshold_binary[1])
        except (TypeError, ValueError):
            raise ValueError(
                f"threshold_binary の要素は数値です: {threshold_binary!r}"
            ) from None
        if not (0.0 <= t <= 255.0 and 0.0 <= m <= 255.0):
            raise ValueError(
                f"threshold_binary は 0〜255 の範囲です: {threshold_binary!r}"
            )
        return t, m
    raise ValueError(
        f"threshold_binary は 0〜255 の数値または2要素シーケンスです: {threshold_binary!r}"
    )


def apply_binary_threshold(
    image: np.ndarray, params: tuple[float, float]
) -> np.ndarray:
    """グレースケール（3ch の場合は変換）して固定閾値で二値化する."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    thresh, maxval = params
    return cv2.threshold(gray, thresh, maxval, cv2.THRESH_BINARY)[1]


def resolve_rect_colors(color: Any) -> tuple[str, str]:
    """プレビュー枠色 ``color`` を ``(hit_color, miss_color)`` に解決する.

    - ``None`` / 空 → ``("blue", "red")``（既存 Re: 既定）
    - 文字列 ``"green"`` → ``("green", "red")``
    - 1 要素以上のシーケンス ``["green", "orange"]`` → ``(c[0], c[1])``
    """
    if color is None:
        return ("blue", "red")
    if isinstance(color, str):
        hit = color.strip() or "blue"
        return (hit, "red")
    if isinstance(color, Sequence) and not isinstance(color, bytes):
        if len(color) == 0:
            return ("blue", "red")
        hit = str(color[0]).strip() or "blue"
        miss = (
            str(color[1]).strip()
            if len(color) >= 2 and str(color[1]).strip()
            else "red"
        )
        return (hit, miss)
    raise ValueError(f"color は色名文字列または2色シーケンスです: {color!r}")
