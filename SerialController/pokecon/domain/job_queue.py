#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""job_queue.py - スレッドセーフなメモリ上ジョブキュー（Tk / I/O 非依存）。

暴走防止のため再起動時は常に空で開始し、異常終了・手動割り込み時は
`pause(reason)` で後続ジョブの自動起動を止めて確認待ちにする。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class QueuedJob:
    """キューに積まれた 1 ジョブ。"""

    queue_id: str
    target: str
    max_seconds: float
    answers: dict[str, Any] = field(default_factory=dict)
    input_policy: str = "fail"
    resume_from: str | None = None
    enqueued_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "queue_id": self.queue_id,
            "target": self.target,
            "max_seconds": self.max_seconds,
            "answers": dict(self.answers),
            "input_policy": self.input_policy,
            "resume_from": self.resume_from,
            "enqueued_at": self.enqueued_at,
        }


class JobQueue:
    """メモリ上ジョブキュー。"""

    def __init__(self, *, max_items: int = 64) -> None:
        self._max_items = max(1, int(max_items))
        self._lock = threading.Lock()
        self._items: deque[QueuedJob] = deque()
        self._paused = False
        self._pause_reason = ""

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def pause_reason(self) -> str:
        with self._lock:
            return self._pause_reason

    def enqueue(
        self,
        target: str,
        *,
        max_seconds: float,
        answers: dict[str, Any] | None = None,
        input_policy: str = "fail",
        resume_from: str | None = None,
    ) -> QueuedJob:
        clean_target = str(target).strip()
        if not clean_target:
            raise ValueError("target は空でない文字列にしてください")
        with self._lock:
            if len(self._items) >= self._max_items:
                raise ValueError(f"キュー上限（{self._max_items} 件）に達しています")
            job = QueuedJob(
                queue_id=f"q-{uuid.uuid4().hex[:8]}",
                target=clean_target,
                max_seconds=float(max_seconds),
                answers=dict(answers) if answers else {},
                input_policy=str(input_policy or "fail"),
                resume_from=str(resume_from).strip() if resume_from else None,
            )
            self._items.append(job)
            return job

    def pop_next(self) -> QueuedJob | None:
        """一時停止中でなければ先頭ジョブを取り出す。"""
        with self._lock:
            if self._paused or not self._items:
                return None
            return self._items.popleft()

    def clear(self) -> int:
        with self._lock:
            count = len(self._items)
            self._items.clear()
            return count

    def pause(self, reason: str = "") -> None:
        with self._lock:
            self._paused = True
            self._pause_reason = str(reason or "paused")

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            self._pause_reason = ""

    def list_items(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item.to_dict() for item in self._items]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "paused": self._paused,
                "pause_reason": self._pause_reason,
                "count": len(self._items),
                "items": [item.to_dict() for item in self._items],
            }
