#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""event_bus.py の単体テスト（終端先行判定・溢れ通知・タイムアウト）。"""

from __future__ import annotations

import threading
import time

from pokecon.domain.event_bus import EventBus


def test_event_bus_wait_returns_existing_event_and_handles_timeout() -> None:
    bus = EventBus(capacity=16)
    c1 = bus.publish("running", job_id="j1")
    res_now = bus.wait(after_cursor=0, job_id="j1", kinds=("running",), timeout_s=1.0)
    assert res_now["matched"] is True
    assert res_now["timed_out"] is False
    assert res_now["cursor"] == c1

    res_to = bus.wait(after_cursor=c1, job_id="j1", kinds=("finished",), timeout_s=0.05)
    assert res_to["matched"] is False
    assert res_to["timed_out"] is True
    assert res_to["overflow"] is False


def test_event_bus_wait_detects_overflow_and_terminal_race() -> None:
    bus = EventBus(capacity=3)
    for i in range(6):
        bus.publish("running", job_id=f"j{i}")
    # cursor=1 は既にリングから押し出されている
    res_ov = bus.wait(after_cursor=1, timeout_s=1.0)
    assert res_ov["overflow"] is True
    assert res_ov["matched"] is False

    # 終端先行チェック（cursor > after_cursor を満たす場合のみ即時返却）
    cur_now = bus.latest_cursor()
    res_term = bus.wait(
        after_cursor=cur_now,
        job_id="done_job",
        timeout_s=1.0,
        terminal_check=lambda: {
            "cursor": cur_now + 1,
            "kind": "finished",
            "job_id": "done_job",
        },
    )
    assert res_term["matched"] is True
    assert res_term["events"][0]["kind"] == "finished"

    # 再起動後などの未来 cursor（after_cursor >= _next_cursor）は即時 overflow=True
    res_stale = bus.wait(after_cursor=cur_now + 999, timeout_s=5.0)
    assert res_stale["overflow"] is True
    assert res_stale["matched"] is False


def test_event_bus_wait_wakes_on_publish_from_another_thread() -> None:
    bus = EventBus(capacity=16)
    start = bus.latest_cursor()

    def _emit() -> None:
        time.sleep(0.05)
        bus.publish("finished", job_id="j9", data={"status": "ok"})

    th = threading.Thread(target=_emit, daemon=True)
    th.start()
    res = bus.wait(after_cursor=start, job_id="j9", kinds=("finished",), timeout_s=2.0)
    th.join(timeout=1.0)
    assert res["matched"] is True
    assert res["events"][0]["data"]["status"] == "ok"
