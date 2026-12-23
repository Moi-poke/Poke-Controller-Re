"""クリーンルーム SdlSurface の構造・定数・契約テスト。"""

from __future__ import annotations

import ctypes
import os
from typing import Any

import numpy as np
import pytest
from pokecon.domain import sdl_surface
from pokecon.domain.preview_renderer import OverlayState, VideoRenderer


def test_sdl_prefers_direct3d11_over_direct3d9() -> None:
    assert sdl_surface._DRIVER_PREFERENCE[0] == "direct3d11"
    assert sdl_surface._DRIVER_PREFERENCE.index(
        "direct3d11"
    ) < sdl_surface._DRIVER_PREFERENCE.index("direct3d")


def test_sdl_pixel_formats_match_d3d11_and_pil_layouts() -> None:
    # ARGB8888 (BGRA bytes on LE) / ABGR8888 (RGBA bytes on LE)
    assert sdl_surface._SDL_PIXELFORMAT_ARGB8888 == 0x16362004
    assert sdl_surface._SDL_PIXELFORMAT_ABGR8888 == 0x16762004
    assert ctypes.sizeof(sdl_surface._SDLVertex) == 20


def test_sdl_library_candidates_honors_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(sdl_surface._SDL_LIB_ENV, "/custom/libSDL2.so")
    assert sdl_surface._sdl_library_candidates() == ["/custom/libSDL2.so"]


def test_sdl_surface_contract_and_unattached_guards() -> None:
    try:
        surface = sdl_surface.SdlSurface()
    except OSError:
        pytest.skip("SDL2 library unavailable")
    assert isinstance(surface, VideoRenderer)
    assert surface.cross_thread_render is False
    assert surface.attached is False
    assert surface.client_size() == (0, 0)
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    assert surface.compose(frame, OverlayState()).detail == "no_hwnd"
    assert surface.recompose(OverlayState()).detail == "no_hwnd"
    assert surface.present().detail == "no_hwnd"
    surface.resize((1, 1))
    surface.release()


def test_sdl_vertex_colors_are_populated_in_fill_triangles() -> None:
    captured: list[Any] = []

    class _FakeDll:
        def SDL_RenderGeometry(
            self, _r: Any, _t: Any, arr: Any, count: int, _i: Any, _ic: int
        ) -> int:
            captured.extend(
                (arr[i].r, arr[i].g, arr[i].b, arr[i].a) for i in range(count)
            )
            return 0

    lib = object.__new__(sdl_surface._SdlLib)
    lib._dll = _FakeDll()
    lib.fill_triangles(1, [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)], (10, 20, 30, 255))
    assert captured == [(10, 20, 30, 255)] * 3


def test_sdl_real_attach_resize_compose_present_release() -> None:
    if os.name != "nt":
        pytest.skip("Windows only")
    import tkinter as tk

    try:
        surface = sdl_surface.SdlSurface()
        root = tk.Tk()
    except (OSError, tk.TclError):
        pytest.skip("SDL2 or Tk display unavailable")
    root.withdraw()
    try:
        surface.attach(int(root.winfo_id()), (320, 180))
        if not surface.attached:
            pytest.skip("SDL renderer unavailable in headless environment")
        assert surface.renderer_name != ""
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        assert surface.compose(frame, OverlayState()).ok is True
        assert surface.present().ok is True
        surface.resize((640, 360))
        assert surface.client_size() == (640, 360)
    finally:
        surface.release()
        assert surface.attached is False
        root.destroy()
