"""Windows 用の GDI プレビュー面（子 HWND + 32bpp DIB + BitBlt/StretchBlt）。

Tk には触れず、子窓は ``win32_child`` 経由で作る（PyDLL + DefWindowProcW）。
全 public メソッドは ``RLock`` で直列化されるため ``PreviewPump`` スレッドから
直接描画できる（``cross_thread_render = True``）。
"""

from __future__ import annotations

import ctypes
import functools
import os
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from typing import Concatenate, ParamSpec, TypeVar

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.Camera import CAPTURE_SIZE
from pokecon.domain.preview import win32_child
from pokecon.domain.preview.overlay_spec import (
    BADGE_CHARSET,
    BADGE_FACE,
    BADGE_FONT_PX,
    BADGE_MIN_FONT_PX,
    BADGE_MIN_PAD,
    BADGE_PAD_PX,
    BADGE_QUALITY,
    BADGE_STROKE_WIDTH,
    BADGE_WEIGHT,
    GUIDE_COLOR,
    GUIDE_STROKE_WIDTH,
    INNER_STROKE_WIDTH,
    LEFT_STICK_COLOR,
    OUTER_STROKE_WIDTH,
    RIGHT_STICK_COLOR,
    RING_STROKE_WIDTH,
    WHITE_COLOR,
    FailureOnceLogger,
    compute_dest_rect,
    dib_channels,
    knob_radius,
    margin_rects,
    valid_resize_size,
)
from pokecon.domain.preview_renderer import (
    BadgeState,
    ImgRectState,
    OverlayRectItem,
    OverlayState,
    OverlayTextItem,
    RectState,
    RenderResult,
    SelfTestResult,
    StickState,
)

# GDI 定数（wingdi.h）
_SRCCOPY = 0x00CC0020
_BLACKNESS = 0x00000042
_COLORONCOLOR = 3
_HALFTONE = 4
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_BITSPIXEL = 12
_PS_SOLID = 0
_PS_DASH = 1
_NULL_BRUSH = 5  # stock 1 は LTGRAY_BRUSH なので注意
_BKMODE_TRANSPARENT = 1
_CLR_INVALID = 0xFFFFFFFF
_EXTENT_PAD = 1  # GDI は右・下を除外するため Tk 包含端に合わせる
_SELF_TEST_SENTINEL = 0x0000FF00  # 緑（R/B 対称なので到達性検査専用）
_KNOWN_BIT_DEPTHS = (16, 24, 32)
_WINDOW_CLASS = "PokeConGdiPreview"

_P = ParamSpec("_P")
_R = TypeVar("_R")
_S = TypeVar("_S", bound="GdiSurface")


def _serialized(
    method: Callable[Concatenate[_S, _P], _R],
) -> Callable[Concatenate[_S, _P], _R]:
    """全 public 呼び出しをインスタンスの RLock で直列化する。"""

    @functools.wraps(method)
    def wrapper(self: _S, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def _is_empty_box(box: tuple[int, int, int, int]) -> bool:
    return box[2] <= box[0] or box[3] <= box[1]


class _GdiLib:
    """PyDLL でロードし全 argtypes/restype を設定した Win32 GDI バインディング。"""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("GdiSurface requires Windows")
        self.user32, _ = win32_child.load_win32_user_kernel()
        # PyDLL で GIL の不要な往復を避ける。
        gdi32 = ctypes.PyDLL("gdi32", use_last_error=True)

        self.user32.GetDC.argtypes = [ctypes.c_void_p]
        self.user32.GetDC.restype = ctypes.c_void_p
        self.user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.user32.ReleaseDC.restype = ctypes.c_int

        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.GetStockObject.argtypes = [ctypes.c_int]
        gdi32.GetStockObject.restype = ctypes.c_void_p
        gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdi32.GetDeviceCaps.restype = ctypes.c_int

        gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_BITMAPINFO),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = ctypes.c_void_p

        gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        gdi32.CreatePen.restype = ctypes.c_void_p
        gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
        gdi32.CreateSolidBrush.restype = ctypes.c_void_p

        # CreateFontW は厳密に 14 引数。1 つでも欠けると文字セット等がずれる。
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int,  # nHeight（負=文字高）
            ctypes.c_int,  # nWidth
            ctypes.c_int,  # nEscapement
            ctypes.c_int,  # nOrientation
            ctypes.c_int,  # fnWeight
            wintypes.DWORD,  # fdwItalic
            wintypes.DWORD,  # fdwUnderline
            wintypes.DWORD,  # fdwStrikeOut
            wintypes.DWORD,  # fdwCharSet
            wintypes.DWORD,  # fdwOutputPrecision
            wintypes.DWORD,  # fdwClipPrecision
            wintypes.DWORD,  # fdwQuality
            wintypes.DWORD,  # fdwPitchAndFamily
            wintypes.LPCWSTR,  # lpszFace
        ]
        gdi32.CreateFontW.restype = ctypes.c_void_p

        gdi32.SetStretchBltMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdi32.SetStretchBltMode.restype = ctypes.c_int
        gdi32.SetBrushOrgEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(_POINT),
        ]
        gdi32.SetBrushOrgEx.restype = wintypes.BOOL
        gdi32.BitBlt.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi32.BitBlt.restype = wintypes.BOOL
        gdi32.StretchBlt.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi32.StretchBlt.restype = wintypes.BOOL
        gdi32.PatBlt.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi32.PatBlt.restype = wintypes.BOOL

        gdi32.Ellipse.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        gdi32.Ellipse.restype = wintypes.BOOL
        gdi32.Rectangle.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        gdi32.Rectangle.restype = wintypes.BOOL
        gdi32.SetBkMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        gdi32.SetTextColor.restype = wintypes.DWORD
        gdi32.GetTextExtentPoint32W.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.c_int,
            ctypes.POINTER(_SIZE),
        ]
        gdi32.GetTextExtentPoint32W.restype = wintypes.BOOL
        gdi32.TextOutW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.LPCWSTR,
            ctypes.c_int,
        ]
        gdi32.TextOutW.restype = wintypes.BOOL
        gdi32.GetPixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        gdi32.GetPixel.restype = wintypes.DWORD
        gdi32.GetClipBox.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
        gdi32.GetClipBox.restype = ctypes.c_int

        self.gdi32 = gdi32


class GdiSurface:
    """Win32 子窓＋32bpp DIB section へ描く高効率プレビュー面。"""

    cross_thread_render = True

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._lib = _GdiLib()
        self._failures = FailureOnceLogger("プレビュー面(GDI)")

        self._child = 0
        self._memory_dc = 0
        self._hbitmap = 0
        self._old_bitmap = 0
        self._back: np.ndarray | None = None
        self._base: np.ndarray | None = None
        self._has_frame = False
        self._base_valid = False
        self._viewport = (0, 0)
        self._dest = (0, 0, 0, 0)

        self._hollow_brush = 0  # stock オブジェクトなので DeleteObject しない
        self._outer_pen = 0
        self._guide_pen = 0
        self._ring_pens: dict[int, int] = {}
        self._knob_brushes: dict[int, int] = {}
        self._pens: dict[tuple[int, int, int], int] = {}
        self._badge_brushes: dict[int, int] = {}
        self._fonts: dict[int, int] = {}

        self._self_test = SelfTestResult("not_run", None, (0, 0, 0, 0))
        self.frames_discarded_dimension_mismatch = 0

    @property
    def attached(self) -> bool:
        return self._child != 0 and self._memory_dc != 0

    @_serialized
    def self_test(self) -> SelfTestResult:
        if (
            self._self_test.outcome == "not_run"
            and self.attached
            and not self._has_frame
            and self._viewport[0] > 1
            and self._viewport[1] > 1
        ):
            self._run_self_test()
        return self._self_test

    @_serialized
    def attach(self, parent_hwnd: int, size: tuple[int, int]) -> None:
        width, height = int(size[0]), int(size[1])
        child = win32_child.create_child_window(
            parent_hwnd,
            width,
            height,
            class_name=_WINDOW_CLASS,
            dpi_aware=True,
        )
        if child == 0:
            self._failures.note(
                "create_child_failed", f"error={ctypes.get_last_error()}"
            )
            return
        self._child = child
        if not self._build_back_buffer(CAPTURE_SIZE[0], CAPTURE_SIZE[1]):
            win32_child.destroy_child_window(child)
            self._child = 0
            return
        self._viewport = (width, height)
        self._dest = compute_dest_rect(CAPTURE_SIZE, self._viewport)
        win32_child.resize_child_window(self._child, width, height, show=True)
        self._build_static_objects()
        self._run_self_test()

    @_serialized
    def resize(self, size: tuple[int, int]) -> None:
        valid = valid_resize_size(size)
        if valid is None:
            return
        self._viewport = valid
        self._dest = compute_dest_rect(CAPTURE_SIZE, self._viewport)
        if self._child:
            win32_child.resize_child_window(self._child, valid[0], valid[1], show=True)

    @_serialized
    def client_size(self) -> tuple[int, int]:
        if not self._child:
            return (0, 0)
        return win32_child.child_client_size(self._child)

    @_serialized
    def compose(self, frame: np.ndarray, overlay: OverlayState) -> RenderResult:
        started = time.perf_counter_ns()
        if not self.attached or self._back is None:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if self._dest[2] <= 0 or self._dest[3] <= 0:
            return RenderResult(False, time.perf_counter_ns() - started, "no_room")
        if not frame.flags["C_CONTIGUOUS"]:
            self._failures.note("frame_not_contiguous")
            return RenderResult(
                False, time.perf_counter_ns() - started, "frame_not_contiguous"
            )
        height, width = frame.shape[:2]
        if (width, height) != CAPTURE_SIZE:
            self.frames_discarded_dimension_mismatch += 1
            self._failures.note("dimension_mismatch", f"{width}x{height}")
            return RenderResult(
                False, time.perf_counter_ns() - started, "dimension_mismatch"
            )

        cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA, dst=self._back)
        self._has_frame = True
        self._base_valid = False
        if self._has_overlay(overlay):
            # オーバーレイがあるときだけ base を退避する（無しフレームの 3.7MB copy 回避）。
            self._snapshot_base()
            self._draw_overlay(overlay)
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    @_serialized
    def recompose(self, overlay: OverlayState) -> RenderResult:
        started = time.perf_counter_ns()
        if not self.attached or self._back is None:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if not self._has_frame:
            return RenderResult(False, time.perf_counter_ns() - started, "no_frame")
        if not self._base_valid:
            self._snapshot_base()
        elif self._base is not None:
            np.copyto(self._back, self._base)
        self._draw_overlay(overlay)
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    @_serialized
    def present(self) -> RenderResult:
        started = time.perf_counter_ns()
        if not self.attached:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if not self._has_frame:
            return RenderResult(False, time.perf_counter_ns() - started, "no_frame")
        dx, dy, dw, dh = self._dest
        if dw <= 0 or dh <= 0:
            return RenderResult(False, time.perf_counter_ns() - started, "no_room")
        child_dc = win32_child.as_handle(
            self._lib.user32.GetDC(ctypes.c_void_p(self._child))
        )
        if child_dc == 0:
            self._failures.note("getdc_failed")
            return RenderResult(False, time.perf_counter_ns() - started, "getdc_failed")
        gdi = self._lib.gdi32
        dc_ptr = ctypes.c_void_p(child_dc)
        mem_ptr = ctypes.c_void_p(self._memory_dc)
        try:
            for mx, my, mw, mh in margin_rects(self._viewport, self._dest):
                gdi.PatBlt(dc_ptr, mx, my, mw, mh, _BLACKNESS)
            src_w, src_h = CAPTURE_SIZE
            if dw == src_w and dh == src_h:
                ok = bool(gdi.BitBlt(dc_ptr, dx, dy, dw, dh, mem_ptr, 0, 0, _SRCCOPY))
                detail = "ok" if ok else "bitblt_failed"
            else:
                if dw < src_w or dh < src_h:
                    gdi.SetStretchBltMode(dc_ptr, _HALFTONE)
                    gdi.SetBrushOrgEx(dc_ptr, 0, 0, None)
                else:
                    gdi.SetStretchBltMode(dc_ptr, _COLORONCOLOR)
                ok = bool(
                    gdi.StretchBlt(
                        dc_ptr, dx, dy, dw, dh, mem_ptr, 0, 0, src_w, src_h, _SRCCOPY
                    )
                )
                detail = "ok" if ok else "stretchblt_failed"
            if not ok:
                self._failures.note(detail)
            return RenderResult(ok, time.perf_counter_ns() - started, detail)
        finally:
            self._lib.user32.ReleaseDC(ctypes.c_void_p(self._child), dc_ptr)

    @_serialized
    def release(self) -> None:
        # DIB メモリを参照する numpy view を必ずハンドル破棄より先に落とす。
        self._back = None
        self._base = None
        self._has_frame = False
        self._base_valid = False
        gdi = self._lib.gdi32
        for pen in self._pens.values():
            if pen:
                gdi.DeleteObject(ctypes.c_void_p(pen))
        self._pens.clear()
        for pen in (self._outer_pen, self._guide_pen, *self._ring_pens.values()):
            if pen:
                gdi.DeleteObject(ctypes.c_void_p(pen))
        self._outer_pen = 0
        self._guide_pen = 0
        self._ring_pens.clear()
        for brush in (*self._knob_brushes.values(), *self._badge_brushes.values()):
            if brush:
                gdi.DeleteObject(ctypes.c_void_p(brush))
        self._knob_brushes.clear()
        self._badge_brushes.clear()
        for font in self._fonts.values():
            if font:
                gdi.DeleteObject(ctypes.c_void_p(font))
        self._fonts.clear()
        self._hollow_brush = 0
        if self._memory_dc:
            if self._old_bitmap:
                gdi.SelectObject(
                    ctypes.c_void_p(self._memory_dc), ctypes.c_void_p(self._old_bitmap)
                )
            gdi.DeleteDC(ctypes.c_void_p(self._memory_dc))
            self._memory_dc = 0
        if self._hbitmap:
            gdi.DeleteObject(ctypes.c_void_p(self._hbitmap))
            self._hbitmap = 0
        self._old_bitmap = 0
        if self._child:
            win32_child.destroy_child_window(self._child)
            self._child = 0

    def _build_back_buffer(self, width: int, height: int) -> bool:
        user32 = self._lib.user32
        gdi = self._lib.gdi32
        window_dc = win32_child.as_handle(user32.GetDC(ctypes.c_void_p(self._child)))
        if window_dc == 0:
            self._failures.note("getdc_failed", f"hwnd={self._child}")
            return False
        dc_ptr = ctypes.c_void_p(window_dc)
        try:
            reported = int(gdi.GetDeviceCaps(dc_ptr, _BITSPIXEL))
            if reported not in _KNOWN_BIT_DEPTHS:
                logger.warning("色深度 {}bpp のため 32bpp DIB で作成します", reported)
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = width
            bmi.bmiHeader.biHeight = -height  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            # 16/24bpp DIB だと cv2.cvtColor(..., dst=back) が黙って書き込まないため 32bpp 固定。
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = _BI_RGB
            bits = ctypes.c_void_p()
            hbitmap = win32_child.as_handle(
                gdi.CreateDIBSection(
                    dc_ptr,
                    ctypes.byref(bmi),
                    _DIB_RGB_COLORS,
                    ctypes.byref(bits),
                    None,
                    0,
                )
            )
            if hbitmap == 0 or not bits.value:
                self._failures.note("dib_failed", f"{width}x{height}")
                return False
            memory_dc = win32_child.as_handle(gdi.CreateCompatibleDC(dc_ptr))
            if memory_dc == 0:
                gdi.DeleteObject(ctypes.c_void_p(hbitmap))
                self._failures.note("compat_dc_failed", f"{width}x{height}")
                return False
            old_bitmap = win32_child.as_handle(
                gdi.SelectObject(ctypes.c_void_p(memory_dc), ctypes.c_void_p(hbitmap))
            )
        finally:
            user32.ReleaseDC(ctypes.c_void_p(self._child), dc_ptr)

        self._memory_dc = memory_dc
        self._hbitmap = hbitmap
        self._old_bitmap = old_bitmap
        buf_type = ctypes.c_uint8 * (height * width * 4)
        self._back = np.frombuffer(
            buf_type.from_address(int(bits.value)), dtype=np.uint8
        ).reshape((height, width, 4))
        return True

    def _build_static_objects(self) -> None:
        gdi = self._lib.gdi32
        self._hollow_brush = win32_child.as_handle(gdi.GetStockObject(_NULL_BRUSH))
        self._outer_pen = win32_child.as_handle(
            gdi.CreatePen(_PS_SOLID, OUTER_STROKE_WIDTH, WHITE_COLOR)
        )
        self._guide_pen = win32_child.as_handle(
            gdi.CreatePen(_PS_DASH, GUIDE_STROKE_WIDTH, GUIDE_COLOR)
        )
        for color in (LEFT_STICK_COLOR, RIGHT_STICK_COLOR):
            self._ring_pens[color] = win32_child.as_handle(
                gdi.CreatePen(_PS_SOLID, RING_STROKE_WIDTH, color)
            )
            self._knob_brushes[color] = win32_child.as_handle(
                gdi.CreateSolidBrush(color)
            )

    def _pen(self, style: int, width: int, color: int) -> int:
        key = (style, width, color)
        pen = self._pens.get(key)
        if pen is None:
            pen = win32_child.as_handle(self._lib.gdi32.CreatePen(style, width, color))
            self._pens[key] = pen
        return pen

    def _badge_brush(self, color: int) -> int:
        brush = self._badge_brushes.get(color)
        if brush is None:
            brush = win32_child.as_handle(self._lib.gdi32.CreateSolidBrush(color))
            self._badge_brushes[color] = brush
        return brush

    def _font(self, height_px: int) -> int:
        font = self._fonts.get(height_px)
        if font is None:
            font = win32_child.as_handle(
                self._lib.gdi32.CreateFontW(
                    -int(height_px),
                    0,
                    0,
                    0,
                    BADGE_WEIGHT,
                    0,
                    0,
                    0,
                    BADGE_CHARSET,
                    0,
                    0,
                    BADGE_QUALITY,
                    0,
                    BADGE_FACE,
                )
            )
            self._fonts[height_px] = font
        return font

    def _snapshot_base(self) -> None:
        if self._back is None:
            return
        if self._base is None or self._base.shape != self._back.shape:
            self._base = self._back.copy()
        else:
            np.copyto(self._base, self._back)
        self._base_valid = True

    @staticmethod
    def _has_overlay(overlay: OverlayState) -> bool:
        return (
            overlay.left_stick.active
            or overlay.right_stick.active
            or overlay.guide.visible
            or overlay.img_rect.visible
            or (overlay.badge.visible and bool(overlay.badge.text))
            or bool(overlay.extra_rects)
            or bool(overlay.extra_texts)
        )

    def _select(self, pen: int, brush: int) -> None:
        mem = ctypes.c_void_p(self._memory_dc)
        self._lib.gdi32.SelectObject(mem, ctypes.c_void_p(pen))
        self._lib.gdi32.SelectObject(mem, ctypes.c_void_p(brush))

    def _draw_stick(self, pen: int, knob_brush: int, stick: StickState) -> None:
        mem = ctypes.c_void_p(self._memory_dc)
        self._select(pen, self._hollow_brush)
        self._lib.gdi32.Ellipse(
            mem,
            stick.center_x - stick.radius - _EXTENT_PAD,
            stick.center_y - stick.radius - _EXTENT_PAD,
            stick.center_x + stick.radius + _EXTENT_PAD,
            stick.center_y + stick.radius + _EXTENT_PAD,
        )
        kr = knob_radius(stick.radius)
        self._select(pen, knob_brush)
        self._lib.gdi32.Ellipse(
            mem,
            stick.knob_x - kr - _EXTENT_PAD,
            stick.knob_y - kr - _EXTENT_PAD,
            stick.knob_x + kr + _EXTENT_PAD,
            stick.knob_y + kr + _EXTENT_PAD,
        )

    def _draw_rect(self, pen: int, rect: RectState) -> None:
        self._select(pen, self._hollow_brush)
        self._lib.gdi32.Rectangle(
            ctypes.c_void_p(self._memory_dc),
            rect.x0,
            rect.y0,
            rect.x1 + _EXTENT_PAD,
            rect.y1 + _EXTENT_PAD,
        )

    def _draw_img_rect(self, img_rect: ImgRectState) -> None:
        self._draw_rect(self._outer_pen, img_rect.outer)
        self._draw_rect(
            self._pen(_PS_SOLID, INNER_STROKE_WIDTH, img_rect.color), img_rect.inner
        )

    def _draw_extra_rect(self, item: OverlayRectItem) -> None:
        self._draw_rect(
            self._pen(_PS_SOLID, OUTER_STROKE_WIDTH, item.outer_color), item.outer
        )
        self._draw_rect(
            self._pen(_PS_SOLID, INNER_STROKE_WIDTH, item.color), item.inner
        )

    def _draw_extra_text(self, item: OverlayTextItem) -> None:
        if not item.text:
            return
        mem = ctypes.c_void_p(self._memory_dc)
        gdi = self._lib.gdi32
        font_h = max(8, int(item.fontsize))
        prev_font = gdi.SelectObject(mem, ctypes.c_void_p(self._font(font_h)))
        gdi.SetBkMode(mem, _BKMODE_TRANSPARENT)
        gdi.SetTextColor(mem, item.color)
        for idx, line in enumerate(item.text.splitlines() or [item.text]):
            gdi.TextOutW(
                mem,
                int(item.x),
                int(item.y) + idx * (font_h + 2),
                line,
                len(line),
            )
        gdi.SelectObject(mem, prev_font)

    def _draw_badge(self, badge: BadgeState) -> None:
        dest_w = self._dest[2]
        scale = dest_w / CAPTURE_SIZE[0] if dest_w > 0 else 0.0
        inverse = 1.0 / scale if scale > 0 else 1.0
        font_h = max(BADGE_MIN_FONT_PX, round(BADGE_FONT_PX * inverse))
        pad = max(BADGE_MIN_PAD, round(BADGE_PAD_PX * inverse))
        mem = ctypes.c_void_p(self._memory_dc)
        gdi = self._lib.gdi32

        prev_font = gdi.SelectObject(mem, ctypes.c_void_p(self._font(font_h)))
        size = _SIZE()
        if not gdi.GetTextExtentPoint32W(
            mem, badge.text, len(badge.text), ctypes.byref(size)
        ):
            gdi.SelectObject(mem, prev_font)
            return
        if size.cx <= 0 or size.cy <= 0:
            gdi.SelectObject(mem, prev_font)
            return
        self._select(
            self._pen(_PS_SOLID, BADGE_STROKE_WIDTH, badge.background),
            self._badge_brush(badge.background),
        )
        gdi.Rectangle(mem, pad, pad, pad + 2 * pad + size.cx, pad + 2 * pad + size.cy)
        gdi.SetBkMode(mem, _BKMODE_TRANSPARENT)
        gdi.SetTextColor(mem, badge.foreground)
        gdi.TextOutW(mem, pad * 2, pad * 2, badge.text, len(badge.text))
        gdi.SelectObject(mem, prev_font)

    def _draw_overlay(self, overlay: OverlayState) -> None:
        for stick, color in (
            (overlay.left_stick, LEFT_STICK_COLOR),
            (overlay.right_stick, RIGHT_STICK_COLOR),
        ):
            if stick.active:
                self._draw_stick(
                    self._ring_pens[color], self._knob_brushes[color], stick
                )
        if overlay.guide.visible:
            self._draw_rect(self._guide_pen, overlay.guide)
        if overlay.img_rect.visible:
            self._draw_img_rect(overlay.img_rect)
        for rect_item in overlay.extra_rects:
            self._draw_extra_rect(rect_item)
        for text_item in overlay.extra_texts:
            self._draw_extra_text(text_item)
        if overlay.badge.visible and overlay.badge.text:
            self._draw_badge(overlay.badge)

    def _run_self_test(self) -> None:
        """sentinel を子 DC 経由で読み戻して遮蔽を検知する（1 回のみ）。"""
        if self._back is None or self._memory_dc == 0:
            return
        self._back[0, 0, :] = dib_channels(_SELF_TEST_SENTINEL)
        child_dc = win32_child.as_handle(
            self._lib.user32.GetDC(ctypes.c_void_p(self._child))
        )
        if child_dc == 0:
            return
        dc_ptr = ctypes.c_void_p(child_dc)
        read_x, read_y = self._dest[0], self._dest[1]
        try:
            if not self._lib.gdi32.BitBlt(
                dc_ptr,
                read_x,
                read_y,
                1,
                1,
                ctypes.c_void_p(self._memory_dc),
                0,
                0,
                _SRCCOPY,
            ):
                return
            pixel = int(self._lib.gdi32.GetPixel(dc_ptr, read_x, read_y))
            rect = _RECT()
            self._lib.gdi32.GetClipBox(dc_ptr, ctypes.byref(rect))
            clip_box = (
                int(rect.left),
                int(rect.top),
                int(rect.right),
                int(rect.bottom),
            )
            if pixel == _CLR_INVALID:
                self._self_test = SelfTestResult(
                    "covered", _is_empty_box(clip_box), clip_box
                )
            elif pixel == _SELF_TEST_SENTINEL:
                self._self_test = SelfTestResult("sentinel_matched", False, clip_box)
            else:
                self._self_test = SelfTestResult("wrong_color", False, (0, 0, 0, 0))
        finally:
            self._lib.user32.ReleaseDC(ctypes.c_void_p(self._child), dc_ptr)
        if self._self_test.outcome != "sentinel_matched":
            logger.warning(
                "プレビュー面の自己検査に失敗 outcome={} fully_occluded={} clip_box={}",
                self._self_test.outcome,
                self._self_test.fully_occluded,
                self._self_test.clip_box,
            )
