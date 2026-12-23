"""log_console_win32.py - Windows 専用 Win32 GDI 仮想コンソール子 HWND.

Tk の Text ウィジェットは非表示行も含めて全行をレイアウトするため、
大量追記やウィンドウリサイズ時に大きく減速する。本モジュールは
Windows 標準 API（user32 / gdi32 / kernel32）のみで子 HWND を作り、
可視行（約 15〜25 行）だけをオフスクリーン DIB/Bitmap へ描画して
BitBlt で転送する。外部 DLL は不要。

- 選択・コピー（ドラッグ選択 / Ctrl+C / Ctrl+A / 右クリック互換）
- 検索ハイライト・次/前移動（非表示レベル・時刻切替対応）
- 行クリック（on_activate）・一時ジャンプ強調
- 等幅の簡易折り返し（全角=2桁、半角=1桁）と横スクロール
- Ctrl+ホイール / Ctrl+± / Ctrl+0 フォントズーム、テーマ即時切替
- 非表示タブでは描画と折り返しを行わず deque へ積むだけ（O(1)）
"""

from __future__ import annotations

import collections
import ctypes
import os
import sys
import tkinter as tk
import unicodedata
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from loguru import logger
from pokecon.domain.log_model import LEVEL_MARKS, LogEntry, format_time

_MAX_HITS = 5000
_PAD_X = 6
_PAD_Y = 2
_CLASS_NAME = "PokeConGdiLogConsole"


def is_win32_console_supported() -> bool:
    """Windows 上で Win32 仮想コンソールバックエンドを使えるか返す。"""
    if sys.platform != "win32":
        return False
    override = os.environ.get("POKECON_LOG_BACKEND", "").strip().lower()
    if override == "tk":
        return False
    return True


def _hex_to_colorref(color: str, fallback: int = 0x000000) -> int:
    c = str(color or "").strip().lstrip("#")
    if len(c) != 6:
        return fallback
    try:
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except ValueError:
        return fallback
    return r | (g << 8) | (b << 16)


def _cell_width(ch: str) -> int:
    """等幅フォント前提の概算セル幅（全角=2、半角=1）。"""
    eaw = unicodedata.east_asian_width(ch)
    return 2 if eaw in ("W", "F") else 1


def _display_width(text: str) -> int:
    return sum(_cell_width(ch) for ch in text)


def _wrap_text_spans(text: str, max_cols: int) -> list[tuple[int, int]]:
    """文字列を max_cols 桁以内に折り返した (start, end) スパン一覧を返す。"""
    n = len(text)
    if n == 0:
        return [(0, 0)]
    if max_cols < 4:
        max_cols = 4
    spans: list[tuple[int, int]] = []
    start = 0
    while start < n:
        cols = 0
        pos = start
        last_space = -1
        while pos < n:
            ch = text[pos]
            w = _cell_width(ch)
            if pos > start and cols + w > max_cols:
                break
            if ch in (" ", "\t", ",", ";", ")", "]"):
                last_space = pos + 1
            cols += w
            pos += 1
        if pos >= n:
            spans.append((start, n))
            break
        if last_space > start and (last_space - start) >= max(1, (pos - start) // 2):
            spans.append((start, last_space))
            start = last_space
        else:
            spans.append((start, pos))
            start = pos
    return spans


@dataclass(slots=True)
class _ConsoleLine:
    abs_line: int
    level: str
    ts: float
    body: str
    count: int = 1
    anchor: int | None = None

    def prefix(self, show_time: bool) -> str:
        parts: list[str] = []
        if show_time:
            parts.append(format_time(self.ts) + " ")
        mark = LEVEL_MARKS.get(self.level, "")
        if mark:
            parts.append(mark)
        return "".join(parts)

    def full_text(self, show_time: bool) -> str:
        ts_part = (format_time(self.ts) + " ") if show_time else ""
        mark = LEVEL_MARKS.get(self.level, "")
        body = self.body or " "
        badge = f" ×{self.count}" if self.count > 1 else ""
        return f"{ts_part}{mark}{body}{badge}"


@dataclass(slots=True)
class _ThemeColors:
    bg: int = 0x00FFFFFF
    fg: int = 0x003B291E
    ts: int = 0x008B7464
    badge_bg: int = 0x008B7464
    badge_fg: int = 0x00FFFFFF
    sel_bg: int = 0x00FEDBBF
    sel_fg: int = 0x008A3A1E
    hit_bg: int = 0x008AE5FF
    hit_fg: int = 0x00000000
    hit_cur_bg: int = 0x003296FF
    hit_cur_fg: int = 0x00FFFFFF
    jump_bg: int = 0x00FFE8CD
    level_fg: dict[str, int] | None = None
    level_bg: dict[str, int] | None = None

    def fg_for(self, level: str) -> int:
        if self.level_fg is not None:
            return self.level_fg.get(level, self.fg)
        return self.fg

    def bg_for(self, level: str) -> int | None:
        if self.level_bg is not None:
            return self.level_bg.get(level)
        return None


def _default_theme() -> _ThemeColors:
    return _ThemeColors(
        level_fg={
            "debug": _hex_to_colorref("#6B6B6B"),
            "system": _hex_to_colorref("#4F4F9A"),
            "info": _hex_to_colorref("#1E293B"),
            "success": _hex_to_colorref("#1B7F3B"),
            "result": _hex_to_colorref("#0B4F9C"),
            "warning": _hex_to_colorref("#7A4A00"),
            "error": _hex_to_colorref("#A0001C"),
            "input": _hex_to_colorref("#4338CA"),
        },
        level_bg={
            "warning": _hex_to_colorref("#FFF4E0"),
            "error": _hex_to_colorref("#FDECEA"),
        },
    )


def _contrast_fg(colorref: int) -> int:
    """COLORREF 背景色に対して視認性の高い前景色（黒または白）を返す。"""
    r = colorref & 0xFF
    g = (colorref >> 8) & 0xFF
    b = (colorref >> 16) & 0xFF
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return 0x00271811 if lum > 140 else 0x00FFFFFF


def _theme_from_palette(palette: dict[str, str]) -> _ThemeColors:
    log_bg = _hex_to_colorref(palette.get("log_bg", "#FFFFFF"))
    info_fg = _hex_to_colorref(palette.get("log_info", "#1E293B"))
    warn_bg = _hex_to_colorref(palette.get("log_warn_bg", ""), log_bg)
    err_bg = _hex_to_colorref(palette.get("log_err_bg", ""), log_bg)
    pin_bg = _hex_to_colorref(palette.get("log_pin_bg", ""), log_bg)
    hit_cur_bg = _hex_to_colorref(palette.get("warn", "#D97706"))
    level_bg: dict[str, int] = {}
    if warn_bg != log_bg:
        level_bg["warning"] = warn_bg
    if err_bg != log_bg:
        level_bg["error"] = err_bg
    if pin_bg != log_bg:
        level_bg["result"] = pin_bg
    return _ThemeColors(
        bg=log_bg,
        fg=info_fg,
        ts=_hex_to_colorref(palette.get("log_time", "#64748B")),
        badge_bg=_hex_to_colorref(palette.get("text_muted", "#64748B")),
        badge_fg=_hex_to_colorref("#FFFFFF"),
        sel_bg=_hex_to_colorref(palette.get("log_hi_bg", "#BFDBFE")),
        sel_fg=_hex_to_colorref(palette.get("log_hi_fg", "#1E3A8A")),
        hit_bg=_hex_to_colorref(palette.get("warn_bg", "#FEF3C7")),
        hit_fg=_hex_to_colorref(palette.get("warn_fg", "#92400E")),
        hit_cur_bg=hit_cur_bg,
        hit_cur_fg=_contrast_fg(hit_cur_bg),
        jump_bg=_hex_to_colorref(palette.get("log_hi_bg", "#CDE8FF")),
        level_fg={
            "debug": _hex_to_colorref(palette.get("log_time", "#64748B")),
            "system": _hex_to_colorref(palette.get("log_input", "#4338CA")),
            "info": info_fg,
            "success": _hex_to_colorref(palette.get("log_ok", "#15803D")),
            "result": _hex_to_colorref(palette.get("log_pin", "#1D4ED8")),
            "warning": _hex_to_colorref(palette.get("log_warn", "#B45309")),
            "error": _hex_to_colorref(palette.get("log_err", "#B91C1C")),
            "input": _hex_to_colorref(palette.get("log_input", "#4338CA")),
        },
        level_bg=level_bg,
    )


# =========================================================================
# Win32 API 定義（64bit 安全）
# =========================================================================

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _LRESULT = ctypes.c_ssize_t
    _WPARAM = ctypes.c_size_t
    _LPARAM = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, _WPARAM, _LPARAM
    )

    _WS_CHILD = 0x40000000
    _WS_VISIBLE = 0x10000000
    _WS_CLIPSIBLINGS = 0x04000000
    _WS_CLIPCHILDREN = 0x02000000
    _CS_DBLCLKS = 0x0008
    _SRCCOPY = 0x00CC0020
    _TRANSPARENT = 1
    _DEFAULT_CHARSET = 1
    _FIXED_PITCH = 1
    _CLEARTYPE_QUALITY = 5
    _FW_NORMAL = 400
    _SWP_NOZORDER = 0x0004
    _SWP_NOACTIVATE = 0x0010
    _IDC_IBEAM = 32513
    _IDC_HAND = 32649
    _IDC_ARROW = 32512

    _WM_DESTROY = 0x0002
    _WM_SIZE = 0x0005
    _WM_SETFOCUS = 0x0007
    _WM_PAINT = 0x000F
    _WM_ERASEBKGND = 0x0014
    _WM_SETCURSOR = 0x0020
    _WM_KEYDOWN = 0x0100
    _WM_MOUSEMOVE = 0x0200
    _WM_LBUTTONDOWN = 0x0201
    _WM_LBUTTONUP = 0x0202
    _WM_RBUTTONUP = 0x0205
    _WM_MOUSEWHEEL = 0x020A

    _MK_CONTROL = 0x0008
    _VK_CONTROL = 0x11
    _VK_PRIOR = 0x21
    _VK_NEXT = 0x22
    _VK_END = 0x23
    _VK_HOME = 0x24
    _VK_UP = 0x26
    _VK_DOWN = 0x28
    _VK_OEM_PLUS = 0xBB
    _VK_OEM_MINUS = 0xBD
    _VK_ADD = 0x6B
    _VK_SUBTRACT = 0x6D
    _VK_0 = 0x30
    _VK_NUMPAD0 = 0x60

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class _TEXTMETRICW(ctypes.Structure):
        _fields_ = [
            ("tmHeight", ctypes.c_long),
            ("tmAscent", ctypes.c_long),
            ("tmDescent", ctypes.c_long),
            ("tmInternalLeading", ctypes.c_long),
            ("tmExternalLeading", ctypes.c_long),
            ("tmAveCharWidth", ctypes.c_long),
            ("tmMaxCharWidth", ctypes.c_long),
            ("tmWeight", ctypes.c_long),
            ("tmOverhang", ctypes.c_long),
            ("tmDigitizedAspectX", ctypes.c_long),
            ("tmDigitizedAspectY", ctypes.c_long),
            ("tmFirstChar", wintypes.WCHAR),
            ("tmLastChar", wintypes.WCHAR),
            ("tmDefaultChar", wintypes.WCHAR),
            ("tmBreakChar", wintypes.WCHAR),
            ("tmItalic", wintypes.BYTE),
            ("tmUnderlined", wintypes.BYTE),
            ("tmStruckOut", wintypes.BYTE),
            ("tmPitchAndFamily", wintypes.BYTE),
            ("tmCharSet", wintypes.BYTE),
        ]

    class _PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wintypes.HDC),
            ("fErase", wintypes.BOOL),
            ("rcPaint", _RECT),
            ("fRestore", wintypes.BOOL),
            ("fIncUpdate", wintypes.BOOL),
            ("rgbReserved", wintypes.BYTE * 32),
        ]

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _kernel32.MulDiv.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    _kernel32.MulDiv.restype = ctypes.c_int

    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = wintypes.ATOM
    _user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        _WPARAM,
        _LPARAM,
    ]
    _user32.DefWindowProcW.restype = _LRESULT
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    _user32.BeginPaint.restype = wintypes.HDC
    _user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    _user32.EndPaint.restype = wintypes.BOOL
    _user32.InvalidateRect.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(_RECT),
        wintypes.BOOL,
    ]
    _user32.InvalidateRect.restype = wintypes.BOOL
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(_RECT), wintypes.HBRUSH]
    _user32.FillRect.restype = ctypes.c_int
    _user32.SetFocus.argtypes = [wintypes.HWND]
    _user32.SetFocus.restype = wintypes.HWND
    _user32.SetCapture.argtypes = [wintypes.HWND]
    _user32.SetCapture.restype = wintypes.HWND
    _user32.ReleaseCapture.argtypes = []
    _user32.ReleaseCapture.restype = wintypes.BOOL
    _user32.GetKeyState.argtypes = [ctypes.c_int]
    _user32.GetKeyState.restype = ctypes.c_short
    _user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.LoadCursorW.restype = wintypes.HANDLE
    _user32.SetCursor.argtypes = [wintypes.HANDLE]
    _user32.SetCursor.restype = wintypes.HANDLE
    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    _gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    _gdi32.CreateFontW.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    _gdi32.CreateFontW.restype = wintypes.HFONT
    _gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    _gdi32.SetBkMode.restype = ctypes.c_int
    _gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    _gdi32.SetTextColor.restype = wintypes.COLORREF
    _gdi32.GetTextMetricsW.argtypes = [wintypes.HDC, ctypes.POINTER(_TEXTMETRICW)]
    _gdi32.GetTextMetricsW.restype = wintypes.BOOL
    _gdi32.GetTextExtentPoint32W.argtypes = [
        wintypes.HDC,
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(_SIZE),
    ]
    _gdi32.GetTextExtentPoint32W.restype = wintypes.BOOL
    _gdi32.ExtTextOutW.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(_RECT),
        wintypes.LPCWSTR,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_int),
    ]
    _gdi32.ExtTextOutW.restype = wintypes.BOOL
    _gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    _gdi32.BitBlt.restype = wintypes.BOOL
    _gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
    _gdi32.GetDeviceCaps.restype = ctypes.c_int

    _INSTANCES: dict[int, GdiLogConsole] = {}
    _CLASS_REGISTERED = False

    def _low_signed(val: int) -> int:
        v = val & 0xFFFF
        return v - 0x10000 if v >= 0x8000 else v

    def _high_signed(val: int) -> int:
        v = (val >> 16) & 0xFFFF
        return v - 0x10000 if v >= 0x8000 else v

    def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        inst = _INSTANCES.get(hwnd)
        if inst is not None:
            try:
                res = inst._handle_message(msg, wparam, lparam)
                if res is not None:
                    return res
            except Exception as exc:
                logger.debug(f"GdiLogConsole message error: {exc!r}")
        if msg == _WM_DESTROY:
            _INSTANCES.pop(hwnd, None)
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # GC で回収されないようモジュール変数として強参照を保持する。
    _WNDPROC_CB = _WNDPROC(_wnd_proc)

    def _ensure_class_registered() -> bool:
        global _CLASS_REGISTERED
        if _CLASS_REGISTERED:
            return True
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.style = _CS_DBLCLKS
        wc.lpfnWndProc = _WNDPROC_CB
        wc.hInstance = _kernel32.GetModuleHandleW(None)
        wc.hCursor = _user32.LoadCursorW(None, ctypes.c_void_p(_IDC_IBEAM))
        wc.lpszClassName = _CLASS_NAME
        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if atom:
            _CLASS_REGISTERED = True
            return True
        # 既に登録済みの場合（ERROR_CLASS_ALREADY_EXISTS = 1410）
        if ctypes.get_last_error() == 1410:
            _CLASS_REGISTERED = True
            return True
        return False


class _LogHostProxy(tk.Frame):
    """self.text として公開される tk.Frame ベースの互換プロキシ。

    Tooltip / tk.Menu / focus_set / bind / grid が本物の Tk 部品として
    動作しつつ、tag_names / tag_ranges / get / configure などを
    GdiLogConsole へ中継する。
    """

    def __init__(self, master: Any, owner: GdiLogConsole) -> None:
        super().__init__(master, bd=0, highlightthickness=0, takefocus=1)
        self._owner = owner
        self._proxy_binds: dict[str, list[Callable[[Any], Any]]] = {}
        self._cursor_name = "xterm"

    def configure(self, cnf: Any = None, **kw: Any) -> Any:
        opts = dict(cnf or {}, **kw)
        if "cursor" in opts:
            self._cursor_name = str(opts.pop("cursor") or "xterm")
            self._owner.set_cursor(self._cursor_name)
        if "height" in opts:
            rows = max(1, int(opts.pop("height")))
            super().configure(height=max(24, rows * self._owner.line_h + _PAD_Y * 2))
        if "width" in opts:
            cols = max(1, int(opts.pop("width")))
            super().configure(width=max(60, cols * self._owner.char_w + _PAD_X * 2))
        for ignore in (
            "wrap",
            "state",
            "font",
            "padx",
            "pady",
            "undo",
            "maxundo",
            "insertwidth",
            "insertunfocussed",
            "exportselection",
            "selectbackground",
            "selectforeground",
            "yscrollcommand",
            "xscrollcommand",
        ):
            opts.pop(ignore, None)
        if "background" in opts:
            self._owner.set_bg_hex(str(opts["background"]))
        opts.pop("foreground", None)
        if opts:
            return super().configure(**opts)
        return None

    config = configure

    def cget(self, key: str) -> Any:
        if key == "yscrollcommand":
            return "win32_yscroll" if self._owner._on_yscroll is not None else ""
        if key == "xscrollcommand":
            return "win32_xscroll" if self._owner._on_xscroll is not None else ""
        if key == "cursor":
            return self._cursor_name
        if key == "wrap":
            return "word" if self._owner.wrap else "none"
        if key == "state":
            return "disabled"
        return super().cget(key)

    def bind(  # type: ignore[override]
        self,
        sequence: str | None = None,
        func: Callable[[Any], Any] | None = None,
        add: bool | str | None = None,
    ) -> Any:
        if sequence is not None and callable(func):
            if sequence in (
                "<FocusIn>",
                "<ButtonPress-1>",
                "<ButtonRelease-1>",
                "<Button-3>",
                "<Control-MouseWheel>",
                "<Control-Button-4>",
                "<Control-Button-5>",
                "<Control-plus>",
                "<Control-equal>",
                "<Control-minus>",
                "<Control-0>",
            ):
                if add == "+" or add is True:
                    self._proxy_binds.setdefault(sequence, []).append(func)
                else:
                    self._proxy_binds[sequence] = [func]
        return super().bind(sequence, func, add)  # type: ignore[arg-type]

    def _emit_bound(self, sequence: str, event: Any) -> Any:
        last_res = None
        for cb in list(self._proxy_binds.get(sequence, ())):
            last_res = cb(event)
        return last_res

    def focus_set(self) -> None:
        super().focus_set()
        self._owner.focus()

    def yview(self, *args: Any) -> Any:
        return self._owner.yview(*args)

    def xview(self, *args: Any) -> Any:
        return self._owner.xview(*args)

    def tag_names(self, index: str | None = None) -> tuple[str, ...]:
        if not index:
            return ()
        try:
            line_no = int(str(index).split(".")[0])
        except ValueError:
            return ()
        line = self._owner.get_line(line_no)
        if line is None:
            return ()
        return (f"lv_{line.level}",)

    def tag_ranges(self, tag: str) -> tuple[str, ...]:
        if tag == "sel":
            return self._owner.selection_ranges()
        return ()

    def get(self, index1: str, index2: str | None = None) -> str:
        if index1 == "sel.first" and index2 == "sel.last":
            return self._owner.selected_text()
        if index1 == "1.0" and index2 in ("end-1c", "end", None):
            return self._owner.all_text()
        return self._owner.all_text()

    def see(self, index: str) -> None:
        if index == "end":
            self._owner.scroll_to_end()
        else:
            try:
                line_no = int(str(index).split(".")[0])
                self._owner.scroll_to_line(line_no)
            except ValueError:
                pass


class GdiLogConsole:
    """LogView の描画バックエンドとして動作する Win32 GDI 仮想コンソール。"""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        font_family: str,
        font_size: int = 9,
        max_lines: int = 5000,
        empty_hint: str = "",
        show_time: bool = True,
        wrap: bool = True,
        group_similar: bool = True,
        on_activate: Callable[[int], None] | None = None,
        on_yscroll: Callable[[float, float], None] | None = None,
        on_xscroll: Callable[[float, float], None] | None = None,
    ) -> None:
        if sys.platform != "win32":
            raise RuntimeError("GdiLogConsole is only supported on Windows")
        if not _ensure_class_registered():
            raise RuntimeError("RegisterClassExW failed for GdiLogConsole")

        self.max_lines = max_lines
        self.empty_hint = empty_hint
        self.show_time = show_time
        self.wrap = wrap
        self.group_similar = group_similar
        self.on_activate = on_activate
        self._on_yscroll = on_yscroll
        self._on_xscroll = on_xscroll
        self._hidden_levels: set[str] = set()
        self._font_family = font_family
        self._font_size = font_size
        self._theme = _default_theme()

        self._lines: collections.deque[_ConsoleLine] = collections.deque()
        self._base = 1
        self._last_key: tuple[str, str] | None = None
        self._anchors: dict[int, int] = {}
        self._content_version = 0

        # 可視行フィルタのキャッシュ（絞り込み時だけ再構築）
        self._vis_cache_ver = -1
        self._vis_indices: list[int] = []

        # 折り返しキャッシュ（可視範囲のみ遅延計算）
        self._wrap_cols = 80
        self._wrap_cache_key: tuple[int, int, bool] = (-1, -1, True)
        self._wrap_cache: dict[int, list[tuple[int, int]]] = {}

        # スクロール状態
        self._scroll_vis_top = 0  # 先頭に表示している論理可視行インデックス
        self._scroll_x_px = 0
        self._max_x_px = 0
        self._following = True

        # 選択状態: ((line_idx_in_lines, char_idx), ...)
        self._sel_anchor: tuple[int, int] | None = None
        self._sel_active: tuple[int, int] | None = None
        self._dragging = False
        self._cursor_name = "xterm"

        # 検索状態: list[(line_idx, start_char, end_char)]
        self._hits: list[tuple[int, int, int]] = []
        self._hits_by_line: dict[int, list[tuple[int, int, int]]] = {}
        self._hit_index = -1
        self._hit_pattern = ""
        self._hit_version = -1

        # ジャンプ強調（論理行番号 1-based）
        self._jump_line: int | None = None

        # Tk ホストと Win32 子 HWND
        self.host = _LogHostProxy(parent, self)
        self._w = max(1, int(self.host.winfo_reqwidth() or 320))
        self._h = max(1, int(self.host.winfo_reqheight() or 120))
        self.hwnd = _user32.CreateWindowExW(
            0,
            _CLASS_NAME,
            "",
            _WS_CHILD | _WS_VISIBLE | _WS_CLIPSIBLINGS | _WS_CLIPCHILDREN,
            0,
            0,
            self._w,
            self._h,
            self.host.winfo_id(),
            None,
            _kernel32.GetModuleHandleW(None),
            None,
        )
        if not self.hwnd:
            self.host.destroy()
            raise RuntimeError(
                f"CreateWindowExW failed (err={ctypes.get_last_error()})"
            )
        _INSTANCES[self.hwnd] = self

        # GDI リソース（使い回し・リサイズ時は拡大時のみ再確保）
        hdc = _user32.GetDC(self.hwnd)
        self._dpi_y = _gdi32.GetDeviceCaps(hdc, 90) or 96
        self._memdc = _gdi32.CreateCompatibleDC(hdc)
        self._bmp_w = self._w
        self._bmp_h = self._h
        self._hbmp = _gdi32.CreateCompatibleBitmap(hdc, self._bmp_w, self._bmp_h)
        self._old_bmp = _gdi32.SelectObject(self._memdc, self._hbmp)
        self._hfont: Any = None
        self._old_font: Any = None
        self.line_h = 16
        self.char_w = 7
        self._rebuild_font(hdc)
        _user32.ReleaseDC(self.hwnd, hdc)
        _gdi32.SetBkMode(self._memdc, _TRANSPARENT)

        self._brushes: dict[int, Any] = {}
        self._sync_brushes()

        # ホスト Tk フレームの大きさ変化に子 HWND を追従させる
        self.host.bind("<Configure>", self._on_host_configure, add="+")
        self.host.bind("<Map>", self._on_host_map, add="+")
        self.host.bind("<Destroy>", self._on_host_destroy, add="+")

        # WNDPROC からは Tk を絶対に呼ばない（live_resize.py と同じ鉄則）。
        # イベント・コピー・スクロール通知はここへ積み、Tk 側の after で吐く。
        self._ui_events: collections.deque[tuple[str, Any]] = collections.deque()
        self._pending_copy = False
        self._pending_activate: int | None = None
        self._pending_scroll_sync = False
        self._poll_after_id: str | None = self.host.after(16, self._poll_ui_queue)

    def _poll_ui_queue(self) -> None:
        self._poll_after_id = None
        if not self.hwnd:
            return
        self._drain_ui_queue()
        try:
            self._poll_after_id = self.host.after(16, self._poll_ui_queue)
        except tk.TclError:
            self._poll_after_id = None

    def _drain_ui_queue(self) -> None:
        if self._pending_scroll_sync:
            self._pending_scroll_sync = False
            self._notify_yscroll()
            self._notify_xscroll()
        if self._pending_copy:
            self._pending_copy = False
            self._copy_selection()
        if self._pending_activate is not None:
            abs_line = self._pending_activate
            self._pending_activate = None
            if self.on_activate is not None:
                self.on_activate(abs_line)
        while self._ui_events:
            seq, ev = self._ui_events.popleft()
            self.host._emit_bound(seq, ev)

    # -- GDI リソース管理 ----------------------------------------------------

    def _rebuild_font(self, hdc: Any = None) -> None:
        release = False
        if hdc is None:
            hdc = _user32.GetDC(self.hwnd)
            release = True
        lf_h = -_kernel32.MulDiv(self._font_size, self._dpi_y, 72)
        new_font = _gdi32.CreateFontW(
            lf_h,
            0,
            0,
            0,
            _FW_NORMAL,
            0,
            0,
            0,
            _DEFAULT_CHARSET,
            0,
            0,
            _CLEARTYPE_QUALITY,
            _FIXED_PITCH,
            self._font_family,
        )
        old = self._hfont
        prev = _gdi32.SelectObject(self._memdc, new_font)
        if self._old_font is None:
            self._old_font = prev
        self._hfont = new_font
        if old:
            _gdi32.DeleteObject(old)
        tm = _TEXTMETRICW()
        _gdi32.GetTextMetricsW(self._memdc, ctypes.byref(tm))
        self.line_h = max(12, int(tm.tmHeight) + 2)
        self.char_w = max(5, int(tm.tmAveCharWidth))
        if release:
            _user32.ReleaseDC(self.hwnd, hdc)
        self._recalc_wrap_cols()

    def _brush_for(self, colorref: int) -> Any:
        br = self._brushes.get(colorref)
        if br is None:
            br = _gdi32.CreateSolidBrush(colorref)
            self._brushes[colorref] = br
        return br

    def _sync_brushes(self) -> None:
        for br in self._brushes.values():
            try:
                _gdi32.DeleteObject(br)
            except Exception:
                pass
        self._brushes.clear()
        self._brush_for(self._theme.bg)
        self._brush_for(self._theme.sel_bg)
        self._brush_for(self._theme.hit_bg)
        self._brush_for(self._theme.hit_cur_bg)
        self._brush_for(self._theme.jump_bg)

    def _recalc_wrap_cols(self) -> None:
        usable = max(32, self._w - _PAD_X * 2)
        new_cols = max(16, usable // max(1, self.char_w))
        key = (new_cols, self._font_size, self.show_time)
        if key != self._wrap_cache_key:
            self._wrap_cols = new_cols
            self._wrap_cache_key = key
            self._wrap_cache.clear()

    def _ensure_bitmap(self, w: int, h: int) -> None:
        if w <= self._bmp_w and h <= self._bmp_h:
            return
        # 拡大時は少し余裕を持って確保し、連続リサイズ時の再作成回数を減らす。
        new_w = max(w, int(self._bmp_w * 1.25))
        new_h = max(h, int(self._bmp_h * 1.25))
        hdc = _user32.GetDC(self.hwnd)
        new_bmp = _gdi32.CreateCompatibleBitmap(hdc, new_w, new_h)
        _gdi32.SelectObject(self._memdc, new_bmp)
        _gdi32.DeleteObject(self._hbmp)
        self._hbmp = new_bmp
        self._bmp_w = new_w
        self._bmp_h = new_h
        _user32.ReleaseDC(self.hwnd, hdc)

    def _on_host_configure(self, event: Any) -> None:
        w = max(1, int(event.width))
        h = max(1, int(event.height))
        if w == self._w and h == self._h:
            return
        self._w = w
        self._h = h
        self._recalc_wrap_cols()
        if self.hwnd:
            _user32.SetWindowPos(
                self.hwnd, None, 0, 0, w, h, _SWP_NOZORDER | _SWP_NOACTIVATE
            )
            self._ensure_bitmap(w, h)
        if self._following:
            self._scroll_to_bottom_internal()
        else:
            self._clamp_scroll()
        self._notify_yscroll()
        self._notify_xscroll()
        self.invalidate()

    def _on_host_map(self, _event: Any = None) -> None:
        if self._following:
            self._scroll_to_bottom_internal()
        self._notify_yscroll()
        self._notify_xscroll()
        self.invalidate()

    def _on_host_destroy(self, event: Any) -> None:
        if event.widget is self.host:
            self.destroy()

    def destroy(self) -> None:
        after_id = getattr(self, "_poll_after_id", None)
        if after_id is not None:
            self._poll_after_id = None
            try:
                self.host.after_cancel(after_id)
            except tk.TclError:
                pass
        hwnd = self.hwnd
        self.hwnd = 0
        if hwnd:
            _INSTANCES.pop(hwnd, None)
            try:
                _user32.DestroyWindow(hwnd)
            except Exception:
                pass
        if getattr(self, "_memdc", None):
            try:
                if self._old_bmp:
                    _gdi32.SelectObject(self._memdc, self._old_bmp)
                if self._old_font:
                    _gdi32.SelectObject(self._memdc, self._old_font)
                if self._hbmp:
                    _gdi32.DeleteObject(self._hbmp)
                if self._hfont:
                    _gdi32.DeleteObject(self._hfont)
                for br in self._brushes.values():
                    _gdi32.DeleteObject(br)
                self._brushes.clear()
                _gdi32.DeleteDC(self._memdc)
            except Exception:
                pass
            self._memdc = None

    def invalidate(self) -> None:
        if self.hwnd:
            _user32.InvalidateRect(self.hwnd, None, False)

    def focus(self) -> None:
        if self.hwnd:
            _user32.SetFocus(self.hwnd)

    def set_cursor(self, name: str) -> None:
        self._cursor_name = name

    def set_bg_hex(self, color: str) -> None:
        self._theme.bg = _hex_to_colorref(color, self._theme.bg)
        self._brush_for(self._theme.bg)
        self.invalidate()

    # -- データ操作 ----------------------------------------------------------

    def line_count(self) -> int:
        return len(self._lines)

    def get_line(self, line_no_1based: int) -> _ConsoleLine | None:
        idx = line_no_1based - 1
        if 0 <= idx < len(self._lines):
            return self._lines[idx]
        return None

    def abs_of(self, line_no_1based: int) -> int:
        return self._base + line_no_1based - 1

    def line_of(self, abs_line: int) -> int | None:
        line = abs_line - self._base + 1
        if 1 <= line <= len(self._lines):
            return line
        return None

    def line_text(self, line_no_1based: int) -> str:
        line = self.get_line(line_no_1based)
        if line is None:
            return ""
        return line.body

    def all_text(self) -> str:
        if not self._lines:
            return ""
        return "\n".join(line.full_text(self.show_time) for line in self._lines)

    def is_line_hidden(self, line_no_1based: int) -> bool:
        line = self.get_line(line_no_1based)
        if line is None:
            return False
        return line.level in self._hidden_levels

    def _visible_indices(self) -> list[int]:
        if not self._hidden_levels:
            return []  # 空リストは「全件表示（インデックス = 行番号）」の目印
        if self._vis_cache_ver != self._content_version:
            hidden = self._hidden_levels
            self._vis_indices = [
                i for i, ln in enumerate(self._lines) if ln.level not in hidden
            ]
            self._vis_cache_ver = self._content_version
        return self._vis_indices

    def _visible_count(self) -> int:
        if not self._hidden_levels:
            return len(self._lines)
        return len(self._visible_indices())

    def _line_idx_at_vis(self, vis_pos: int) -> int | None:
        if not self._hidden_levels:
            return vis_pos if 0 <= vis_pos < len(self._lines) else None
        vis = self._visible_indices()
        return vis[vis_pos] if 0 <= vis_pos < len(vis) else None

    def _vis_pos_of_line(self, line_idx: int) -> int | None:
        if not self._hidden_levels:
            return line_idx if 0 <= line_idx < len(self._lines) else None
        vis = self._visible_indices()
        # 二分探索
        lo, hi = 0, len(vis) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            v = vis[mid]
            if v == line_idx:
                return mid
            if v < line_idx:
                lo = mid + 1
            else:
                hi = mid - 1
        return None

    def append(
        self, entries: Sequence[LogEntry], anchors: Sequence[int] | None = None
    ) -> tuple[list[int], int, bool]:
        """行を追記し、(abs_lines, added_count, bumped_existing) を返す。"""
        if not entries:
            return [], 0, False
        abs_lines: list[int] = []
        added = 0
        bumped = False
        for i, entry in enumerate(entries):
            anchor = anchors[i] if anchors is not None else None
            key = (entry.level, entry.text)
            if self.group_similar and self._lines and key == self._last_key:
                last = self._lines[-1]
                last.count += 1
                abs_lines.append(last.abs_line)
                self._wrap_cache.pop(last.abs_line, None)
                bumped = True
                continue
            abs_line = self._base + len(self._lines)
            self._lines.append(
                _ConsoleLine(
                    abs_line=abs_line,
                    level=entry.level,
                    ts=entry.ts,
                    body=entry.text,
                    count=1,
                    anchor=anchor,
                )
            )
            if anchor is not None:
                self._anchors[abs_line] = anchor
            abs_lines.append(abs_line)
            self._last_key = key
            added += 1

        # 上限トリム（O(1) の popleft）
        excess = len(self._lines) - self.max_lines
        if excess > 0:
            for _ in range(excess):
                old = self._lines.popleft()
                self._wrap_cache.pop(old.abs_line, None)
                self._anchors.pop(old.abs_line, None)
            self._base += excess
            if self._sel_anchor is not None:
                self._sel_anchor = (
                    max(0, self._sel_anchor[0] - excess),
                    self._sel_anchor[1],
                )
            if self._sel_active is not None:
                self._sel_active = (
                    max(0, self._sel_active[0] - excess),
                    self._sel_active[1],
                )
            if not self._following:
                self._scroll_vis_top = max(0, self._scroll_vis_top - excess)
            if self._jump_line is not None:
                self._jump_line = self._jump_line - excess
                if self._jump_line < 1:
                    self._jump_line = None
            if not self._lines:
                self._last_key = None

        self._content_version += 1
        if self._following:
            self._scroll_to_bottom_internal()
        self._notify_yscroll()
        self._notify_xscroll()
        if self.host.winfo_ismapped():
            self.invalidate()
        return abs_lines, added, bumped

    def clear(self) -> None:
        self._base += len(self._lines)
        self._lines.clear()
        self._wrap_cache.clear()
        self._anchors.clear()
        self._last_key = None
        self._sel_anchor = None
        self._sel_active = None
        self._jump_line = None
        self._scroll_vis_top = 0
        self._scroll_x_px = 0
        self._max_x_px = 0
        self._following = True
        self.clear_find()
        self._content_version += 1
        self._notify_yscroll()
        self._notify_xscroll()
        self.invalidate()

    # -- 表示設定 ------------------------------------------------------------

    def apply_theme(self, palette: dict[str, str]) -> None:
        self._theme = _theme_from_palette(palette)
        self._sync_brushes()
        self.invalidate()

    def set_wrap(self, wrap: bool) -> None:
        self.wrap = bool(wrap)
        self._wrap_cache.clear()
        if self.wrap:
            self._scroll_x_px = 0
        if self._following:
            self._scroll_to_bottom_internal()
        self._notify_yscroll()
        self._notify_xscroll()
        self.invalidate()

    def set_show_time(self, show: bool) -> None:
        self.show_time = bool(show)
        self._wrap_cache.clear()
        self._content_version += 1
        self.invalidate()

    def set_font_size(self, size: int) -> None:
        self._font_size = int(size)
        self._rebuild_font()
        self._wrap_cache.clear()
        if self._following:
            self._scroll_to_bottom_internal()
        self._notify_yscroll()
        self._notify_xscroll()
        self.invalidate()

    def set_hidden_levels(self, hidden: set[str]) -> None:
        self._hidden_levels = set(hidden)
        self._content_version += 1
        self._scroll_vis_top = 0
        if self._following:
            self._scroll_to_bottom_internal()
        self._notify_yscroll()
        self.invalidate()

    # -- スクロール ----------------------------------------------------------

    def _rows_per_page(self) -> int:
        return max(1, (self._h - _PAD_Y * 2) // max(1, self.line_h))

    def _line_spans(self, line: _ConsoleLine) -> list[tuple[int, int]]:
        if not self.wrap:
            txt = line.full_text(self.show_time)
            return [(0, len(txt))]
        cached = self._wrap_cache.get(line.abs_line)
        if cached is not None:
            return cached
        txt = line.full_text(self.show_time)
        spans = _wrap_text_spans(txt, self._wrap_cols)
        self._wrap_cache[line.abs_line] = spans
        return spans

    def _scroll_to_bottom_internal(self) -> None:
        total = self._visible_count()
        if total == 0:
            self._scroll_vis_top = 0
            return
        rows = self._rows_per_page()
        if not self.wrap:
            self._scroll_vis_top = max(0, total - rows)
            return
        # 末尾から折り返し行数を数えてぴったり収まる先頭論理行を求める。
        used = 0
        pos = total - 1
        while pos >= 0:
            idx = self._line_idx_at_vis(pos)
            if idx is None:
                break
            used += len(self._line_spans(self._lines[idx]))
            if used >= rows:
                break
            pos -= 1
        self._scroll_vis_top = max(0, pos)

    def _clamp_scroll(self) -> None:
        total = self._visible_count()
        rows = self._rows_per_page()
        max_top = max(0, total - rows) if not self.wrap else max(0, total - 1)
        self._scroll_vis_top = max(0, min(self._scroll_vis_top, max_top))

    def scroll_to_end(self) -> None:
        self._following = True
        self._scroll_to_bottom_internal()
        self._notify_yscroll()
        self.invalidate()

    def scroll_to_line(self, line_no_1based: int) -> None:
        vis_pos = self._vis_pos_of_line(line_no_1based - 1)
        if vis_pos is None:
            return
        rows = self._rows_per_page()
        self._scroll_vis_top = max(0, vis_pos - max(0, rows // 3))
        self._clamp_scroll()
        self._following = self._is_at_bottom()
        self._notify_yscroll()
        self.invalidate()

    def _is_at_bottom(self) -> bool:
        total = self._visible_count()
        rows = self._rows_per_page()
        if total <= rows:
            return True
        if not self.wrap:
            return self._scroll_vis_top + rows >= total
        used = 0
        pos = self._scroll_vis_top
        while pos < total:
            idx = self._line_idx_at_vis(pos)
            if idx is None:
                break
            used += len(self._line_spans(self._lines[idx]))
            if used > rows:
                return False
            pos += 1
        return True

    def _notify_yscroll(self) -> None:
        cb = self._on_yscroll
        if cb is None:
            return
        total = self._visible_count()
        rows = self._rows_per_page()
        if total <= 0:
            cb(0.0, 1.0)
            return
        if self._is_at_bottom() and self._scroll_vis_top == 0:
            cb(0.0, 1.0)
            return
        first = max(0.0, min(1.0, self._scroll_vis_top / total))
        span = max(1, rows) / total
        last = 1.0 if self._is_at_bottom() else min(1.0, first + span)
        cb(first, last)

    def _notify_xscroll(self) -> None:
        cb = self._on_xscroll
        if cb is None or self.wrap:
            return
        view_w = max(1, self._w - _PAD_X * 2)
        total_w = max(view_w, self._max_x_px)
        first = max(0.0, min(1.0, self._scroll_x_px / total_w))
        last = max(first, min(1.0, (self._scroll_x_px + view_w) / total_w))
        cb(first, last)

    def yview(self, *args: Any) -> Any:
        total = self._visible_count()
        rows = self._rows_per_page()
        if not args:
            if total <= 0:
                return (0.0, 1.0)
            first = max(0.0, min(1.0, self._scroll_vis_top / total))
            last = min(1.0, (self._scroll_vis_top + rows) / total)
            return (first, last)
        cmd = str(args[0])
        if cmd == "moveto":
            frac = float(args[1])
            self._scroll_vis_top = int(round(frac * max(0, total)))
            self._clamp_scroll()
        elif cmd == "scroll":
            amount = int(args[1])
            unit = str(args[2]) if len(args) > 2 else "units"
            step = amount * (rows if unit == "pages" else 3)
            self._scroll_vis_top = max(0, self._scroll_vis_top + step)
            self._clamp_scroll()
        self._following = self._is_at_bottom()
        self._notify_yscroll()
        self.invalidate()
        return None

    def xview(self, *args: Any) -> Any:
        if self.wrap:
            return (0.0, 1.0) if not args else None
        view_w = max(1, self._w - _PAD_X * 2)
        total_w = max(view_w, self._max_x_px)
        if not args:
            return (
                self._scroll_x_px / total_w,
                min(1.0, (self._scroll_x_px + view_w) / total_w),
            )
        cmd = str(args[0])
        if cmd == "moveto":
            frac = float(args[1])
            self._scroll_x_px = int(round(frac * total_w))
        elif cmd == "scroll":
            amount = int(args[1])
            unit = str(args[2]) if len(args) > 2 else "units"
            step = amount * (view_w if unit == "pages" else self.char_w * 4)
            self._scroll_x_px += step
        self._scroll_x_px = max(0, min(self._scroll_x_px, total_w - view_w))
        self._notify_xscroll()
        self.invalidate()
        return None

    # -- 選択・コピー・座標変換 ----------------------------------------------

    def _measure_px(self, text: str) -> int:
        if not text:
            return 0
        sz = _SIZE()
        _gdi32.GetTextExtentPoint32W(self._memdc, text, len(text), ctypes.byref(sz))
        return int(sz.cx)

    def _char_index_at_px(self, text: str, target_px: int) -> int:
        """実描画幅に対する二分探索で文字インデックスを返す。"""
        if target_px <= 0 or not text:
            return 0
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._measure_px(text[:mid]) <= target_px:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def _hit_test(self, x: int, y: int) -> tuple[int, int] | None:
        total = self._visible_count()
        if total == 0:
            return None
        target_row = max(0, (y - _PAD_Y) // max(1, self.line_h))
        row = 0
        pos = self._scroll_vis_top
        while pos < total:
            idx = self._line_idx_at_vis(pos)
            if idx is None:
                break
            line = self._lines[idx]
            full = line.full_text(self.show_time)
            spans = self._line_spans(line)
            for s, e in spans:
                if row == target_row:
                    seg = full[s:e]
                    px = x - _PAD_X + self._scroll_x_px
                    return (idx, s + self._char_index_at_px(seg, px))
                row += 1
            pos += 1
        last_idx = self._line_idx_at_vis(total - 1)
        if last_idx is None:
            return None
        return (last_idx, len(self._lines[last_idx].full_text(self.show_time)))

    def line_at(self, x: int, y: int) -> int:
        hit = self._hit_test(x, y)
        if hit is None:
            return 1
        return hit[0] + 1

    def _normalized_selection(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self._sel_anchor is None or self._sel_active is None:
            return None
        if self._sel_anchor == self._sel_active:
            return None
        a, b = self._sel_anchor, self._sel_active
        return (a, b) if a <= b else (b, a)

    def selection_ranges(self) -> tuple[str, ...]:
        sel = self._normalized_selection()
        if sel is None:
            return ()
        (l1, c1), (l2, c2) = sel
        return (f"{l1 + 1}.{c1}", f"{l2 + 1}.{c2}")

    def selected_text(self) -> str:
        sel = self._normalized_selection()
        if sel is None:
            return ""
        (l1, c1), (l2, c2) = sel
        parts: list[str] = []
        for idx in range(max(0, l1), min(len(self._lines), l2 + 1)):
            txt = self._lines[idx].full_text(self.show_time)
            if idx == l1 and idx == l2:
                parts.append(txt[c1:c2])
            elif idx == l1:
                parts.append(txt[c1:])
            elif idx == l2:
                parts.append(txt[:c2])
            else:
                parts.append(txt)
        return "\n".join(parts)

    def _copy_selection(self) -> None:
        txt = self.selected_text()
        if not txt:
            return
        try:
            self.host.clipboard_clear()
            self.host.clipboard_append(txt)
        except tk.TclError:
            pass

    def _select_all(self) -> None:
        if not self._lines:
            return
        last_idx = len(self._lines) - 1
        self._sel_anchor = (0, 0)
        self._sel_active = (
            last_idx,
            len(self._lines[last_idx].full_text(self.show_time)),
        )
        self.invalidate()

    # -- 検索 / ジャンプ -----------------------------------------------------

    def set_jump_line(self, line_no_1based: int | None) -> None:
        self._jump_line = line_no_1based
        self.invalidate()

    def next_tagged(self, tag: str) -> int | None:
        if not tag.startswith("lv_") or not self._lines:
            return None
        level = tag[3:]
        start = (
            self._jump_line if self._jump_line is not None else self._scroll_vis_top + 1
        )
        n = len(self._lines)
        for offset in range(n):
            idx = (start + offset) % n
            if self._lines[idx].level == level and level not in self._hidden_levels:
                return idx + 1
        return None

    def find(self, pattern: str, backwards: bool = False) -> tuple[int, int]:
        if not pattern:
            self.clear_find()
            return 0, 0
        if (
            pattern == self._hit_pattern
            and self._hit_version == self._content_version
            and self._hits
        ):
            step = -1 if backwards else 1
            self._hit_index = (self._hit_index + step) % len(self._hits)
            self.scroll_to_line(self._hits[self._hit_index][0] + 1)
            return self._hit_index + 1, len(self._hits)

        prev = (
            self._hits[self._hit_index]
            if 0 <= self._hit_index < len(self._hits)
            else None
        )
        self._hits = []
        self._hits_by_line = {}
        self._hit_index = -1
        needle = pattern.lower()
        nlen = len(needle)
        hidden = self._hidden_levels
        for idx, line in enumerate(self._lines):
            if line.level in hidden:
                continue
            txt = line.full_text(self.show_time)
            low = txt.lower()
            pos = 0
            while len(self._hits) < _MAX_HITS:
                found = low.find(needle, pos)
                if found < 0:
                    break
                hit = (idx, found, found + nlen)
                self._hits.append(hit)
                self._hits_by_line.setdefault(idx, []).append(hit)
                pos = found + nlen
            if len(self._hits) >= _MAX_HITS:
                break
        self._hit_pattern = pattern
        self._hit_version = self._content_version
        if not self._hits:
            self.invalidate()
            return 0, 0
        if prev is None:
            origin = self._line_idx_at_vis(self._scroll_vis_top) or 0
            cand = [i for i, h in enumerate(self._hits) if h[0] >= origin]
            pick = cand[0] if cand else 0
            if backwards:
                pick = (pick - 1) % len(self._hits)
        elif backwards:
            before = [i for i, h in enumerate(self._hits) if h < prev]
            pick = before[-1] if before else len(self._hits) - 1
        else:
            after = [i for i, h in enumerate(self._hits) if h > prev]
            pick = after[0] if after else 0
        self._hit_index = pick
        self.scroll_to_line(self._hits[pick][0] + 1)
        return pick + 1, len(self._hits)

    def clear_find(self) -> None:
        self._hits = []
        self._hits_by_line = {}
        self._hit_index = -1
        self._hit_pattern = ""
        self._hit_version = -1
        self.invalidate()

    # -- Win32 描画 ----------------------------------------------------------

    def _fill_rect_color(self, x0: int, y0: int, x1: int, y1: int, color: int) -> None:
        if x1 <= x0 or y1 <= y0:
            return
        rc = _RECT(x0, y0, x1, y1)
        _user32.FillRect(self._memdc, ctypes.byref(rc), self._brush_for(color))

    def set_empty_hint(self, hint: str) -> None:
        self.empty_hint = str(hint or "")
        if not self._lines:
            self.invalidate()

    def _paint(self) -> None:
        mdc = self._memdc
        w, h = self._w, self._h
        theme = self._theme
        self._fill_rect_color(0, 0, w, h, theme.bg)

        total = self._visible_count()
        if total == 0:
            if self.empty_hint:
                _gdi32.SetTextColor(mdc, theme.ts)
                # 複数行の案内文も中央揃えで描画する（HWND の上に Tk Label を重ねない）。
                hint_lines = self.empty_hint.splitlines() or [self.empty_hint]
                total_h = len(hint_lines) * self.line_h
                y0 = max(_PAD_Y, (h - total_h) // 2)
                for line_s in hint_lines:
                    lw = self._measure_px(line_s)
                    x0 = max(_PAD_X, (w - lw) // 2)
                    _gdi32.ExtTextOutW(mdc, x0, y0, 0, None, line_s, len(line_s), None)
                    y0 += self.line_h
            return
        rows = self._rows_per_page() + 1
        sel = self._normalized_selection()
        cur_hit = (
            self._hits[self._hit_index]
            if 0 <= self._hit_index < len(self._hits)
            else None
        )
        max_x_seen = self._max_x_px
        y = _PAD_Y
        row = 0
        pos = self._scroll_vis_top
        line_h = self.line_h
        x_off = _PAD_X - self._scroll_x_px

        while pos < total and row < rows:
            idx = self._line_idx_at_vis(pos)
            if idx is None:
                break
            line = self._lines[idx]
            ts_str = (format_time(line.ts) + " ") if self.show_time else ""
            mark = LEVEL_MARKS.get(line.level, "")
            body = line.body or " "
            badge = f" ×{line.count}" if line.count > 1 else ""
            full = f"{ts_str}{mark}{body}{badge}"
            ts_end = len(ts_str)
            body_end = len(ts_str) + len(mark) + len(body)
            lv_fg = theme.fg_for(line.level)
            lv_bg = theme.bg_for(line.level)
            is_jump = self._jump_line == idx + 1
            line_hits = self._hits_by_line.get(idx)

            spans = self._line_spans(line)
            if not self.wrap:
                px_w = self._measure_px(full) + _PAD_X * 2
                if px_w > max_x_seen:
                    max_x_seen = px_w

            for s, e in spans:
                if row >= rows:
                    break
                y_bot = y + line_h
                # 行背景（ジャンプ強調 > レベル背景）
                if is_jump:
                    self._fill_rect_color(0, y, w, y_bot, theme.jump_bg)
                elif lv_bg is not None:
                    self._fill_rect_color(0, y, w, y_bot, lv_bg)

                seg = full[s:e]
                # 検索ハイライト背景
                if line_hits:
                    for h_tuple in line_hits:
                        _, hs, he = h_tuple
                        os_ = max(s, hs)
                        oe_ = min(e, he)
                        if os_ < oe_:
                            hx0 = x_off + self._measure_px(full[s:os_])
                            hx1 = x_off + self._measure_px(full[s:oe_])
                            hbg = (
                                theme.hit_cur_bg if h_tuple == cur_hit else theme.hit_bg
                            )
                            self._fill_rect_color(hx0, y, hx1, y_bot, hbg)

                # 選択範囲背景
                if sel is not None:
                    (sl1, sc1), (sl2, sc2) = sel
                    if sl1 <= idx <= sl2:
                        cs = sc1 if idx == sl1 else 0
                        ce = sc2 if idx == sl2 else len(full)
                        os_ = max(s, cs)
                        oe_ = min(e, ce)
                        if os_ < oe_:
                            sx0 = x_off + self._measure_px(full[s:os_])
                            sx1 = x_off + self._measure_px(full[s:oe_])
                            self._fill_rect_color(sx0, y, sx1, y_bot, theme.sel_bg)

                # テキスト描画（ts / mark+body / badge の最大 3 セグメント）
                if seg:
                    x_cur = x_off
                    # 1. タイムスタンプ
                    if s < ts_end:
                        t_end = min(e, ts_end)
                        part = full[s:t_end]
                        _gdi32.SetTextColor(mdc, theme.ts)
                        _gdi32.ExtTextOutW(
                            mdc, x_cur, y + 1, 0, None, part, len(part), None
                        )
                        x_cur += self._measure_px(part)
                    # 2. マーク + 本文
                    b_start = max(s, ts_end)
                    b_end = min(e, body_end)
                    if b_start < b_end:
                        part = full[b_start:b_end]
                        _gdi32.SetTextColor(mdc, lv_fg)
                        _gdi32.ExtTextOutW(
                            mdc, x_cur, y + 1, 0, None, part, len(part), None
                        )
                        x_cur += self._measure_px(part)
                    # 3. 繰り返しバッジ（×N）
                    if e > body_end:
                        g_start = max(s, body_end)
                        part = full[g_start:e]
                        bw = self._measure_px(part)
                        self._fill_rect_color(
                            x_cur + 2, y + 2, x_cur + bw + 2, y_bot - 2, theme.badge_bg
                        )
                        _gdi32.SetTextColor(mdc, theme.badge_fg)
                        _gdi32.ExtTextOutW(
                            mdc, x_cur, y + 1, 0, None, part, len(part), None
                        )

                # 検索ハイライト・選択範囲の文字色を上書き描画（背景と同化させない）
                if line_hits:
                    for h_tuple in line_hits:
                        _, hs, he = h_tuple
                        os_ = max(s, hs)
                        oe_ = min(e, he)
                        if os_ < oe_:
                            hx0 = x_off + self._measure_px(full[s:os_])
                            hfg = (
                                theme.hit_cur_fg if h_tuple == cur_hit else theme.hit_fg
                            )
                            hpart = full[os_:oe_]
                            _gdi32.SetTextColor(mdc, hfg)
                            _gdi32.ExtTextOutW(
                                mdc, hx0, y + 1, 0, None, hpart, len(hpart), None
                            )
                if sel is not None:
                    (sl1, sc1), (sl2, sc2) = sel
                    if sl1 <= idx <= sl2:
                        cs = sc1 if idx == sl1 else 0
                        ce = sc2 if idx == sl2 else len(full)
                        os_ = max(s, cs)
                        oe_ = min(e, ce)
                        if os_ < oe_:
                            sx0 = x_off + self._measure_px(full[s:os_])
                            spart = full[os_:oe_]
                            _gdi32.SetTextColor(mdc, theme.sel_fg)
                            _gdi32.ExtTextOutW(
                                mdc, sx0, y + 1, 0, None, spart, len(spart), None
                            )

                y += line_h
                row += 1
            pos += 1

        if max_x_seen != self._max_x_px and not self.wrap:
            self._max_x_px = max_x_seen
            self._pending_scroll_sync = True

    def _make_tk_event(self, x: int, y: int, delta: int = 0) -> Any:
        pt = _POINT(x, y)
        _user32.ClientToScreen(self.hwnd, ctypes.byref(pt))
        return SimpleNamespace(
            x=x,
            y=y,
            x_root=int(pt.x),
            y_root=int(pt.y),
            delta=delta,
            widget=self.host,
        )

    def _handle_message(self, msg: int, wparam: int, lparam: int) -> int | None:
        if msg == _WM_ERASEBKGND:
            return 1
        if msg == _WM_PAINT:
            ps = _PAINTSTRUCT()
            hdc = _user32.BeginPaint(self.hwnd, ctypes.byref(ps))
            self._paint()
            _gdi32.BitBlt(hdc, 0, 0, self._w, self._h, self._memdc, 0, 0, _SRCCOPY)
            _user32.EndPaint(self.hwnd, ctypes.byref(ps))
            return 0
        if msg == _WM_SETCURSOR:
            cid = _IDC_HAND if self._cursor_name == "hand2" else _IDC_IBEAM
            _user32.SetCursor(_user32.LoadCursorW(None, ctypes.c_void_p(cid)))
            return 1
        if msg == _WM_SETFOCUS:
            self._ui_events.append(("<FocusIn>", self._make_tk_event(0, 0)))
            return 0
        if msg == _WM_LBUTTONDOWN:
            x, y = _low_signed(lparam), _high_signed(lparam)
            _user32.SetFocus(self.hwnd)
            _user32.SetCapture(self.hwnd)
            ev = self._make_tk_event(x, y)
            self._ui_events.append(("<ButtonPress-1>", ev))
            hit = self._hit_test(x, y)
            self._sel_anchor = hit
            self._sel_active = hit
            self._dragging = True
            self.invalidate()
            return 0
        if msg == _WM_MOUSEMOVE:
            if self._dragging:
                x, y = _low_signed(lparam), _high_signed(lparam)
                hit = self._hit_test(x, y)
                if hit != self._sel_active:
                    self._sel_active = hit
                    self.invalidate()
            return 0
        if msg == _WM_LBUTTONUP:
            if self._dragging:
                self._dragging = False
                _user32.ReleaseCapture()
                x, y = _low_signed(lparam), _high_signed(lparam)
                hit = self._hit_test(x, y)
                self._sel_active = hit
                ev = self._make_tk_event(x, y)
                self._ui_events.append(("<ButtonRelease-1>", ev))
                if (
                    self._normalized_selection() is None
                    and self.on_activate is not None
                    and hit is not None
                ):
                    self._pending_activate = self.abs_of(hit[0] + 1)
                self.invalidate()
            return 0
        if msg == _WM_RBUTTONUP:
            x, y = _low_signed(lparam), _high_signed(lparam)
            ev = self._make_tk_event(x, y)
            self._ui_events.append(("<Button-3>", ev))
            return 0
        if msg == _WM_MOUSEWHEEL:
            delta = _high_signed(wparam)
            keys = wparam & 0xFFFF
            if keys & _MK_CONTROL:
                ev = self._make_tk_event(0, 0, delta=delta)
                self._ui_events.append(("<Control-MouseWheel>", ev))
                return 0
            step = -3 if delta > 0 else 3
            self._scroll_vis_top = max(0, self._scroll_vis_top + step)
            self._clamp_scroll()
            self._following = self._is_at_bottom()
            self._pending_scroll_sync = True
            self.invalidate()
            return 0
        if msg == _WM_KEYDOWN:
            ctrl = bool(_user32.GetKeyState(_VK_CONTROL) & 0x8000)
            vk = wparam
            if ctrl and vk == ord("C"):
                self._pending_copy = True
                return 0
            if ctrl and vk == ord("A"):
                self._select_all()
                return 0
            if ctrl and vk in (_VK_OEM_PLUS, _VK_ADD):
                self._ui_events.append(("<Control-plus>", self._make_tk_event(0, 0)))
                return 0
            if ctrl and vk in (_VK_OEM_MINUS, _VK_SUBTRACT):
                self._ui_events.append(("<Control-minus>", self._make_tk_event(0, 0)))
                return 0
            if ctrl and vk in (_VK_0, _VK_NUMPAD0):
                self._ui_events.append(("<Control-0>", self._make_tk_event(0, 0)))
                return 0
            rows = self._rows_per_page()
            if vk == _VK_UP:
                self._scroll_vis_top = max(0, self._scroll_vis_top - 1)
            elif vk == _VK_DOWN:
                self._scroll_vis_top += 1
            elif vk == _VK_PRIOR:
                self._scroll_vis_top = max(0, self._scroll_vis_top - rows)
            elif vk == _VK_NEXT:
                self._scroll_vis_top += rows
            elif vk == _VK_HOME:
                self._scroll_vis_top = 0
            elif vk == _VK_END:
                self._scroll_to_bottom_internal()
            else:
                return None
            self._clamp_scroll()
            self._following = self._is_at_bottom()
            self._pending_scroll_sync = True
            self.invalidate()
            return 0
        return None
