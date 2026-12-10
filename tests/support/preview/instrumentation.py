"""Synthetic frame source and compose/present instrumentation for preview FPS tests."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

from support.preview.models import (
    NS_PER_MS,
    NS_PER_S,
    SOURCE_HEIGHT,
    SOURCE_HZ,
    SOURCE_WIDTH,
    SYNTHETIC_CAPTURE_DEVICE,
    CallbackSchedule,
    CameraReadRecord,
    ConfigError,
    DispatchRecord,
    DrawRecord,
    PresentRecord,
)
from support.preview.reporting import select_dispatch_target


class SyntheticFrameSource:
    physical_camera_evidence = False
    physical_unique_frame_claim = False

    def __init__(self, source_hz: int = SOURCE_HZ) -> None:
        if source_hz != SOURCE_HZ:
            raise ConfigError("POKECON_FPS_SOURCE_HZ", "must be exactly 180")
        self.source_hz = source_hz
        self.capture_size = (SOURCE_WIDTH, SOURCE_HEIGHT)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._stopped = False
        self._frame = np.empty((SOURCE_HEIGHT, SOURCE_WIDTH, 3), dtype=np.uint8)
        self._frame[:] = (23, 47, 91)
        self._frame.setflags(write=False)
        self._seq = 0
        self._last_read_seq: int | None = None
        self._reads: list[CameraReadRecord] = []
        self._publish_ns: list[int] = []
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._stopped = False
        self._thread = threading.Thread(
            target=self._produce,
            name="PreviewFpsSyntheticSource",
            daemon=True,
        )
        self._thread.start()

    def _produce(self) -> None:
        period_ns = NS_PER_S // self.source_hz
        next_ns = time.perf_counter_ns()
        while not self._stop.is_set():
            now_ns = time.perf_counter_ns()
            if now_ns < next_ns:
                if self._stop.wait((next_ns - now_ns) / NS_PER_S):
                    return
                continue
            with self._lock:
                self._seq += 1
                self._publish_ns.append(now_ns)
            next_ns += period_ns
            if next_ns <= now_ns:
                skipped = (now_ns - next_ns) // period_ns + 1
                next_ns += skipped * period_ns

    def stop(self) -> bool:
        self._stop.set()
        with self._lock:
            self._stopped = True
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=1.0)
        return not thread.is_alive()

    def destroy(self) -> bool:
        return self.stop()

    def is_alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def producer_thread_native_id(self) -> int:
        thread = self._thread
        if thread is None or thread.native_id is None:
            return 0
        return int(thread.native_id)

    def _record_read_locked(
        self,
        sequence: int,
        *,
        frame_present: bool,
        error: str | None,
    ) -> None:
        duplicate = self._last_read_seq == sequence
        regression = self._last_read_seq is not None and sequence < self._last_read_seq
        self._reads.append(
            CameraReadRecord(
                perf_counter_ns=time.perf_counter_ns(),
                thread_native_id=threading.get_native_id(),
                sequence=sequence,
                frame_present=frame_present,
                duplicate=duplicate,
                regression=regression,
                error=error,
                post_teardown=self._stopped,
            )
        )
        self._last_read_seq = sequence

    def readFrame(self, copy: bool = False) -> np.ndarray | None:
        if copy:
            raise AssertionError("synthetic source is immutable")
        with self._lock:
            self._record_read_locked(
                self._seq,
                frame_present=True,
                error=None,
            )
            return self._frame

    def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray | None, int]:
        if copy:
            raise AssertionError("synthetic source is immutable")
        with self._lock:
            sequence = self._seq
            self._record_read_locked(
                sequence,
                frame_present=True,
                error=None,
            )
            return self._frame, sequence

    def readFrameWithTiming(
        self, copy: bool = False
    ) -> tuple[np.ndarray | None, int, int, int]:
        # core.Camera と同じ 4 つ組。提示経路の入力はここを通る。
        if copy:
            raise AssertionError("synthetic source is immutable")
        with self._lock:
            sequence = self._seq
            self._record_read_locked(
                sequence,
                frame_present=True,
                error=None,
            )
            t_capture_ns = time.perf_counter_ns()
            t_ready_ns = time.perf_counter_ns()
            return self._frame, sequence, t_capture_ns, t_ready_ns

    def frame_seq(self) -> int:
        with self._lock:
            return self._seq

    def camera_records(self) -> tuple[CameraReadRecord, ...]:
        with self._lock:
            return tuple(self._reads)

    def camera_summary(self) -> dict[str, Any]:
        rows = self.camera_records()
        sequences = [row.sequence for row in rows]
        return {
            "camera_read_count": len(rows),
            "camera_frame_present_count": sum(row.frame_present for row in rows),
            "camera_none_count": sum(not row.frame_present for row in rows),
            "camera_read_error_count": sum(row.error is not None for row in rows),
            "camera_unique_sequence_count": len(set(sequences)),
            "camera_duplicate_sequence_count": sum(row.duplicate for row in rows),
            "camera_sequence_regression_count": sum(row.regression for row in rows),
            "camera_last_sequence": sequences[-1] if sequences else 0,
            "post_teardown_camera_read_count": sum(row.post_teardown for row in rows),
            "camera_thread_claim": "not_applicable_synthetic_source",
            "capture_device": dict(SYNTHETIC_CAPTURE_DEVICE),
        }


class PresentInstrumentation:
    def __init__(
        self,
        area: Any,
        configured_fps: int,
        dispatch_target: str | None = None,
    ) -> None:
        self.area = area
        self.configured_fps = configured_fps
        self.surface = area._surface
        self.target_name, self.dispatch_oracle = select_dispatch_target(
            area,
            dispatch_target,
        )
        self.original_dispatch = getattr(area, self.target_name)
        self.original_after = area.after
        self.original_draw = area._drawFrame
        self.original_compose = self.surface.compose
        self.original_present = self.surface.present
        self.target_had_instance_value = self.target_name in vars(area)
        self.target_instance_value = vars(area).get(self.target_name)
        self.after_had_instance_value = "after" in vars(area)
        self.after_instance_value = vars(area).get("after")
        self.draw_had_instance_value = "_drawFrame" in vars(area)
        self.draw_instance_value = vars(area).get("_drawFrame")
        self.compose_had_instance_value = "compose" in vars(self.surface)
        self.compose_instance_value = vars(self.surface).get("compose")
        self.present_had_instance_value = "present" in vars(self.surface)
        self.present_instance_value = vars(self.surface).get("present")
        self.dispatch_records: list[DispatchRecord] = []
        self.presents: list[PresentRecord] = []
        self.draws: list[DrawRecord] = []
        self.callback_schedules: list[CallbackSchedule] = []
        self._active_dispatch: DispatchRecord | None = None
        self._active_draw: DrawRecord | None = None
        self._last_draw_sequence: int | None = None
        self._compose_duration_ns = 0
        self._next_dispatch_id = 0
        self._closed = False
        self._dispatch_result_type: Any = None
        try:
            from pokecon.ui import preview_clock

            self._dispatch_result_type = preview_clock.DispatchResult
        except ImportError:
            self._dispatch_result_type = None
        self._install()

    def _clock_health(self) -> Mapping[str, Any]:
        clock = getattr(self.area, "_preview_clock", None)
        if clock is None:
            return {}
        return clock.health_snapshot()

    def _install(self) -> None:
        def dispatch_wrapper(*args: Any, **kwargs: Any) -> Any:
            health = self._clock_health()
            record = DispatchRecord(
                dispatch_id=self._next_dispatch_id,
                dispatch_enter_ns=time.perf_counter_ns(),
                dispatch_exit_ns=None,
                sequence=int(health.get("last_sequence", 0)),
                epoch=int(health.get("epoch", 0)),
                generation=int(health.get("generation", 0)),
                configured_fps=int(health.get("configured_fps", self.configured_fps)),
                schedule="unknown",
                present_observed=False,
            )
            self._next_dispatch_id += 1
            previous = self._active_dispatch
            self._active_dispatch = record
            try:
                result = self.original_dispatch(*args, **kwargs)
                if self._dispatch_result_type is not None and isinstance(
                    result, self._dispatch_result_type
                ):
                    record.schedule = str(result.schedule)
                else:
                    record.schedule = "legacy_unknown"
                return result
            finally:
                record.dispatch_exit_ns = time.perf_counter_ns()
                self.dispatch_records.append(record)
                self._active_dispatch = previous

        def after_wrapper(
            delay_ms: int, callback: Callable[..., Any], *args: Any, **kwargs: Any
        ) -> Any:
            enter_ns = time.perf_counter_ns()
            after_id = self.original_after(delay_ms, callback, *args, **kwargs)
            self.callback_schedules.append(
                CallbackSchedule(
                    callback_name=getattr(
                        callback, "__name__", type(callback).__name__
                    ),
                    requested_delay_ms=int(delay_ms),
                    schedule_enter_ns=enter_ns,
                    scheduled_due_ns=enter_ns + int(delay_ms) * NS_PER_MS,
                    after_id=str(after_id),
                )
            )
            return after_id

        def draw_wrapper(frame: Any, sequence: int | None = None) -> Any:
            enter_ns = time.perf_counter_ns()
            duplicate = sequence is not None and sequence == self._last_draw_sequence
            if sequence is not None:
                self._last_draw_sequence = sequence
            record = DrawRecord(
                draw_enter_ns=enter_ns,
                draw_exit_ns=enter_ns,
                sequence=sequence,
                frame_present=frame is not None,
                duplicate_sequence=duplicate,
            )
            self.draws.append(record)
            previous = self._active_draw
            self._active_draw = record
            try:
                return self.original_draw(frame, sequence)
            finally:
                self.draws[-1] = DrawRecord(
                    draw_enter_ns=record.draw_enter_ns,
                    draw_exit_ns=time.perf_counter_ns(),
                    sequence=record.sequence,
                    frame_present=record.frame_present,
                    duplicate_sequence=record.duplicate_sequence,
                )
                self._active_draw = previous

        def compose_wrapper(*args: Any, **kwargs: Any) -> Any:
            enter_ns = time.perf_counter_ns()
            try:
                return self.original_compose(*args, **kwargs)
            finally:
                self._compose_duration_ns = time.perf_counter_ns() - enter_ns

        def present_wrapper(*args: Any, **kwargs: Any) -> Any:
            enter_ns = time.perf_counter_ns()
            active_dispatch = self._active_dispatch
            active_draw = self._active_draw
            try:
                return self.original_present(*args, **kwargs)
            finally:
                exit_ns = time.perf_counter_ns()
                if active_dispatch is not None:
                    active_dispatch.present_observed = True
                self.presents.append(
                    PresentRecord(
                        present_enter_ns=enter_ns,
                        present_exit_ns=exit_ns,
                        present_duration_ns=exit_ns - enter_ns,
                        compose_duration_ns=self._compose_duration_ns,
                        sequence=active_draw.sequence if active_draw else None,
                        dispatch_id=(
                            active_dispatch.dispatch_id if active_dispatch else None
                        ),
                    )
                )

        setattr(self.area, self.target_name, dispatch_wrapper)
        self.area.after = after_wrapper
        self.area._drawFrame = draw_wrapper
        self.surface.compose = compose_wrapper
        self.surface.present = present_wrapper

    @staticmethod
    def _restore_instance(target: Any, name: str, had_value: bool, value: Any) -> None:
        if had_value:
            setattr(target, name, value)
            return
        try:
            delattr(target, name)
        except AttributeError:
            return

    def close(self) -> None:
        if self._closed:
            return
        self._restore_instance(
            self.area,
            self.target_name,
            self.target_had_instance_value,
            self.target_instance_value,
        )
        self._restore_instance(
            self.area,
            "after",
            self.after_had_instance_value,
            self.after_instance_value,
        )
        self._restore_instance(
            self.area,
            "_drawFrame",
            self.draw_had_instance_value,
            self.draw_instance_value,
        )
        self._restore_instance(
            self.surface,
            "compose",
            self.compose_had_instance_value,
            self.compose_instance_value,
        )
        self._restore_instance(
            self.surface,
            "present",
            self.present_had_instance_value,
            self.present_instance_value,
        )
        self._closed = True

    def dispatch_entries(self) -> tuple[int, ...]:
        return tuple(record.dispatch_enter_ns for record in self.dispatch_records)

    def present_entries(self) -> tuple[int, ...]:
        return tuple(record.present_enter_ns for record in self.presents)


