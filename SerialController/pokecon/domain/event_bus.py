#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""event_bus.py - カーソル付きイベントリングバッファと条件変数 wait（Tk / I/O 非依存）。"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

DEFAULT_EVENT_CAPACITY = 512
MAX_WAIT_TIMEOUT_S = 30.0
DEFAULT_WAIT_TIMEOUT_S = 25.0

#: ジョブの終端イベント種別。
TERMINAL_EVENT_KINDS: frozenset[str] = frozenset(
    {"finished", "stopped", "error", "timeout"}
)


@dataclass(frozen=True, slots=True)
class JobEvent:
    """ジョブ・状態遷移の 1 イベント（単調増加 cursor 付き）。"""

    cursor: int
    kind: str
    job_id: str
    ts: float
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cursor": self.cursor,
            "kind": self.kind,
            "job_id": self.job_id,
            "ts": self.ts,
            "data": dict(self.data),
        }


class EventBus:
    """スレッドセーフなカーソル付きイベントバス。

    `wait()` はスリープ前に必ず「指定 cursor のリング溢れ」と「既存マッチイベント」を
    先行判定するため、`run` 直後に短時間ジョブが完了済みでも取りこぼさない。
    """

    def __init__(self, capacity: int = DEFAULT_EVENT_CAPACITY) -> None:
        if capacity < 1:
            raise ValueError("capacity は 1 以上にしてください")
        self._capacity = int(capacity)
        self._cond = threading.Condition()
        self._buf: deque[JobEvent] = deque(maxlen=self._capacity)
        self._next_cursor = 1

    def latest_cursor(self) -> int:
        """直近に発行されたイベントの cursor（未発行なら 0）。"""
        with self._cond:
            return self._next_cursor - 1

    def publish(
        self,
        kind: str,
        *,
        job_id: str = "",
        data: dict[str, Any] | None = None,
        ts: float | None = None,
    ) -> int:
        """イベントを発行し、割り当てた cursor を返す。"""
        stamp = time.time() if ts is None else float(ts)
        with self._cond:
            cursor = self._next_cursor
            self._next_cursor = cursor + 1
            self._buf.append(
                JobEvent(
                    cursor=cursor,
                    kind=str(kind),
                    job_id=str(job_id),
                    ts=stamp,
                    data=dict(data) if data else {},
                )
            )
            self._cond.notify_all()
            return cursor

    def _matches(
        self,
        ev: JobEvent,
        *,
        after_cursor: int,
        job_id: str | None,
        kinds: frozenset[str] | None,
    ) -> bool:
        if ev.cursor <= after_cursor:
            return False
        if job_id and ev.job_id != job_id:
            return False
        if kinds is not None and ev.kind not in kinds:
            return False
        return True

    def wait(
        self,
        after_cursor: int = 0,
        *,
        job_id: str | None = None,
        kinds: tuple[str, ...] | frozenset[str] | None = None,
        timeout_s: float = DEFAULT_WAIT_TIMEOUT_S,
        terminal_check: Any = None,
    ) -> dict[str, Any]:
        """条件に合うイベントが発行されるまで最大 timeout_s 秒待つ（上限 30 秒）。

        時間切れ時は例外ではなく `matched=False, timed_out=True` を返す。
        """
        eff_timeout = max(0.0, min(MAX_WAIT_TIMEOUT_S, float(timeout_s)))
        kind_set = frozenset(kinds) if kinds is not None else None
        deadline = time.monotonic() + eff_timeout

        while True:
            # ABBA デッドロック防止のため terminal_check はロック外で呼ぶ
            term_ev: dict[str, Any] | None = None
            if callable(terminal_check):
                raw_term = terminal_check()
                if isinstance(raw_term, dict):
                    t_cursor = int(raw_term.get("cursor", 0))
                    t_kind = str(raw_term.get("kind", "")).lower()
                    if t_cursor > after_cursor and (
                        kind_set is None or t_kind in kind_set
                    ):
                        term_ev = raw_term

            with self._cond:
                # 1) cursor 不整合（溢れ・アプリ再起動後の旧 cursor）は即座に返す
                if after_cursor >= self._next_cursor:
                    return {
                        "matched": False,
                        "timed_out": False,
                        "overflow": True,
                        "cursor": self._next_cursor - 1,
                        "events": [],
                    }
                if self._buf and after_cursor > 0:
                    oldest = self._buf[0].cursor
                    if after_cursor < oldest - 1:
                        return {
                            "matched": False,
                            "timed_out": False,
                            "overflow": True,
                            "cursor": self._next_cursor - 1,
                            "events": [],
                        }

                # 2) 既に条件に一致するイベントが溜まっていれば即座に返す
                matched = [
                    ev
                    for ev in self._buf
                    if self._matches(
                        ev, after_cursor=after_cursor, job_id=job_id, kinds=kind_set
                    )
                ]
                if matched:
                    return {
                        "matched": True,
                        "timed_out": False,
                        "overflow": False,
                        "cursor": matched[-1].cursor,
                        "events": [ev.to_dict() for ev in matched],
                    }

                # 3) ロック外で取得した終端イベントが after_cursor / kinds を満たせば即時返却
                if term_ev is not None:
                    return {
                        "matched": True,
                        "timed_out": False,
                        "overflow": False,
                        "cursor": int(term_ev.get("cursor", self._next_cursor - 1)),
                        "events": [term_ev],
                    }

                remain = deadline - time.monotonic()
                if remain <= 0.0:
                    return {
                        "matched": False,
                        "timed_out": True,
                        "overflow": False,
                        "cursor": self._next_cursor - 1,
                        "events": [],
                    }
                self._cond.wait(timeout=remain)
