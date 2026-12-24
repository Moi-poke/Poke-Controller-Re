"""Teardown probe and post-shutdown verification helpers for preview FPS tests."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

from support.preview.instrumentation import SyntheticFrameSource
from support.preview.models import (
    ARTIFACT_MANIFEST_FILE,
    GAP_THRESHOLD_NS,
    REPORT_SCHEMA_VERSION,
    SOURCE_HEIGHT,
    SOURCE_WIDTH,
    SYNTHETIC_CAPTURE_DEVICE,
    CadenceResult,
    E2EConfig,
    FilePin,
    HarnessStateError,
    PerformanceReference,
)
from support.preview.reporting import (
    EvidenceWriter,
    _root_exists,
    _root_is_destroyed,
    _source_pin_rows,
    _source_pins,
    _start_capture_and_get_clock,
    _write_artifacts,
    cadence_contract,
    source_pins_complete,
    source_pins_unchanged,
    thread_ids_valid,
)


class _TeardownDependencies:
    stats_dirty = False
    stop_waited = 0
    sender: Any = None

    def notify_closing(self) -> None:
        return None

    def cancel_watch(self) -> None:
        return None

    def shutdown(self, *_args: Any) -> bool:
        return True

    def stop_keyboard(self) -> None:
        return None


class _ZeroHeightPane:
    def winfo_height(self) -> int:
        return 0


def _pending_after_ids(root: Any) -> list[str]:
    import tkinter as tk

    try:
        return [str(after_id) for after_id in root.tk.call("after", "info")]
    except (tk.TclError, TypeError, ValueError):
        return []


def _clock_worker_alive(clock: Any) -> bool:
    runtime = getattr(clock, "_runtime", None)
    worker = getattr(clock, "_worker", None)
    if worker is None and runtime is not None:
        worker = getattr(runtime, "worker", None)
    if worker is None and runtime is not None:
        worker = getattr(runtime, "_thread", None)
    return bool(
        worker is not None
        and callable(getattr(worker, "is_alive", None))
        and worker.is_alive()
    )


def _zero_camera_evidence() -> dict[str, Any]:
    return {
        "camera_read_count": 0,
        "camera_frame_present_count": 0,
        "camera_none_count": 0,
        "camera_read_error_count": 0,
        "camera_unique_sequence_count": 0,
        "camera_duplicate_sequence_count": 0,
        "camera_sequence_regression_count": 0,
        "camera_last_sequence": 0,
        "post_teardown_camera_read_count": 0,
        "camera_thread_claim": "not_applicable_synthetic_source",
        "capture_device": dict(SYNTHETIC_CAPTURE_DEVICE),
    }


def _write_teardown_result(
    config: E2EConfig,
    writer: EvidenceWriter,
    *,
    start_pins: Mapping[str, FilePin],
    end_pins: Mapping[str, FilePin],
    teardown: Mapping[str, Any],
    camera: Mapping[str, Any],
    thread_ids: Mapping[str, int | str | None],
    health: Mapping[str, Any],
) -> dict[str, Any]:
    pins_unchanged = source_pins_unchanged(start_pins, end_pins)
    pins_complete = source_pins_complete(end_pins)
    pending_proven = bool(teardown.get("pending_teardown_proven"))
    functional_ok = bool(
        teardown.get("stop_result") == "stopped"
        and teardown.get("root_alive_while_pending") is True
        and teardown.get("root_destroyed_after_stop") is True
        and teardown.get("preview_worker_alive") is False
        and teardown.get("synthetic_source_alive") is False
        and teardown.get("post_teardown_camera_read_count") == 0
        and teardown.get("pending_after_ids") == []
        and teardown.get("window_class_destroyed") is True
        and teardown.get("window_class_unregistered") is True
    )
    evidence_ok = bool(
        pending_proven
        and functional_ok
        and pins_unchanged
        and pins_complete
        and thread_ids_valid(thread_ids)
    )
    contract = cadence_contract(config.configured_fps)
    camera_rows = list(camera.get("records", []))
    report_camera = {key: value for key, value in camera.items() if key != "records"}
    report: dict[str, Any] = {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "test_id": config.test_id,
        "phase": config.phase.value,
        "configured_fps": config.configured_fps,
        "diagnostic_rate_hz": config.diagnostic_rate_hz,
        "run_class": config.run_class.value,
        "diagnostic_only": False,
        "clock_mode": str(teardown.get("clock_mode", "unavailable")),
        "target_mean_min_hz": contract.target_mean_min_hz,
        "target_mean_max_hz": contract.target_mean_max_hz,
        "target_p1_min_hz": contract.target_p1_min_hz,
        "cap_tolerance_hz": contract.cap_tolerance_hz,
        "cap_tolerance_semantics": contract.cap_tolerance_semantics,
        "measurement_start_ns": 0,
        "nominal_window_end_ns": 0,
        "actual_window_end_ns": 0,
        "measurement_overshoot_ns": 0,
        "measurement_overshoot_limit_ns": 0,
        "measurement_overshoot_ok": False,
        "dispatch_summary": asdict(CadenceResult(0, 0.0, 0.0)),
        "present_summary": asdict(CadenceResult(0, 0.0, 0.0)),
        "production_accepted": False,
        "functional_accepted": functional_ok,
        "test_passed": evidence_ok,
        "accepted": False,
        "performance_reference": asdict(PerformanceReference(within_reference=False)),
        "period_skipped_count": 0,
        "blit_skipped_no_new_frame": 0,
        "suppressed_blit_interval_count": 0,
        "worker_tick_published_count": 0,
        "pending_tick_superseded_count": 0,
        "main_dispatch_count": 0,
        "stale_tick_dropped_count": 0,
        "pending_tick_present_at_window_end": 0,
        "latest_only_accounting_ok": False,
        "wake_reason_counts": {},
        "gap_threshold_ns": GAP_THRESHOLD_NS,
        "dispatch_gaps": [],
        "present_gaps": [],
        "worker_tick_gaps": [],
        "control_wake_gaps": [],
        "thread_ids": dict(thread_ids),
        "source_pins_unchanged": pins_unchanged,
        "source_pins_complete": pins_complete,
        "artifact_manifest_path": ARTIFACT_MANIFEST_FILE,
        "physical_camera_evidence": False,
        "physical_unique_frame_claim": False,
        "compositor_or_scanout_proof": False,
        "status": "passed" if evidence_ok else "failed",
        "teardown": dict(teardown),
    }
    report.update(report_camera)
    source_pins = {
        "schema_version": 1,
        "start": _source_pin_rows(start_pins),
        "end": _source_pin_rows(end_pins),
        "unchanged": pins_unchanged,
        "complete": pins_complete,
    }
    _write_artifacts(
        writer,
        report,
        {
            "wakes": [],
            "clock_pairs": [],
            "present_intervals": [],
            "dispatch_intervals": [],
            "camera_reads": camera_rows,
            "health": [dict(health)],
            "teardown": dict(teardown),
            "thread_ids": dict(thread_ids),
            "source_pins": source_pins,
        },
    )
    return report


def _unavailable_teardown_result(
    config: E2EConfig,
    writer: EvidenceWriter,
    start_pins: Mapping[str, FilePin],
) -> dict[str, Any]:
    teardown = {
        "stop_result": "unavailable",
        "root_alive_while_pending": None,
        "root_destroyed_after_stop": False,
        "preview_worker_alive": False,
        "synthetic_source_alive": False,
        "post_teardown_camera_read_count": 0,
        "pending_after_ids": [],
        "window_class_destroyed": None,
        "window_class_unregistered": None,
        "pending_teardown_proven": False,
        "phase_order": ["preview_clock_unavailable"],
        "preview_clock_available": False,
    }
    return _write_teardown_result(
        config,
        writer,
        start_pins=start_pins,
        end_pins=start_pins,
        teardown=teardown,
        camera=_zero_camera_evidence(),
        thread_ids={
            "schema_version": 1,
            "main": threading.get_native_id(),
            "window_owner": threading.get_native_id(),
            "preview_worker": 0,
            "camera_source": 0,
            "camera_thread": None,
            "camera_thread_claim": "not_applicable_synthetic_source",
        },
        health={"record_type": "teardown_unavailable"},
    )


def _run_teardown_probe(
    config: E2EConfig,
    writer: EvidenceWriter,
) -> dict[str, Any]:
    import tkinter as tk

    start_pins = _source_pins()
    try:
        import pokecon.app.Window as window_module
        from pokecon.ui import preview_clock
        from pokecon.ui.GuiAssets import CaptureArea
    except ImportError:
        return _unavailable_teardown_result(config, writer, start_pins)

    root = tk.Tk()
    root.geometry("640x360+0+0")
    setattr(
        root,
        "is_use_left_stick_mouse",
        tk.BooleanVar(master=root, value=True),
    )
    setattr(
        root,
        "is_use_right_stick_mouse",
        tk.BooleanVar(master=root, value=True),
    )
    is_show = tk.BooleanVar(master=root, value=True)
    source = SyntheticFrameSource(config.source_hz)
    area = CaptureArea(
        source,
        config.configured_fps,
        is_show,
        None,
        master=root,
        show_width=SOURCE_WIDTH,
        show_height=SOURCE_HEIGHT,
        take_stick_log=False,
    )
    dependencies = _TeardownDependencies()
    app = object.__new__(window_module.PokeControllerApp)
    app.root = root
    app.mainwindow = root
    app.camera_panel = SimpleNamespace(preview=area, camera=source)
    app.serial_panel = SimpleNamespace(close=lambda: None)
    app.bcon_panel = SimpleNamespace(_close_bcon_tab=lambda: None)
    app.controller_panel = SimpleNamespace(close=lambda: None)
    app.log_panel = SimpleNamespace(log_pane=_ZeroHeightPane())
    app.audio_panel = SimpleNamespace(close=lambda: None)
    app._closable_panels = ()
    app.runner = dependencies
    app.serial = dependencies
    app.serial_service = dependencies
    app.menu = None
    app.logArea = root
    app.log_pane = app.log_panel.log_pane
    app.settings = object()
    app.command_stats = None
    app.profile = "preview-fps-e2e"
    app.audio_service = dependencies
    app._closing = False
    app._exit_requested = False
    app._exit_phase = "idle"
    app._exit_retry_after_id = None
    app._display_after_id = None
    app._sash_after_id = None
    app._save_settings = lambda: None
    app._remember_geometry = lambda: None
    app._cancel_player_lamp_patrol = lambda: None
    app._stop_meter = lambda: None
    app.closingController = lambda: None
    source.start()
    clock = _start_capture_and_get_clock(area)
    if clock is None:
        root.destroy()
        source.stop()
        raise HarnessStateError("CaptureArea did not create its owned PreviewClock")
    phase_order: list[str] = []
    stop_call_count = 0
    original_stop = clock.stop
    stop_result_type = preview_clock.StopResult

    def stop_wrapper() -> Any:
        nonlocal stop_call_count
        stop_call_count += 1
        result = stop_result_type.PENDING if stop_call_count == 1 else original_stop()
        phase_order.append(f"preview_stop:{result.value}")
        return result

    clock.stop = stop_wrapper
    original_askyesno = window_module.tkmsg.askyesno
    window_module.tkmsg.askyesno = lambda *_args, **_kwargs: True
    root_alive_while_pending = False
    root_destroyed_after_stop = False
    preview_worker_alive = False
    source_alive_after_app = True
    pending_before_retry: list[str] = []
    retry_id: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    try:
        app.exit()
        root_alive_while_pending = _root_exists(root)
        pending_before_retry = _pending_after_ids(root)
        retry_raw = getattr(app, "_exit_retry_after_id", None)
        retry_id = None if retry_raw is None else str(retry_raw)
        if root_alive_while_pending and retry_id is not None:
            try:
                root.after_cancel(retry_id)
            except (tk.TclError, ValueError):
                pass
            root.after(0, app._continue_exit)
            root.update()
        root_destroyed_after_stop = _root_is_destroyed(root)
        preview_worker_alive = _clock_worker_alive(clock)
        source_alive_after_app = source.is_alive()
        phase_order.append("scheduled_retry_observed")
    except (
        AttributeError,
        HarnessStateError,
        tk.TclError,
        TypeError,
        ValueError,
    ) as exc:
        error_type = type(exc).__name__
        error_message = str(exc)
    finally:
        window_module.tkmsg.askyesno = original_askyesno
        if clock.health_snapshot().get("running", False):
            original_stop()
        source.stop()
        if _root_exists(root):
            root.destroy()
    health = dict(clock.health_snapshot())
    camera = source.camera_summary()
    teardown = {
        "stop_result": (
            "stopped" if stop_call_count >= 2 else "pending_or_unavailable"
        ),
        "root_alive_while_pending": root_alive_while_pending,
        "root_destroyed_after_stop": root_destroyed_after_stop,
        "preview_worker_alive": preview_worker_alive,
        "synthetic_source_alive": source_alive_after_app,
        "post_teardown_camera_read_count": camera["post_teardown_camera_read_count"],
        "pending_after_ids": _pending_after_ids(root),
        "window_class_destroyed": bool(health.get("window_class_destroyed", False)),
        "window_class_unregistered": bool(
            health.get("window_class_unregistered", False)
        ),
        "pending_teardown_proven": bool(
            stop_call_count >= 2
            and root_alive_while_pending
            and root_destroyed_after_stop
            and not preview_worker_alive
        ),
        "phase_order": phase_order,
        "preview_clock_available": True,
        "pending_after_ids_before_retry": pending_before_retry,
        "scheduled_retry_id": retry_id,
        "error_type": error_type,
        "error_message": error_message,
    }
    thread_ids: dict[str, int | str | None] = {
        "schema_version": 1,
        "main": threading.get_native_id(),
        "window_owner": threading.get_native_id(),
        "preview_worker": int(health.get("worker_thread_native_id", 0)),
        "camera_source": source.producer_thread_native_id(),
        "camera_thread": None,
        "camera_thread_claim": "not_applicable_synthetic_source",
    }
    camera_rows = [asdict(row) for row in source.camera_records()]
    return _write_teardown_result(
        config,
        writer,
        start_pins=start_pins,
        end_pins=_source_pins(),
        teardown=teardown,
        camera={**camera, "records": camera_rows},
        thread_ids=thread_ids,
        health=health,
    )
