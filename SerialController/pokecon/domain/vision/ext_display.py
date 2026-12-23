"""ext 互換のプレビュー描画・ポップアップ画像表示 Mixin（GUI 非依存・domain 層）.

実際の Tk/SDL/GDI 描画は ``self.gui``（CaptureAreaProxy 等）へ委譲する。
GUI が無い（CUI / ヘッドレス実行）場合は安全にスキップまたはログ出力のみ行う。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np
from loguru import logger


def _parse_point(value: Any, name: str) -> tuple[float, float]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{name} は (x, y) の2要素で指定してください: {value!r}")
    if len(value) != 2:
        raise ValueError(f"{name} は (x, y) の2要素で指定してください: {value!r}")
    try:
        return (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        raise ValueError(f"{name} の座標は数値で指定してください: {value!r}") from None


def _resolve_display_colors(color: Any) -> tuple[str, str]:
    """displayRectangle の ``color`` を ``(inner_color, outer_color)`` へ解決する."""
    if color is None:
        return ("blue", "white")
    if isinstance(color, str):
        inner = color.strip() or "blue"
        return (inner, "white")
    if isinstance(color, Sequence) and not isinstance(color, bytes):
        if len(color) == 0:
            return ("blue", "white")
        inner = str(color[0]).strip() or "blue"
        outer = (
            str(color[1]).strip()
            if len(color) >= 2 and str(color[1]).strip()
            else "white"
        )
        return (inner, outer)
    raise ValueError(f"color は色名文字列または2色シーケンスです: {color!r}")


class VisionDisplayMixin:
    """displayRectangle / deleteRectangle / displayText / deleteText / popupImage."""

    if TYPE_CHECKING:
        gui: Any

        def getCameraImage(
            self, crop_fmt: Any = "", crop: Any = None
        ) -> np.ndarray: ...

    def displayRectangle(
        self,
        max_loc: Sequence[int | float],
        width: int | float,
        height: int | float,
        tag: str | None = None,
        ms: int = 2000,
        color: Any = ("blue", "orange"),
    ) -> None:
        """プレビュー画面上にタグ付き矩形を描画する（ext 互換）."""
        x1, y1 = _parse_point(max_loc, "max_loc")
        try:
            w = float(width)
            h = float(height)
            ms_int = int(ms)
        except (TypeError, ValueError):
            raise ValueError(
                f"width / height / ms は数値で指定してください: {(width, height, ms)!r}"
            ) from None
        if w < 0 or h < 0:
            raise ValueError(f"width / height は 0 以上で指定してください: {(w, h)!r}")
        inner_color, outer_color = _resolve_display_colors(color)
        x2 = x1 + w
        y2 = y1 + h

        gui = getattr(self, "gui", None)
        if gui is None:
            return
        draw_fn = getattr(gui, "displayRectangle", None)
        if callable(draw_fn):
            draw_fn(
                x1,
                y1,
                x2,
                y2,
                tag="" if tag is None else str(tag),
                ms=ms_int,
                color=inner_color,
                outer_color=outer_color,
            )
            return
        img_rect = getattr(gui, "ImgRect", None)
        if callable(img_rect):
            img_rect(
                x1,
                y1,
                x2,
                y2,
                outline=inner_color,
                tag="" if tag is None else str(tag),
                ms=max(1, ms_int),
            )

    def deleteRectangle(self, tag: str | None = None) -> None:
        """displayRectangle で描いた矩形を消去する（tag=None で全消去）."""
        gui = getattr(self, "gui", None)
        if gui is None:
            return
        del_fn = getattr(gui, "deleteRectangle", None)
        if callable(del_fn):
            del_fn(tag)
            return
        fallback = getattr(gui, "deleteImageRect", None)
        if callable(fallback):
            fallback("" if tag is None else str(tag))

    def displayText(
        self,
        position: Sequence[int | float],
        txt: Any,
        tag: str | None = None,
        ms: int = 2000,
        font: str = "Arial",
        fontsize: int = 20,
        color: str = "black",
    ) -> None:
        """プレビュー画面上の任意位置にテキストを描画する（ext 互換）."""
        x, y = _parse_point(position, "position")
        try:
            size_int = max(8, int(fontsize))
            ms_int = int(ms)
        except (TypeError, ValueError):
            raise ValueError(
                f"fontsize / ms は整数で指定してください: {(fontsize, ms)!r}"
            ) from None

        gui = getattr(self, "gui", None)
        if gui is None:
            return
        draw_fn = getattr(gui, "displayText", None)
        if callable(draw_fn):
            draw_fn(
                x,
                y,
                str(txt),
                tag="" if tag is None else str(tag),
                ms=ms_int,
                font=str(font or ""),
                fontsize=size_int,
                color=str(color or "black"),
            )

    def deleteText(self, tag: str | None = None) -> None:
        """displayText で描いたテキストを消去する（tag=None で全消去）."""
        gui = getattr(self, "gui", None)
        if gui is None:
            return
        del_fn = getattr(gui, "deleteText", None)
        if callable(del_fn):
            del_fn(tag)

    def popupImage(
        self,
        crop_fmt: Any = "",
        crop: Any = None,
        title: str = "image",
    ) -> np.ndarray:
        """現在のカメラ画像（任意で切り抜き）を別ウィンドウで表示する（ext 互換）.

        GUI が無い環境では例外を出さず警告ログのみ残し、取得した BGR 画像を返す。
        """
        img = self.getCameraImage(crop_fmt=crop_fmt, crop=crop)
        gui = getattr(self, "gui", None)
        popup_fn = getattr(gui, "popupImage", None) if gui is not None else None
        if callable(popup_fn):
            popup_fn(img, title=str(title or "image"))
        else:
            logger.info(f"GUI が無いため popupImage({title!r}) の表示を省略しました。")
        return img
