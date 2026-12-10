#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GuiAssets.py - Poke-Controller Re: の GUI 部品（互換ファサード）.

実装は ``pokecon/ui/preview/`` および ``pokecon/ui/WindowUtils.py`` へ分割済み。
既存の import 経路とテストの monkeypatch 互換を維持するために再エクスポートする。
"""

from __future__ import annotations

import time as time

from pokecon.domain.gdi_surface import GdiSurface as GdiSurface
from pokecon.ui.WindowUtils import MyScrolledText as MyScrolledText
from pokecon.ui.preview.capture_area import (
    DISABLED_IMAGE_PATH as DISABLED_IMAGE_PATH,
    DISCARD_COUNTER as DISCARD_COUNTER,
    IDLE_INTERVAL_MS as IDLE_INTERVAL_MS,
    _DIMENSION_MISMATCH as _DIMENSION_MISMATCH,
    _PUMP_SWITCH_INTERVAL_S as _PUMP_SWITCH_INTERVAL_S,
    CaptureArea as CaptureArea,
)
from pokecon.ui.preview.preview_stick_controller import (
    MOTION_MIN_INTERVAL as MOTION_MIN_INTERVAL,
)
from pokecon.ui.preview.preview_surface_factory import (
    _INVALID_PREVIEW_FPS_MESSAGE as _INVALID_PREVIEW_FPS_MESSAGE,
    _build_named_surface as _build_named_surface,
    _create_preview_surface as _create_preview_surface,
    _photo_surface as _photo_surface,
    _surface_order as _surface_order,
    _validated_preview_fps as _validated_preview_fps,
)
from pokecon.ui.preview.serial_sender_guard import (
    LOG_DIR as LOG_DIR,
    SER_OPENED_TTL_S as SER_OPENED_TTL_S,
    STICK_LOG_INTERVAL as STICK_LOG_INTERVAL,
    STICK_SEND_INTERVAL as STICK_SEND_INTERVAL,
    STICK_SEND_MAG_STEP as STICK_SEND_MAG_STEP,
    _SER_OPENED_CACHE as _SER_OPENED_CACHE,
    CaptureAreaProxy as CaptureAreaProxy,
    MouseStick as MouseStick,
    _StickRecorder as _StickRecorder,
    _ser_opened_clock as _ser_opened_clock,
    isTakeLog as isTakeLog,
    live_sender as live_sender,
    nowtime as nowtime,
)
