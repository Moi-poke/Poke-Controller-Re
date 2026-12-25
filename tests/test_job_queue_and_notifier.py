#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""job_queue.py / notifier.py の単体テスト。"""

from __future__ import annotations

from pathlib import Path

from pokecon.domain.job_queue import JobQueue
from pokecon.runtime.notifier import (
    DiscordNotifier,
    NotificationPayload,
    format_handoff_message,
)


def test_job_queue_fifo_pause_resume_and_clear() -> None:
    q = JobQueue(max_items=4)
    j1 = q.enqueue("CmdA", max_seconds=10.0)
    j2 = q.enqueue("CmdB", max_seconds=20.0)
    assert q.snapshot()["count"] == 2

    q.pause(reason="MANUAL_OVERRIDE")
    assert q.paused is True
    assert q.pop_next() is None

    q.resume()
    popped1 = q.pop_next()
    assert popped1 is not None and popped1.queue_id == j1.queue_id
    assert q.clear() == 1
    assert q.pop_next() is None
    assert j2.target == "CmdB"


def test_notifier_handoff_message_and_missing_config_noop(tmp_path: Path) -> None:
    payload = NotificationPayload(
        event="timeout",
        job_id="20261225-001",
        command="EggLoop",
        reason="max_seconds 到達",
        checkpoint={"hatched": 12},
        watch_attempts={"comm_error": 2},
        frame_path="frames/001_err.jpg",
    )
    msg = format_handoff_message(payload)
    assert "何が起きたか" in msg
    assert "どこまで進んだか" in msg
    assert "何を試したか" in msg
    assert "frames/001_err.jpg" in msg

    notifier = DiscordNotifier(tmp_path / "missing_discord.yml")
    assert notifier.should_notify("finished") is False
    assert notifier.should_notify("timeout") is True
    assert notifier.notify(payload) is False
