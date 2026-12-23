"""クリーンルーム PreviewClock の振る舞い・Win32 制約テスト。"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from pokecon.ui import preview_clock


class _FakeRoot:
    def __init__(self) -> None:
        self.scheduled: list[tuple[int, Any, str]] = []
        self.cancelled: list[str] = []
        self._next_id = 1

    def after(self, delay_ms: int, callback: Any) -> str:
        after_id = f"after#{self._next_id}"
        self._next_id += 1
        self.scheduled.append((delay_ms, callback, after_id))
        return after_id

    def after_cancel(self, after_id: str) -> None:
        self.cancelled.append(after_id)

    def after_idle(self, _callback: Any) -> str:
        raise AssertionError("after_idle must never be used by PreviewClock")


@pytest.mark.parametrize("bad_fps", [0, 1, 24, 59, 61, 60.0, True, False, "60"])
def test_preview_clock_rejects_invalid_fps(bad_fps: Any) -> None:
    root = _FakeRoot()
    with pytest.raises(ValueError):
        preview_clock.PreviewClock(
            root, lambda: preview_clock.DispatchResult("active"), bad_fps, 200
        )


@pytest.mark.parametrize("bad_idle", [0, -1, 1.5, True, False, "200"])
def test_preview_clock_rejects_invalid_idle_interval(bad_idle: Any) -> None:
    root = _FakeRoot()
    with pytest.raises(ValueError):
        preview_clock.PreviewClock(
            root, lambda: preview_clock.DispatchResult("active"), 30, bad_idle
        )


def test_negative_due_100ns_rounds_up_and_clamps_to_negative_one() -> None:
    # Given: QPC 10MHz
    assert preview_clock._negative_due_100ns(0, 10_000_000) == -1
    assert preview_clock._negative_due_100ns(-5, 10_000_000) == -1
    assert preview_clock._negative_due_100ns(1, 10_000_000) == -1
    assert preview_clock._negative_due_100ns(10, 10_000_000) == -10


def test_advance_deadline_skips_whole_periods() -> None:
    assert preview_clock._advance_deadline(1.0, 1.05, 0.1) == pytest.approx(1.05)
    assert preview_clock._advance_deadline(1.0, 1.0, 0.1) == pytest.approx(1.1)
    assert preview_clock._advance_deadline(1.35, 1.0, 0.1) == pytest.approx(1.4)


def test_start_dispatches_initial_tick_and_falls_back_when_native_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: native worker init raises
    def _boom(_fps: int) -> Any:
        raise preview_clock._NativeClockError("no timer")

    monkeypatch.setattr(preview_clock, "_QpcTimerWorker", _boom)
    root = _FakeRoot()
    calls: list[int] = []
    hooks: list[int] = []

    def _dispatch() -> preview_clock.DispatchResult:
        calls.append(1)
        return preview_clock.DispatchResult("active")

    clock = preview_clock.PreviewClock(root, _dispatch, 30, 200)
    clock.set_poll_hook(lambda: hooks.append(1))

    # When: start -> fallback tick -> stop
    clock.start()
    assert len(calls) == 1
    assert clock.mode() == "after"
    assert root.scheduled[0][0] >= 1

    _, cb, _ = root.scheduled[-1]
    cb()
    assert len(calls) == 2
    assert len(hooks) == 1

    assert clock.stop() is preview_clock.StopResult.STOPPED
    assert clock.mode() == "stopped"


def test_set_fps_same_is_noop_and_different_updates_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        preview_clock,
        "_QpcTimerWorker",
        lambda _fps: (_ for _ in ()).throw(preview_clock._NativeClockError("off")),
    )
    root = _FakeRoot()
    clock = preview_clock.PreviewClock(
        root, lambda: preview_clock.DispatchResult("active"), 30, 200
    )
    clock.start()
    count_before = len(root.scheduled)

    clock.set_fps(30)
    assert len(root.scheduled) == count_before

    clock.set_fps(60)
    assert len(root.scheduled) == count_before + 1
    assert clock.health_snapshot()["configured_fps"] == 60
    assert clock.stop() is preview_clock.StopResult.STOPPED


def test_realign_dispatches_once_and_ignores_stopped_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        preview_clock,
        "_QpcTimerWorker",
        lambda _fps: (_ for _ in ()).throw(preview_clock._NativeClockError("off")),
    )
    root = _FakeRoot()
    calls: list[int] = []

    def _dispatch() -> preview_clock.DispatchResult:
        calls.append(1)
        return preview_clock.DispatchResult("active")

    clock = preview_clock.PreviewClock(root, _dispatch, 30, 200)
    clock.realign()
    assert calls == []

    clock.start()
    assert len(calls) == 1
    clock.realign()
    assert len(calls) == 2
    assert clock.health_snapshot()["realign_count"] == 1
    clock.stop()


def test_native_poll_uses_at_least_1ms_delay_and_never_after_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeWorker:
        def __init__(self, fps: int, _idle_ms: int = 200) -> None:
            self.fps = fps
            self.pending = True
            self.stopped = False

        def set_control(self, **_kwargs: Any) -> None:
            pass

        def consume_tick(self) -> bool:
            if self.pending:
                self.pending = False
                return True
            return False

        def is_alive(self) -> bool:
            return not self.stopped

        def error(self) -> str:
            return ""

        def stats(self) -> tuple[int, int]:
            return (1, 0)

        def request_stop(self) -> None:
            self.stopped = True

        def try_finish_stop(self) -> bool:
            return True

    monkeypatch.setattr(preview_clock, "_QpcTimerWorker", _FakeWorker)
    root = _FakeRoot()
    dispatches = 0
    hooks = 0

    def _dispatch() -> preview_clock.DispatchResult:
        nonlocal dispatches
        dispatches += 1
        return preview_clock.DispatchResult("active")

    clock = preview_clock.PreviewClock(root, _dispatch, 60, 200)
    clock.set_poll_hook(lambda: None)
    clock.start()
    assert clock.mode() == "high_resolution"
    assert root.scheduled[0][0] >= 1

    # poll tick で hook と consume_tick が 1 回ずつ動く
    def _hook() -> None:
        nonlocal hooks
        hooks += 1

    clock.set_poll_hook(_hook)
    _, poll_cb, _ = root.scheduled[0]
    poll_cb()
    assert hooks == 1
    assert dispatches == 2
    assert root.scheduled[-1][0] >= 1

    snap = clock.health_snapshot()
    assert snap["main_dispatch_count"] == 2
    assert snap["worker_tick_published_count"] == 1
    assert snap["pending_tick_superseded_count"] == 0
    assert clock.stop() is preview_clock.StopResult.STOPPED


def test_cross_thread_access_is_rejected() -> None:
    root = _FakeRoot()
    clock = preview_clock.PreviewClock(
        root, lambda: preview_clock.DispatchResult("active"), 30, 200
    )
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            clock.mode()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=_worker)
    thread.start()
    thread.join(timeout=2.0)
    assert errors and isinstance(errors[0], RuntimeError)


def test_win32_kernel32_bindings_and_no_wndproc_dead_machinery() -> None:
    import os

    if os.name != "nt":
        pytest.skip("Windows only")
    k32 = preview_clock._build_win32_kernel32()
    assert len(k32.SetWaitableTimer.argtypes) == 6
    assert k32.CreateWaitableTimerExW.restype is not None
    assert not hasattr(preview_clock, "_WNDPROC_TYPE")
    assert not hasattr(preview_clock, "_WNDPROC_FACTORY")


def test_native_worker_keeps_ticking_during_idle_and_recovers_to_active() -> None:
    import os
    import time

    if os.name != "nt":
        pytest.skip("Windows only")
    worker = preview_clock._QpcTimerWorker(configured_fps=60, idle_interval_ms=30)
    try:
        worker.set_control(active=False, realign=True)
        deadline = time.monotonic() + 0.5
        got_idle = False
        while time.monotonic() < deadline:
            if worker.consume_tick():
                got_idle = True
                break
            time.sleep(0.005)
        assert got_idle, "idle 中も低頻度 tick が必要（active 復帰不能の防止）"

        worker.set_control(active=True, realign=True)
        t0 = time.monotonic()
        active_ticks = 0
        while time.monotonic() - t0 < 0.15:
            if worker.consume_tick():
                active_ticks += 1
            time.sleep(0.002)
        assert active_ticks >= 5
    finally:
        worker.request_stop()
        assert worker.try_finish_stop() is True
