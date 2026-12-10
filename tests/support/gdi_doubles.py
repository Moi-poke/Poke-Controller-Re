"""Headless Win32/GDI test doubles for GdiSurface contract tests."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import Any

import numpy as np

_BITSPIXEL = 12
_SRCCOPY = 0x00CC0020
_BI_RGB = 0
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_WS_CLIPSIBLINGS = 0x04000000
_SWP_SHOWWINDOW = 0x0040
_HWND_TOP = 0
_PS_SOLID = 0
_PS_DASH = 1
_CLR_INVALID = 0xFFFFFFFF
_PREFILL = 0x5A
_ALPHA = 0xFF
_SIZE = (1280, 720)
_BLACKNESS = 0x00000042
_HALFTONE = 4
_COLORONCOLOR = 3
_TRANSPARENT = 1


# ---------------------------------------------------------------------------
# Recorded call shapes. Field names mirror what production passes, so a mismatch
# is a contract failure rather than a test artefact.
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DibHeader:
    """Mirror of the ``BITMAPINFOHEADER`` handed to ``CreateDIBSection``."""

    bi_width: int
    bi_height: int  # NEGATIVE for the top-down DIB the design requires.
    bi_bit_count: int
    bi_compression: int  # BI_RGB == 0


@dataclass(frozen=True, slots=True)
class DibSection:
    """Mirror of what ``CreateDIBSection`` hands back."""

    hbitmap: int
    bits_address: int
    bi_width: int
    bi_height: int
    bi_bit_count: int


@dataclass(frozen=True, slots=True)
class DcRequest:
    hwnd: int


@dataclass(frozen=True, slots=True)
class PixelRequest:
    hdc: int
    x: int
    y: int


@dataclass(frozen=True, slots=True)
class ShapeRequest:
    hdc: int
    left: int
    top: int
    right: int
    bottom: int


@dataclass(frozen=True, slots=True)
class PenRequest:
    style: int
    width: int
    color: int


@dataclass(frozen=True, slots=True)
class BrushRequest:
    color: int


@dataclass(frozen=True, slots=True)
class FontRequest:
    """The three parameters ``CreateFontW`` is driven with.

    ``height`` is stored as the *signed* value production passes, because the
    sign is the contract: a negative ``cHeight`` asks GDI for the character
    height rather than the cell height, and a double that normalised the sign
    would let a positive-height implementation pass.
    """

    height: int
    weight: int
    face: str


@dataclass(frozen=True, slots=True)
class BitBltRequest:
    dest_dc: int
    dest_x: int
    dest_y: int
    width: int
    height: int
    src_dc: int
    src_x: int
    src_y: int
    rop: int


@dataclass(frozen=True, slots=True)
class StretchBltRequest:
    dest_dc: int
    dest_x: int
    dest_y: int
    dest_w: int
    dest_h: int
    src_dc: int
    src_x: int
    src_y: int
    src_w: int
    src_h: int
    rop: int


@dataclass(frozen=True, slots=True)
class PatBltRequest:
    hdc: int
    x: int
    y: int
    width: int
    height: int
    rop: int


@dataclass(frozen=True, slots=True)
class CreateWindowRecord:
    class_name: str
    instance: int
    parent: int
    ex_style: int
    x: int
    y: int
    width: int
    height: int
    style: int
    hwnd: int


@dataclass(frozen=True, slots=True)
class WindowPosRecord:
    hwnd: int
    insert_after: int
    x: int
    y: int
    width: int
    height: int
    flags: int


@dataclass(frozen=True, slots=True)
class _Dib:
    address: int
    size: int
    stride: int
    bit_count: int
    width: int
    height: int


class _DefWindowProcSentinel:
    """Stands in for ``user32.DefWindowProcW``.

    Deliberately a plain Python object: a ctypes trampoline carries ``_flags_``
    and is an instance of the callback type, so this sentinel keeps "the surface
    passed the api's native proc" and "the surface built a Python window
    procedure" distinguishable at runtime as well as in the source.
    """

    __slots__ = ()


_DEF_WINDOW_PROC = _DefWindowProcSentinel()


class RecordingGdiApi:
    """Deterministic Win32/GDI double that drives the whole preview surface.

    Handles, DCs, DIB memory and return values are all deterministic, so the
    exact Win32 call sequence and its release order can be asserted with no
    display, no window, no Tk interpreter and no GDI object anywhere.
    """

    def __init__(
        self,
        *,
        bits_pixel: int = 32,
        client_size: tuple[int, int] = _SIZE,
        prefill: int = _PREFILL,
        clip_box: tuple[int, int, int, int] = (0, 0, *_SIZE),
        bitblt_results: list[bool] | None = None,
        stretchblt_results: list[bool] | None = None,
        get_dc_results: list[int] | None = None,
        get_pixel_results: list[int] | None = None,
        register_class_results: list[int] | None = None,
        create_window_results: list[int] | None = None,
        compatible_dc_results: list[int] | None = None,
        null_present_dc: bool = False,
    ) -> None:
        self.bits_pixel = bits_pixel
        self.prefill = prefill
        self.bitblt_results = list(bitblt_results or [])
        self.stretchblt_results = list(stretchblt_results or [])
        self.get_dc_results = list(get_dc_results or [])
        self.get_pixel_results = list(get_pixel_results or [])
        self.register_class_results = list(register_class_results or [])
        self.create_window_results = list(create_window_results or [])
        self.compatible_dc_results = list(compatible_dc_results or [])
        self.null_present_dc = null_present_dc
        self.last_error = 0
        # Ordered logs: names for order assertions, name+args for interleaving.
        self.calls: list[str] = []
        self.log: list[tuple[str, tuple[Any, ...]]] = []
        self.dpi_aware_calls = 0
        self.register_class_calls: list[tuple[str, int, Any]] = []
        self.create_window_calls: list[CreateWindowRecord] = []
        self.enable_window_calls: list[tuple[int, bool]] = []
        self.get_dc_calls: list[DcRequest] = []
        self.release_dc_calls: list[tuple[int, int]] = []
        self.device_caps_calls: list[tuple[int, int]] = []
        self.dib_headers: list[DibHeader] = []
        self.dib_sections: list[DibSection] = []
        self.compatible_dc_calls: list[int] = []
        self.select_object_calls: list[tuple[int, int]] = []
        self.window_pos_calls: list[WindowPosRecord] = []
        self.pen_calls: list[PenRequest] = []
        self.pen_handles: list[int] = []
        self.brush_calls: list[BrushRequest] = []
        self.brush_handles: list[int] = []
        self.hollow_brush_handles: list[int] = []
        self.font_calls: list[FontRequest] = []
        self.font_handles: list[int] = []
        #: Each font handle's character height, so ``get_text_extent`` can answer
        #: a width derived from the font that is actually selected. Recording the
        #: height is what makes the badge's background box checkable by hand
        #: instead of by a magic constant.
        self._font_heights: dict[int, int] = {}
        self.text_extent_calls: list[tuple[int, str]] = []
        self.bk_mode_calls: list[tuple[int, int]] = []
        self.text_color_calls: list[int] = []
        self.text_out_calls: list[tuple[int, int, int, str]] = []
        self.ellipse_calls: list[ShapeRequest] = []
        self.rectangle_calls: list[ShapeRequest] = []
        self.bit_blt_calls: list[BitBltRequest] = []
        self.stretch_blt_calls: list[StretchBltRequest] = []
        self.pat_blt_calls: list[PatBltRequest] = []
        self.stretch_mode_calls: list[tuple[int, int]] = []
        self.brush_org_calls: list[tuple[int, int, int]] = []
        self.pixel_calls: list[PixelRequest] = []
        self.clip_box_calls: list[int] = []
        self.client_rect_calls: list[int] = []
        self.desktop_window_calls = 0
        self.window_proc_calls = 0
        self.destroy_window_calls: list[int] = []
        self.delete_dc_calls: list[int] = []
        self.delete_object_calls: list[int] = []
        self._next_handle = 0x1000
        self._clip_box = clip_box
        # What kind of GDI object each handle is. Win32 keeps the pen, the brush
        # and the font as three *independent* selections on a DC, and
        # SelectObject answers the previous object **of the same kind**, so the
        # bookkeeping has to be per (DC, kind) rather than per DC.
        self._handle_kinds: dict[int, str] = {}
        self._selected: dict[tuple[int, str], int] = {}
        self._client_rect = (0, 0, client_size[0], client_size[1])
        self._dc_by_hwnd: dict[int, int] = {}
        # Handles currently held from a GetDC. Win32 hands out an invalid DC
        # once it is released, which is what the memory-DC contract below
        # depends on, so validity is state rather than a value.
        self._held_dcs: set[int] = set()
        self._window_hwnds: list[int] = []
        self._memory_dc = 0
        self._blocks: list[Any] = []
        self._dib: _Dib | None = None
        self._self_test_done = False

    # -- production contract: the Win32 entry points GdiSurface may call -----
    def set_process_dpi_aware(self) -> bool:
        self._record("set_process_dpi_aware")
        self.dpi_aware_calls += 1
        return True

    def register_class_ex(
        self, class_name: str, instance: int, window_proc: Any
    ) -> int:
        self._record("register_class_ex", class_name, instance, window_proc)
        self.register_class_calls.append((class_name, instance, window_proc))
        if self.register_class_results:
            return self.register_class_results.pop(0)
        return 0x00C1

    def create_window_ex(
        self,
        class_name: str,
        instance: int,
        parent: int,
        ex_style: int,
        x: int,
        y: int,
        width: int,
        height: int,
        style: int,
    ) -> int:
        hwnd = self._new_handle()
        self._record(
            "create_window_ex",
            class_name,
            instance,
            parent,
            ex_style,
            x,
            y,
            width,
            height,
            style,
        )
        if self.create_window_results:
            hwnd = self.create_window_results.pop(0)
        self.create_window_calls.append(
            CreateWindowRecord(
                class_name=class_name,
                instance=instance,
                parent=parent,
                ex_style=ex_style,
                x=x,
                y=y,
                width=width,
                height=height,
                style=style,
                hwnd=hwnd,
            )
        )
        self._window_hwnds.append(hwnd)
        return hwnd

    def enable_window(self, hwnd: int, enabled: bool) -> bool:
        self._record("enable_window", hwnd, enabled)
        self.enable_window_calls.append((hwnd, enabled))
        return True

    def get_dc(self, hwnd: int) -> int:
        self._record("get_dc", hwnd)
        self.get_dc_calls.append(DcRequest(hwnd))
        if self.get_dc_results:
            return self.get_dc_results.pop(0)
        if self.null_present_dc and self._self_test_done and hwnd in self._window_hwnds:
            return 0
        hdc = self._dc_by_hwnd.get(hwnd)
        if hdc is None:
            hdc = self._new_handle()
            self._dc_by_hwnd[hwnd] = hdc
        self._held_dcs.add(hdc)
        return hdc

    def release_dc(self, hwnd: int, hdc: int) -> int:
        self._record("release_dc", hwnd, hdc)
        self.release_dc_calls.append((hwnd, hdc))
        self._held_dcs.discard(hdc)
        return 1

    def get_device_caps(self, hdc: int, index: int) -> int:
        self._record("get_device_caps", hdc, index)
        self.device_caps_calls.append((hdc, index))
        return self.bits_pixel

    def create_dib_section(self, info: Any) -> Any:
        self._record("create_dib_section", info)
        header = DibHeader(
            bi_width=int(info.bi_width),
            bi_height=int(info.bi_height),
            bi_bit_count=int(info.bi_bit_count),
            bi_compression=int(info.bi_compression),
        )
        self.dib_headers.append(header)
        channels = max(1, header.bi_bit_count // 8)
        stride = ((header.bi_width * channels + 3) // 4) * 4
        size = max(4, stride * abs(header.bi_height))
        block = ctypes.create_string_buffer(bytes([self.prefill]) * size)
        self._blocks.append(block)
        self._dib = _Dib(
            address=ctypes.addressof(block),
            size=size,
            stride=stride,
            bit_count=header.bi_bit_count,
            width=header.bi_width,
            height=abs(header.bi_height),
        )
        section = DibSection(
            hbitmap=self._new_handle(),
            bits_address=self._dib.address,
            bi_width=header.bi_width,
            bi_height=header.bi_height,
            bi_bit_count=header.bi_bit_count,
        )
        self._handle_kinds[section.hbitmap] = "bitmap"
        self.dib_sections.append(section)
        return section

    def create_compatible_dc(self, hdc: int) -> int:
        self._record("create_compatible_dc", hdc)
        self.compatible_dc_calls.append(hdc)
        if hdc not in self._held_dcs:
            # GetDC していない DC、または ReleaseDC 済みの DC は Win32 で
            # CreateCompatibleDC が NULL を返す（実測 last_error=6）。これを
            # モデル化しないと、解放後の DC を再使う欠陥が二重で緑になる。
            self.last_error = 6
            return 0
        if self.compatible_dc_results:
            return self.compatible_dc_results.pop(0)
        self._memory_dc = self._new_handle()
        return self._memory_dc

    def select_object(self, hdc: int, obj: int) -> int:
        self._record("select_object", hdc, obj)
        self.select_object_calls.append((hdc, obj))
        # Win32 answers the object of the same kind that was selected until now.
        # That is how a caller puts back whatever it found; a single slot per DC
        # would answer the badge's brush for a font question and hide a missing
        # restore.
        key = (hdc, self._handle_kinds.get(obj, "object"))
        previous = self._selected.get(key, 0)
        self._selected[key] = obj
        return previous

    def set_window_pos(
        self,
        hwnd: int,
        insert_after: int,
        x: int,
        y: int,
        width: int,
        height: int,
        flags: int,
    ) -> bool:
        self._record("set_window_pos", hwnd, insert_after, x, y, width, height, flags)
        self.window_pos_calls.append(
            WindowPosRecord(
                hwnd=hwnd,
                insert_after=insert_after,
                x=x,
                y=y,
                width=width,
                height=height,
                flags=flags,
            )
        )
        return True

    def create_pen(self, style: int, width: int, color: int) -> int:
        self._record("create_pen", style, width, color)
        self.pen_calls.append(PenRequest(style, width, color))
        handle = self._new_handle()
        self._handle_kinds[handle] = "pen"
        self.pen_handles.append(handle)
        return handle

    def create_hollow_brush(self) -> int:
        self._record("create_hollow_brush")
        handle = self._new_handle()
        self._handle_kinds[handle] = "brush"
        self.hollow_brush_handles.append(handle)
        return handle

    def create_solid_brush(self, color: int) -> int:
        self._record("create_solid_brush", color)
        self.brush_calls.append(BrushRequest(color))
        handle = self._new_handle()
        self._handle_kinds[handle] = "brush"
        self.brush_handles.append(handle)
        return handle

    def create_font(self, height: int, weight: int, face: str) -> int:
        self._record("create_font", height, weight, face)
        self.font_calls.append(FontRequest(height, weight, face))
        handle = self._new_handle()
        self._handle_kinds[handle] = "font"
        self.font_handles.append(handle)
        self._font_heights[handle] = abs(int(height))
        return handle

    def get_text_extent(self, hdc: int, text: str) -> tuple[int, int]:
        """The size of ``text`` in the font currently selected into ``hdc``.

        Deterministic instead of measured: half the character height per
        character, and the height itself. A real ``GetTextExtentPoint32W``
        depends on font metrics and hinting this double cannot know, so the
        width is derived from the one value the surface chose -- which is what
        the badge's background box contract is actually about.
        """
        self._record("get_text_extent", hdc, text)
        self.text_extent_calls.append((hdc, text))
        selected = self._selected.get((hdc, "font"), 0)
        em = self._font_heights.get(selected, 16)
        return (len(text) * em // 2, em)

    def set_bk_mode(self, hdc: int, mode: int) -> int:
        self._record("set_bk_mode", hdc, mode)
        self.bk_mode_calls.append((hdc, mode))
        # The previous mode. OPAQUE (2) is the DC default, so a caller that
        # never restored it would find 2 here.
        return 2

    def set_text_color(self, hdc: int, color: int) -> int:
        self._record("set_text_color", hdc, color)
        self.text_color_calls.append(color)
        return 0

    def text_out(self, hdc: int, x: int, y: int, text: str) -> bool:
        self._record("text_out", hdc, x, y, text)
        self.text_out_calls.append((hdc, x, y, text))
        return True

    def ellipse(self, hdc: int, left: int, top: int, right: int, bottom: int) -> bool:
        self._record("ellipse", hdc, left, top, right, bottom)
        self.ellipse_calls.append(ShapeRequest(hdc, left, top, right, bottom))
        return True

    def rectangle(self, hdc: int, left: int, top: int, right: int, bottom: int) -> bool:
        self._record("rectangle", hdc, left, top, right, bottom)
        self.rectangle_calls.append(ShapeRequest(hdc, left, top, right, bottom))
        return True

    def bit_blt(
        self,
        dest_dc: int,
        dest_x: int,
        dest_y: int,
        width: int,
        height: int,
        src_dc: int,
        src_x: int,
        src_y: int,
        rop: int,
    ) -> bool:
        self._record(
            "bit_blt",
            dest_dc,
            dest_x,
            dest_y,
            width,
            height,
            src_dc,
            src_x,
            src_y,
            rop,
        )
        self.bit_blt_calls.append(
            BitBltRequest(
                dest_dc=dest_dc,
                dest_x=dest_x,
                dest_y=dest_y,
                width=width,
                height=height,
                src_dc=src_dc,
                src_x=src_x,
                src_y=src_y,
                rop=rop,
            )
        )
        if self.bitblt_results:
            return self.bitblt_results.pop(0)
        return True

    def stretch_blt(
        self,
        dest_dc: int,
        dest_x: int,
        dest_y: int,
        dest_w: int,
        dest_h: int,
        src_dc: int,
        src_x: int,
        src_y: int,
        src_w: int,
        src_h: int,
        rop: int,
    ) -> bool:
        self._record(
            "stretch_blt",
            dest_dc,
            dest_x,
            dest_y,
            dest_w,
            dest_h,
            src_dc,
            src_x,
            src_y,
            src_w,
            src_h,
            rop,
        )
        self.stretch_blt_calls.append(
            StretchBltRequest(
                dest_dc=dest_dc,
                dest_x=dest_x,
                dest_y=dest_y,
                dest_w=dest_w,
                dest_h=dest_h,
                src_dc=src_dc,
                src_x=src_x,
                src_y=src_y,
                src_w=src_w,
                src_h=src_h,
                rop=rop,
            )
        )
        if self.stretchblt_results:
            return self.stretchblt_results.pop(0)
        return True

    def set_stretch_blt_mode(self, hdc: int, mode: int) -> int:
        self._record("set_stretch_blt_mode", hdc, mode)
        self.stretch_mode_calls.append((hdc, mode))
        return 0

    def set_brush_org_ex(self, hdc: int, x: int, y: int) -> bool:
        self._record("set_brush_org_ex", hdc, x, y)
        self.brush_org_calls.append((hdc, x, y))
        return True

    def pat_blt(
        self,
        hdc: int,
        x: int,
        y: int,
        width: int,
        height: int,
        rop: int,
    ) -> bool:
        self._record("pat_blt", hdc, x, y, width, height, rop)
        self.pat_blt_calls.append(PatBltRequest(hdc, x, y, width, height, rop))
        return True

    def get_pixel(self, hdc: int, x: int, y: int) -> int:
        self._record("get_pixel", hdc, x, y)
        self.pixel_calls.append(PixelRequest(hdc, x, y))
        self._self_test_done = True
        if self.get_pixel_results:
            return self.get_pixel_results.pop(0)
        dib = self._dib
        if dib is None or dib.bit_count != 32 or not self._blit_covered(hdc, x, y):
            return 0
        # 子窓 DC は「どこへ blit したか」しか知らない。sentinel を back[0,0] に
        # 書いて (dx, dy) へ出したとき、GetPixel(dx, dy) が同じ画素を返して
        # 初めて一致と判定できる。提示位置と読み戻し位置の換算を入れないと
        # 二つが食い違い、常に wrong_color になる。
        origin_x, origin_y = self._last_blit_origin(hdc)
        blue, green, red, _alpha = ctypes.string_at(
            dib.address + (y - origin_y) * dib.stride + (x - origin_x) * 4, 4
        )
        return (red << 16) | (green << 8) | blue

    def get_clip_box(self, hdc: int) -> tuple[int, int, int, int]:
        self._record("get_clip_box", hdc)
        self.clip_box_calls.append(hdc)
        return self._clip_box

    def get_client_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        self._record("get_client_rect", hwnd)
        self.client_rect_calls.append(hwnd)
        left, top, right, bottom = self._client_rect
        return (left, top, right, bottom)

    def get_desktop_window(self) -> int:
        self._record("get_desktop_window")
        self.desktop_window_calls += 1
        return 0xFFFFFFFF

    def native_window_proc(self) -> Any:
        self.window_proc_calls += 1
        return _DEF_WINDOW_PROC

    def destroy_window(self, hwnd: int) -> bool:
        self._record("destroy_window", hwnd)
        self.destroy_window_calls.append(hwnd)
        return True

    def delete_dc(self, hdc: int) -> bool:
        self._record("delete_dc", hdc)
        self.delete_dc_calls.append(hdc)
        return True

    def delete_object(self, obj: int) -> bool:
        self._record("delete_object", obj)
        self.delete_object_calls.append(obj)
        return True

    def get_last_error(self) -> int:
        return self.last_error

    # -- test-only inspection and fault injection; not a production contract
    @property
    def child_hwnd(self) -> int:
        assert self._window_hwnds, "no child window has been created yet"
        return self._window_hwnds[-1]

    @property
    def child_dc(self) -> int:
        return self._dc_by_hwnd[self.child_hwnd]

    @property
    def memory_dc(self) -> int:
        return self._memory_dc

    @property
    def bitmap_handle(self) -> int:
        return self.dib_sections[0].hbitmap

    def brush_count(self) -> int:
        return len(self.brush_handles) + len(self.hollow_brush_handles)

    def all_brush_handles(self) -> tuple[int, ...]:
        return (*self.brush_handles, *self.hollow_brush_handles)

    def selected_object(self, hdc: int, kind: str) -> int:
        """What of ``kind`` ("bitmap"/"pen"/"brush"/"font") the DC holds now.

        The stateful half of :meth:`select_object`. A test needs it to ask "did
        the surface put my font back?", which the call log alone cannot answer
        because the last ``select_object`` may have selected a brush.
        """
        return self._selected.get((hdc, kind), 0)

    def created_object_handles(self) -> tuple[int, ...]:
        """Every GDI object handle handed out, in creation order.

        DIB section の HBITMAP も含める。設計 §6 は DIB をメモリ DC に
        SelectObject することを要求し、test_attach_issues_the_creation_
        sequence_in_order がその呼び出しを固定する。HBITMAP を漏らすと
        「選択される GDI オブジェクトは全て生成済み」という検査と
        互いに矛盾し、どの実装も両方を満たせない。バッジのフォントも
        選択対象なのでここに入，否则「選択は生成済み」という検査を
        静かに壊す。
        """
        return (
            *(section.hbitmap for section in self.dib_sections),
            *self.pen_handles,
            *self.brush_handles,
            *self.hollow_brush_handles,
            *self.font_handles,
        )

    def set_client_rect(self, size: tuple[int, int]) -> None:
        self._client_rect = (0, 0, size[0], size[1])

    def fill_dib(self, value: int) -> None:
        dib = self._require_dib()
        payload = bytes([value]) * dib.size
        ctypes.memmove(dib.address, payload, len(payload))

    def dib_bytes(self) -> bytes:
        dib = self._require_dib()
        return ctypes.string_at(dib.address, dib.size)

    def dib_bgra(self) -> Any:
        """A 32bpp ``(h, w, 4)`` copy of the DIB memory, read independently."""
        dib = self._require_dib()
        assert dib.bit_count == 32, "dib_bgra is only meaningful for a 32bpp DIB"
        rows = np.frombuffer(self.dib_bytes(), dtype=np.uint8).reshape(
            dib.height, dib.stride
        )
        return rows[:, : dib.width * 4].reshape(dib.height, dib.width, 4).copy()

    def dib_is_uniform(self, value: int) -> bool:
        raw = self.dib_bytes()
        return raw == bytes([value]) * len(raw)

    def presented_blits(self) -> list[BitBltRequest]:
        return [blit for blit in self.bit_blt_calls if blit.src_dc == self.memory_dc]

    def presented_stretches(self) -> list[StretchBltRequest]:
        return [
            call for call in self.stretch_blt_calls if call.src_dc == self.memory_dc
        ]

    def _record(self, name: str, *args: Any) -> None:
        self.calls.append(name)
        self.log.append((name, args))

    def _require_dib(self) -> _Dib:
        if self._dib is None:
            raise AssertionError("no DIB section has been created yet")
        return self._dib

    def _blit_covered(self, hdc: int, x: int, y: int) -> bool:
        if not self.bit_blt_calls:
            return False
        blit = self.bit_blt_calls[-1]
        if blit.dest_dc != hdc:
            return False
        return (
            blit.dest_x <= x < blit.dest_x + blit.width
            and blit.dest_y <= y < blit.dest_y + blit.height
        )

    def _last_blit_origin(self, hdc: int) -> tuple[int, int]:
        """The dest origin of the last blit into ``hdc``, defaulting to (0, 0)."""
        for blit in reversed(self.bit_blt_calls):
            if blit.dest_dc == hdc:
                return (blit.dest_x, blit.dest_y)
        return (0, 0)

    def _new_handle(self) -> int:
        handle = self._next_handle
        self._next_handle += 1
        return handle
