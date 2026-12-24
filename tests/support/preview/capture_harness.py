"""Real-Tk CaptureArea harness for preview FPS E2E measurement."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Mapping
from typing import Any, assert_never

from support.preview.instrumentation import PresentInstrumentation, SyntheticFrameSource
from support.preview.models import (
    NS_PER_S,
    SOURCE_HEIGHT,
    SOURCE_WIDTH,
    ConfigError,
    E2EConfig,
    HarnessStateError,
    RunClass,
    Window,
)
from support.preview.reporting import (
    _root_is_destroyed,
    _source_pins,
    _start_capture_and_get_clock,
    _tk_delay_ms,
)
from support.preview.teardown import _clock_worker_alive, _pending_after_ids


class RealCaptureHarness:
    def __init__(self, config: E2EConfig) -> None:
        self.config = config
        self.root: Any | None = None
        self.source: SyntheticFrameSource | None = None
        self.area: Any | None = None
        self.instrumentation: PresentInstrumentation | None = None
        self.is_show: Any | None = None
        self.clock: Any | None = None
        self.clock_mode = "after"
        self.dispatch_oracle = "legacy CaptureArea.after callback entry"
        self.start_pins = _source_pins()
        self.end_pins = self.start_pins
        self.start_snapshot: dict[str, Any] = {}
        self.end_snapshot: dict[str, Any] = {}
        self.end_accounting: Mapping[str, Any] = {"latest_only_accounting_ok": False}
        self.health_rows: list[dict[str, Any]] = []
        self.measurement_window: Window | None = None
        self.stop_result: str = "not_stopped"
        self.preview_worker_native_id = 0
        self.main_native_id = threading.get_native_id()
        self._preview_clock_module: Any | None = None
        self.preview_clock_available = False
        self._original_factory: Any | None = None
        self._measurement_stop_after_id: str | None = None
        self._measurement_quit_after_id: str | None = None
        self._closed = False

    def _install_factory_patch(self) -> None:
        try:
            from pokecon.ui import preview_clock
        except ImportError:
            return
        self._preview_clock_module = preview_clock
        self.preview_clock_available = True
        self._original_factory = preview_clock._QpcTimerWorker
        original_factory = self._original_factory
        match self.config.run_class:
            case RunClass.DIAGNOSTIC:
                diagnostic_rate_hz = self.config.diagnostic_rate_hz
                if diagnostic_rate_hz is None:
                    raise ConfigError(
                        "POKECON_FPS_DIAGNOSTIC_RATE_HZ",
                        "is required for diagnostic runs",
                    )

                def diagnostic_factory(
                    configured_fps: int, idle_interval_ms: int = 200
                ) -> Any:
                    _ = configured_fps
                    return original_factory(
                        int(diagnostic_rate_hz),
                        idle_interval_ms,
                    )

                setattr(preview_clock, "_QpcTimerWorker", diagnostic_factory)
            case RunClass.FALLBACK_FUNCTIONAL:

                def fallback_factory(*_args: Any, **_kwargs: Any) -> Any:
                    raise preview_clock._NativeClockError(
                        "E2E forced native initialization failure"
                    )

                setattr(preview_clock, "_QpcTimerWorker", fallback_factory)
            case RunClass.NATIVE_PRODUCTION:
                return
            case unreachable:
                assert_never(unreachable)

    def _restore_factory_patch(self) -> None:
        preview_clock = self._preview_clock_module
        original_factory = self._original_factory
        if preview_clock is not None and original_factory is not None:
            setattr(preview_clock, "_QpcTimerWorker", original_factory)
        self._preview_clock_module = None
        self._original_factory = None

    def _make_source(self) -> Any:
        # The single place a source is chosen. Synthetic by default; a subclass
        # that measures a physical board overrides this and nothing else, so the
        # Tk root, the area, the instrumentation, the clock and the report are
        # the identical machinery for both. A second construction site would let
        # the two runs diverge silently, so there must only ever be one.
        return getattr(
            sys.modules.get("preview_fps_support"),
            "SyntheticFrameSource",
            SyntheticFrameSource,
        )(self.config.source_hz)

    def start(self) -> None:
        import tkinter as tk

        from pokecon.ui.GuiAssets import CaptureArea

        self._install_factory_patch()
        self.source = self._make_source()
        self.root = tk.Tk()
        self.root.title("PokeCon preview FPS E2E")
        self.root.geometry("1280x720+0+0")
        setattr(
            self.root,
            "is_use_left_stick_mouse",
            tk.BooleanVar(master=self.root, value=True),
        )
        setattr(
            self.root,
            "is_use_right_stick_mouse",
            tk.BooleanVar(master=self.root, value=True),
        )
        self.is_show = tk.BooleanVar(master=self.root, value=True)
        self.area = CaptureArea(
            self.source,
            self.config.configured_fps,
            self.is_show,
            None,
            master=self.root,
            show_width=SOURCE_WIDTH,
            show_height=SOURCE_HEIGHT,
            take_stick_log=False,
        )
        self.area.pack(fill=tk.BOTH, expand=True)
        self.root.update_idletasks()
        self.source.start()
        dispatch_target = (
            None
            if self.config.run_class is RunClass.FALLBACK_FUNCTIONAL
            else "_dispatch_tick"
        )
        self.instrumentation = PresentInstrumentation(
            self.area,
            configured_fps=self.config.configured_fps,
            dispatch_target=dispatch_target,
        )
        self.clock = _start_capture_and_get_clock(self.area)
        self.dispatch_oracle = self.instrumentation.dispatch_oracle
        if self.clock is None:
            self.clock_mode = "after"
        else:
            self.clock_mode = str(self.clock.mode())
            snapshot = self.clock.health_snapshot()
            self.preview_worker_native_id = int(
                snapshot.get("worker_thread_native_id", 0)
            )
        self.health_rows.append(
            {
                "record_type": "harness_start",
                "clock_mode": self.clock_mode,
                "configured_fps": self.config.configured_fps,
                "diagnostic_rate_hz": self.config.diagnostic_rate_hz,
                "thread_ids": self.thread_ids_payload(),
            }
        )

    def _record_transition(
        self, transition: str, before: Mapping[str, Any], after: Mapping[str, Any]
    ) -> None:
        self.health_rows.append(
            {
                "record_type": "schedule_transition",
                "transition": transition,
                "before": dict(before),
                "after": dict(after),
            }
        )

    def _health_snapshot(self) -> dict[str, Any]:
        if self.clock is None:
            return {}
        return dict(self.clock.health_snapshot())

    def begin_evidence_window(self, measurement_start_ns: int) -> None:
        if self.clock is not None:
            self.clock._begin_evidence_window()
            self.start_snapshot = self._health_snapshot()
        else:
            self.start_snapshot = {}
        self.health_rows.append(
            {
                "record_type": "measurement_start_snapshot",
                "perf_counter_ns": measurement_start_ns,
                "snapshot": self.start_snapshot,
            }
        )

    def end_evidence_window(self, actual_window_end_ns: int) -> None:
        if self.clock is not None:
            self.end_accounting = self.clock._end_evidence_window()
            self.end_snapshot = self._health_snapshot()
        else:
            self.end_accounting = {"latest_only_accounting_ok": False}
            self.end_snapshot = {}
        self.health_rows.append(
            {
                "record_type": "measurement_end_snapshot",
                "perf_counter_ns": actual_window_end_ns,
                "snapshot": self.end_snapshot,
                "accounting": dict(self.end_accounting),
            }
        )
        if self.area is None:
            raise HarnessStateError("CaptureArea was not created")
        self._record_stop_result(self.area.stopCapture())
        if self.stop_result == "pending":
            self._schedule_measurement_stop_retry()
        else:
            self._schedule_measurement_quit()

    def _record_stop_result(self, result: Any) -> None:
        self.stop_result = (
            "stopped" if result is None else str(getattr(result, "value", result))
        )

    def _schedule_measurement_stop_retry(self) -> None:
        if self.root is None or self._measurement_stop_after_id is not None:
            return
        self._measurement_stop_after_id = str(
            self.root.after(50, self._retry_measurement_stop)
        )

    def _schedule_measurement_quit(self) -> None:
        if self.root is None or self._measurement_quit_after_id is not None:
            return
        self._measurement_quit_after_id = str(
            self.root.after(50, self._quit_after_measurement_stop)
        )

    def _retry_measurement_stop(self) -> None:
        self._measurement_stop_after_id = None
        if self.area is None:
            raise HarnessStateError("CaptureArea was not created")
        self._record_stop_result(self.area.stopCapture())
        if self.stop_result == "pending":
            self._schedule_measurement_stop_retry()
            return
        self._schedule_measurement_quit()

    def _quit_after_measurement_stop(self) -> None:
        self._measurement_quit_after_id = None
        if self.root is not None:
            self.root.quit()

    def _complete_five_hz_warmup(self, root: Any) -> None:
        area = self.area
        is_show = self.is_show
        instrumentation = self.instrumentation
        if area is None or is_show is None or instrumentation is None:
            raise HarnessStateError("5 Hz warmup harness is incomplete")
        before = self._health_snapshot()
        area.setFps(15)
        self._record_transition("set_fps_15", before, self._health_snapshot())
        root.after(67, lambda: self._complete_five_hz_idle(root))

    def _complete_five_hz_idle(self, root: Any) -> None:
        area = self.area
        is_show = self.is_show
        instrumentation = self.instrumentation
        if area is None or is_show is None or instrumentation is None:
            raise HarnessStateError("5 Hz idle harness is incomplete")
        before = self._health_snapshot()
        area.setFps(5)
        self._record_transition("set_fps_5", before, self._health_snapshot())
        before_idle = self._health_snapshot()
        is_show.set(False)
        self._record_transition(
            "show_false",
            before_idle,
            self._health_snapshot(),
        )
        idle_turns = 0
        started_ns = time.perf_counter_ns()

        def check_idle() -> None:
            nonlocal idle_turns
            idle_turns += 1
            elapsed_ns = time.perf_counter_ns() - started_ns
            if idle_turns < 2 or elapsed_ns < 400_000_000:
                root.after(50, check_idle)
                return
            before_idle = self._health_snapshot()
            is_show.set(True)
            self._record_transition(
                "show_true",
                before_idle,
                self._health_snapshot(),
            )
            root.after(200, self._begin_measurement_window)

        root.after(50, check_idle)

    def _begin_measurement_window(self) -> None:
        root = self.root
        if root is None:
            raise HarnessStateError("Tk root was not created")
        measurement_start_ns = time.perf_counter_ns()
        self.begin_evidence_window(measurement_start_ns)
        nominal_end_ns = measurement_start_ns + int(
            self.config.measurement_s * NS_PER_S
        )
        self.measurement_window = Window(measurement_start_ns, nominal_end_ns)
        root.after(
            _tk_delay_ms(int(self.config.measurement_s * NS_PER_S)),
            self._measurement_tick,
        )

    def _measurement_tick(self) -> None:
        if self.measurement_window is None or self.root is None:
            raise HarnessStateError("measurement window was not initialized")
        now_ns = time.perf_counter_ns()
        if now_ns < self.measurement_window.end_ns:
            remaining_ns = self.measurement_window.end_ns - now_ns
            self.root.after(
                _tk_delay_ms(remaining_ns),
                self._measurement_tick,
            )
            return
        self.end_evidence_window(now_ns)
        self.measurement_window = Window(
            self.measurement_window.start_ns,
            now_ns,
        )

    def run_measurement(self) -> Window:
        root = self.root
        if root is None:
            raise HarnessStateError("harness was not started")
        origin_ns = time.perf_counter_ns()
        warmup_deadline_ns = origin_ns + int(self.config.warmup_s * NS_PER_S)

        def warmup_tick() -> None:
            now_ns = time.perf_counter_ns()
            if now_ns < warmup_deadline_ns:
                remaining_ns = warmup_deadline_ns - now_ns
                root.after(
                    _tk_delay_ms(remaining_ns),
                    warmup_tick,
                )
                return
            if self.config.configured_fps == 5:
                self._complete_five_hz_warmup(root)
            else:
                self._begin_measurement_window()

        root.after(0, warmup_tick)
        root.mainloop()
        if self.measurement_window is None:
            raise HarnessStateError("Tk event loop ended before measurement completed")
        return self.measurement_window

    def thread_ids_payload(self) -> dict[str, int | None | str]:
        source_thread_id = (
            0 if self.source is None else self.source.producer_thread_native_id()
        )
        return {
            "schema_version": 1,
            "main": self.main_native_id,
            "window_owner": self.main_native_id,
            "preview_worker": self.preview_worker_native_id,
            "camera_source": source_thread_id,
            "camera_thread": None,
            "camera_thread_claim": "not_applicable_synthetic_source",
        }

    def close(self) -> dict[str, Any]:
        if self._closed:
            return {"already_closed": True}
        phase_order: list[str] = []
        if self.area is not None:
            self._record_stop_result(self.area.stopCapture())
        if self._measurement_stop_after_id is not None and self.root is not None:
            self.root.after_cancel(self._measurement_stop_after_id)
            self._measurement_stop_after_id = None
        if self._measurement_quit_after_id is not None and self.root is not None:
            self.root.after_cancel(self._measurement_quit_after_id)
            self._measurement_quit_after_id = None
        phase_order.append("preview_stop")
        source_stopped = True
        if self.source is not None:
            source_stopped = self.source.stop()
        phase_order.append("synthetic_source_stop")
        instrumentation_closed = True
        if self.instrumentation is not None:
            self.instrumentation.close()
        phase_order.append("instrumentation_restore")
        self._restore_factory_patch()
        pending_after_ids = [] if self.root is None else _pending_after_ids(self.root)
        preview_worker_alive = _clock_worker_alive(self.clock)
        root_destroyed = False
        if self.root is not None:
            import tkinter as tk

            try:
                self.root.destroy()
                root_destroyed = _root_is_destroyed(self.root)
            except (tk.TclError, RuntimeError, AttributeError):
                root_destroyed = False
        phase_order.append("root_destroy")
        self._closed = True
        camera_summary = {} if self.source is None else self.source.camera_summary()
        class_evidence: bool | None = None
        if self.clock is not None:
            health = self._health_snapshot()
            class_evidence = bool(
                health.get("window_class_destroyed", False)
                and health.get("window_class_unregistered", False)
            )
        return {
            "stop_result": self.stop_result,
            "root_alive_while_pending": None,
            "root_destroyed_after_stop": root_destroyed,
            "preview_worker_alive": preview_worker_alive,
            "synthetic_source_alive": (
                False if self.source is None else self.source.is_alive()
            ),
            "post_teardown_camera_read_count": int(
                camera_summary.get("post_teardown_camera_read_count", 0)
            ),
            "pending_after_ids": pending_after_ids,
            "window_class_destroyed": class_evidence,
            "window_class_unregistered": class_evidence,
            "source_stopped": source_stopped,
            "instrumentation_closed": instrumentation_closed,
            "phase_order": phase_order,
            "preview_clock_available": self.preview_clock_available,
            "pending_teardown_proven": False,
        }
