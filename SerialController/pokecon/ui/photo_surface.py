"""非 Windows / フォールバック用のプレビュー面（Canvas + PhotoImage）。

Tk ウィジェットに触れるため ``ui/`` に置く（``cross_thread_render = False``）。
オーバーレイの色・寸法・余白計算は ``overlay_spec`` をそのまま共有する。
"""

from __future__ import annotations

import time
import tkinter as tk
from collections.abc import Callable
from typing import Any, Final

import cv2
import numpy as np
from PIL import Image, ImageTk
from pokecon.domain.Camera import CAPTURE_SIZE
from pokecon.domain.preview.overlay_spec import (
    BADGE_FACE,
    BADGE_FONT_PT,
    BADGE_PAD_PX,
    GUIDE_COLOR,
    GUIDE_STROKE_WIDTH,
    INNER_STROKE_WIDTH,
    KNOB_RADIUS_DIVISOR,
    LEFT_STICK_COLOR,
    OUTER_STROKE_WIDTH,
    RIGHT_STICK_COLOR,
    RING_STROKE_WIDTH,
    WHITE_COLOR,
    FailureOnceLogger,
    compute_dest_rect,
    hex_from_colorref,
    valid_resize_size,
)
from pokecon.domain.preview_renderer import (
    BadgeState,
    OverlayState,
    RenderResult,
    SelfTestResult,
    StickState,
)

CANVAS_BACKGROUND = "black"
_BADGE_FONT: Final[tuple[str, int, str]] = (BADGE_FACE, BADGE_FONT_PT, "bold")
_FORWARDABLE_KINDS: Final[tuple[str, ...]] = (
    "Button",
    "ButtonRelease",
    "Motion",
    "MouseWheel",
    "Key",
    "KeyRelease",
)


def _is_forwardable(sequence: str) -> bool:
    """仮想イベント（``<<...>>``）を除き、完全一致トークンのみ転送を許可する。"""
    if sequence.startswith("<<"):
        return False
    tokens = sequence.strip("<>").split("-")
    return any(token in _FORWARDABLE_KINDS for token in tokens)


class PhotoImageSurface:
    """Canvas 上に PhotoImage と図形アイテムを描くフォールバック面。"""

    cross_thread_render = False

    def __init__(self, host: Any) -> None:
        self._host = host
        self._canvas: Any = None
        self._image_id: Any = None
        self._size = (0, 0)
        self._dest = (0, 0, 0, 0)
        self._photo: Any = None
        self._overlay = OverlayState()
        self._pending_frame = False
        self._rebuilding = False
        self._failures = FailureOnceLogger("プレビュー面(Photo)")
        self._forwarded: set[str] = set()

    @property
    def attached(self) -> bool:
        return self._canvas is not None

    def attach(self, parent_hwnd: int, size: tuple[int, int]) -> None:
        _ = parent_hwnd
        self.release()
        try:
            # Canvas の要求サイズ変動が host へ逆流しないよう伝播を切る。
            self._host.pack_propagate(False)
            cursor = ""
            try:
                cursor = str(self._host.cget("cursor"))
            except Exception:
                cursor = ""
            canvas = tk.Canvas(
                self._host,
                background=CANVAS_BACKGROUND,
                highlightthickness=0,
                borderwidth=0,
                cursor=cursor,
            )
        except Exception as error:
            self._failures.note("stage=attach canvas_create_failed", str(error))
            print("プレビュー用 Canvas を作れません。映像は表示されません。")
            return
        canvas.pack(fill=tk.BOTH, expand=True)
        self._canvas = canvas
        self._image_id = canvas.create_image(0, 0, anchor=tk.NW)
        canvas.bind("<Destroy>", self._on_canvas_destroy, add="+")
        self.sync_host_binds()
        self._size = (0, 0)
        self._pending_frame = False
        self.resize(size)

    def _on_canvas_destroy(self, event: Any) -> None:
        _ = event
        self._canvas = None
        self._image_id = None
        self._size = (0, 0)
        self._pending_frame = False
        self._forwarded.clear()

    def sync_host_binds(self) -> None:
        """host のポインタ／キー束縛を Canvas へ冪等に同期する。"""
        if self._canvas is None:
            return
        wanted = {seq for seq in self._host.bind() if _is_forwardable(seq)}
        for seq in sorted(wanted - self._forwarded):
            self._canvas.bind(seq, self._reemitter(seq), add="+")
            self._forwarded.add(seq)
        for seq in sorted(self._forwarded - wanted):
            self._canvas.unbind(seq)
            self._forwarded.discard(seq)

    def _reemitter(self, sequence: str) -> Callable[[Any], None]:
        def _reemit(event: Any) -> None:
            kwargs: dict[str, Any] = {"x": event.x, "y": event.y, "when": "now"}
            if "MouseWheel" in sequence:
                kwargs["delta"] = event.delta
            if "Key" in sequence:
                kwargs["keysym"] = event.keysym
            self._host.event_generate(sequence, **kwargs)

        return _reemit

    def resize(self, size: tuple[int, int]) -> None:
        if self._canvas is None or self._rebuilding:
            return
        valid = valid_resize_size(size)
        if valid is None or valid == self._size:
            return
        self._rebuilding = True
        try:
            self._canvas.config(width=valid[0], height=valid[1])
            self._size = valid
            self._dest = compute_dest_rect(CAPTURE_SIZE, valid)
        finally:
            self._rebuilding = False

    def client_size(self) -> tuple[int, int]:
        canvas = self._canvas
        if canvas is None:
            return (0, 0)
        try:
            return (int(canvas.winfo_width()), int(canvas.winfo_height()))
        except Exception:
            return self._size

    def self_test(self) -> SelfTestResult:
        canvas = self._canvas
        if canvas is None:
            return SelfTestResult("not_run", None, (0, 0, 0, 0))
        width, height = self.client_size()
        if not bool(canvas.winfo_ismapped()) or not bool(canvas.winfo_viewable()):
            return SelfTestResult("not_mapped", True, (0, 0, 0, 0))
        if width <= 1 or height <= 1:
            return SelfTestResult("empty_box", True, (0, 0, width, height))
        return SelfTestResult("visible", False, (0, 0, width, height))

    def compose(self, frame: np.ndarray, overlay: OverlayState) -> RenderResult:
        started = time.perf_counter_ns()
        if self._canvas is None:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        dx, dy, dw, dh = self._dest
        if dw <= 0 or dh <= 0:
            return RenderResult(False, time.perf_counter_ns() - started, "no_room")
        if not frame.flags["C_CONTIGUOUS"]:
            self._failures.note("frame_not_contiguous")
            return RenderResult(
                False, time.perf_counter_ns() - started, "frame_not_contiguous"
            )
        height, width = frame.shape[:2]
        if (width, height) != CAPTURE_SIZE:
            self._failures.note("dimension_mismatch", f"{width}x{height}")
            return RenderResult(
                False, time.perf_counter_ns() - started, "dimension_mismatch"
            )
        if (dw, dh) != CAPTURE_SIZE:
            interp = cv2.INTER_AREA if (dw < width or dh < height) else cv2.INTER_LINEAR
            resized = cv2.resize(frame, (dw, dh), interpolation=interp)
        else:
            resized = frame
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        self._photo = ImageTk.PhotoImage(image=Image.fromarray(rgb))
        self._overlay = overlay
        self._pending_frame = True
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    def recompose(self, overlay: OverlayState) -> RenderResult:
        started = time.perf_counter_ns()
        canvas = self._canvas
        if canvas is None:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if self._photo is None:
            return RenderResult(False, time.perf_counter_ns() - started, "no_frame")
        self._overlay = overlay
        canvas.delete("overlay")
        self._draw_overlay(canvas, overlay)
        self._pending_frame = True
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    def present(self) -> RenderResult:
        started = time.perf_counter_ns()
        canvas = self._canvas
        if canvas is None:
            return RenderResult(False, time.perf_counter_ns() - started, "no_hwnd")
        if not self._pending_frame or self._photo is None:
            return RenderResult(False, time.perf_counter_ns() - started, "no_frame")
        dx, dy, _, _ = self._dest
        if self._image_id is not None:
            canvas.coords(self._image_id, dx, dy)
            canvas.itemconfig(self._image_id, image=self._photo)
        canvas.delete("overlay")
        self._draw_overlay(canvas, self._overlay)
        self._pending_frame = False
        return RenderResult(True, time.perf_counter_ns() - started, "ok")

    def release(self) -> None:
        if self._canvas is not None:
            for seq in sorted(self._forwarded):
                try:
                    self._canvas.unbind(seq)
                except Exception:
                    pass
            self._forwarded.clear()
            try:
                self._canvas.destroy()
            except Exception:
                pass
            self._canvas = None
        self._image_id = None
        self._size = (0, 0)
        self._photo = None
        self._pending_frame = False

    def _to_display(self, x: int, y: int) -> tuple[int, int]:
        dx, dy, dw, dh = self._dest
        cw, ch = CAPTURE_SIZE
        return (dx + round(x * dw / cw), dy + round(y * dh / ch))

    def _draw_stick(self, canvas: Any, stick: StickState, colorref: int) -> None:
        color = hex_from_colorref(colorref)
        _, _, dw, _ = self._dest
        scale = dw / CAPTURE_SIZE[0]
        cx, cy = self._to_display(stick.center_x, stick.center_y)
        r = round(stick.radius * scale)
        canvas.create_oval(
            cx - r,
            cy - r,
            cx + r,
            cy + r,
            outline=color,
            width=RING_STROKE_WIDTH,
            tags="overlay",
        )
        kx, ky = self._to_display(stick.knob_x, stick.knob_y)
        kr = max(1, r // KNOB_RADIUS_DIVISOR)
        canvas.create_oval(
            kx - kr,
            ky - kr,
            kx + kr,
            ky + kr,
            outline=color,
            fill=color,
            tags="overlay",
        )

    def _draw_overlay(self, canvas: Any, overlay: OverlayState) -> None:
        for stick, colorref in (
            (overlay.left_stick, LEFT_STICK_COLOR),
            (overlay.right_stick, RIGHT_STICK_COLOR),
        ):
            if stick.active:
                self._draw_stick(canvas, stick, colorref)
        if overlay.guide.visible:
            x0, y0 = self._to_display(overlay.guide.x0, overlay.guide.y0)
            x1, y1 = self._to_display(overlay.guide.x1, overlay.guide.y1)
            canvas.create_rectangle(
                x0,
                y0,
                x1,
                y1,
                outline=hex_from_colorref(GUIDE_COLOR),
                width=GUIDE_STROKE_WIDTH,
                dash=(4, 4),
                tags="overlay",
            )
        if overlay.img_rect.visible:
            ox0, oy0 = self._to_display(
                overlay.img_rect.outer.x0, overlay.img_rect.outer.y0
            )
            ox1, oy1 = self._to_display(
                overlay.img_rect.outer.x1, overlay.img_rect.outer.y1
            )
            canvas.create_rectangle(
                ox0,
                oy0,
                ox1,
                oy1,
                outline=hex_from_colorref(WHITE_COLOR),
                width=OUTER_STROKE_WIDTH,
                tags="overlay",
            )
            ix0, iy0 = self._to_display(
                overlay.img_rect.inner.x0, overlay.img_rect.inner.y0
            )
            ix1, iy1 = self._to_display(
                overlay.img_rect.inner.x1, overlay.img_rect.inner.y1
            )
            canvas.create_rectangle(
                ix0,
                iy0,
                ix1,
                iy1,
                outline=hex_from_colorref(overlay.img_rect.color),
                width=INNER_STROKE_WIDTH,
                tags="overlay",
            )
        for rect_item in overlay.extra_rects:
            ox0, oy0 = self._to_display(rect_item.outer.x0, rect_item.outer.y0)
            ox1, oy1 = self._to_display(rect_item.outer.x1, rect_item.outer.y1)
            canvas.create_rectangle(
                ox0,
                oy0,
                ox1,
                oy1,
                outline=hex_from_colorref(rect_item.outer_color),
                width=OUTER_STROKE_WIDTH,
                tags="overlay",
            )
            ix0, iy0 = self._to_display(rect_item.inner.x0, rect_item.inner.y0)
            ix1, iy1 = self._to_display(rect_item.inner.x1, rect_item.inner.y1)
            canvas.create_rectangle(
                ix0,
                iy0,
                ix1,
                iy1,
                outline=hex_from_colorref(rect_item.color),
                width=INNER_STROKE_WIDTH,
                tags="overlay",
            )
        for text_item in overlay.extra_texts:
            if not text_item.text:
                continue
            tx, ty = self._to_display(text_item.x, text_item.y)
            _, _, dw, _ = self._dest
            scale = dw / CAPTURE_SIZE[0] if CAPTURE_SIZE[0] > 0 else 1.0
            font_pt = max(8, int(round(max(8, int(text_item.fontsize)) * scale * 0.75)))
            font_face = text_item.font or BADGE_FACE
            canvas.create_text(
                tx,
                ty,
                text=text_item.text,
                fill=hex_from_colorref(text_item.color),
                font=(font_face, font_pt),
                anchor=tk.NW,
                tags="overlay",
            )
        badge = overlay.badge
        if badge.visible and badge.text:
            self._draw_badge(canvas, badge)

    def _draw_badge(self, canvas: Any, badge: BadgeState) -> None:
        # Tk は作成順に描くので、空の背景 rect を先に作ってテキスト計測後に移動する。
        dx, dy, _, _ = self._dest
        x = dx + BADGE_PAD_PX
        y = dy + BADGE_PAD_PX
        rect_id = canvas.create_rectangle(
            x,
            y,
            x,
            y,
            fill=hex_from_colorref(badge.background),
            outline="",
            tags="overlay",
        )
        text_id = canvas.create_text(
            x,
            y,
            text=badge.text,
            fill=hex_from_colorref(badge.foreground),
            font=_BADGE_FONT,
            anchor=tk.NW,
            tags="overlay",
        )
        bbox = canvas.bbox(text_id)
        if bbox is None:
            canvas.delete(rect_id)
            canvas.delete(text_id)
            return
        canvas.coords(
            rect_id,
            bbox[0] - BADGE_PAD_PX,
            bbox[1] - BADGE_PAD_PX,
            bbox[2] + BADGE_PAD_PX,
            bbox[3] + BADGE_PAD_PX,
        )
