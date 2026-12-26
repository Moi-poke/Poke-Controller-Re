#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live_hub.py - Blockly v2 向けスレッドセーフ SSE 購読ハブ（GUI 非依存）。"""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

MAX_SUBSCRIBER_QUEUE = 64
MAX_SUBSCRIBERS = 16


@dataclass
class _Subscriber:
    q: queue.Queue[dict[str, Any]]
    active_key: tuple[str, str, str] | None = None


class LiveHub:
    """ブラウザ・Control API へイベントを配信するインメモリ Pub/Sub ハブ。"""

    def __init__(
        self,
        *,
        max_queue_size: int = MAX_SUBSCRIBER_QUEUE,
        max_subscribers: int = MAX_SUBSCRIBERS,
    ) -> None:
        self._lock = threading.RLock()
        self._max_queue_size = max(1, int(max_queue_size))
        self._max_subscribers = max(1, int(max_subscribers))
        self._subs: dict[str, _Subscriber] = {}

    def subscribe(
        self,
        *,
        active_key: tuple[str, str, str] | None = None,
    ) -> tuple[str, queue.Queue[dict[str, Any]]]:
        """新しい購読キューを登録し `(sub_id, queue)` を返す。上限超過時は RuntimeError。"""
        sub_id = uuid.uuid4().hex
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=self._max_queue_size)
        with self._lock:
            if len(self._subs) >= self._max_subscribers:
                raise RuntimeError("SSE 接続数が上限に達しました")
            self._subs[sub_id] = _Subscriber(q=q, active_key=active_key)
        return sub_id, q

    def unsubscribe(self, sub_id: str) -> bool:
        """購読を解除する。存在していたら True。"""
        with self._lock:
            return self._subs.pop(sub_id, None) is not None

    def set_subscriber_key(
        self, sub_id: str, active_key: tuple[str, str, str] | None
    ) -> bool:
        """購読者が現在開いているワークスペース鍵を更新する。"""
        with self._lock:
            sub = self._subs.get(sub_id)
            if sub is None:
                return False
            sub.active_key = active_key
            return True

    def has_subscriber_for(self, key: tuple[str, str, str]) -> bool:
        """指定ワークスペース鍵を開いている購読者が 1 人以上いるか。"""
        with self._lock:
            return any(sub.active_key == key for sub in self._subs.values())

    def subscriber_count(self) -> int:
        """現在の購読者数を返す。"""
        with self._lock:
            return len(self._subs)

    def publish(self, event: str, data: dict[str, Any]) -> int:
        """全購読者へイベントを配信する（満杯時は最古 1 件を捨てて投入）。"""
        payload: dict[str, Any] = {
            "event": str(event),
            "data": dict(data),
            "ts": time.time(),
        }
        with self._lock:
            targets = [sub.q for sub in self._subs.values()]
        delivered = 0
        for q in targets:
            try:
                q.put_nowait(payload)
                delivered += 1
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(payload)
                    delivered += 1
                except queue.Full:
                    pass
        return delivered
