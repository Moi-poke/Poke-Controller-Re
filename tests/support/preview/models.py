"""Shared constants, contracts, config, and data models for preview FPS harness."""

from __future__ import annotations

import sys
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final, Literal, TypedDict, assert_never

TESTS_DIR = Path(__file__).resolve().parent.parent.parent
REPO_ROOT = TESTS_DIR.parent
SERIAL_CONTROLLER = REPO_ROOT / "SerialController"
if str(SERIAL_CONTROLLER) not in sys.path:
    sys.path.insert(0, str(SERIAL_CONTROLLER))

NS_PER_S: Final[int] = 1_000_000_000
NS_PER_MS: Final[int] = 1_000_000
SOURCE_HZ: Final[int] = 180
SOURCE_WIDTH: Final[int] = 1280
SOURCE_HEIGHT: Final[int] = 720
PRODUCTION_FPS_VALUES: Final[tuple[int, ...]] = (5, 15, 30, 45, 60)
DIAGNOSTIC_RATES_HZ: Final[tuple[float, ...]] = (60.01, 60.03, 60.06)
GAP_THRESHOLD_NS: Final[int] = 25_000_000
REPORT_SCHEMA_VERSION: Final[int] = 3
CAP_TOLERANCE_SEMANTICS: Final[str] = "finite_window_boundary_not_rate_relaxation"
MEAN_HZ_SEMANTICS: Final[str] = (
    "endpoint_derived: observed first-to-last in-window span divided by the "
    "adjacent in-window interval count, not the nominal measurement window"
)
SOURCE_PIN_PATHS: Final[tuple[str, ...]] = (
    "SerialController/pokecon/ui/preview_clock.py",
    "SerialController/pokecon/ui/GuiAssets.py",
    "SerialController/pokecon/app/Window.py",
    "SerialController/pokecon/domain/Camera.py",
    "SerialController/pokecon/ui/camera_panel.py",
    "SerialController/pokecon/domain/config.py",
    "SerialController/pokecon/ui/WindowUtils.py",
    "tests/test_preview_clock.py",
    "tests/preview_fps_support.py",
    "tests/test_preview_fps_e2e.py",
    "tests/test_preview_fps_internal_rate_contract.py",
)
REQUIRED_EVIDENCE_FILES: Final[tuple[str, ...]] = (
    "report.json",
    "wakes.jsonl",
    "clock_pairs.jsonl",
    "present_intervals.jsonl",
    "dispatch_intervals.jsonl",
    "camera_reads.jsonl",
    "health.jsonl",
    "teardown.json",
    "thread_ids.json",
    "source_pins.json",
)
REQUIRED_REPORT_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "configured_fps",
        "diagnostic_rate_hz",
        "run_class",
        "diagnostic_only",
        "clock_mode",
        "target_mean_min_hz",
        "target_mean_max_hz",
        "target_p1_min_hz",
        "cap_tolerance_hz",
        "cap_tolerance_semantics",
        "measurement_start_ns",
        "nominal_window_end_ns",
        "actual_window_end_ns",
        "measurement_overshoot_ns",
        "measurement_overshoot_limit_ns",
        "measurement_overshoot_ok",
        "dispatch_summary",
        "present_summary",
        "production_accepted",
        "functional_accepted",
        "test_passed",
        "accepted",
        "performance_reference",
        "period_skipped_count",
        "blit_skipped_no_new_frame",
        "suppressed_blit_interval_count",
        "worker_tick_published_count",
        "pending_tick_superseded_count",
        "main_dispatch_count",
        "stale_tick_dropped_count",
        "pending_tick_present_at_window_end",
        "latest_only_accounting_ok",
        "wake_reason_counts",
        "gap_threshold_ns",
        "dispatch_gaps",
        "present_gaps",
        "worker_tick_gaps",
        "control_wake_gaps",
        "camera_read_count",
        "camera_frame_present_count",
        "camera_none_count",
        "camera_read_error_count",
        "camera_unique_sequence_count",
        "camera_duplicate_sequence_count",
        "camera_sequence_regression_count",
        "camera_last_sequence",
        "post_teardown_camera_read_count",
        "capture_device",
        "thread_ids",
        "source_pins_unchanged",
        "source_pins_complete",
        "artifact_manifest_path",
        "physical_camera_evidence",
        "physical_unique_frame_claim",
        "compositor_or_scanout_proof",
    }
)
ARTIFACT_MANIFEST_FILE: Final[str] = "artifact_hashes.json"
# 実機デバイスの読み戻し表（report.json の capture_device 1個に収まる）。
# 物理ボードが無い実行では全計測値を None にする。0 を書くと「0x0・0fps・
# 読めない FOURCC の壊れたボード」と同じ形になり、実測していないのに実測を
# 主張できてしまう。None はドライバが出せない値。主張の有無は claim が担う
# （camera_thread_claim と同じ書き方）。
SYNTHETIC_CAPTURE_DEVICE: Final[dict[str, Any]] = {
    "claim": "not_applicable_synthetic_source",
    "requested_width": None,
    "requested_height": None,
    "requested_fps": None,
    "actual_width": None,
    "actual_height": None,
    "actual_fps": None,
    "fourcc": None,
    "fourcc_readable": False,
    "size_not_applied": False,
    "fourcc_not_mjpg": False,
    "fps_not_applied": False,
}
CLAIM_TOKEN_ENV: Final[str] = "POKECON_FPS_CLAIM_TOKEN"
PARENT_HANDOFF_FILE: Final[str] = "parent-handoff.json"
CHILD_OWNER_FILE: Final[str] = "child-owner.json"
CHILD_ENVIRONMENT_FILE: Final[str] = "child-environment.json"
PARENT_OWNERSHIP_FILES: Final[frozenset[str]] = frozenset(
    {"environment.json", PARENT_HANDOFF_FILE}
)

type EvidenceRole = Literal["parent", "child"]


class ExecutionContract(TypedDict):
    phase: str
    run_class: str
    configured_fps: int
    diagnostic_rate_hz: float | None
    source_hz: int
    warmup_s: float
    measurement_s: float
    evidence_dir: str
    test_id: str
    watchdog_timeout_s: float


class ParentHandoffPayload(TypedDict):
    schema_version: int
    claim_token: str
    execution_contract: ExecutionContract
    source_pins: list[dict[str, str | int | bool]]


class ChildOwnershipPayload(TypedDict):
    schema_version: int
    claim_token: str
    pid: int
    execution_contract: ExecutionContract
    source_pins: list[dict[str, str | int | bool]]


@dataclass(frozen=True, slots=True)
class FilePin:
    path: str
    exists: bool
    bytes: int
    sha256: str


@dataclass(slots=True)  # brief-required in-place completion.
class DispatchRecord:
    """Mutable while its dispatch is in flight, then frozen by teardown timing."""

    dispatch_id: int
    dispatch_enter_ns: int
    dispatch_exit_ns: int | None
    sequence: int
    epoch: int
    generation: int
    configured_fps: int
    schedule: str
    present_observed: bool


@dataclass(frozen=True, slots=True)
class CameraReadRecord:
    perf_counter_ns: int
    thread_native_id: int
    sequence: int
    frame_present: bool
    duplicate: bool
    regression: bool
    error: str | None
    post_teardown: bool


@dataclass(frozen=True, slots=True)
class PresentRecord:
    present_enter_ns: int
    present_exit_ns: int
    present_duration_ns: int
    # compose と present を別々に包むのは、合成時間と blit 時間を
    # 独立して測れるようにするため（設計 5節）。
    compose_duration_ns: int
    sequence: int | None
    dispatch_id: int | None


@dataclass(frozen=True, slots=True)
class DrawRecord:
    draw_enter_ns: int
    draw_exit_ns: int
    sequence: int | None
    frame_present: bool
    duplicate_sequence: bool


@dataclass(frozen=True, slots=True)
class CallbackSchedule:
    callback_name: str
    requested_delay_ms: int
    schedule_enter_ns: int
    scheduled_due_ns: int
    after_id: str


@dataclass(frozen=True, slots=True)
class CadenceContract:
    configured_fps: int
    target_mean_min_hz: float
    target_mean_max_hz: float
    target_p1_min_hz: float
    cap_tolerance_hz: float
    cap_tolerance_semantics: str


@dataclass(frozen=True, slots=True)
class CadenceResult:
    count: int
    mean_hz: float
    p1_hz: float
    # Observed alongside ``count`` so the N-events-give-N-1-intervals relation is
    # falsifiable by an independent quantity rather than by inverting mean_hz.
    interval_count: int = 0
    observed_span_ns: int = 0
    mean_hz_semantics: str = MEAN_HZ_SEMANTICS


@dataclass(frozen=True, slots=True)
class PerformanceReference:
    """Whether the measured cadence met the configured production reference.

    Recorded, never gated: a miss is a measurement result, not a test failure.
    """

    within_reference: bool


@dataclass(frozen=True, slots=True)
class AcceptanceDecision:
    production_accepted: bool
    functional_accepted: bool
    test_passed: bool
    accepted: bool
    performance_reference: PerformanceReference = PerformanceReference(True)
    period_skipped_count: int = 0
    blit_skipped_no_new_frame: int = 0


@dataclass(frozen=True, slots=True)
class Window:
    start_ns: int
    end_ns: int


class ConfigError(ValueError):
    def __init__(self, field: str, reason: str) -> None:
        self.field = field
        self.reason = reason
        super().__init__(f"{field}: {reason}")


class HarnessStateError(RuntimeError):
    """The opt-in harness cannot safely continue from its current state."""


def make_fake_exit_app(
    monkeypatch: Any,
    *,
    stop_results: Sequence[Any],
) -> tuple[Any, list[str], Any]:
    """Build a real Window exit caller with deterministic external fakes."""
    from pokecon.app.Window import PokeControllerApp
    from pokecon.ui import preview_clock

    events: list[str] = []

    class ManualRoot:
        def __init__(self) -> None:
            self.callbacks: list[tuple[str, int, Any]] = []
            self.scheduled_delays: list[int] = []
            self.destroy_calls = 0

        def after(self, delay_ms: int, callback: Any) -> str:
            after_id = f"after-{len(self.callbacks) + 1}"
            self.callbacks.append((after_id, delay_ms, callback))
            self.scheduled_delays.append(delay_ms)
            return after_id

        def after_cancel(self, after_id: str) -> None:
            self.callbacks = [row for row in self.callbacks if row[0] != after_id]

        def run_next(self) -> None:
            assert self.callbacks
            _after_id, _delay_ms, callback = self.callbacks.pop(0)
            callback()

        def destroy(self) -> None:
            self.destroy_calls += 1
            events.append("root_destroy")

    class FakeSurface:
        def release(self) -> None:
            events.append("surface_released")

    class FakePreview:
        def __init__(self) -> None:
            self.results = deque(stop_results)
            self.surface = FakeSurface()

        def UnbindLeftClick(self) -> None:
            events.append("unbind_left")

        def UnbindRightClick(self) -> None:
            events.append("unbind_right")

        def stopCapture(self) -> preview_clock.StopResult:
            result = self.results.popleft()
            match result:
                case preview_clock.StopResult.PENDING:
                    events.append("preview_stop_pending")
                case preview_clock.StopResult.STOPPED:
                    events.append("preview_stopped")
                case unreachable:
                    assert_never(unreachable)
            return result

    def record(phase: str) -> None:
        events.append(phase)

    def serial_shutdown() -> bool:
        record("serial_shutdown")
        return False

    root = ManualRoot()
    runner = SimpleNamespace(
        notify_closing=lambda: None,
        cancel_watch=lambda: None,
        shutdown=lambda _sender: record("runner_shutdown"),
        stats_dirty=True,
    )
    serial = SimpleNamespace(
        sender=object(),
        stop_keyboard=lambda: record("keyboard_stop"),
        shutdown=serial_shutdown,
    )
    app = object.__new__(PokeControllerApp)
    app.root = root
    app.camera_panel = SimpleNamespace(
        preview=FakePreview(),
        camera=SimpleNamespace(destroy=lambda: record("camera_destroy")),
    )
    app.serial_panel = SimpleNamespace(close=lambda: None)
    app.bcon_panel = SimpleNamespace(_close_bcon_tab=lambda: None)
    app.controller_panel = SimpleNamespace(close=lambda: record("controller_closing"))
    app.log_panel = SimpleNamespace(log_pane=object())
    app.audio_panel = SimpleNamespace(close=lambda: record("audio_meter_stop"))
    app._closable_panels = ()
    app.runner = runner
    app.serial = serial
    app.menu = SimpleNamespace(closeAll=lambda: record("child_windows_closed"))
    app.audio_service = SimpleNamespace(shutdown=lambda: record("audio_shutdown"))
    app.settings = object()
    app.logArea = root
    app.log_pane = app.log_panel.log_pane
    app.command_stats = {}
    app.profile = ""
    app._closing = False
    app._exit_requested = False
    app._exit_phase = "idle"
    app._exit_retry_after_id = None
    app._display_after_id = None
    app._sash_after_id = None
    setattr(app, "_cancel_player_lamp_patrol", lambda: None)
    setattr(app, "_remember_geometry", lambda: record("geometry_saved"))
    setattr(app, "_save_settings", lambda: record("settings_saved"))
    setattr(app, "_stop_meter", lambda: record("audio_meter_stop"))
    setattr(app, "closingController", lambda: record("controller_closing"))

    import pokecon.app.Window as window_module

    monkeypatch.setattr(
        window_module.tkmsg,
        "askyesno",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        window_module.cv2,
        "destroyAllWindows",
        lambda: record("cv2_destroy"),
    )
    monkeypatch.setattr(
        window_module.WindowGeometry,
        "rememberSash",
        lambda *_args: record("sash_saved"),
    )
    monkeypatch.setattr(
        window_module.CommandStats,
        "save",
        lambda *_args: record("stats_saved"),
    )
    return app, events, root


@dataclass(frozen=True, slots=True)
class ClaimToken:
    value: str


class RunClass(StrEnum):
    NATIVE_PRODUCTION = "native_production"
    FALLBACK_FUNCTIONAL = "fallback_functional"
    DIAGNOSTIC = "diagnostic"


class RunPhase(StrEnum):
    PRODUCTION = "production"
    FALLBACK = "fallback"
    DIAGNOSTIC = "diagnostic"
    TEARDOWN = "teardown"


class ChildMode(StrEnum):
    NORMAL = "normal"
    CHILD = "child"


@dataclass(frozen=True, slots=True)
class E2EConfig:
    phase: RunPhase
    run_class: RunClass
    configured_fps: int
    diagnostic_rate_hz: float | None
    warmup_s: float
    measurement_s: float
    evidence_dir: Path
    source_hz: int
    child_mode: ChildMode
    test_id: str
    watchdog_timeout_s: float

    def execution_contract(self) -> ExecutionContract:
        return {
            "phase": self.phase.value,
            "run_class": self.run_class.value,
            "configured_fps": self.configured_fps,
            "diagnostic_rate_hz": self.diagnostic_rate_hz,
            "source_hz": self.source_hz,
            "warmup_s": self.warmup_s,
            "measurement_s": self.measurement_s,
            "evidence_dir": str(self.evidence_dir),
            "test_id": self.test_id,
            "watchdog_timeout_s": self.watchdog_timeout_s,
        }

    def as_json(self) -> dict[str, Any]:
        return {**self.execution_contract(), "child_mode": self.child_mode.value}


TEST_CONTRACTS: Final[dict[str, tuple[RunPhase, RunClass]]] = {
    "test_native_production_60hz_meets_hard_contract": (
        RunPhase.PRODUCTION,
        RunClass.NATIVE_PRODUCTION,
    ),
    "test_native_production_15hz_meets_configured_contract": (
        RunPhase.PRODUCTION,
        RunClass.NATIVE_PRODUCTION,
    ),
    "test_native_production_5hz_records_performance_reference": (
        RunPhase.PRODUCTION,
        RunClass.NATIVE_PRODUCTION,
    ),
    "test_native_extended_target_meets_configured_contract": (
        RunPhase.PRODUCTION,
        RunClass.NATIVE_PRODUCTION,
    ),
    "test_after_fallback_functional_at_configured_target": (
        RunPhase.FALLBACK,
        RunClass.FALLBACK_FUNCTIONAL,
    ),
    "test_diagnostic_rate_is_reference_only": (
        RunPhase.DIAGNOSTIC,
        RunClass.DIAGNOSTIC,
    ),
    "test_window_exit_waits_for_preview_teardown": (
        RunPhase.TEARDOWN,
        RunClass.NATIVE_PRODUCTION,
    ),
}
