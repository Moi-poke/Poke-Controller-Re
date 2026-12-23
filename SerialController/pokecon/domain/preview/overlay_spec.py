"""全プレビュー面（GDI / SDL / Photo）で共有する色・寸法・矩形計算。"""

from __future__ import annotations

from typing import Final

from loguru import logger
from pokecon.domain.coordinates import fit_rect


def colorref_from_rgb(tk_rgb: int) -> int:
    """Convert 0x00RRGGBB (Tk) to Win32 COLORREF 0x00BBGGRR."""
    red = (tk_rgb >> 16) & 0xFF
    green = (tk_rgb >> 8) & 0xFF
    blue = tk_rgb & 0xFF
    return (blue << 16) | (green << 8) | red


def rgba_from_colorref(colorref: int) -> tuple[int, int, int, int]:
    """Convert Win32 COLORREF (0x00BBGGRR) to (r, g, b, 255) for SDL."""
    return (colorref & 0xFF, (colorref >> 8) & 0xFF, (colorref >> 16) & 0xFF, 0xFF)


def hex_from_colorref(colorref: int) -> str:
    """Convert Win32 COLORREF (0x00BBGGRR) to Tk '#RRGGBB'."""
    red = colorref & 0xFF
    green = (colorref >> 8) & 0xFF
    blue = (colorref >> 16) & 0xFF
    return f"#{red:02X}{green:02X}{blue:02X}"


def dib_channels(colorref: int) -> tuple[int, int, int, int]:
    """Convert Win32 COLORREF (0x00BBGGRR) to 32bpp BI_RGB DIB order (B, G, R, A)."""
    return ((colorref >> 16) & 0xFF, (colorref >> 8) & 0xFF, colorref & 0xFF, 0xFF)


# Shared overlay colors (Win32 COLORREF 0x00BBGGRR)
WHITE_COLOR: Final[int] = 0x00FFFFFF
LEFT_STICK_COLOR: Final[int] = colorref_from_rgb(0x00FFFF)  # cyan
RIGHT_STICK_COLOR: Final[int] = colorref_from_rgb(0xFF0000)  # red
GUIDE_COLOR: Final[int] = RIGHT_STICK_COLOR

# Shared overlay geometry & strokes
KNOB_RADIUS_DIVISOR: Final[int] = 10
OUTER_STROKE_WIDTH: Final[int] = 4
INNER_STROKE_WIDTH: Final[int] = 2
GUIDE_STROKE_WIDTH: Final[int] = 1
RING_STROKE_WIDTH: Final[int] = 1

# Shared badge typography & padding
BADGE_FACE: Final[str] = "Yu Gothic UI"
BADGE_WEIGHT: Final[int] = 700  # FW_BOLD
BADGE_CHARSET: Final[int] = 1  # DEFAULT_CHARSET
BADGE_QUALITY: Final[int] = 5  # CLEARTYPE_QUALITY
BADGE_FONT_PX: Final[int] = 16
BADGE_MIN_FONT_PX: Final[int] = 12
BADGE_PAD_PX: Final[int] = 4
BADGE_MIN_PAD: Final[int] = 2
BADGE_STROKE_WIDTH: Final[int] = 1
BADGE_FONT_PT: Final[int] = 11


def knob_radius(outer_radius: int) -> int:
    """全サーフェス統一のノブ半径（capture 空間）。"""
    return max(1, int(outer_radius) // KNOB_RADIUS_DIVISOR)


def valid_resize_size(size: tuple[int, int]) -> tuple[int, int] | None:
    """Tk 初期化前の 1x1 以下の退化 Configure を弾く。"""
    width, height = int(size[0]), int(size[1])
    if width <= 1 or height <= 1:
        return None
    return (width, height)


def compute_dest_rect(
    source_size: tuple[int, int], viewport: tuple[int, int]
) -> tuple[int, int, int, int]:
    """アスペクト比維持の転送先矩形 (x, y, w, h) を返す。"""
    vw, vh = int(viewport[0]), int(viewport[1])
    if vw <= 0 or vh <= 0:
        return (0, 0, 0, 0)
    return fit_rect(source_size, (vw, vh))


def margin_rects(
    viewport: tuple[int, int], dest: tuple[int, int, int, int]
) -> list[tuple[int, int, int, int]]:
    """レターボックス／ピラーボックスの余白矩形 (x, y, w, h) を返す。"""
    vw, vh = viewport
    dx, dy, dw, dh = dest
    candidates = (
        (0, 0, vw, dy),
        (0, dy + dh, vw, vh - (dy + dh)),
        (0, dy, dx, dh),
        (dx + dw, dy, vw - (dx + dw), dh),
    )
    return [rect for rect in candidates if rect[2] > 0 and rect[3] > 0]


class FailureOnceLogger:
    """同じ描画失敗を毎フレーム連打せず、キーごとに 1 回だけ warning を出す。"""

    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self._seen: set[str] = set()

    def note(self, key: str, detail: str = "") -> None:
        if key in self._seen:
            return
        self._seen.add(key)
        if detail:
            logger.warning("{}: {} ({})", self._prefix, key, detail)
        else:
            logger.warning("{}: {}", self._prefix, key)

    def reset(self) -> None:
        self._seen.clear()
