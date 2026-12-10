#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CommandVision.py - 画像認識 API（VisionMixin・互換ファサード）.

実装は ``pokecon/domain/vision/`` パッケージへ分割済み。
既存の import 経路とテストの monkeypatch 互換を維持するために再エクスポートする。
"""

from __future__ import annotations

from pokecon.domain.Camera import (
    BASE_DIR as BASE_DIR,
    imread as imread,
    imwrite as imwrite,
)
from pokecon.domain.vision import (
    IMREAD_CACHE_SIZE as IMREAD_CACHE_SIZE,
    TEMPLATE_PATH as TEMPLATE_PATH,
    VisionColorMotionMixin as VisionColorMotionMixin,
    VisionFramePipelineMixin as VisionFramePipelineMixin,
    VisionGeminiMixin as VisionGeminiMixin,
    VisionMixin as VisionMixin,
    VisionTemplateMatchingMixin as VisionTemplateMatchingMixin,
    _get_template_filespec as _get_template_filespec,
    _imread_or_raise as _imread_or_raise,
    clear_template_cache as clear_template_cache,
)
