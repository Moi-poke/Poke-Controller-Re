"""Phase 3: ext 互換プレビュー描画・popupImage・SwitchKeyboard の単体検査.

実機・カメラ不要。3 面オーバーレイ契約・CaptureAreaProxy 委譲・BCON キーボード送出・
終了時クリーンアップ解放まで検証する。
"""

from __future__ import annotations

import tkinter as tk
from typing import Any

import numpy as np
import pytest
from Commands.Keys import KeyPress
from Commands.PythonCommandBase import ImageProcPythonCommand, PythonCommand
from Commands.SwitchKeyboard import KEY, build_boot_report, resolve_key_spec
from pokecon.domain.gdi_surface import GdiSurface
from pokecon.domain.preview_renderer import (
    TK_COLORREF,
    OverlayRectItem,
    OverlayState,
    OverlayTextItem,
    RectState,
    colorref_from_name,
)
from pokecon.domain.serial import bcon_keyboard
from pokecon.ui.photo_surface import PhotoImageSurface
from pokecon.ui.preview.preview_overlay_tools import PreviewOverlayToolsMixin
from pokecon.ui.preview.serial_sender_guard import CaptureAreaProxy


class _FakePreview(PreviewOverlayToolsMixin):
    """Tk の after / after_cancel だけを擬似時計で模倣するプレビュー受け皿."""

    def __init__(self) -> None:
        self._timers: dict[str, Any] = {}
        self._seq = 0
        self.cancelled: list[str] = []
        self.popups: list[tuple[tuple[int, ...], str]] = []

    def after(self, ms: int, func: Any = None, *args: Any) -> str:
        _ = (ms, args)
        self._seq += 1
        token = f"timer_{self._seq}"
        self._timers[token] = func
        return token

    def after_cancel(self, timer_id: str) -> None:
        self.cancelled.append(timer_id)
        self._timers.pop(timer_id, None)

    def fire(self, timer_id: str) -> None:
        fn = self._timers.pop(timer_id, None)
        if callable(fn):
            fn()

    def popupImage(self, image_bgr: Any, title: str = "image") -> Any:
        self.popups.append((tuple(image_bgr.shape), title))
        return None


class _FakeInbox:
    def __init__(self) -> None:
        self.jobs: list[Any] = []

    def post(self, fn: Any) -> None:
        self.jobs.append(fn)

    def drain(self) -> None:
        while self.jobs:
            fn = self.jobs.pop(0)
            fn()


class _FakeCam:
    def __init__(self, frame: np.ndarray) -> None:
        self._frame = frame

    def readFrame(self, copy: bool = False) -> np.ndarray:
        return self._frame.copy() if copy else self._frame


class _ImageCmd(ImageProcPythonCommand):
    def do(self) -> None:
        pass


class _FakeKeyboardTransport:
    def __init__(self, *, ok: bool = True) -> None:
        self.reports: list[bytes] = []
        self.ok = ok

    def send_keyboard(self, report: bytes) -> bool:
        self.reports.append(bytes(report))
        return self.ok


class _DummySender:
    def __init__(self, transport: Any = None) -> None:
        self.transport = transport
        self.rows: list[str] = []

    def writeRow(self, row: str, is_show: bool = True) -> None:
        _ = is_show
        self.rows.append(row)


class _KbCmd(PythonCommand):
    def __init__(self, transport: Any = None) -> None:
        super().__init__()
        self.waits: list[float] = []
        self.ser = _DummySender(transport=transport)
        self.keys = KeyPress(self.ser)

    def do(self) -> None:
        pass

    def wait(self, wait: float = 0.0) -> None:
        self.waits.append(float(wait))


# ---------------------------------------------------------------------------
# Color & OverlayState / 3 面レンダラ契約
# ---------------------------------------------------------------------------


def test_colorref_from_name_supports_names_and_hex() -> None:
    assert colorref_from_name("orange") == 0x0000A5FF
    assert colorref_from_name("BLUE") == 0x00FF0000
    assert colorref_from_name("#112233") == 0x00332211
    assert colorref_from_name("#f0a") == 0x00AA00FF
    assert colorref_from_name("unknown_color", default=0x00ABCDEF) == 0x00ABCDEF
    assert colorref_from_name(0x00123456) == 0x00123456


def test_gdi_has_overlay_detects_extra_rects_and_texts() -> None:
    assert GdiSurface._has_overlay(OverlayState()) is False
    with_rect = OverlayState(
        extra_rects=(OverlayRectItem(tag="r1", inner=RectState(0, 0, 10, 10, True)),)
    )
    with_text = OverlayState(
        extra_texts=(OverlayTextItem(tag="t1", x=10, y=20, text="hello"),)
    )
    assert GdiSurface._has_overlay(with_rect) is True
    assert GdiSurface._has_overlay(with_text) is True


def test_display_rectangle_and_text_lifecycle_and_proxy_marshal() -> None:
    preview = _FakePreview()
    inbox = _FakeInbox()
    proxy = CaptureAreaProxy(root=object(), target=preview, inbox=inbox)
    frame = np.zeros((100, 160, 3), dtype=np.uint8)
    cmd = _ImageCmd(_FakeCam(frame), gui=proxy)

    # 2 つのタグ付き矩形を追加（片方は ms=0 常駐、もう片方はタイマー付き）
    cmd.displayRectangle(
        (10, 20), 30, 40, tag="box_a", ms=1500, color=["green", "orange"]
    )
    cmd.displayRectangle((50, 60), 20, 15, tag="box_b", ms=0, color="#ff0080")
    inbox.drain()

    rects = preview._extra_rects_state()
    assert [r.tag for r in rects] == ["box_a", "box_b"]
    assert rects[0].inner == RectState(10, 20, 40, 60, True)
    assert rects[0].color == TK_COLORREF["green"]
    assert rects[0].outer_color == colorref_from_name("orange")
    assert rects[1].color == 0x008000FF

    # 同じ tag で上書きすると旧タイマーがキャンセルされる
    first_timer = preview._extra_rect_timers["box_a"]
    cmd.displayRectangle((12, 22), 30, 40, tag="box_a", ms=500, color="cyan")
    inbox.drain()
    assert first_timer in preview.cancelled
    new_timer = preview._extra_rect_timers["box_a"]
    preview.fire(new_timer)
    assert [r.tag for r in preview._extra_rects_state()] == ["box_b"]

    # 全消去
    cmd.deleteRectangle()
    inbox.drain()
    assert preview._extra_rects_state() == ()

    # テキスト描画・タグ削除・全削除
    cmd.displayText((15, 25), "Count: 3", tag="cnt", ms=0, fontsize=24, color="yellow")
    cmd.displayText((15, 55), "Status: OK", tag="st", ms=1000, color="white")
    inbox.drain()
    texts = preview._extra_texts_state()
    assert [(t.tag, t.text, t.x, t.y, t.fontsize) for t in texts] == [
        ("cnt", "Count: 3", 15, 25, 24),
        ("st", "Status: OK", 15, 55, 20),
    ]
    cmd.deleteText("cnt")
    inbox.drain()
    assert [t.tag for t in preview._extra_texts_state()] == ["st"]
    cmd.deleteText()
    inbox.drain()
    assert preview._extra_texts_state() == ()


def test_photo_surface_draws_extra_rects_and_texts_on_canvas(
    tk_root: tk.Tk,
) -> None:
    """PhotoImageSurface._draw_overlay が extra_rects / extra_texts を Canvas へ描く."""
    host = tk.Toplevel(tk_root)
    host.withdraw()
    canvas = tk.Canvas(host, width=640, height=360)
    try:
        surface = PhotoImageSurface(host)
        surface._canvas = canvas
        surface._dest = (0, 0, 640, 360)
        overlay = OverlayState(
            extra_rects=(
                OverlayRectItem(
                    tag="r1",
                    outer=RectState(9, 19, 101, 81, True),
                    inner=RectState(10, 20, 100, 80, True),
                    color=TK_COLORREF["green"],
                    outer_color=colorref_from_name("orange"),
                ),
            ),
            extra_texts=(
                OverlayTextItem(
                    tag="t1",
                    x=20,
                    y=30,
                    text="テスト表示",
                    font="Arial",
                    fontsize=20,
                    color=TK_COLORREF["yellow"],
                ),
            ),
        )
        surface._draw_overlay(canvas, overlay)
        items = canvas.find_withtag("overlay")
        types: list[str] = [str(canvas.type(item)) for item in items]
        assert types.count("rectangle") == 2
        assert types.count("text") == 1
    finally:
        canvas.destroy()
        host.destroy()


def test_popup_image_crops_and_delegates_to_gui_or_headless() -> None:
    frame = np.zeros((90, 120, 3), dtype=np.uint8)
    frame[10:40, 20:60] = (1, 2, 3)

    # GUI あり（Proxy 経由）
    preview = _FakePreview()
    inbox = _FakeInbox()
    proxy = CaptureAreaProxy(root=object(), target=preview, inbox=inbox)
    cmd = _ImageCmd(_FakeCam(frame), gui=proxy)
    img = cmd.popupImage(crop_fmt=2, crop=[20, 10, 40, 30], title="確認")
    inbox.drain()
    assert img.shape == (30, 40, 3)
    assert preview.popups == [((30, 40, 3), "確認")]

    # GUI なし（ヘッドレスでも落ちない）
    headless = _ImageCmd(_FakeCam(frame), gui=None)
    img2 = headless.popupImage(crop_fmt=2, crop=[20, 10, 40, 30], title="headless")
    assert img2.shape == (30, 40, 3)


def test_display_validation_errors() -> None:
    cmd = _ImageCmd(_FakeCam(np.zeros((40, 40, 3), dtype=np.uint8)))
    with pytest.raises(ValueError, match="max_loc"):
        cmd.displayRectangle((10,), 20, 20)
    with pytest.raises(ValueError, match="0 以上"):
        cmd.displayRectangle((10, 10), -5, 20)
    with pytest.raises(ValueError, match="position"):
        cmd.displayText((10, 20, 30), "bad")


# ---------------------------------------------------------------------------
# Commands.SwitchKeyboard & KeyboardMixin
# ---------------------------------------------------------------------------


def test_resolve_key_spec_and_boot_report() -> None:
    assert resolve_key_spec(KEY.ENTER) == (0, 0x28)
    assert resolve_key_spec(KEY.LEFT_SHIFT) == (0x02, 0)
    assert resolve_key_spec("a") == (0, 0x04)
    assert resolve_key_spec("A") == (0x02, 0x04)
    assert resolve_key_spec("enter") == (0, 0x28)
    assert build_boot_report(0x02, [KEY.A, KEY.B]) == bytes(
        (0x02, 0, 0x04, 0x05, 0, 0, 0, 0)
    )
    with pytest.raises(ValueError, match="未対応"):
        resolve_key_spec("UNKNOWN_KEY_NAME")


def test_keyboard_press_release_type_and_cleanup() -> None:
    transport = _FakeKeyboardTransport()
    cmd = _KbCmd(transport=transport)

    assert cmd.KeyBoard_Init(interval=0.03) is True
    assert transport.reports[-1] == bcon_keyboard.NEUTRAL

    # Shift + A 同時押し → A 解放 → 全解放
    assert cmd.PressKey(KEY.LEFT_SHIFT) is True
    assert transport.reports[-1] == bytes((0x02, 0, 0, 0, 0, 0, 0, 0))
    assert cmd.PressKey(KEY.A) is True
    assert transport.reports[-1] == bytes((0x02, 0, 0x04, 0, 0, 0, 0, 0))
    assert cmd.ReleaseKey(KEY.A) is True
    assert transport.reports[-1] == bytes((0x02, 0, 0, 0, 0, 0, 0, 0))

    # 押しっぱなしのまま _cleanup に入っても必ず NEUTRAL が送られる
    cmd._cleanup(cmd.ser)
    assert transport.reports[-1] == bcon_keyboard.NEUTRAL


def test_type_key_string_and_stringln(capsys: pytest.CaptureFixture[str]) -> None:
    transport = _FakeKeyboardTransport()
    cmd = _KbCmd(transport=transport)
    cmd.KeyBoard_Init(interval=0.02)
    transport.reports.clear()

    assert cmd.TypeKey(KEY.TAB, show_value=True) is True
    assert "TypeKey" in capsys.readouterr().out
    assert transport.reports == [
        bytes((0, 0, int(KEY.TAB), 0, 0, 0, 0, 0)),
        bcon_keyboard.NEUTRAL,
    ]

    transport.reports.clear()
    assert cmd.TypeStringln("Ab") is True
    # 'A' (Shift+a), neutral, 'b', neutral, cleanup neutral, Enter, neutral
    assert bytes((0x02, 0, 0x04, 0, 0, 0, 0, 0)) in transport.reports
    assert bytes((0x00, 0, 0x05, 0, 0, 0, 0, 0)) in transport.reports
    assert bytes((0x00, 0, int(KEY.ENTER), 0, 0, 0, 0, 0)) in transport.reports
    assert transport.reports[-1] == bcon_keyboard.NEUTRAL


def test_keyboard_on_unsupported_transport_returns_false_without_crash() -> None:
    cmd = _KbCmd(transport=None)
    assert cmd.KeyBoard_Init() is False
    assert cmd.PressKey(KEY.A) is False
    assert cmd.TypeString("abc") is False
    # 未対応文字は送信前に ValueError で弾く
    with pytest.raises(ValueError, match="未対応"):
        cmd.TypeString("日本語")
