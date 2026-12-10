"""Headless Win32 API test double and worker runtime helpers for PreviewClock."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple


class TimerCreateCall(NamedTuple):
    attributes: int | None
    name: str | None
    flags: int
    desired_access: int


@dataclass(frozen=True, slots=True)
class SetWaitableTimerCall:
    timer_handle: int
    due_100ns: int
    period_ms: int
    completion_routine: None
    completion_argument: None
    f_resume: bool


class FakeWin32Api:
    """Deterministic Win32 boundary used to run the real worker loop."""

    def __init__(
        self,
        *,
        qpc_frequency_hz: int = 10_000_000,
        qpc_values: list[int] | None = None,
        post_message_results: list[bool] | None = None,
        timer_creation_results: list[int | None] | None = None,
        set_timer_results: list[bool] | None = None,
        cancel_timer_results: list[bool] | None = None,
        set_event_results: list[bool] | None = None,
        destroy_window_results: list[bool] | None = None,
        unregister_class_results: list[bool] | None = None,
        wait_results: list[int] | None = None,
        auto_timer_on_start: bool | None = None,
    ) -> None:
        self.qpc_frequency_hz = qpc_frequency_hz
        self.qpc_values = list(qpc_values or [])
        self.post_message_results = list(post_message_results or [])
        self.timer_creation_results = list(timer_creation_results or [])
        self.set_timer_results = list(set_timer_results or [])
        self.cancel_timer_results = list(cancel_timer_results or [])
        self.set_event_results = list(set_event_results or [])
        self.destroy_window_results = list(destroy_window_results or [])
        self.unregister_class_results = list(unregister_class_results or [])
        self.timer_create_calls: list[TimerCreateCall] = []
        self.ordinary_timer_create_calls = 0
        self.event_create_calls: list[tuple[int | None, bool, bool, str | None]] = []
        self.set_waitable_timer_calls: list[SetWaitableTimerCall] = []
        self.cancel_waitable_timer_calls: list[int] = []
        self.wait_calls: list[tuple[tuple[int, ...], bool, int]] = []
        self.post_message_calls: list[tuple[int, int, int, int]] = []
        self.register_class_calls: list[tuple[str, int]] = []
        self.create_window_calls: list[tuple[str, int, int]] = []
        self.destroy_window_calls: list[int] = []
        self.unregister_class_calls: list[tuple[str, int]] = []
        self.close_handle_calls: list[int] = []
        self.set_event_calls: list[int] = []
        self.stop_signal_order: list[str] = []
        self.last_error = 0
        self.rearm_after_post_failure = True
        self._auto_timer_on_start = (
            bool(self.post_message_results and self.post_message_results[0] is False)
            if auto_timer_on_start is None
            else auto_timer_on_start
        )
        self._force_timer_once = False
        self._timer_armed = False
        self._auto_timer_consumed = False
        self._worker_exited = False
        self._next_handle = 100
        self._events: dict[int, bool] = {}
        self._stop_event_handle: int | None = None
        self._scripted_wait_results = deque(wait_results or [])
        self._condition = threading.Condition()
        self._qpc_index = 0
        self._module_handle = 1
        self.class_proc: Callable[..., int] | None = None
        self.last_wndclass: Any | None = None

    def _new_handle(self) -> int:
        handle = self._next_handle
        self._next_handle += 1
        return handle

    def query_performance_frequency(self) -> int:
        return self.qpc_frequency_hz

    def query_performance_counter(self) -> int:
        with self._condition:
            if self.qpc_values:
                return self.qpc_values.pop(0)
            self._qpc_index += 1
            step = max(1, self.qpc_frequency_hz // 60)
            return self._qpc_index * step

    def create_waitable_timer_ex(
        self,
        attributes: int | None,
        name: str | None,
        flags: int,
        desired_access: int,
    ) -> int:
        self.timer_create_calls.append(
            TimerCreateCall(attributes, name, flags, desired_access)
        )
        if flags != 0x00000002:
            self.ordinary_timer_create_calls += 1
            return 0
        if self.timer_creation_results:
            configured = self.timer_creation_results.pop(0)
            return int(configured or 0)
        return self._new_handle()

    def create_event(
        self,
        attributes: int | None,
        manual_reset: bool,
        initial_state: bool,
        name: str | None,
    ) -> int:
        self.event_create_calls.append((attributes, manual_reset, initial_state, name))
        handle = self._new_handle()
        if self._stop_event_handle is None:
            self._stop_event_handle = handle
        with self._condition:
            self._events[handle] = initial_state
        return handle

    def register_class_ex(
        self,
        class_name: str,
        instance: int,
        window_proc: Callable[..., int],
    ) -> int:
        self.register_class_calls.append((class_name, instance))
        self.class_proc = window_proc
        return 201

    def create_window_ex(self, class_name: str, instance: int, parent: int) -> int:
        self.create_window_calls.append((class_name, instance, parent))
        return 202

    def set_waitable_timer(
        self,
        handle: int,
        due_100ns: int,
        period_ms: int,
        completion_routine: None,
        completion_argument: None,
        resume: bool,
    ) -> bool:
        self.set_waitable_timer_calls.append(
            SetWaitableTimerCall(
                timer_handle=handle,
                due_100ns=due_100ns,
                period_ms=period_ms,
                completion_routine=completion_routine,
                completion_argument=completion_argument,
                f_resume=resume,
            )
        )
        if self.set_timer_results:
            result = self.set_timer_results.pop(0)
            if not result:
                self._worker_exited = True
                return False
        with self._condition:
            self._timer_armed = True
            self._condition.notify_all()
        return True

    def cancel_waitable_timer(self, handle: int) -> bool:
        self.cancel_waitable_timer_calls.append(handle)
        self.stop_signal_order.append("cancel_timer")
        if self.cancel_timer_results and not self.cancel_timer_results.pop(0):
            self.last_error = 6
            return False
        with self._condition:
            self._timer_armed = False
            self._condition.notify_all()
        return True

    def set_event(self, handle: int) -> bool:
        self.set_event_calls.append(handle)
        if handle == self._stop_event_handle:
            self.stop_signal_order.append("set_event")
        if self.set_event_results and not self.set_event_results.pop(0):
            self.last_error = 5
            return False
        with self._condition:
            self._events[handle] = True
            self._condition.notify_all()
        return True

    def event_is_set(self, handle: int) -> bool:
        with self._condition:
            return bool(self._events.get(handle, False))

    def wait_for_multiple_objects(
        self,
        handles: Sequence[int],
        wait_all: bool,
        timeout_ms: int,
    ) -> int:
        self.wait_calls.append((tuple(handles), wait_all, timeout_ms))
        with self._condition:
            if self._scripted_wait_results:
                return self._scripted_wait_results.popleft()
            while True:
                if self.event_is_set(handles[0]):
                    return 0
                if len(handles) > 1 and self.event_is_set(handles[1]):
                    return 1
                if self._force_timer_once:
                    self._force_timer_once = False
                    return 2
                if (
                    self._auto_timer_on_start
                    and not self._auto_timer_consumed
                    and self._timer_armed
                ):
                    self._auto_timer_consumed = True
                    return 2
                if timeout_ms != 0xFFFFFFFF:
                    self._condition.wait(timeout_ms / 1000.0)
                    return 258
                self._condition.wait(0.01)

    def post_message(self, hwnd: int, message: int, wparam: int, lparam: int) -> bool:
        self.post_message_calls.append((hwnd, message, wparam, lparam))
        result = self.post_message_results.pop(0) if self.post_message_results else True
        if not result:
            self.last_error = 5
            self.rearm_after_post_failure = False
            self._worker_exited = True
        return result

    def destroy_window(self, hwnd: int) -> bool:
        self.destroy_window_calls.append(hwnd)
        if self.destroy_window_results:
            return self.destroy_window_results.pop(0)
        return True

    def unregister_class(self, class_name: str, instance: int) -> bool:
        self.unregister_class_calls.append((class_name, instance))
        if self.unregister_class_results:
            return self.unregister_class_results.pop(0)
        return True

    def close_handle(self, handle: int) -> bool:
        self.close_handle_calls.append(handle)
        with self._condition:
            self._events.pop(handle, None)
        return True

    def get_last_error(self) -> int:
        return self.last_error

    def get_module_handle(self, module_name: str | None) -> int:
        del module_name
        return self._module_handle

    def native_window_proc(self) -> Callable[..., int]:
        def window_proc(
            hwnd: int,
            message: int,
            wparam: int,
            lparam: int,
        ) -> int:
            del hwnd, wparam, lparam
            return 1 if message == 0x0081 else 0

        return window_proc

    def auto_run_one_timer_wake(self) -> None:
        with self._condition:
            deadline = time.monotonic() + 1.0
            while not self.set_waitable_timer_calls and not self._worker_exited:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return
                self._condition.wait(remaining)
            before = len(self.set_waitable_timer_calls)
            self._force_timer_once = True
            self._condition.notify_all()
            while (
                len(self.set_waitable_timer_calls) <= before and not self._worker_exited
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return
                self._condition.wait(remaining)


def build_runtime_for_test(api: FakeWin32Api) -> Any:
    from pokecon.ui import preview_clock

    if api.post_message_results == [False]:
        api.post_message_results[:] = [True, False]
    return preview_clock._WindowsNativeRuntime(
        owner_thread_id=threading.get_native_id(),
        configured_fps=60,
        idle_interval_ms=200,
        api=api,
    )


def worker_context_for_test() -> Any:
    from pokecon.ui import preview_clock

    return preview_clock._worker_context_for_test(FakeWin32Api())
