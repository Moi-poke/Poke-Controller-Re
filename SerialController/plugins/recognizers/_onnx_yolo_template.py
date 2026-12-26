#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ONNX / YOLO 等を後付けするための Recognizer プラグインひな形。

ファイル名が `_` で始まるため、このままでは起動時に読み込まれない。
使うときはこのファイルをコピーして先頭の `_` を外し（例: `my_yolo_detector.py`）、
`MODEL_PATH` と推論処理を自分のモデルに合わせて書き換える。

依存パッケージ（例: `onnxruntime` や `ultralytics`）は本体に含めない前提のため、
`uv pip install onnxruntime` 等で各自の環境へ追加してから利用する。
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import numpy as np

RecognizerFn = Callable[[Any, dict[str, Any]], tuple[bool, float] | dict[str, Any]]

_SESSION_CACHE: dict[str, Any] = {}


def _get_onnx_session(model_path: str) -> Any:
    """ONNX Runtime セッションを遅延ロード＆キャッシュする。"""
    resolved = str(Path(model_path).expanduser().resolve())
    cached = _SESSION_CACHE.get(resolved)
    if cached is not None:
        return cached
    try:
        ort = importlib.import_module("onnxruntime")
    except ImportError as exc:
        raise RuntimeError(
            "onnxruntime が未インストールです。`uv pip install onnxruntime` を実行してください。"
        ) from exc
    if not Path(resolved).is_file():
        raise FileNotFoundError(f"ONNX モデルが見つかりません: {resolved}")
    sess = ort.InferenceSession(resolved, providers=["CPUExecutionProvider"])
    _SESSION_CACHE[resolved] = sess
    return sess


def onnx_classifier_template(frame: Any, params: dict[str, Any]) -> dict[str, Any]:
    """ONNX 画像分類 / 軽量検出の実装ひな形。

    params:
        model (str): .onnx ファイルへのパス（必須）。
        input_size (int): モデル入力サイズ（既定 224）。
        target_class (int): 一致とみなすクラス ID（既定 0）。
        threshold (float): スコア下限（既定 0.7）。
    """
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        return {
            "status": "error",
            "matched": False,
            "score": 0.0,
            "error": "empty frame",
        }

    model_path = str(params.get("model", "") or "").strip()
    if not model_path:
        return {
            "status": "error",
            "matched": False,
            "score": 0.0,
            "error": "params.model に .onnx ファイルパスを指定してください",
        }

    size = int(params.get("input_size", 224))
    target_class = int(params.get("target_class", 0))
    threshold = float(params.get("threshold", 0.7))

    sess = _get_onnx_session(model_path)
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    resized = cv2.resize(rgb, (size, size), interpolation=cv2.INTER_AREA)
    tensor = np.transpose(resized.astype(np.float32) / 255.0, (2, 0, 1))[None, ...]

    input_name = sess.get_inputs()[0].name
    outputs = sess.run(None, {input_name: tensor})
    logits = np.asarray(outputs[0], dtype=np.float32).reshape(-1)
    if logits.size == 0:
        return {"matched": False, "score": 0.0}

    # Softmax 確率へ正規化して target_class のスコアを取り出す
    shifted = logits - float(np.max(logits))
    probs = np.exp(shifted) / float(np.sum(np.exp(shifted)))
    pred_class = int(np.argmax(probs))
    score = float(probs[target_class]) if 0 <= target_class < probs.size else 0.0
    return {
        "matched": pred_class == target_class and score >= threshold,
        "score": round(score, 4),
        "pred_class": pred_class,
        "target_class": target_class,
    }


def register(register_fn: Callable[[str, RecognizerFn], None]) -> None:
    """起動時のプラグイン登録フック（コピー後に `_` を外して有効化）。"""
    register_fn("my_onnx_classifier", onnx_classifier_template)
