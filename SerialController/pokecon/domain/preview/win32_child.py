"""GDI / SDL 共通の Win32 子 HWND 管理（Tk に触れず PyDLL で GIL を避ける）。

Windows 上で Tk の Frame HWND をそのまま描画器へ渡すと、SDL が WndProc を
差し替えたり Tk の描画と競合したりする。また Python 製の WNDPROC コールバック
トランポリンは ``0xC0000409`` クラッシュの実績があるため、必ず ``DefWindowProcW``
を直結する。64bit 環境での ``HMODULE`` / ``HWND`` 切り捨てを防ぐため全関数に
``argtypes`` と ``restype`` を明示する。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Any

WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_CLIPSIBLINGS = 0x04000000
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
HWND_TOP = 0

_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", wintypes.LPVOID),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HANDLE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HANDLE),
    ]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


_REGISTERED_CLASSES: set[str] = set()
_WIN32_CACHE: tuple[Any, Any] | None = None


def load_win32_user_kernel() -> tuple[Any, Any]:
    """``(user32, kernel32)`` を PyDLL でロードし、共通関数の型を設定する。"""
    global _WIN32_CACHE
    if _WIN32_CACHE is not None:
        return _WIN32_CACHE
    if os.name != "nt":
        raise OSError("Win32 child window requires Windows")

    # PyDLL を使って呼び出し前後の不要な GIL 往復を避ける（GDI 実測で 7.0ms→5.5ms）。
    user32 = ctypes.PyDLL("user32", use_last_error=True)
    kernel32 = ctypes.PyDLL("kernel32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p

    user32.SetProcessDPIAware.argtypes = []
    user32.SetProcessDPIAware.restype = wintypes.BOOL

    user32.DefWindowProcW.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = ctypes.c_void_p

    user32.EnableWindow.argtypes = [ctypes.c_void_p, wintypes.BOOL]
    user32.EnableWindow.restype = wintypes.BOOL

    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    user32.GetClientRect.restype = wintypes.BOOL

    user32.IsWindow.argtypes = [ctypes.c_void_p]
    user32.IsWindow.restype = wintypes.BOOL

    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.DestroyWindow.restype = wintypes.BOOL

    _WIN32_CACHE = (user32, kernel32)
    return _WIN32_CACHE


def as_handle(value: Any) -> int:
    """ctypes が返す void*/None/int を整数ハンドルへ正規化する。"""
    if not value:
        return 0
    return int(value)


def register_child_class(class_name: str) -> None:
    """プロセス内で 1 回だけ子窓クラスを登録する（背景ブラシ無しでちらつき防止）。"""
    if class_name in _REGISTERED_CLASSES:
        return
    user32, kernel32 = load_win32_user_kernel()
    hinst = kernel32.GetModuleHandleW(None)
    def_proc = ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p).value
    wc = _WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
    wc.lpfnWndProc = def_proc
    wc.hInstance = hinst
    wc.hbrBackground = None
    wc.lpszClassName = class_name
    user32.RegisterClassExW(ctypes.byref(wc))
    _REGISTERED_CLASSES.add(class_name)


def create_child_window(
    parent_hwnd: int,
    width: int,
    height: int,
    *,
    class_name: str = "STATIC",
    dpi_aware: bool = False,
) -> int:
    """入力を透過（EnableWindow=False）する Win32 子窓を作って HWND を返す。"""
    user32, kernel32 = load_win32_user_kernel()
    if dpi_aware:
        # 150% DPI 環境の仮想化で 1:1 転送判定が崩れるのを防ぐ。
        user32.SetProcessDPIAware()
    if class_name != "STATIC":
        register_child_class(class_name)
    hinst = kernel32.GetModuleHandleW(None)
    hwnd = user32.CreateWindowExW(
        0,
        class_name,
        "",
        WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS,
        0,
        0,
        max(1, int(width)),
        max(1, int(height)),
        ctypes.c_void_p(int(parent_hwnd)),
        None,
        ctypes.c_void_p(hinst) if hinst else None,
        None,
    )
    child = as_handle(hwnd)
    if child == 0:
        return 0
    # 125Hz の Tk bind() がマウス事象を受け続けるよう子窓は無効化する。
    user32.EnableWindow(ctypes.c_void_p(child), False)
    return child


def resize_child_window(
    hwnd: int, width: int, height: int, *, show: bool = False
) -> None:
    """子窓の大きさを SetWindowPos で直接変える（SDL_WINDOW_FOREIGN でも効く）。"""
    if not hwnd:
        return
    user32, _ = load_win32_user_kernel()
    flags = SWP_NOZORDER | SWP_NOACTIVATE
    if show:
        flags |= SWP_SHOWWINDOW
        insert_after = ctypes.c_void_p(HWND_TOP)
    else:
        flags |= SWP_NOMOVE
        insert_after = None
    user32.SetWindowPos(
        ctypes.c_void_p(int(hwnd)),
        insert_after,
        0,
        0,
        max(1, int(width)),
        max(1, int(height)),
        flags,
    )


def child_client_size(hwnd: int) -> tuple[int, int]:
    """子窓のクライアント領域サイズ (width, height) を返す。"""
    if not hwnd:
        return (0, 0)
    user32, _ = load_win32_user_kernel()
    rect = _RECT()
    if not user32.GetClientRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(rect)):
        return (0, 0)
    return (max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top)))


def destroy_child_window(hwnd: int) -> None:
    """有効な子窓なら破棄する。"""
    if not hwnd:
        return
    user32, _ = load_win32_user_kernel()
    ptr = ctypes.c_void_p(int(hwnd))
    if user32.IsWindow(ptr):
        user32.DestroyWindow(ptr)
