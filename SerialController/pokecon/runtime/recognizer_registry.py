#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recognizer_registry.py - 汎用画像認識器プラグインの登録簿と自動読込（GUI 非依存）。

本体に重い依存（ONNX / YOLO 等）を入れずに、`SerialController/plugins/recognizers/*.py`
へドロップインした認識器を `scenes.yaml`（`kind: plugin`）や
`self.screen.recognize(...)` から統一的に呼び出せるようにする。
"""

from __future__ import annotations

import importlib.util
import sys
import threading
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from loguru import logger

RecognizerFn = Callable[[Any, dict[str, Any]], tuple[bool, float] | dict[str, Any]]

_LOCK = threading.RLock()
_RECOGNIZERS: dict[str, RecognizerFn] = {}


def register_recognizer(name: str, fn: RecognizerFn) -> None:
    """認識器関数を名前付きで登録する。"""
    key = str(name or "").strip()
    if not key:
        raise ValueError("recognizer 名が空です")
    if not callable(fn):
        raise TypeError("recognizer には呼び出し可能オブジェクトを指定してください")
    with _LOCK:
        _RECOGNIZERS[key] = fn


def unregister_recognizer(name: str) -> bool:
    """登録済みの認識器を外す。存在していたら True。"""
    key = str(name or "").strip()
    with _LOCK:
        return _RECOGNIZERS.pop(key, None) is not None


def get_recognizer(name: str) -> RecognizerFn | None:
    """登録済みの認識器を返す。未登録なら None。"""
    key = str(name or "").strip()
    if not key:
        return None
    with _LOCK:
        return _RECOGNIZERS.get(key)


def list_recognizers() -> list[str]:
    """登録済み認識器名の一覧をソート済みで返す。"""
    with _LOCK:
        return sorted(_RECOGNIZERS.keys())


def normalize_recognizer_result(raw: Any, *, recognizer: str) -> dict[str, Any]:
    """認識器の戻り値（`(bool, float)` または `dict`）を統一辞書へ正規化する。"""
    if isinstance(raw, Mapping):
        out = dict(raw)
        out["matched"] = bool(out.get("matched", False))
        try:
            out["score"] = float(out.get("score", 1.0 if out["matched"] else 0.0))
        except (TypeError, ValueError):
            out["score"] = 0.0
        out.setdefault("status", "ok")
        out["recognizer"] = recognizer
        return out
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        matched = bool(raw[0])
        try:
            score = float(raw[1])
        except (TypeError, ValueError):
            score = 0.0
        return {
            "status": "ok",
            "recognizer": recognizer,
            "matched": matched,
            "score": score,
        }
    return {
        "status": "error",
        "recognizer": recognizer,
        "matched": False,
        "score": 0.0,
        "error": f"認識器の戻り値形式が不正です: {type(raw).__name__}",
    }


def run_recognizer(
    name: str,
    frame: Any,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """認識器を安全に実行し、統一辞書を返す。"""
    key = str(name or "").strip()
    fn = get_recognizer(key)
    if fn is None:
        logger.debug(f"未登録の recognizer です: {key!r}")
        return {
            "status": "not_found",
            "recognizer": key,
            "matched": False,
            "score": 0.0,
            "error": f"未登録の recognizer です: {key}",
        }
    try:
        raw = fn(frame, dict(params) if params else {})
    except Exception as exc:
        logger.warning(f"recognizer '{key}' の実行中に例外が発生しました: {exc}")
        return {
            "status": "error",
            "recognizer": key,
            "matched": False,
            "score": 0.0,
            "error": f"{type(exc).__name__}: {exc}",
        }
    return normalize_recognizer_result(raw, recognizer=key)


def load_recognizer_plugins(plugins_dir: str | Path) -> tuple[list[str], list[str]]:
    """`plugins/recognizers/*.py` を隔離読込する。

    戻り値は `(登録された名前一覧, エラー理由一覧)`。
    1 ファイルの失敗が起動や他のプラグインを止めないよう per-file で隔離する。
    """
    directory = Path(plugins_dir)
    if not directory.is_dir():
        return [], []

    loaded: list[str] = []
    errors: list[str] = []
    for fp in sorted(directory.glob("*.py")):
        if fp.name.startswith("_") or fp.is_symlink() or not fp.is_file():
            continue
        mod_name = f"pokecon_recognizer_plugin_{fp.stem}"
        try:
            spec = importlib.util.spec_from_file_location(mod_name, fp)
            if spec is None or spec.loader is None:
                errors.append(f"{fp.name}: モジュール spec を作成できません")
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            try:
                spec.loader.exec_module(mod)
            except BaseException:
                sys.modules.pop(mod_name, None)
                raise
            reg_hook = getattr(mod, "register", None)
            if not callable(reg_hook):
                errors.append(f"{fp.name}: register(register_fn) が定義されていません")
                continue

            def _scoped_register(name: str, fn: RecognizerFn) -> None:
                register_recognizer(name, fn)
                loaded.append(str(name).strip())

            reg_hook(_scoped_register)
        except (Exception, SystemExit) as exc:
            logger.warning(
                f"recognizer プラグイン '{fp.name}' の読込に失敗しました: "
                f"{exc}\n{traceback.format_exc()}"
            )
            errors.append(f"{fp.name}: {exc}")
    return loaded, errors
