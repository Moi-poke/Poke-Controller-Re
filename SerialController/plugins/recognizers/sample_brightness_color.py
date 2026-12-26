#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汎用 Recognizer プラグイン見本（暗転/明転判定・特定色占有率判定）。

本体依存（NumPy / OpenCV）のみで動作し、起動時に自動登録される。
登録 ID:
- `sample_blackout`: 画面（または指定領域）の平均輝度で暗転・白飛びを判定する。
- `sample_dominant_bgr`: 指定 BGR 色に近い画素の占有率で色変化・状態を判定する。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import cv2
import numpy as np

RecognizerFn = Callable[[Any, dict[str, Any]], tuple[bool, float] | dict[str, Any]]


def _as_bgr_array(frame: Any) -> np.ndarray | None:
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    if frame.ndim == 2:
        return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    if frame.ndim == 3 and frame.shape[2] >= 3:
        return frame[:, :, :3]
    return None


def sample_blackout(frame: Any, params: dict[str, Any]) -> dict[str, Any]:
    """平均輝度で暗転（または白飛び）を判定する。

    params:
        max_luma (float): 暗転とみなす平均輝度の上限（0〜255、既定 20.0）。
        min_luma (float | None): 指定時は平均輝度がこの値以上で一致（白飛び判定）。
    """
    bgr = _as_bgr_array(frame)
    if bgr is None:
        return {
            "status": "error",
            "matched": False,
            "score": 0.0,
            "error": "empty frame",
        }

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mean_luma = float(np.asarray(gray, dtype=np.float32).mean())

    min_luma_raw = params.get("min_luma")
    if min_luma_raw is not None:
        min_luma = float(min_luma_raw)
        matched = mean_luma >= min_luma
        score = max(0.0, min(1.0, mean_luma / 255.0))
        return {
            "matched": matched,
            "score": round(score, 4),
            "mean_luma": round(mean_luma, 2),
            "mode": "bright",
        }

    max_luma = float(params.get("max_luma", 20.0))
    matched = mean_luma <= max_luma
    score = max(0.0, min(1.0, 1.0 - (mean_luma / 255.0)))
    return {
        "matched": matched,
        "score": round(score, 4),
        "mean_luma": round(mean_luma, 2),
        "mode": "dark",
    }


def sample_dominant_bgr(frame: Any, params: dict[str, Any]) -> dict[str, Any]:
    """指定 BGR 色に近い画素の占有率で一致判定を行う。

    params:
        target_bgr (list[int]): 目標色 [B, G, R]（既定 [255, 255, 255]）。
        tolerance (int): 各チャネルの許容誤差 0〜255（既定 30）。
        min_ratio (float): 一致とみなす画素占有率の下限 0.0〜1.0（既定 0.5）。
    """
    bgr = _as_bgr_array(frame)
    if bgr is None:
        return {
            "status": "error",
            "matched": False,
            "score": 0.0,
            "error": "empty frame",
        }

    raw_target = params.get("target_bgr", [255, 255, 255])
    if not isinstance(raw_target, (list, tuple)) or len(raw_target) != 3:
        return {
            "status": "error",
            "matched": False,
            "score": 0.0,
            "error": "target_bgr は [B, G, R] の3要素で指定してください",
        }
    target = np.array([int(v) for v in raw_target], dtype=np.int16)
    tolerance = max(0, min(255, int(params.get("tolerance", 30))))
    min_ratio = float(params.get("min_ratio", 0.5))

    diff = np.abs(bgr.astype(np.int16) - target)
    mask = np.all(diff <= tolerance, axis=2)
    ratio = float(np.mean(mask))
    return {
        "matched": ratio >= min_ratio,
        "score": round(ratio, 4),
        "ratio": round(ratio, 4),
        "tolerance": tolerance,
    }


def register(register_fn: Callable[[str, RecognizerFn], None]) -> None:
    """起動時のプラグイン登録フック。"""
    register_fn("sample_blackout", sample_blackout)
    register_fn("sample_dominant_bgr", sample_dominant_bgr)
