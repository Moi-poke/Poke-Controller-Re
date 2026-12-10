#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Camera.py - カメラ制御（互換ファサード）。

実装は ``pokecon/domain/camera/`` 配下へ分割済み。既存の import 経路と
``CamMod.cv2`` / ``CamMod.time`` / ``CamMod._configure_capture`` 等のテスト
パッチ互換を維持するために再エクスポートする。
"""

from __future__ import annotations

import time as time

import cv2 as cv2
from pokecon.domain.camera.camera_process import (
    CameraController as CameraController,
    CameraQueue as CameraQueue,
    _camera_worker as _camera_worker,
)
from pokecon.domain.camera.camera_thread import Camera as Camera
from pokecon.domain.camera.capture_config import (
    BASE_DIR as BASE_DIR,
    CAPTURE_DIR as CAPTURE_DIR,
    CAPTURE_SIZE as CAPTURE_SIZE,
    FACE_COUNT as FACE_COUNT,
    PROCESS_JOIN_TIMEOUT as PROCESS_JOIN_TIMEOUT,
    READ_FAILURE_FLOOR_S as READ_FAILURE_FLOOR_S,
    RELEASE_RETRY_TOTAL_S as RELEASE_RETRY_TOTAL_S,
    SHARED_MEMORY_NAME as SHARED_MEMORY_NAME,
    THREAD_JOIN_TIMEOUT as THREAD_JOIN_TIMEOUT,
    THREAD_RELEASE_TIMEOUT as THREAD_RELEASE_TIMEOUT,
    CaptureDeviceReadback as CaptureDeviceReadback,
    _configure_capture as _configure_capture,
    frame_shape as frame_shape,
)
from pokecon.domain.camera.frame_mailbox import (
    FrameSnapshot as FrameSnapshot,
    LatestFrame as LatestFrame,
)
from pokecon.domain.camera.image_io import (
    _build_filename as _build_filename,
    _crop_image as _crop_image,
    _get_save_filespec as _get_save_filespec,
    imread as imread,
    imwrite as imwrite,
    save_capture as save_capture,
)
