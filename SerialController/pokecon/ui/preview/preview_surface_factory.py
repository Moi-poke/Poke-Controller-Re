"""Preview renderer factory and FPS validation."""

from __future__ import annotations

import os
import sys
from typing import Any, Final

from loguru import logger
from pokecon.domain.gdi_surface import GdiSurface
from pokecon.domain.preview_renderer import VideoRenderer
from pokecon.ui import WindowUtils

_INVALID_PREVIEW_FPS_MESSAGE: Final[str] = "FPS must be one of 5, 15, 30, 45, 60"
_SURFACE_CANDIDATES: Final[tuple[str, ...]] = ("sdl", "gdi", "photo")


def _facade_attr(name: str, default: Any) -> Any:
    """Resolve compat-facade attributes so monkeypatches on GuiAssets take effect."""
    facade = sys.modules.get("pokecon.ui.GuiAssets")
    return getattr(facade, name, default) if facade is not None else default


def _validated_preview_fps(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(_INVALID_PREVIEW_FPS_MESSAGE)
    try:
        fps = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(_INVALID_PREVIEW_FPS_MESSAGE) from exc
    if fps not in WindowUtils.FPS_VALUES:
        raise ValueError(_INVALID_PREVIEW_FPS_MESSAGE)
    return fps


def _photo_surface(host: Any) -> VideoRenderer:
    """最終手段の Canvas 面。ここだけは必ず作れる前提で最後に置く。"""
    from pokecon.ui.photo_surface import PhotoImageSurface

    return PhotoImageSurface(host)


def _build_named_surface(host: Any, name: str) -> VideoRenderer | None:
    """候補 1 つを組み立てる。この環境に無ければ None（次の候補が引き継ぐ）。"""
    if name == "sdl":
        from pokecon.domain.sdl_surface import SdlSurface

        try:
            return SdlSurface()
        except OSError as error:
            # SDL2 の実体が見つからない・読めない環境。起動は止めない。
            logger.warning("GPU 面（SDL）を作れないため次の面へ落とします: {}", error)
            return None
    if name == "gdi":
        if os.name != "nt":
            # GDI が無い環境で構築を試みない。CtypesGdiApi の OSError 捕捉は
            # 実行時の最終防衛として残すが、通常経路ではここで寄せる。
            logger.warning("この環境に GDI は無いため photo を使います")
            return None
        try:
            gdi_cls = _facade_attr("GdiSurface", GdiSurface)
            return gdi_cls()
        except OSError as error:
            # 名前で指定しても、この環境には GDI が無いことがある
            # （CtypesGdiApi が OSError を上げる）。ここで落とすと
            # mac/Linux の起動が壊れるので、必ず代替へ落とす。
            logger.warning("GDI の面を作れないため Canvas 実装に落とします: {}", error)
            return None
    photo_fn = _facade_attr("_photo_surface", _photo_surface)
    return photo_fn(host)


def _surface_order(renderer: str) -> list[str]:
    """``renderer`` から試す順を作る。

    ``auto`` は GPU → GDI → Canvas の順。明示された名前はそれを先頭にし、
    下位の面だけを控えに置く（gdi を選んだ人が勝手に GPU へ行かない）。
    """
    if renderer in WindowUtils.RENDERER_VALUES:
        name = renderer
    else:
        logger.warning("描画方式 '{}' は候補に無いため 'auto' として扱います", renderer)
        name = "auto"
    if name == "auto":
        return list(_SURFACE_CANDIDATES)
    fallbacks = {
        "sdl": ("gdi", "photo"),
        "gdi": ("photo",),
        "photo": (),
    }
    return [name, *fallbacks.get(name, ("photo",))]


def _create_preview_surface(host: Any, renderer: str = "auto") -> VideoRenderer:
    """指定の描画方式で面を作る。既定は GPU（SDL）で、無ければ下位へ落ちる。

    面の組み立てに失敗した場合はここで次の候補へ移る。組み立ては成功しても
    ``attach`` で繋げないことがある（GPU 無し・子窓を作れない）ので、その
    場合は ``CaptureArea`` が 1 段下の面へ切り替える。
    """
    build_fn = _facade_attr("_build_named_surface", _build_named_surface)
    photo_fn = _facade_attr("_photo_surface", _photo_surface)
    for name in _surface_order(renderer):
        surface = build_fn(host, name)
        if surface is not None:
            logger.info("プレビュー面を作成 surface={}", type(surface).__name__)
            return surface
    # ここへは来ない想定（photo は必ず作れる）。念のため落とさず返す。
    surface = photo_fn(host)
    logger.info("プレビュー面を作成 surface={}", type(surface).__name__)
    return surface
