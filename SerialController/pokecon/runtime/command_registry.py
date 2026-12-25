#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""command_registry.py - ロード済み Python コマンドの公開名前解決レジストリ（GUI 非依存）。

`app/` 層の `PythonCommand.call_command()` が `ui/` を import せずに
既存コマンドを `NAME`（またはクラス名）で安全に呼び出せるようにする。
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

_LOCK = threading.RLock()
_BY_NAME: dict[str, type] = {}
_BY_CLASS_NAME: dict[str, type] = {}


def set_command_catalog(classes: Sequence[type]) -> None:
    """ロード済みコマンドクラス一覧で登録簿を入れ替える。"""
    by_name: dict[str, type] = {}
    by_cls: dict[str, type] = {}
    for cls in classes:
        raw_name = str(getattr(cls, "NAME", "") or "").strip()
        if raw_name and raw_name not in by_name:
            by_name[raw_name] = cls
        cls_name = str(getattr(cls, "__name__", "") or "").strip()
        if cls_name and cls_name not in by_cls:
            by_cls[cls_name] = cls
    with _LOCK:
        _BY_NAME.clear()
        _BY_NAME.update(by_name)
        _BY_CLASS_NAME.clear()
        _BY_CLASS_NAME.update(by_cls)


def register_command_class(cls: type) -> None:
    """単一コマンドクラスを登録する（主にテストや動的登録用）。"""
    raw_name = str(getattr(cls, "NAME", "") or "").strip()
    cls_name = str(getattr(cls, "__name__", "") or "").strip()
    with _LOCK:
        if raw_name:
            _BY_NAME[raw_name] = cls
        if cls_name:
            _BY_CLASS_NAME[cls_name] = cls


def clear_command_catalog() -> None:
    """登録簿を空にする。"""
    with _LOCK:
        _BY_NAME.clear()
        _BY_CLASS_NAME.clear()


def resolve_command_class(name: str) -> type | None:
    """NAME 完全一致 → クラス名完全一致の順でコマンドクラスを返す。"""
    key = str(name or "").strip()
    if not key:
        return None
    with _LOCK:
        return _BY_NAME.get(key) or _BY_CLASS_NAME.get(key)


def list_command_names() -> list[str]:
    """登録済みコマンドの NAME 一覧をソート済みで返す。"""
    with _LOCK:
        return sorted(_BY_NAME.keys())
