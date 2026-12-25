#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ocr_engine.py の単体テスト（前処理・空白正規化・フォールバック・Windows 実 OCR）。"""

from __future__ import annotations

import sys

import cv2
import numpy as np
from pokecon.domain.scene_spec import OcrPreprocessSpec
from pokecon.runtime.ocr_engine import (
    UnavailableOcrEngine,
    WindowsOcrEngine,
    normalize_ocr_text,
    preprocess_for_ocr,
)


def test_preprocess_for_ocr_scales_and_pads_adaptively() -> None:
    # 暗背景（黒背景白文字 UI 想定）は黒余白でコントラストを保つ
    dark = np.zeros((20, 60, 3), dtype=np.uint8)
    out_dark = preprocess_for_ocr(dark, scale=2.0, pad=10, binarize=True)
    # 20*2 + 10*2 = 60, 60*2 + 10*2 = 140
    assert out_dark.shape == (60, 140, 3)
    assert tuple(out_dark[0, 0]) == (0, 0, 0)

    # 明背景（白背景黒文字 UI 想定）は白余白を付与
    light = np.full((20, 60, 3), 255, dtype=np.uint8)
    out_light = preprocess_for_ocr(light, scale=2.0, pad=10, binarize=False)
    assert out_light.shape == (60, 140, 3)
    assert tuple(out_light[0, 0]) == (255, 255, 255)


def test_normalize_ocr_text_strips_spaces() -> None:
    assert normalize_ocr_text(" ほ げ \u3000ふが ", strip_spaces=True) == "ほげふが"
    assert normalize_ocr_text(" hello world ", strip_spaces=False) == "hello world"


def test_unavailable_ocr_engine_returns_graceful_result() -> None:
    eng = UnavailableOcrEngine("未導入")
    res = eng.recognize(np.zeros((20, 20, 3), dtype=np.uint8))
    assert res.available is False
    assert res.engine == "unavailable"
    assert "未導入" in res.error


def test_windows_ocr_engine_recognizes_ascii_on_win32() -> None:
    if sys.platform != "win32":
        return
    canvas = np.full((80, 320, 3), 255, dtype=np.uint8)
    cv2.putText(
        canvas, "HELLO 123", (15, 58), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 0, 0), 4
    )
    eng = WindowsOcrEngine()
    res = eng.recognize(canvas, opts=OcrPreprocessSpec(scale=2.0, pad=16, lang="ja"))
    assert res.available is True
    assert res.engine == "windows_ocr"
    assert "HELLO" in res.text.upper()
