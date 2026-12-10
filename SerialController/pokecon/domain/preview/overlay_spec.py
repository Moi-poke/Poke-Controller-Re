"""Shared overlay geometry, stroke, badge, and color conversion specs for all preview surfaces."""

from __future__ import annotations

from typing import Final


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
