"""GPU プレビュー面（SDL_Renderer 経由）。tkinter には触れない。

SDL2 の実体は pygame 同梱物（または ``POKECON_SDL2_LIB``）を使う。
Windows では ``direct3d11`` を優先し（D3D9 は子窓に 1 画素も出ない）、
``ARGB8888`` テクスチャへ OpenCV の BGR2BGRA をそのまま転送する。
子窓管理は ``win32_child`` と共有し、``SDL_SetWindowSize`` は foreign HWND で
効かないため ``SetWindowPos`` で直接リサイズする。
"""

from __future__ import annotations

import ctypes
import ctypes.util
import math
import os
import time
from typing import Any, Final

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.Camera import CAPTURE_SIZE
from pokecon.domain.preview import win32_child
from pokecon.domain.preview.overlay_spec import (
    BADGE_FONT_PX,
    BADGE_PAD_PX,
    GUIDE_COLOR,
    INNER_STROKE_WIDTH,
    LEFT_STICK_COLOR,
    OUTER_STROKE_WIDTH,
    RIGHT_STICK_COLOR,
    WHITE_COLOR,
    FailureOnceLogger,
    compute_dest_rect,
    knob_radius,
    rgba_from_colorref,
    valid_resize_size,
)
from pokecon.domain.preview_renderer import (
    BadgeState,
    OverlayState,
    OverlayTextItem,
    RectState,
    RenderResult,
    SelfTestResult,
    StickState,
)

# SDL2 定数
_SDL_INIT_VIDEO = 0x00000020
_SDL_RENDERER_ACCELERATED = 0x00000002
_SDL_TEXTUREACCESS_STREAMING = 1
_SDL_PIXELFORMAT_ARGB8888 = 0x16362004  # リトルエンディアンで B,G,R,A（D3D11 直通）
_SDL_PIXELFORMAT_ABGR8888 = 0x16762004  # PIL RGBA バイト列と一致
_SDL_BLENDMODE_BLEND = 1
_SDL_SCALEMODE_LINEAR = 1

_DRIVER_PREFERENCE: Final[tuple[str, ...]] = (
    "direct3d11",
    "metal",
    "opengl",
    "opengles2",
    "direct3d",
)
_CIRCLE_SEGMENTS = 64
_UNIT_CIRCLE: Final[tuple[tuple[float, float], ...]] = tuple(
    (
        math.cos(2.0 * math.pi * i / _CIRCLE_SEGMENTS),
        math.sin(2.0 * math.pi * i / _CIRCLE_SEGMENTS),
    )
    for i in range(_CIRCLE_SEGMENTS + 1)
)
_DASH_PX = 4
_BADGE_CACHE_SIZE = 4
_TEXT_CACHE_SIZE = 32
_BADGE_FONT_CANDIDATES: Final[tuple[str, ...]] = (
    "C:/Windows/Fonts/YuGothB.ttc",
    "C:/Windows/Fonts/meiryob.ttc",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
)
_SDL_LIB_ENV = "POKECON_SDL2_LIB"


def _sdl_library_candidates() -> list[str]:
    override = os.environ.get(_SDL_LIB_ENV)
    if override:
        return [override]
    found: list[str] = []
    try:
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        import pygame
    except Exception:
        package_dir = ""
    else:
        package_dir = os.path.dirname(os.path.abspath(pygame.__file__))
    if package_dir:
        for base in (
            package_dir,
            os.path.join(os.path.dirname(package_dir), "pygame.libs"),
        ):
            if not os.path.isdir(base):
                continue
            for entry in sorted(os.listdir(base)):
                name = entry.lower()
                if not name.startswith(("sdl2", "libsdl2")):
                    continue
                if name.endswith((".dll", ".dylib")) or ".so" in name:
                    path = os.path.join(base, entry)
                    if path not in found:
                        found.append(path)
    for name in ("SDL2", "SDL2-2.0"):
        resolved = ctypes.util.find_library(name)
        if resolved and resolved not in found:
            found.append(resolved)
    return found


def _load_badge_font(px: int) -> Any:
    from PIL import ImageFont

    for path in _BADGE_FONT_CANDIDATES:
        if not os.path.exists(path):
            continue
        try:
            return ImageFont.truetype(path, px)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px)
    except TypeError:
        return ImageFont.load_default()


class _SDLVertex(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_float),
        ("y", ctypes.c_float),
        ("r", ctypes.c_uint8),
        ("g", ctypes.c_uint8),
        ("b", ctypes.c_uint8),
        ("a", ctypes.c_uint8),
        ("u", ctypes.c_float),
        ("v", ctypes.c_float),
    ]


class _SDLRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("w", ctypes.c_int),
        ("h", ctypes.c_int),
    ]


class _SDLRendererInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("flags", ctypes.c_uint32),
        ("num_texture_formats", ctypes.c_uint32),
        ("texture_formats", ctypes.c_uint32 * 16),
        ("max_texture_width", ctypes.c_int),
        ("max_texture_height", ctypes.c_int),
    ]


class _SdlLib:
    """SDL2 共有ライブラリの ctypes ラッパ。"""

    def __init__(self, library: str | None = None) -> None:
        self._dll = self._load(library)
        self._driver_names: list[str] = []
        self._bind()

    @staticmethod
    def _load(library: str | None) -> Any:
        candidates = [library] if library else _sdl_library_candidates()
        errors: list[str] = []
        loader = ctypes.WinDLL if os.name == "nt" else ctypes.CDLL
        for path in candidates:
            if not path:
                continue
            try:
                return loader(path)
            except OSError as exc:
                errors.append(f"{path}: {exc}")
        raise OSError("SDL2 の共有ライブラリが見つかりません: " + "; ".join(errors))

    def _bind(self) -> None:
        u32, i32, ptr, u8 = (
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint8,
        )
        rgba = [u8, u8, u8, u8]
        signatures: dict[str, tuple[list[Any], Any]] = {
            "SDL_Init": ([u32], i32),
            "SDL_GetError": ([], ctypes.c_char_p),
            "SDL_GetNumRenderDrivers": ([], i32),
            "SDL_GetRenderDriverInfo": ([i32, ctypes.POINTER(_SDLRendererInfo)], i32),
            "SDL_CreateWindowFrom": ([ptr], ptr),
            "SDL_DestroyWindow": ([ptr], None),
            "SDL_CreateRenderer": ([ptr, i32, u32], ptr),
            "SDL_DestroyRenderer": ([ptr], None),
            "SDL_GetRendererInfo": ([ptr, ctypes.POINTER(_SDLRendererInfo)], i32),
            "SDL_GetRendererOutputSize": (
                [ptr, ctypes.POINTER(i32), ctypes.POINTER(i32)],
                i32,
            ),
            "SDL_RenderSetVSync": ([ptr, i32], i32),
            "SDL_CreateTexture": ([ptr, u32, i32, i32, i32], ptr),
            "SDL_DestroyTexture": ([ptr], None),
            "SDL_UpdateTexture": ([ptr, ctypes.POINTER(_SDLRect), ptr, i32], i32),
            "SDL_SetTextureScaleMode": ([ptr, i32], i32),
            "SDL_SetTextureBlendMode": ([ptr, i32], i32),
            "SDL_SetRenderDrawColor": ([ptr, *rgba], i32),
            "SDL_RenderClear": ([ptr], i32),
            "SDL_RenderCopy": (
                [ptr, ptr, ctypes.POINTER(_SDLRect), ctypes.POINTER(_SDLRect)],
                i32,
            ),
            "SDL_RenderFillRect": ([ptr, ctypes.POINTER(_SDLRect)], i32),
            "SDL_RenderDrawLine": ([ptr, i32, i32, i32, i32], i32),
            "SDL_RenderGeometry": (
                [ptr, ptr, ctypes.POINTER(_SDLVertex), i32, ptr, i32],
                i32,
            ),
            "SDL_RenderSetClipRect": ([ptr, ctypes.POINTER(_SDLRect)], i32),
            "SDL_RenderPresent": ([ptr], None),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self._dll, name)
            fn.argtypes = args
            fn.restype = result

    def last_error(self) -> str:
        msg = self._dll.SDL_GetError()
        return msg.decode("utf-8", "replace") if msg else ""

    def init_video(self) -> bool:
        if self._dll.SDL_Init(_SDL_INIT_VIDEO) != 0:
            logger.warning("SDL の映像初期化に失敗: {}", self.last_error())
            return False
        count = int(self._dll.SDL_GetNumRenderDrivers())
        self._driver_names = []
        for idx in range(count):
            info = _SDLRendererInfo()
            if self._dll.SDL_GetRenderDriverInfo(idx, ctypes.byref(info)) == 0:
                self._driver_names.append(
                    info.name.decode("utf-8", "replace") if info.name else ""
                )
        return True

    def create_renderer(self, window: int) -> int:
        for name in _DRIVER_PREFERENCE:
            if name not in self._driver_names:
                continue
            idx = self._driver_names.index(name)
            renderer = win32_child.as_handle(
                self._dll.SDL_CreateRenderer(
                    ctypes.c_void_p(window), idx, _SDL_RENDERER_ACCELERATED
                )
            )
            if renderer:
                return renderer
            logger.warning("SDL の描画器 {} を作れない: {}", name, self.last_error())
        return win32_child.as_handle(
            self._dll.SDL_CreateRenderer(
                ctypes.c_void_p(window), -1, _SDL_RENDERER_ACCELERATED
            )
        )

    def renderer_name(self, renderer: int) -> str:
        info = _SDLRendererInfo()
        if (
            self._dll.SDL_GetRendererInfo(ctypes.c_void_p(renderer), ctypes.byref(info))
            != 0
        ):
            return ""
        return info.name.decode("utf-8", "replace") if info.name else ""

    def output_size(self, renderer: int) -> tuple[int, int]:
        w, h = ctypes.c_int(0), ctypes.c_int(0)
        if (
            self._dll.SDL_GetRendererOutputSize(
                ctypes.c_void_p(renderer), ctypes.byref(w), ctypes.byref(h)
            )
            != 0
        ):
            return (0, 0)
        return (int(w.value), int(h.value))

    def create_streaming_texture(
        self, renderer: int, fmt: int, size: tuple[int, int]
    ) -> int:
        return win32_child.as_handle(
            self._dll.SDL_CreateTexture(
                ctypes.c_void_p(renderer),
                fmt,
                _SDL_TEXTUREACCESS_STREAMING,
                int(size[0]),
                int(size[1]),
            )
        )

    def fill_triangles(
        self,
        renderer: int,
        vertices: list[tuple[float, float]],
        rgba: tuple[int, int, int, int],
    ) -> None:
        if not vertices:
            return
        r, g, b, a = rgba
        array = (_SDLVertex * len(vertices))()
        for i, (x, y) in enumerate(vertices):
            v = array[i]
            v.x, v.y, v.r, v.g, v.b, v.a = x, y, r, g, b, a
        self._dll.SDL_RenderGeometry(
            ctypes.c_void_p(renderer), None, array, len(vertices), None, 0
        )


class SdlSurface:
    """SDL2 GPU プレビュー面（Tk メインスレッド専用）。"""

    cross_thread_render = False

    def __init__(self, library: str | None = None) -> None:
        self._lib = _SdlLib(library)
        self._failures = FailureOnceLogger("プレビュー面(SDL)")

        self._child_hwnd = 0
        self._window = 0
        self._renderer = 0
        self._renderer_name = ""
        self._texture = 0
        self._texture_size = (0, 0)
        self._bgra: np.ndarray | None = None
        self._viewport = (0, 0)
        self._dest = (0, 0, 0, 0)
        self._frame_size = CAPTURE_SIZE
        self._has_frame = False
        self._overlay = OverlayState()
        self._badge_cache: dict[tuple[str, int, int], tuple[int, int, int]] = {}
        self._text_cache: dict[tuple[str, int, int], tuple[int, int, int]] = {}
        self._self_test = SelfTestResult("not_run", None, (0, 0, 0, 0))

    @property
    def attached(self) -> bool:
        return self._window != 0 and self._renderer != 0

    @property
    def renderer_name(self) -> str:
        return self._renderer_name

    def self_test(self) -> SelfTestResult:
        return self._self_test

    def attach(self, parent_hwnd: int, size: tuple[int, int]) -> None:
        if not self._lib.init_video():
            self._failures.note("sdl_init_failed")
            return
        width, height = max(1, int(size[0])), max(1, int(size[1]))
        if os.name == "nt":
            child = win32_child.create_child_window(
                parent_hwnd, width, height, class_name="STATIC"
            )
            if not child:
                self._failures.note("create_child_failed")
                return
            self._child_hwnd = child
            target = child
        else:
            target = int(parent_hwnd)
        window = win32_child.as_handle(
            self._lib._dll.SDL_CreateWindowFrom(ctypes.c_void_p(target))
        )
        if not window:
            self._failures.note("create_window_failed", self._lib.last_error())
            if self._child_hwnd:
                win32_child.destroy_child_window(self._child_hwnd)
                self._child_hwnd = 0
            return
        renderer = self._lib.create_renderer(window)
        if not renderer:
            self._failures.note("create_renderer_failed", self._lib.last_error())
            self._lib._dll.SDL_DestroyWindow(ctypes.c_void_p(window))
            if self._child_hwnd:
                win32_child.destroy_child_window(self._child_hwnd)
                self._child_hwnd = 0
            return
        # 提示間隔は Tk tick が握るため vsync を切る（1 フレーム遅延回避）。
        self._lib._dll.SDL_RenderSetVSync(ctypes.c_void_p(renderer), 0)
        self._window = window
        self._renderer = renderer
        self._renderer_name = self._lib.renderer_name(renderer)
        self._viewport = (width, height)
        self._dest = compute_dest_rect(self._frame_size, self._viewport)
        self._self_test = SelfTestResult(
            "sentinel_matched", False, (0, 0, width, height)
        )

    def resize(self, size: tuple[int, int]) -> None:
        valid = valid_resize_size(size)
        if valid is None:
            return
        self._viewport = valid
        self._dest = compute_dest_rect(self._frame_size, self._viewport)
        if self._child_hwnd:
            win32_child.resize_child_window(self._child_hwnd, valid[0], valid[1])

    def client_size(self) -> tuple[int, int]:
        if not self._renderer:
            return (0, 0)
        return self._lib.output_size(self._renderer)

    def compose(self, frame: np.ndarray, overlay: OverlayState) -> RenderResult:
        started = time.perf_counter_ns()
        if not self.attached:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if frame.ndim != 3 or frame.shape[2] != 3:
            self._failures.note("frame_format")
            return RenderResult(False, time.perf_counter_ns() - started, "frame_format")
        if not frame.flags["C_CONTIGUOUS"]:
            self._failures.note("frame_not_contiguous")
            return RenderResult(
                False, time.perf_counter_ns() - started, "frame_not_contiguous"
            )
        height, width = frame.shape[:2]
        if not self._ensure_texture((width, height)) or self._bgra is None:
            return RenderResult(
                False, time.perf_counter_ns() - started, "texture_failed"
            )
        cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA, dst=self._bgra)
        ok = (
            self._lib._dll.SDL_UpdateTexture(
                ctypes.c_void_p(self._texture),
                None,
                ctypes.c_void_p(self._bgra.ctypes.data),
                width * 4,
            )
            == 0
        )
        if not ok:
            self._failures.note("upload_failed", self._lib.last_error())
            return RenderResult(
                False, time.perf_counter_ns() - started, "upload_failed"
            )
        if (width, height) != self._frame_size:
            self._frame_size = (width, height)
            self._dest = compute_dest_rect(self._frame_size, self._viewport)
        self._has_frame = True
        self._overlay = overlay
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    def recompose(self, overlay: OverlayState) -> RenderResult:
        started = time.perf_counter_ns()
        if not self.attached:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if not self._has_frame:
            return RenderResult(False, time.perf_counter_ns() - started, "no_frame")
        self._overlay = overlay
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    def present(self) -> RenderResult:
        started = time.perf_counter_ns()
        if not self.attached:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if not self._has_frame or not self._texture:
            return RenderResult(False, time.perf_counter_ns() - started, "no_frame")
        dx, dy, dw, dh = self._dest
        if dw <= 0 or dh <= 0:
            return RenderResult(False, time.perf_counter_ns() - started, "no_room")
        dll = self._lib._dll
        rptr = ctypes.c_void_p(self._renderer)
        if (
            dll.SDL_SetRenderDrawColor(rptr, 0, 0, 0, 255) != 0
            or dll.SDL_RenderClear(rptr) != 0
        ):
            self._failures.note("clear_failed", self._lib.last_error())
            return RenderResult(False, time.perf_counter_ns() - started, "clear_failed")
        dest_rect = _SDLRect(dx, dy, dw, dh)
        if (
            dll.SDL_RenderCopy(
                rptr, ctypes.c_void_p(self._texture), None, ctypes.byref(dest_rect)
            )
            != 0
        ):
            self._failures.note("draw_failed", self._lib.last_error())
            return RenderResult(False, time.perf_counter_ns() - started, "draw_failed")
        self._draw_overlay(self._overlay)
        dll.SDL_RenderPresent(rptr)
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    def release(self) -> None:
        dll = self._lib._dll
        for tex, _, _ in self._badge_cache.values():
            if tex:
                dll.SDL_DestroyTexture(ctypes.c_void_p(tex))
        self._badge_cache.clear()
        for tex, _, _ in self._text_cache.values():
            if tex:
                dll.SDL_DestroyTexture(ctypes.c_void_p(tex))
        self._text_cache.clear()
        if self._texture:
            dll.SDL_DestroyTexture(ctypes.c_void_p(self._texture))
            self._texture = 0
        self._texture_size = (0, 0)
        self._bgra = None
        self._has_frame = False
        if self._renderer:
            dll.SDL_DestroyRenderer(ctypes.c_void_p(self._renderer))
            self._renderer = 0
        if self._window:
            dll.SDL_DestroyWindow(ctypes.c_void_p(self._window))
            self._window = 0
        if self._child_hwnd:
            win32_child.destroy_child_window(self._child_hwnd)
            self._child_hwnd = 0

    def _ensure_texture(self, size: tuple[int, int]) -> bool:
        if self._texture and self._texture_size == size:
            return True
        if self._texture:
            self._lib._dll.SDL_DestroyTexture(ctypes.c_void_p(self._texture))
            self._texture = 0
        tex = self._lib.create_streaming_texture(
            self._renderer, _SDL_PIXELFORMAT_ARGB8888, size
        )
        if not tex:
            self._failures.note("texture_failed", self._lib.last_error())
            return False
        self._lib._dll.SDL_SetTextureScaleMode(
            ctypes.c_void_p(tex), _SDL_SCALEMODE_LINEAR
        )
        self._texture = tex
        self._texture_size = size
        self._bgra = np.empty((size[1], size[0], 4), dtype=np.uint8)
        return True

    def _to_display(self, x: float, y: float) -> tuple[float, float]:
        dx, dy, dw, dh = self._dest
        fw, fh = self._frame_size
        if fw <= 0 or fh <= 0:
            return (float(dx), float(dy))
        return (dx + x * dw / fw, dy + y * dh / fh)

    def _draw_overlay(self, overlay: OverlayState) -> None:
        rptr = ctypes.c_void_p(self._renderer)
        dx, dy, dw, dh = self._dest
        clip = _SDLRect(dx, dy, dw, dh)
        self._lib._dll.SDL_RenderSetClipRect(rptr, ctypes.byref(clip))
        try:
            for stick, color in (
                (overlay.left_stick, LEFT_STICK_COLOR),
                (overlay.right_stick, RIGHT_STICK_COLOR),
            ):
                if stick.active:
                    self._draw_stick(stick, rgba_from_colorref(color))
            if overlay.guide.visible:
                self._draw_rect(
                    overlay.guide, rgba_from_colorref(GUIDE_COLOR), dashed=True
                )
            if overlay.img_rect.visible:
                self._draw_thick_rect(
                    overlay.img_rect.outer,
                    rgba_from_colorref(WHITE_COLOR),
                    OUTER_STROKE_WIDTH,
                )
                self._draw_thick_rect(
                    overlay.img_rect.inner,
                    rgba_from_colorref(overlay.img_rect.color),
                    INNER_STROKE_WIDTH,
                )
            for rect_item in overlay.extra_rects:
                self._draw_thick_rect(
                    rect_item.outer,
                    rgba_from_colorref(rect_item.outer_color),
                    OUTER_STROKE_WIDTH,
                )
                self._draw_thick_rect(
                    rect_item.inner,
                    rgba_from_colorref(rect_item.color),
                    INNER_STROKE_WIDTH,
                )
            for text_item in overlay.extra_texts:
                if text_item.text:
                    self._draw_extra_text(text_item)
            if overlay.badge.visible and overlay.badge.text:
                self._draw_badge(overlay.badge)
        finally:
            self._lib._dll.SDL_RenderSetClipRect(rptr, None)

    def _draw_stick(self, stick: StickState, rgba: tuple[int, int, int, int]) -> None:
        fw = self._frame_size[0]
        scale = self._dest[2] / fw if fw > 0 else 1.0
        cx, cy = self._to_display(stick.center_x, stick.center_y)
        r = stick.radius * scale
        self._lib._dll.SDL_SetRenderDrawColor(ctypes.c_void_p(self._renderer), *rgba)
        for i in range(_CIRCLE_SEGMENTS):
            x0, y0 = _UNIT_CIRCLE[i]
            x1, y1 = _UNIT_CIRCLE[i + 1]
            self._lib._dll.SDL_RenderDrawLine(
                ctypes.c_void_p(self._renderer),
                int(round(cx + x0 * r)),
                int(round(cy + y0 * r)),
                int(round(cx + x1 * r)),
                int(round(cy + y1 * r)),
            )
        kx, ky = self._to_display(stick.knob_x, stick.knob_y)
        kr = max(1.0, knob_radius(stick.radius) * scale)
        tris: list[tuple[float, float]] = []
        for i in range(_CIRCLE_SEGMENTS):
            x0, y0 = _UNIT_CIRCLE[i]
            x1, y1 = _UNIT_CIRCLE[i + 1]
            tris.extend(
                (
                    (kx, ky),
                    (kx + x0 * kr, cy_pt := ky + y0 * kr),
                    (kx + x1 * kr, ky + y1 * kr),
                )
            )
            _ = cy_pt
        self._lib.fill_triangles(self._renderer, tris, rgba)

    def _draw_rect(
        self, rect: RectState, rgba: tuple[int, int, int, int], *, dashed: bool = False
    ) -> None:
        x0, y0 = self._to_display(rect.x0, rect.y0)
        x1, y1 = self._to_display(rect.x1, rect.y1)
        rptr = ctypes.c_void_p(self._renderer)
        self._lib._dll.SDL_SetRenderDrawColor(rptr, *rgba)
        edges = ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0))
        if not dashed:
            for ex0, ey0, ex1, ey1 in edges:
                self._lib._dll.SDL_RenderDrawLine(
                    rptr,
                    int(round(ex0)),
                    int(round(ey0)),
                    int(round(ex1)),
                    int(round(ey1)),
                )
            return
        for ex0, ey0, ex1, ey1 in edges:
            length = math.hypot(ex1 - ex0, ey1 - ey0)
            if length < 1e-6:
                continue
            step = _DASH_PX * 2
            pos = 0.0
            while pos < length:
                end = min(pos + _DASH_PX, length)
                t0, t1 = pos / length, end / length
                self._lib._dll.SDL_RenderDrawLine(
                    rptr,
                    int(round(ex0 + (ex1 - ex0) * t0)),
                    int(round(ey0 + (ey1 - ey0) * t0)),
                    int(round(ex0 + (ex1 - ex0) * t1)),
                    int(round(ey0 + (ey1 - ey0) * t1)),
                )
                pos += step

    def _draw_thick_rect(
        self, rect: RectState, rgba: tuple[int, int, int, int], width: int
    ) -> None:
        x0, y0 = self._to_display(rect.x0, rect.y0)
        x1, y1 = self._to_display(rect.x1, rect.y1)
        left, top = int(round(min(x0, x1))), int(round(min(y0, y1)))
        right, bottom = int(round(max(x0, x1))), int(round(max(y0, y1)))
        w = max(1, int(width))
        rptr = ctypes.c_void_p(self._renderer)
        self._lib._dll.SDL_SetRenderDrawColor(rptr, *rgba)
        for bx, by, bw, bh in (
            (left, top, right - left + w, w),
            (left, bottom, right - left + w, w),
            (left, top, w, bottom - top + w),
            (right, top, w, bottom - top + w),
        ):
            if bw > 0 and bh > 0:
                box = _SDLRect(bx, by, bw, bh)
                self._lib._dll.SDL_RenderFillRect(rptr, ctypes.byref(box))

    def _draw_badge(self, badge: BadgeState) -> None:
        key = (badge.text, badge.background, badge.foreground)
        cached = self._badge_cache.get(key)
        if cached is None:
            cached = self._build_badge_texture(badge)
            if cached is None:
                return
            if len(self._badge_cache) >= _BADGE_CACHE_SIZE:
                old_key = next(iter(self._badge_cache))
                old_tex, _, _ = self._badge_cache.pop(old_key)
                self._lib._dll.SDL_DestroyTexture(ctypes.c_void_p(old_tex))
            self._badge_cache[key] = cached
        tex, tw, th = cached
        dest = _SDLRect(
            self._dest[0] + BADGE_PAD_PX, self._dest[1] + BADGE_PAD_PX, tw, th
        )
        self._lib._dll.SDL_RenderCopy(
            ctypes.c_void_p(self._renderer),
            ctypes.c_void_p(tex),
            None,
            ctypes.byref(dest),
        )

    def _build_badge_texture(self, badge: BadgeState) -> tuple[int, int, int] | None:
        from PIL import Image, ImageDraw

        font = _load_badge_font(BADGE_FONT_PX)
        probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        bbox = probe.textbbox((0, 0), badge.text, font=font)
        tw = max(1, int(bbox[2] - bbox[0]) + BADGE_PAD_PX * 2)
        th = max(1, int(bbox[3] - bbox[1]) + BADGE_PAD_PX * 2)
        img = Image.new("RGBA", (tw, th), rgba_from_colorref(badge.background))
        draw = ImageDraw.Draw(img)
        draw.text(
            (BADGE_PAD_PX - bbox[0], BADGE_PAD_PX - bbox[1]),
            badge.text,
            font=font,
            fill=rgba_from_colorref(badge.foreground),
        )
        arr = np.ascontiguousarray(np.asarray(img, dtype=np.uint8))
        tex = self._lib.create_streaming_texture(
            self._renderer, _SDL_PIXELFORMAT_ABGR8888, (tw, th)
        )
        if not tex:
            return None
        dll = self._lib._dll
        dll.SDL_SetTextureBlendMode(ctypes.c_void_p(tex), _SDL_BLENDMODE_BLEND)
        if (
            dll.SDL_UpdateTexture(
                ctypes.c_void_p(tex), None, ctypes.c_void_p(arr.ctypes.data), tw * 4
            )
            != 0
        ):
            dll.SDL_DestroyTexture(ctypes.c_void_p(tex))
            return None
        return (tex, tw, th)

    def _draw_extra_text(self, item: OverlayTextItem) -> None:
        fw = self._frame_size[0]
        scale = self._dest[2] / fw if fw > 0 else 1.0
        px_size = max(8, int(round(max(8, int(item.fontsize)) * scale)))
        key = (item.text, px_size, item.color)
        cached = self._text_cache.get(key)
        if cached is None:
            cached = self._build_text_texture(item.text, px_size, item.color)
            if cached is None:
                return
            if len(self._text_cache) >= _TEXT_CACHE_SIZE:
                old_key = next(iter(self._text_cache))
                old_tex, _, _ = self._text_cache.pop(old_key)
                self._lib._dll.SDL_DestroyTexture(ctypes.c_void_p(old_tex))
            self._text_cache[key] = cached
        tex, tw, th = cached
        tx, ty = self._to_display(item.x, item.y)
        dest = _SDLRect(int(round(tx)), int(round(ty)), tw, th)
        self._lib._dll.SDL_RenderCopy(
            ctypes.c_void_p(self._renderer),
            ctypes.c_void_p(tex),
            None,
            ctypes.byref(dest),
        )

    def _build_text_texture(
        self, text: str, px_size: int, colorref: int
    ) -> tuple[int, int, int] | None:
        from PIL import Image, ImageDraw

        font = _load_badge_font(px_size)
        probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        bbox = probe.multiline_textbbox((0, 0), text, font=font)
        tw = max(1, int(bbox[2] - bbox[0]) + 4)
        th = max(1, int(bbox[3] - bbox[1]) + 4)
        img = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.multiline_text(
            (2 - bbox[0], 2 - bbox[1]),
            text,
            font=font,
            fill=rgba_from_colorref(colorref),
        )
        arr = np.ascontiguousarray(np.asarray(img, dtype=np.uint8))
        tex = self._lib.create_streaming_texture(
            self._renderer, _SDL_PIXELFORMAT_ABGR8888, (tw, th)
        )
        if not tex:
            return None
        dll = self._lib._dll
        dll.SDL_SetTextureBlendMode(ctypes.c_void_p(tex), _SDL_BLENDMODE_BLEND)
        if (
            dll.SDL_UpdateTexture(
                ctypes.c_void_p(tex), None, ctypes.c_void_p(arr.ctypes.data), tw * 4
            )
            != 0
        ):
            dll.SDL_DestroyTexture(ctypes.c_void_p(tex))
            return None
        return (tex, tw, th)
