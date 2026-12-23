"""プレビュー描画の契約層。tkinter にも PIL にも触れない。

Canvas の項目は廃止し、オーバーレイは不変データとして renderer へ渡す。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable

import numpy as np

#: Tk の色名 → Win32 ``COLORREF`` (``0x00BBGGRR``)。
#: Tk 内部形 ``0x00RRGGBB`` とは赤・青が逆。変換はこの境界で一度だけ行う。
TK_COLORREF: Final[dict[str, int]] = {
    "black": 0x00000000,
    "white": 0x00FFFFFF,
    "red": 0x000000FF,
    "green": 0x0000FF00,
    "blue": 0x00FF0000,
    "yellow": 0x0000FFFF,
    "cyan": 0x00FFFF00,
    "magenta": 0x00FF00FF,
}


@dataclass(frozen=True, slots=True)
class SelfTestResult:
    """起動時 1 回の自己検査の結果（GDI / SDL / Photo 共通）。"""

    outcome: str
    fully_occluded: bool | None = False
    clip_box: tuple[int, int, int, int] = (0, 0, 0, 0)


@dataclass(frozen=True, slots=True)
class RenderResult:
    """1 回の描画操作の結果。例外にしないので mainloop は生き残る。"""

    ok: bool
    elapsed_ns: int
    detail: str = ""


@dataclass(frozen=True, slots=True)
class StickState:
    """スティックの外周円とノブ。押下中も外周円は動かない。"""

    active: bool = False
    center_x: int = 0
    center_y: int = 0
    radius: int = 0
    knob_x: int = 0
    knob_y: int = 0


@dataclass(frozen=True, slots=True)
class RectState:
    """範囲枠。Tk と同じ包含端の座標をそのまま持つ。"""

    x0: int = 0
    y0: int = 0
    x1: int = 0
    y1: int = 0
    visible: bool = False


@dataclass(frozen=True, slots=True)
class ImgRectState:
    """認識枠。外（白）と内（色付き）を 1 枚ずつ持つ。"""

    outer: RectState = RectState()
    inner: RectState = RectState()
    visible: bool = False
    color: int = 0


@dataclass(frozen=True, slots=True)
class BadgeState:
    """プレビュー左上の状態バッジ（背景・文字色は Win32 COLORREF）。"""

    text: str = ""
    background: int = 0x00303030
    foreground: int = 0x00FFFFFF
    visible: bool = False


@dataclass(frozen=True, slots=True)
class OverlayState:
    """1 フレームの上に描く全てのオーバーレイ。"""

    left_stick: StickState = StickState()
    right_stick: StickState = StickState()
    guide: RectState = RectState()
    img_rect: ImgRectState = ImgRectState()
    badge: BadgeState = BadgeState()


@runtime_checkable
class VideoRenderer(Protocol):
    """映像 1 枚とオーバーレイを描き、表示面へ出す契約。"""

    cross_thread_render: bool

    def attach(self, parent_hwnd: int, size: tuple[int, int]) -> None: ...

    def resize(self, size: tuple[int, int]) -> None: ...

    def compose(self, frame: np.ndarray, overlay: OverlayState) -> RenderResult: ...

    def recompose(self, overlay: OverlayState) -> RenderResult: ...

    def present(self) -> RenderResult: ...

    def release(self) -> None: ...

    def client_size(self) -> tuple[int, int]: ...
