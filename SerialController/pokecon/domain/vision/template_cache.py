"""Template image path resolution and LRU-cached imread."""

from __future__ import annotations

import functools
import sys
from os import path
from typing import Any

import numpy as np
from pokecon.domain.Camera import BASE_DIR, imread
from pokecon.domain.recovery import TemplateImageError

IMREAD_CACHE_SIZE = 128
TEMPLATE_PATH = path.normpath(path.join(BASE_DIR, "Template"))


def _resolve_template_path() -> str:
    facade = sys.modules.get("pokecon.domain.CommandVision")
    if facade is not None and hasattr(facade, "TEMPLATE_PATH"):
        return str(facade.TEMPLATE_PATH)
    return TEMPLATE_PATH


def _get_template_filespec(template_path: str) -> str:
    """テンプレート画像ファイルのパスを取得する。絶対パスならそのまま正規化して返す。"""
    if path.isabs(template_path):
        return path.normpath(template_path)
    return path.normpath(path.join(_resolve_template_path(), template_path))


@functools.lru_cache(maxsize=IMREAD_CACHE_SIZE)
def _imread_or_raise(template_path: str, flags: int) -> np.ndarray:
    """テンプレート画像を読み込む。失敗したら理由の分かる例外にする。"""
    filespec = _get_template_filespec(template_path)
    facade = sys.modules.get("pokecon.domain.CommandVision")
    reader = getattr(facade, "imread", imread) if facade is not None else imread
    image: Any = reader(filespec, flags)
    if image is None:
        tpl_root = _resolve_template_path()
        if not path.isfile(filespec):
            reason = "ファイルがありません"
            hint = (
                "画像は Template の下に相対パスで置きます"
                "（例: Template/my-pack/a.png）。"
                "配布物は `Template/<パッケージ名>/` に置く規約です。"
                "パスの書き間違いを直す場合は「中止」し、スクリプトを"
                "修正して再読み込み（F5）してから実行し直してください"
            )
        else:
            reason = "ファイルはありますが画像として読めません（破損・形式違い）"
            hint = (
                "別の画像ビューアで開けるか確かめ、開けない場合は作り直してください。"
                "直した画像で「再試行」できます"
            )
        raise TemplateImageError(
            f"テンプレート画像を読み込めませんでした（{reason}）: {filespec}"
            f"（指定: {template_path!r}）",
            hint=hint,
            path=filespec,
            root=tpl_root,
            reason=reason,
        )
    image.flags.writeable = False
    return image


def clear_template_cache() -> None:
    """テンプレート画像のキャッシュ（CPU 側）を捨てる。"""
    _imread_or_raise.cache_clear()
