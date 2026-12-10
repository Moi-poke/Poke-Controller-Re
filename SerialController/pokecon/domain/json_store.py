"""json_store.py - JSON 設定・履歴ファイルの共通原子的永続化ヘルパ。

プロファイル別パス生成・原子的書き込み（失敗時の一時ファイル削除込み）・
破損ファイルの `.corrupt-*` 退避を 1 箇所へ集約する。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from loguru import logger


def profile_path(base_path: str, profile: str = "") -> str:
    """ベースパスにプロファイル名（空ならそのまま）を差し込む。"""
    if not profile:
        return base_path
    root, ext = os.path.splitext(base_path)
    return f"{root}.{profile}{ext}"


def quarantine_corrupt(path: str | Path) -> str:
    """壊れたファイルを `.corrupt-YYYYMMDD_HHMMSS` へ退避し、移動先を返す。"""
    src = str(path)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = f"{src}.corrupt-{stamp}"
    try:
        os.replace(src, target)
    except OSError as exc:
        logger.warning(f"破損ファイルの退避に失敗: {exc}")
        return ""
    return target


def save_json_atomic(path: str | Path, data: Any, *, indent: int = 2) -> None:
    """一時ファイルへ書き出してから os.replace で原子的に置き換える。

    途中で例外が起きた場合は一時ファイルを確実に削除してから送出する。
    """
    dst = str(path)
    directory = os.path.dirname(dst)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory or ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=indent)
        os.replace(tmp, dst)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
