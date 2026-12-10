#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sdl_runtime.py - SDL2 / pygame 初期化・再試行・重複警告抑制の共通部品。

SdlPadReader と SdlSensorReader の双方で重複していた SDL 初期化・
バックオフ付き再試行・1 回限り警告（_warn_once）を共通化する。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from loguru import logger

# SDL 初期化に失敗したときの再試行間隔（秒）。一度の失敗を永久に
# 引きずると、以降ずっと「ゲームパッド／センサーが見つかりません」になる。
ENSURE_RETRY_S = 2.0


class WarnOnce:
    """同じキーの警告をスレッド安全に 1 回だけ出力する。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: set[str] = set()

    def warn(self, key: str, message: str) -> None:
        with self._lock:
            if key in self._seen:
                return
            self._seen.add(key)
        logger.warning(message)


def init_pygame_controller() -> None:
    """pygame と pygame._sdl2.controller を初期化する。"""
    import pygame
    from pygame._sdl2 import controller as _gc

    pygame.init()
    _gc.init()


class SdlInitGate:
    """バックオフ付きで SDL 初期化を管理するゲート。

    一度失敗しても ``retry_s`` 秒後に再試行できる。成功後は即 True を返す。
    """

    def __init__(
        self,
        *,
        retry_s: float = ENSURE_RETRY_S,
        warn_once: WarnOnce | None = None,
    ) -> None:
        self._retry_s = float(retry_s)
        self._warn = warn_once or WarnOnce()
        self._ready: bool | None = None
        self._retry_at = 0.0

    @property
    def ready(self) -> bool | None:
        return self._ready

    @ready.setter
    def ready(self, value: bool | None) -> None:
        self._ready = value

    def ensure(
        self,
        initializer: Callable[[], bool] | None = None,
        *,
        now: float | None = None,
    ) -> bool:
        """初期化済みなら True。失敗時は ``retry_s`` 秒間だけ False を維持する。"""
        if self._ready is True:
            return True
        ts = time.monotonic() if now is None else float(now)
        if self._ready is False and ts < self._retry_at:
            return False
        try:
            if initializer is None:
                init_pygame_controller()
                self._ready = True
            else:
                self._ready = bool(initializer())
        except Exception as e:
            self._ready = False
            self._retry_at = ts + self._retry_s
            self._warn.warn(f"ensure:{e!r}", f"SDLを初期化できません: {e}")
            return False
        if not self._ready:
            self._retry_at = ts + self._retry_s
        return self._ready
