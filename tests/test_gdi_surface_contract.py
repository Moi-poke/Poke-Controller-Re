"""クリーンルーム GdiSurface / win32_child / overlay_spec の契約＆実 Win32 テスト。"""

from __future__ import annotations

import os

import numpy as np
import pytest
from pokecon.domain.Camera import CAPTURE_SIZE
from pokecon.domain.gdi_surface import GdiSurface, _GdiLib
from pokecon.domain.preview import overlay_spec, win32_child
from pokecon.domain.preview_renderer import (
    BadgeState,
    ImgRectState,
    OverlayState,
    RectState,
    StickState,
    VideoRenderer,
)


def test_gdi_surface_satisfies_video_renderer_protocol_and_cross_thread_flag() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    surface = GdiSurface()
    assert isinstance(surface, VideoRenderer)
    assert surface.cross_thread_render is True
    assert surface.attached is False
    assert surface.client_size() == (0, 0)


def test_gdi_unattached_operations_fail_cleanly_without_raising() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    surface = GdiSurface()
    frame = np.zeros((CAPTURE_SIZE[1], CAPTURE_SIZE[0], 3), dtype=np.uint8)
    assert surface.compose(frame, OverlayState()).detail == "no_hwnd"
    assert surface.recompose(OverlayState()).detail == "no_hwnd"
    assert surface.present().detail == "no_hwnd"
    surface.resize((1, 1))
    surface.release()


def test_gdi_lib_sets_create_font_14_args_and_real_win32_handles() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    lib = _GdiLib()
    assert len(lib.gdi32.CreateFontW.argtypes) == 14
    assert lib.gdi32.CreateDIBSection.restype is not None
    assert lib.user32.GetDC.restype is not None
    # NULL_BRUSH (stock 5) は有効ハンドルを返す
    null_brush = win32_child.as_handle(lib.gdi32.GetStockObject(5))
    assert null_brush != 0


def test_win32_child_module_uses_def_window_proc_and_64bit_restype() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    user32, kernel32 = win32_child.load_win32_user_kernel()
    assert kernel32.GetModuleHandleW.restype is not None
    assert user32.CreateWindowExW.restype is not None
    assert user32.DefWindowProcW.restype is not None
    # 実在するウィンドウ生成・リサイズ・サイズ取得・破棄（非表示メッセージ窓相当）
    # Tk のルート HWND を使う代わりに CreateWindowExW の親=0 (top-level? 不可) ではなく
    # 自己検証のため overlay ヘルパの境界を確認する。
    assert win32_child.child_client_size(0) == (0, 0)
    win32_child.destroy_child_window(0)


def test_gdi_compose_rejects_dimension_mismatch_and_non_contiguous() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    surface = GdiSurface()
    surface._child = 1
    surface._memory_dc = 1
    surface._dest = (0, 0, CAPTURE_SIZE[0], CAPTURE_SIZE[1])
    surface._back = np.zeros((CAPTURE_SIZE[1], CAPTURE_SIZE[0], 4), dtype=np.uint8)

    bad_size = np.zeros((100, 100, 3), dtype=np.uint8)
    assert surface.compose(bad_size, OverlayState()).detail == "dimension_mismatch"
    assert surface.frames_discarded_dimension_mismatch == 1

    non_contig = np.zeros((CAPTURE_SIZE[1], CAPTURE_SIZE[0], 3), dtype=np.uint8)[
        :, ::-1, :
    ]
    assert surface.compose(non_contig, OverlayState()).detail == "frame_not_contiguous"


def test_overlay_spec_shared_geometry_and_color_helpers() -> None:
    assert overlay_spec.colorref_from_rgb(0xFF0000) == 0x000000FF
    assert overlay_spec.rgba_from_colorref(0x00FF0000) == (0, 0, 255, 255)
    assert overlay_spec.hex_from_colorref(0x00FF0000) == "#0000FF"
    assert overlay_spec.dib_channels(0x00FF0000) == (255, 0, 0, 255)
    assert overlay_spec.knob_radius(40) == 4
    assert overlay_spec.knob_radius(5) == 1
    assert overlay_spec.valid_resize_size((1, 1)) is None
    assert overlay_spec.valid_resize_size((640, 360)) == (640, 360)
    assert overlay_spec.compute_dest_rect((1280, 720), (800, 600)) == (0, 75, 800, 450)
    assert overlay_spec.margin_rects((800, 600), (0, 75, 800, 450)) == [
        (0, 0, 800, 75),
        (0, 525, 800, 75),
    ]


def test_gdi_has_overlay_detects_each_active_component() -> None:
    assert GdiSurface._has_overlay(OverlayState()) is False
    assert (
        GdiSurface._has_overlay(OverlayState(left_stick=StickState(active=True)))
        is True
    )
    assert GdiSurface._has_overlay(OverlayState(guide=RectState(visible=True))) is True
    assert (
        GdiSurface._has_overlay(OverlayState(img_rect=ImgRectState(visible=True)))
        is True
    )
    assert (
        GdiSurface._has_overlay(OverlayState(badge=BadgeState(text="OK", visible=True)))
        is True
    )
    assert (
        GdiSurface._has_overlay(OverlayState(badge=BadgeState(text="", visible=True)))
        is False
    )


def test_gdi_real_window_attach_compose_present_release() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    import tkinter as tk

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display unavailable")
    root.geometry("700x420")
    root.update_idletasks()
    surface = GdiSurface()
    try:
        surface.attach(int(root.winfo_id()), (320, 180))
        assert surface.attached is True
        assert surface.client_size() == (320, 180)
        assert surface.self_test().outcome == "sentinel_matched"
        frame = np.zeros((CAPTURE_SIZE[1], CAPTURE_SIZE[0], 3), dtype=np.uint8)
        overlay = OverlayState(
            left_stick=StickState(True, 200, 200, 40, 210, 200),
            guide=RectState(10, 10, 100, 100, True),
            img_rect=ImgRectState(
                RectState(19, 19, 81, 81, True),
                RectState(20, 20, 80, 80, True),
                True,
                0x00FF0000,
            ),
            badge=BadgeState("テスト", 0x00303030, 0x00FFFFFF, True),
        )
        assert surface.compose(frame, overlay).ok is True
        assert surface.recompose(OverlayState()).ok is True
        assert surface.present().ok is True
        surface.resize((640, 360))
        assert surface.client_size() == (640, 360)
    finally:
        surface.release()
        assert surface.attached is False
        root.destroy()
