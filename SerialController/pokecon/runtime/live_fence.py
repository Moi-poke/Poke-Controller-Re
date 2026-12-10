"""Live-worker fencing and asynchronous resume controller for CommandRunner."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from loguru import logger


class LiveFenceController:
    """逃げたコマンドスレッドの封鎖（live 送出停止）と後続の再開を管理する。"""

    def __init__(self, *, is_closing: Callable[[], bool]) -> None:
        self._is_closing = is_closing
        self.fenced_thread: Any = None
        self.fenced_live: bool = False
        self.fenced_owner: str | None = None
        self.resume_gen: int = 0

    def bump_gen(self) -> None:
        self.resume_gen += 1

    def reap_thread(self, default_ser: Any) -> None:
        """塞ぎの線が死んでいたら外し、止めた live worker を起こし直す。"""
        fenced = self.fenced_thread
        if fenced is None:
            return
        try:
            alive = bool(fenced.is_alive())
        except Exception:
            alive = False
        if not alive:
            self.fenced_thread = None
            self.resume_fenced_live(default_ser)

    def fence_live(self, ser: Any) -> None:
        """生き残りが線へ書き続けないよう送出だけ止める。失敗は握る。"""
        try:
            if ser is not None:
                capable = getattr(ser, "isLiveCapable", None)
                running = getattr(ser, "isLiveWorkerRunning", None)
                if callable(capable) and callable(running):
                    try:
                        if capable() and running():
                            self.fenced_live = True
                    except Exception as e:
                        logger.warning(f"live worker の稼働確認で例外: {e}")
                discard = getattr(ser, "discardLive", None)
                if callable(discard):
                    try:
                        discard()
                    except Exception as e:
                        logger.warning(f"liveの破棄で例外: {e}")
                stopper = getattr(ser, "stopLiveWorker", None)
                if callable(stopper):
                    try:
                        stopper(0.5)
                    except Exception as e:
                        logger.warning(f"live worker の停止で例外: {e}")
        except Exception as e:
            logger.warning(f"線の封鎖で例外: {e}")

    def resume_fenced_live(self, ser: Any) -> None:
        """塞ぎで止めた live worker を起こし直す（片付けは同期、再試行は裏）。"""
        resume, self.fenced_live = self.fenced_live, False
        owner, self.fenced_owner = self.fenced_owner, None
        if not resume or self._is_closing():
            return
        try:
            capable = getattr(ser, "isLiveCapable", None)
            if not callable(capable) or not capable():
                return
            is_open = getattr(ser, "isOpened", None)
            if callable(is_open) and not is_open():
                logger.debug("線が閉じているため live worker を起こしません")
                return
            discard = getattr(ser, "discardLive", None)
            if callable(discard):
                try:
                    discard()
                except Exception as e:
                    logger.warning(f"live の破棄で例外（再開は続けます）: {e}")
            dropper = getattr(ser, "dropOwner", None)
            if owner is not None and callable(dropper):
                try:
                    dropper(owner)
                except Exception as e:
                    logger.warning(f"押下の取り下げで例外（再開は続けます）: {e}")
            elif owner is None:
                logger.warning("逃げた送り元が不明なため押下の取り下げを省きました")
        except Exception as e:
            logger.warning(f"live の片付けで例外（再開は続けます）: {e}")
        self.resume_gen += 1
        threading.Thread(
            target=self._resume_worker_bg,
            args=(ser, self.resume_gen),
            name="LiveResumer",
            daemon=True,
        ).start()

    def _resume_worker_bg(self, ser: Any, gen: int) -> None:
        """裏で worker を起こし直す。Tk には触らない。"""
        running = getattr(ser, "isLiveWorkerRunning", None)
        stopper = getattr(ser, "stopLiveWorker", None)
        starter = getattr(ser, "startLiveWorker", None)
        if not callable(starter):
            return

        def _stale() -> bool:
            return self._is_closing() or gen != self.resume_gen

        try:
            for _ in range(5):
                if _stale():
                    return
                if callable(running) and running():
                    if callable(stopper):
                        stopper(0.5)
                    if _stale():
                        return
                    time.sleep(0.05)
                    continue
                if _stale():
                    return
                if starter():
                    return
                time.sleep(0.1)
            logger.error("live worker を起こし直せませんでした（塞ぎは解除済み）")
            print("送信の再開に失敗しました。シリアルを接続し直してください")
        except Exception as e:
            logger.warning(f"live worker の再開で例外: {e}")
