"""Windows 高分解能タイマー（timeBeginPeriod(1)）の参照カウント管理。

複数スレッド・サブシステム（PythonCommand / Sender / Gamepad / Bcon）から
個別に WinMM の分解能変更を呼ぶと、片方の終了で他方の分解能まで落ちる。
参照カウントで 0 <-> 1 の遷移時だけ OS API を呼び、プロセス終了時に必ず解放する。
"""

from __future__ import annotations

import atexit
import os
import threading
from typing import Any

from loguru import logger

_lock = threading.Lock()
_refcount = 0
_winmm: Any = None
_atexit_registered = False


def _load_winmm() -> Any:
    global _winmm
    if _winmm is None:
        import ctypes

        _winmm = ctypes.WinDLL("winmm")
    return _winmm


def _release_all() -> None:
    """プロセス終了時に残っている参照をまとめて戻す。"""
    global _refcount
    with _lock:
        if _refcount <= 0:
            return
        _refcount = 0
        try:
            _load_winmm().timeEndPeriod(1)
        except Exception as exc:
            logger.debug(f"timeEndPeriod 解放に失敗しました: {exc}")


def acquire_high_res_timer() -> bool:
    """Windows のタイマー分解能を 1ms へ上げる（参照カウント +1）。

    非 Windows や DLL 読み込み失敗時は False を返して何もしない。
    """
    global _refcount, _atexit_registered
    if os.name != "nt":
        return False
    with _lock:
        if _refcount > 0:
            _refcount += 1
            return True
        try:
            _load_winmm().timeBeginPeriod(1)
        except Exception as exc:
            logger.warning(
                f"timeBeginPeriod is unavailable; timer stays coarse ({exc})"
            )
            return False
        _refcount = 1
        if not _atexit_registered:
            atexit.register(_release_all)
            _atexit_registered = True
        return True


def release_high_res_timer() -> None:
    """acquire_high_res_timer() と対で呼び、参照が 0 になったら分解能を戻す。"""
    global _refcount
    if os.name != "nt":
        return
    with _lock:
        if _refcount <= 0:
            return
        _refcount -= 1
        if _refcount > 0:
            return
        try:
            _load_winmm().timeEndPeriod(1)
        except Exception as exc:
            logger.debug(f"timeEndPeriod 解放に失敗しました: {exc}")
