"""高分解能プレビュー時計（Win32 WaitableTimer + Tk after() フォールバック）。

Tk の ``after_idle`` は ``after(ms)`` タイマーを飢えさせてログや Bcon タブが
止まるため絶対に使わず、下限 1ms の ``after(1)`` のみで mailbox を確認する。
``Tcl_AsyncMark`` および Python ``WNDPROC`` トランポリンもクラッシュ実績が
あるため使わない。
"""

from __future__ import annotations

import ctypes
import math
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, Literal

SUPPORTED_FPS: Final[tuple[int, ...]] = (5, 15, 30, 45, 60)

_POLL_INTERVAL_MS: Final[int] = 1
_JOIN_TIMEOUT_S: Final[float] = 0.02
_CREATE_WAITABLE_TIMER_HIGH_RESOLUTION: Final[int] = 0x00000002
_TIMER_MODIFY_STATE: Final[int] = 0x00000002
_SYNCHRONIZE: Final[int] = 0x00100000
_WAIT_OBJECT_0: Final[int] = 0
_WAIT_FAILED: Final[int] = 0xFFFFFFFF
_INFINITE: Final[int] = 0xFFFFFFFF
_HUNDRED_NS_PER_S: Final[int] = 10_000_000


class StopResult(StrEnum):
    """メインスレッドからの停止要求の結果。"""

    STOPPED = "stopped"
    PENDING = "pending"


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """1 tick の描画ディスパッチ結果。"""

    schedule: Literal["active", "idle"]


class _NativeClockError(RuntimeError):
    """Win32 高分解能タイマーを初期化できないときの例外。"""


def _validate_fps(fps: object) -> int:
    if isinstance(fps, bool) or not isinstance(fps, int) or fps not in SUPPORTED_FPS:
        raise ValueError(f"fps must be one of {SUPPORTED_FPS}, got {fps!r}")
    return fps


def _validate_idle_ms(idle_ms: object) -> int:
    if isinstance(idle_ms, bool) or not isinstance(idle_ms, int) or idle_ms <= 0:
        raise ValueError(f"idle_interval_ms must be a positive int, got {idle_ms!r}")
    return idle_ms


def _negative_due_100ns(remaining_qpc: int, qpc_freq_hz: int) -> int:
    """QPC 残り tick 数を SetWaitableTimer 用の負の相対 100ns 値へ変換する。"""
    if remaining_qpc <= 0:
        return -1
    ticks = (remaining_qpc * _HUNDRED_NS_PER_S + qpc_freq_hz - 1) // qpc_freq_hz
    return -max(1, ticks)


def _advance_deadline(now: float, deadline: float, period: float) -> float:
    """デッドラインを周期の整数倍で now より先へ進める。"""
    if period <= 0.0:
        return now
    if deadline > now:
        return deadline
    steps = int((now - deadline) // period) + 1
    return deadline + steps * period


def _build_win32_kernel32() -> Any:
    """64bit ハンドルを切り捨てないよう argtypes/restype を設定した kernel32。"""
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    k32.QueryPerformanceFrequency.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    k32.QueryPerformanceFrequency.restype = wintypes.BOOL
    k32.QueryPerformanceCounter.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    k32.QueryPerformanceCounter.restype = wintypes.BOOL

    k32.CreateWaitableTimerExW.argtypes = [
        wintypes.LPVOID,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    k32.CreateWaitableTimerExW.restype = wintypes.HANDLE

    k32.SetWaitableTimer.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_int64),
        wintypes.LONG,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.BOOL,
    ]
    k32.SetWaitableTimer.restype = wintypes.BOOL

    k32.CancelWaitableTimer.argtypes = [wintypes.HANDLE]
    k32.CancelWaitableTimer.restype = wintypes.BOOL

    k32.CreateEventW.argtypes = [
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    k32.CreateEventW.restype = wintypes.HANDLE

    k32.SetEvent.argtypes = [wintypes.HANDLE]
    k32.SetEvent.restype = wintypes.BOOL

    k32.WaitForMultipleObjects.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    k32.WaitForMultipleObjects.restype = wintypes.DWORD

    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    return k32


class _QpcTimerWorker:
    """Win32 WaitableTimer で latest-wins の tick を発行する裏スレッド。

    HWND や PostMessageW は使わない（従来の実装でも DefWindowProcW が
    握りつぶして 1ms ポーリングで動いていた）。mailbox を 1ms 周期の
    ``after(1)`` から読むだけの構成に単純化する。
    """

    def __init__(self, configured_fps: int, idle_interval_ms: int = 200) -> None:
        if os.name != "nt":
            raise _NativeClockError("native preview clock requires Windows")
        self._k32 = _build_win32_kernel32()
        freq = ctypes.c_int64()
        if (
            not self._k32.QueryPerformanceFrequency(ctypes.byref(freq))
            or freq.value <= 0
        ):
            raise _NativeClockError("QueryPerformanceFrequency failed")
        self._qpc_freq = int(freq.value)

        self._stop_event = self._k32.CreateEventW(None, True, False, None)
        self._control_event = self._k32.CreateEventW(None, False, False, None)
        self._timer = self._k32.CreateWaitableTimerExW(
            None,
            None,
            _CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
            _TIMER_MODIFY_STATE | _SYNCHRONIZE,
        )
        if not self._stop_event or not self._control_event or not self._timer:
            self._close_handles()
            raise _NativeClockError("failed to create Win32 timer/event handles")

        self._lock = threading.Lock()
        self._fps = configured_fps
        self._idle_interval_ms = max(1, int(idle_interval_ms))
        self._active = True
        self._generation = 1
        self._realign_requested = True
        self._pending_gen: int | None = None
        self._published_count = 0
        self._superseded_count = 0
        self._stop_requested = False
        self._error = ""
        self._closed = False
        self._thread = threading.Thread(
            target=self._run,
            name="PreviewClockQpcWorker",
            daemon=True,
        )
        self._thread.start()

    def _publish_tick(self) -> bool:
        with self._lock:
            if self._stop_requested:
                return False
            if self._pending_gen is not None:
                self._superseded_count += 1
            self._pending_gen = self._generation
            self._published_count += 1
            return True

    def _qpc_now(self) -> int:
        now = ctypes.c_int64()
        if not self._k32.QueryPerformanceCounter(ctypes.byref(now)):
            raise _NativeClockError("QueryPerformanceCounter failed")
        return int(now.value)

    def _arm_timer(self, remaining_qpc: int) -> None:
        due = ctypes.c_int64(_negative_due_100ns(remaining_qpc, self._qpc_freq))
        if not self._k32.SetWaitableTimer(
            self._timer, ctypes.byref(due), 0, None, None, False
        ):
            raise _NativeClockError("SetWaitableTimer failed")

    def _run(self) -> None:
        handles = (ctypes.c_void_p * 3)(
            self._stop_event,
            self._control_event,
            self._timer,
        )
        deadline_qpc = 0
        period_qpc = max(1, self._qpc_freq // self._fps)
        try:
            while True:
                with self._lock:
                    if self._stop_requested:
                        return
                    active = self._active
                    fps = self._fps
                    generation = self._generation
                    realign = self._realign_requested
                    self._realign_requested = False

                if active:
                    period_qpc = max(1, (self._qpc_freq + fps // 2) // fps)
                else:
                    # idle 中も低頻度 tick を出し続けないと active へ復帰できない。
                    period_qpc = max(
                        1, (self._qpc_freq * self._idle_interval_ms + 500) // 1000
                    )
                now_qpc = self._qpc_now()
                if realign or deadline_qpc == 0:
                    deadline_qpc = now_qpc + period_qpc
                remaining = deadline_qpc - now_qpc
                if remaining <= 0:
                    # 期限超過なら 1 tick 発行して次の整数倍グリッドへ進める
                    with self._lock:
                        if self._pending_gen is not None:
                            self._superseded_count += 1
                        self._pending_gen = generation
                        self._published_count += 1
                    steps = ((now_qpc - deadline_qpc) // period_qpc) + 1
                    deadline_qpc += steps * period_qpc
                    remaining = deadline_qpc - now_qpc
                self._arm_timer(remaining)

                wait = self._k32.WaitForMultipleObjects(3, handles, False, _INFINITE)
                if wait == _WAIT_OBJECT_0:
                    return
                if wait == _WAIT_OBJECT_0 + 1:
                    continue
                if wait == _WAIT_OBJECT_0 + 2:
                    if not self._publish_tick():
                        continue
                    now_qpc = self._qpc_now()
                    if deadline_qpc <= now_qpc:
                        steps = ((now_qpc - deadline_qpc) // period_qpc) + 1
                        deadline_qpc += steps * period_qpc
                    continue
                if wait == _WAIT_FAILED:
                    raise _NativeClockError("WaitForMultipleObjects failed")
        except Exception as exc:
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"

    def set_control(
        self,
        *,
        fps: int | None = None,
        active: bool | None = None,
        realign: bool = False,
    ) -> None:
        with self._lock:
            changed = False
            if fps is not None and fps != self._fps:
                self._fps = fps
                self._generation += 1
                self._pending_gen = None
                self._realign_requested = True
                changed = True
            if active is not None and active != self._active:
                self._active = active
                self._realign_requested = True
                if not active:
                    self._pending_gen = None
                changed = True
            if realign:
                self._generation += 1
                self._pending_gen = None
                self._realign_requested = True
                changed = True
        if changed and self._control_event:
            self._k32.SetEvent(self._control_event)

    def consume_tick(self) -> bool:
        """未消化の最新 tick があれば消費して True を返す。"""
        with self._lock:
            if self._pending_gen is None or self._pending_gen != self._generation:
                self._pending_gen = None
                return False
            self._pending_gen = None
            return True

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def error(self) -> str:
        with self._lock:
            return self._error

    def stats(self) -> tuple[int, int]:
        with self._lock:
            return self._published_count, self._superseded_count

    def request_stop(self) -> None:
        """停止イベント通知→タイマー取消の順でワーカーを起こす。"""
        with self._lock:
            self._stop_requested = True
            self._pending_gen = None
        if self._stop_event:
            self._k32.SetEvent(self._stop_event)
        if self._timer:
            self._k32.CancelWaitableTimer(self._timer)

    def try_finish_stop(self) -> bool:
        """ワーカーを短時間 join し、終了していればハンドルを閉じる。"""
        if self._closed:
            return True
        self._thread.join(timeout=_JOIN_TIMEOUT_S)
        if self._thread.is_alive():
            return False
        self._close_handles()
        return True

    def _close_handles(self) -> None:
        if self._closed:
            return
        self._closed = True
        for attr in ("_timer", "_control_event", "_stop_event"):
            handle = getattr(self, attr, None)
            if handle:
                self._k32.CloseHandle(handle)
                setattr(self, attr, None)


class PreviewClock:
    """Tk メインスレッド用のプレビュー時計（高分解能タイマー / after 排他切替）。"""

    def __init__(
        self,
        root: Any,
        dispatch_tick: Callable[[], DispatchResult],
        configured_fps: int,
        idle_interval_ms: int,
    ) -> None:
        self._root = root
        self._dispatch_tick = dispatch_tick
        self._fps = _validate_fps(configured_fps)
        self._idle_interval_ms = _validate_idle_ms(idle_interval_ms)
        self._owner_thread_id = threading.get_native_id()
        self._poll_hook: Callable[[], object] | None = None

        self._mode: Literal["stopped", "high_resolution", "after"] = "stopped"
        self._worker: _QpcTimerWorker | None = None
        self._after_id: str | None = None
        self._last_schedule: Literal["active", "idle"] = "active"
        self._fallback_deadline_s: float = 0.0
        self._in_dispatch = False

        self._dispatch_count = 0
        self._realign_count = 0

    def _assert_owner(self) -> None:
        if threading.get_native_id() != self._owner_thread_id:
            raise RuntimeError("PreviewClock must be used on its owner thread")

    def start(self) -> None:
        """時計を開始する。先に 1 tick を同期実行して初期状態を決める。"""
        self._assert_owner()
        if self._mode != "stopped":
            return
        result = self._invoke_dispatch()
        self._last_schedule = result.schedule
        try:
            worker = _QpcTimerWorker(self._fps, self._idle_interval_ms)
        except Exception:
            self._enter_after_fallback()
            return
        self._worker = worker
        self._mode = "high_resolution"
        worker.set_control(active=(result.schedule == "active"), realign=True)
        self._schedule_after(_POLL_INTERVAL_MS, self._poll_native)

    def stop(self) -> StopResult:
        """時計を停止する。ワーカーが未終了なら PENDING を返す。"""
        self._assert_owner()
        self._cancel_after()
        self._poll_hook = None
        worker = self._worker
        if worker is None:
            self._mode = "stopped"
            return StopResult.STOPPED
        worker.request_stop()
        if not worker.try_finish_stop():
            return StopResult.PENDING
        self._worker = None
        self._mode = "stopped"
        return StopResult.STOPPED

    def set_poll_hook(self, hook: Callable[[], object] | None) -> None:
        """既存の 1ms 見張り／after tick に相乗りさせる追加コールバック。"""
        self._assert_owner()
        self._poll_hook = hook

    def set_fps(self, fps: int) -> None:
        """描画上限 FPS を変更する。同じ値なら何もしない。"""
        self._assert_owner()
        validated = _validate_fps(fps)
        if validated == self._fps:
            return
        self._fps = validated
        if self._worker is not None and self._mode == "high_resolution":
            self._worker.set_control(fps=validated)
        elif self._mode == "after":
            self._fallback_deadline_s = time.monotonic()
            self._cancel_after()
            self._schedule_fallback()

    def realign(self) -> None:
        """FPS を変えずに位相だけ揃え直し、即時 1 tick を実行する。"""
        self._assert_owner()
        if self._mode == "stopped" or self._in_dispatch:
            return
        self._realign_count += 1
        result = self._invoke_dispatch()
        self._last_schedule = result.schedule
        if self._worker is not None and self._mode == "high_resolution":
            self._worker.set_control(
                active=(result.schedule == "active"),
                realign=True,
            )
        elif self._mode == "after":
            self._fallback_deadline_s = time.monotonic() + self._current_period_s()
            self._cancel_after()
            self._schedule_fallback()

    def mode(self) -> Literal["stopped", "high_resolution", "after"]:
        self._assert_owner()
        return self._mode

    def health_snapshot(self) -> dict[str, int | str | bool]:
        """テレメトリ用の軽量スナップショット。"""
        published, superseded = (
            self._worker.stats() if self._worker is not None else (0, 0)
        )
        return {
            "mode": self._mode,
            "configured_fps": self._fps,
            "schedule": self._last_schedule,
            "main_dispatch_count": self._dispatch_count,
            "worker_tick_published_count": published,
            "pending_tick_superseded_count": superseded,
            "realign_count": self._realign_count,
            "worker_alive": self._worker.is_alive()
            if self._worker is not None
            else False,
            "worker_error": self._worker.error() if self._worker is not None else "",
        }

    def _current_period_s(self) -> float:
        if self._last_schedule == "idle":
            return self._idle_interval_ms / 1000.0
        return 1.0 / float(self._fps)

    def _invoke_dispatch(self) -> DispatchResult:
        self._in_dispatch = True
        try:
            self._dispatch_count += 1
            return self._dispatch_tick()
        finally:
            self._in_dispatch = False

    def _run_poll_hook(self) -> None:
        hook = self._poll_hook
        if hook is None:
            return
        hook()

    def _schedule_after(self, delay_ms: int, callback: Callable[[], None]) -> None:
        # 必ず 1ms 以上。0ms や after_idle は Tk の他タイマー・再描画を飢えさせる。
        safe_delay = max(_POLL_INTERVAL_MS, int(delay_ms))
        self._after_id = self._root.after(safe_delay, callback)

    def _cancel_after(self) -> None:
        after_id = self._after_id
        if after_id is None:
            return
        self._after_id = None
        try:
            self._root.after_cancel(after_id)
        except Exception:
            pass

    def _poll_native(self) -> None:
        self._after_id = None
        worker = self._worker
        if self._mode != "high_resolution" or worker is None:
            return
        if not worker.is_alive() or worker.error():
            worker.request_stop()
            worker.try_finish_stop()
            self._worker = None
            self._enter_after_fallback()
            return
        try:
            self._run_poll_hook()
            if worker.consume_tick():
                result = self._invoke_dispatch()
                self._last_schedule = result.schedule
                worker.set_control(active=(result.schedule == "active"))
        finally:
            if self._mode == "high_resolution":
                self._schedule_after(_POLL_INTERVAL_MS, self._poll_native)

    def _enter_after_fallback(self) -> None:
        self._cancel_after()
        self._mode = "after"
        self._fallback_deadline_s = time.monotonic() + self._current_period_s()
        self._schedule_fallback()

    def _schedule_fallback(self) -> None:
        now = time.monotonic()
        period = self._current_period_s()
        self._fallback_deadline_s = _advance_deadline(
            now, self._fallback_deadline_s, period
        )
        delay_ms = max(
            _POLL_INTERVAL_MS, math.ceil((self._fallback_deadline_s - now) * 1000.0)
        )
        self._schedule_after(delay_ms, self._fallback_tick)

    def _fallback_tick(self) -> None:
        self._after_id = None
        if self._mode != "after":
            return
        result = self._invoke_dispatch()
        self._last_schedule = result.schedule
        self._run_poll_hook()
        if self._mode == "after":
            self._schedule_fallback()
