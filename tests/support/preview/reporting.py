"""Cadence evaluation, evidence writing, report building, and gated runner."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import secrets
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, NoReturn, assert_never

from support.preview.models import (
    ARTIFACT_MANIFEST_FILE,
    CAP_TOLERANCE_SEMANTICS,
    CHILD_ENVIRONMENT_FILE,
    CHILD_OWNER_FILE,
    CLAIM_TOKEN_ENV,
    DIAGNOSTIC_RATES_HZ,
    GAP_THRESHOLD_NS,
    NS_PER_MS,
    NS_PER_S,
    PARENT_HANDOFF_FILE,
    PARENT_OWNERSHIP_FILES,
    PRODUCTION_FPS_VALUES,
    REPORT_SCHEMA_VERSION,
    REPO_ROOT,
    REQUIRED_EVIDENCE_FILES,
    REQUIRED_REPORT_FIELDS,
    SOURCE_HZ,
    SOURCE_PIN_PATHS,
    TEST_CONTRACTS,
    AcceptanceDecision,
    CadenceContract,
    CadenceResult,
    ChildMode,
    ChildOwnershipPayload,
    ClaimToken,
    ConfigError,
    E2EConfig,
    EvidenceRole,
    FilePin,
    HarnessStateError,
    ParentHandoffPayload,
    PerformanceReference,
    RunClass,
    RunPhase,
    Window,
)


def pin_files(paths: Sequence[Path]) -> dict[str, FilePin]:
    pins: dict[str, FilePin] = {}
    for path in paths:
        path_text = str(path)
        if not path.is_file():
            pins[path_text] = FilePin(path_text, False, 0, "")
            continue
        payload = path.read_bytes()
        pins[path_text] = FilePin(
            path_text,
            True,
            len(payload),
            hashlib.sha256(payload).hexdigest(),
        )
    return pins


def source_pins_unchanged(
    start: Mapping[str, FilePin], end: Mapping[str, FilePin]
) -> bool:
    return start == end


def source_pins_complete(pins: Mapping[str, FilePin]) -> bool:
    return all(pin.exists for pin in pins.values())


def latest_only_accounting_balanced(
    *,
    worker_tick_published_count: int,
    main_dispatch_count: int,
    pending_tick_superseded_count: int,
    stale_tick_dropped_count: int,
    pending_tick_present_at_window_end: int,
) -> bool:
    return worker_tick_published_count == (
        main_dispatch_count
        + pending_tick_superseded_count
        + stale_tick_dropped_count
        + pending_tick_present_at_window_end
    )


def thread_ids_valid(thread_ids: Mapping[str, int | str | None]) -> bool:
    try:
        main_raw = thread_ids["main"]
        window_owner_raw = thread_ids["window_owner"]
        preview_worker_raw = thread_ids["preview_worker"]
        camera_source_raw = thread_ids["camera_source"]
        if (
            main_raw is None
            or window_owner_raw is None
            or preview_worker_raw is None
            or camera_source_raw is None
        ):
            return False
        main = int(main_raw)
        window_owner = int(window_owner_raw)
        preview_worker = int(preview_worker_raw)
        camera_source = int(camera_source_raw)
    except (KeyError, TypeError, ValueError):
        return False
    camera_thread_valid = (
        "camera_thread" in thread_ids and thread_ids["camera_thread"] is None
    )
    camera_claim_valid = (
        thread_ids.get("camera_thread_claim") == "not_applicable_synthetic_source"
    )
    return bool(
        main == window_owner
        and preview_worker != main
        and camera_source != main
        and camera_thread_valid
        and camera_claim_valid
    )


def cadence_contract(configured_fps: int) -> CadenceContract:
    if configured_fps not in PRODUCTION_FPS_VALUES:
        raise ConfigError(
            "POKECON_FPS_CONFIGURED_FPS",
            f"must be one of {PRODUCTION_FPS_VALUES}",
        )
    return CadenceContract(
        configured_fps=configured_fps,
        target_mean_min_hz=float(configured_fps),
        target_mean_max_hz=configured_fps + 0.1,
        target_p1_min_hz=configured_fps - 1.0,
        cap_tolerance_hz=0.1,
        cap_tolerance_semantics=CAP_TOLERANCE_SEMANTICS,
    )


def measurement_overshoot(
    measurement_start_ns: int,
    actual_window_end_ns: int,
    configured_measurement_s: float,
    configured_fps: int,
) -> tuple[int, int, bool]:
    cadence_contract(configured_fps)
    nominal_end_ns = measurement_start_ns + int(configured_measurement_s * NS_PER_S)
    overshoot_ns = max(0, actual_window_end_ns - nominal_end_ns)
    target_period_ns = NS_PER_S // configured_fps
    limit_ns = max(2 * target_period_ns, 50_000_000)
    return overshoot_ns, limit_ns, overshoot_ns <= limit_ns


def _endpoint_intervals(
    entries_ns: Sequence[int], window_start_ns: int, window_end_ns: int
) -> list[tuple[int, int]]:
    inside = sorted(
        stamp for stamp in entries_ns if window_start_ns <= stamp < window_end_ns
    )
    return [
        (left, right)
        for left, right in zip(inside, inside[1:], strict=False)
        if window_start_ns <= left and right < window_end_ns
    ]


def _tk_delay_ms(duration_ns: int) -> int:
    return max(1, math.ceil(duration_ns / NS_PER_MS))


def _root_exists(root: Any) -> bool:
    import tkinter as tk

    try:
        return bool(root.winfo_exists())
    except tk.TclError:
        return False


def _root_is_destroyed(root: Any) -> bool:
    import tkinter as tk

    try:
        return not bool(root.winfo_exists())
    except tk.TclError:
        return True


def summarize_cadence(
    entries_ns: Sequence[int],
    *,
    measurement_start_ns: int,
    nominal_window_end_ns: int,
    configured_measurement_s: float,
) -> CadenceResult:
    count = sum(
        measurement_start_ns <= stamp < nominal_window_end_ns for stamp in entries_ns
    )
    intervals = _endpoint_intervals(
        entries_ns,
        measurement_start_ns,
        nominal_window_end_ns,
    )
    if not intervals:
        p1_hz = 0.0
    else:
        rank = max(1, math.ceil(0.01 * len(intervals)))
        frequencies = sorted(NS_PER_S / (right - left) for left, right in intervals)
        p1_hz = frequencies[rank - 1]
    interval_count = len(intervals)
    observed_span_ns = intervals[-1][1] - intervals[0][0] if intervals else 0
    mean_hz = interval_count * NS_PER_S / observed_span_ns if observed_span_ns else 0.0
    return CadenceResult(
        count=count,
        mean_hz=mean_hz,
        p1_hz=p1_hz,
        interval_count=interval_count,
        observed_span_ns=observed_span_ns,
    )


def normal_teardown_evidence_ok(
    teardown: Mapping[str, Any],
    *,
    native_clock: bool,
) -> bool:
    common = bool(
        teardown.get("stop_result") == "stopped"
        and teardown.get("root_destroyed_after_stop") is True
        and teardown.get("preview_worker_alive") is False
        and teardown.get("synthetic_source_alive") is False
        and teardown.get("pending_after_ids") == []
        and teardown.get("post_teardown_camera_read_count") == 0
        and teardown.get("source_stopped") is True
        and teardown.get("instrumentation_closed") is True
    )
    if not native_clock:
        return common
    return bool(
        common
        and teardown.get("window_class_destroyed") is True
        and teardown.get("window_class_unregistered") is True
    )


def evidence_gate_passes(
    run_class: str,
    *,
    functional_ok: bool,
    non_accounting_evidence_ok: bool,
    latest_only_accounting_ok: bool,
) -> bool:
    try:
        run_class_value = RunClass(run_class)
    except ValueError as exc:
        raise ConfigError("run_class", f"unknown run class: {run_class}") from exc
    match run_class_value:
        case RunClass.FALLBACK_FUNCTIONAL:
            return functional_ok and non_accounting_evidence_ok
        case RunClass.DIAGNOSTIC | RunClass.NATIVE_PRODUCTION:
            return (
                functional_ok
                and non_accounting_evidence_ok
                and latest_only_accounting_ok
            )
        case unreachable:
            assert_never(unreachable)


def decide_acceptance(
    *,
    run_class: str,
    clock_mode: str,
    contract: CadenceContract,
    dispatch: CadenceResult,
    present: CadenceResult,
    measurement_overshoot_ok: bool,
    functional_ok: bool,
    evidence_ok: bool,
    period_skipped_count: int = 0,
    blit_skipped_no_new_frame: int = 0,
) -> AcceptanceDecision:
    try:
        run_class_value = RunClass(run_class)
    except ValueError as exc:
        raise ConfigError("run_class", f"unknown run class: {run_class}") from exc
    evidence_passed = functional_ok and evidence_ok
    match run_class_value:
        case RunClass.DIAGNOSTIC | RunClass.FALLBACK_FUNCTIONAL:
            return AcceptanceDecision(
                production_accepted=False,
                functional_accepted=evidence_passed,
                test_passed=evidence_passed,
                accepted=False,
                period_skipped_count=period_skipped_count,
                blit_skipped_no_new_frame=blit_skipped_no_new_frame,
            )
        case RunClass.NATIVE_PRODUCTION:
            cadence_passed = all(
                result.count >= 2
                and contract.target_mean_min_hz
                <= result.mean_hz
                <= contract.target_mean_max_hz
                and result.p1_hz >= contract.target_p1_min_hz
                for result in (dispatch, present)
            )
            native_clock = clock_mode == "high_resolution"
            return AcceptanceDecision(
                production_accepted=(
                    native_clock
                    and cadence_passed
                    and measurement_overshoot_ok
                    and evidence_passed
                ),
                functional_accepted=evidence_passed,
                test_passed=evidence_passed,
                # Cadence is a recorded reference, not a gate: a sub-target run
                # is still accepted when it is functionally sound. A native
                # production run that fell back to the ``after`` clock is not.
                accepted=native_clock and evidence_passed,
                performance_reference=PerformanceReference(
                    within_reference=cadence_passed
                ),
                period_skipped_count=period_skipped_count,
                blit_skipped_no_new_frame=blit_skipped_no_new_frame,
            )
        case unreachable:
            assert_never(unreachable)


def select_dispatch_target(
    area: Any,
    dispatch_target: str | None = None,
) -> tuple[str, str]:
    if dispatch_target == "_dispatch_tick":
        return (
            dispatch_target,
            "PreviewClock WNDPROC to CaptureArea entry",
        )
    if dispatch_target == "capture":
        return (dispatch_target, "legacy CaptureArea.after callback entry")
    if dispatch_target is not None:
        raise ValueError(f"unsupported preview dispatch target: {dispatch_target}")
    clock = getattr(area, "_preview_clock", None)
    if clock is not None:
        return (
            "_dispatch_tick",
            "PreviewClock WNDPROC to CaptureArea entry",
        )
    return ("capture", "legacy CaptureArea.after callback entry")


def _start_capture_and_get_clock(area: Any) -> Any | None:
    area.startCapture()
    return getattr(area, "_preview_clock", None)


def _source_paths() -> tuple[Path, ...]:
    return tuple(REPO_ROOT / relative for relative in SOURCE_PIN_PATHS)


def _source_pins() -> dict[str, FilePin]:
    absolute = pin_files(_source_paths())
    return {
        relative: absolute[str(REPO_ROOT / relative)] for relative in SOURCE_PIN_PATHS
    }


def _source_pin_rows(
    pins: Mapping[str, FilePin],
) -> list[dict[str, str | int | bool]]:
    return [
        {
            "path": relative,
            "exists": pins[relative].exists,
            "bytes": pins[relative].bytes,
            "sha256": pins[relative].sha256,
        }
        for relative in SOURCE_PIN_PATHS
    ]


def _source_pins_from_rows(rows: Any) -> dict[str, FilePin]:
    if not isinstance(rows, list):
        raise ConfigError("source_pins", "parent source pin rows are invalid")
    pins: dict[str, FilePin] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise ConfigError("source_pins", "parent source pin row is invalid")
        path = row.get("path")
        exists = row.get("exists")
        byte_count = row.get("bytes")
        sha256 = row.get("sha256")
        if (
            not isinstance(path, str)
            or not isinstance(exists, bool)
            or not isinstance(byte_count, int)
            or not isinstance(sha256, str)
        ):
            raise ConfigError("source_pins", "parent source pin row is invalid")
        pins[path] = FilePin(path, exists, byte_count, sha256)
    if set(pins) != set(SOURCE_PIN_PATHS):
        raise ConfigError("source_pins", "parent source pin file set is invalid")
    return pins


def _missing_source_pins() -> dict[str, FilePin]:
    return {relative: FilePin(relative, False, 0, "") for relative in SOURCE_PIN_PATHS}


def _runtime_metadata() -> dict[str, str | int | float]:
    import tkinter as tk

    return {
        "pid": os.getpid(),
        "python_executable": sys.executable,
        "python_version": sys.version,
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "tk_version": float(tk.TkVersion),
        "tcl_version": float(tk.TclVersion),
    }


def write_artifact_manifest(directory: Path) -> None:
    rows: list[dict[str, str | int | bool]] = []
    for name in REQUIRED_EVIDENCE_FILES:
        path = directory / name
        pin = pin_files((path,))[str(path)]
        rows.append(
            {
                "path": name,
                "exists": pin.exists,
                "bytes": pin.bytes,
                "sha256": pin.sha256,
            }
        )
    (directory / ARTIFACT_MANIFEST_FILE).write_text(
        json.dumps(
            {"schema_version": 1, "artifacts": rows},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def verify_artifact_manifest(directory: Path) -> None:
    manifest_path = directory / ARTIFACT_MANIFEST_FILE
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AssertionError("artifact manifest is missing or invalid") from exc
    if not isinstance(manifest, dict):
        raise AssertionError("artifact manifest root is invalid")
    schema_version = manifest.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise AssertionError("artifact manifest schema mismatch")
    if schema_version != 1:
        raise AssertionError("artifact manifest schema mismatch")
    rows = manifest.get("artifacts")
    if not isinstance(rows, list):
        raise AssertionError("artifact manifest rows are invalid")
    recorded: dict[str, tuple[bool, int, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise AssertionError("artifact manifest row is invalid")
        name = row.get("path")
        if not isinstance(name, str) or name == ARTIFACT_MANIFEST_FILE:
            raise AssertionError("artifact manifest path is invalid")
        if name in recorded:
            raise AssertionError(f"artifact manifest duplicate path: {name}")
        if not {"exists", "bytes", "sha256"} <= row.keys():
            raise AssertionError(f"invalid artifact metadata: {name}")
        exists = row.get("exists")
        if not isinstance(exists, bool):
            raise AssertionError(f"invalid artifact metadata: {name}")
        if exists is not True:
            raise AssertionError(f"required artifact missing: {name}")
        byte_count = row.get("bytes")
        if (
            not isinstance(byte_count, int)
            or isinstance(byte_count, bool)
            or byte_count < 0
        ):
            raise AssertionError(f"invalid artifact metadata: {name}")
        sha256 = row.get("sha256")
        if (
            not isinstance(sha256, str)
            or len(sha256) != 64
            or any(character not in "0123456789abcdefABCDEF" for character in sha256)
        ):
            raise AssertionError(f"invalid SHA-256 for artifact: {name}")
        recorded[name] = (exists, byte_count, sha256)
    if set(recorded) != set(REQUIRED_EVIDENCE_FILES):
        raise AssertionError("artifact manifest file set mismatch")
    for name in REQUIRED_EVIDENCE_FILES:
        path = directory / name
        pin = pin_files((path,))[str(path)]
        if pin.exists is not True:
            raise AssertionError(f"required artifact missing: {name}")
        current = (pin.exists, pin.bytes, pin.sha256)
        if current != recorded[name]:
            raise AssertionError(
                f"artifact manifest mismatch for {name}: "
                f"expected {recorded[name]!r}, got {current!r}"
            )


class EvidenceWriter:
    def __init__(self, directory: Path, role: EvidenceRole) -> None:
        if not directory.is_dir():
            raise ConfigError(
                "POKECON_FPS_EVIDENCE_DIR",
                "must be claimed before evidence is written",
            )
        self.directory = directory
        self.role = role

    def _require_role(self, expected: EvidenceRole, artifact: str) -> None:
        if self.role != expected:
            raise ConfigError(artifact, f"requires {expected} writer")

    def write_json(self, name: str, payload: Mapping[str, Any]) -> None:
        if self.role == "child" and name in PARENT_OWNERSHIP_FILES:
            raise ConfigError(name, "parent ownership artifact is immutable")
        (self.directory / name).write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def write_jsonl(self, name: str, rows: Sequence[Mapping[str, Any]]) -> None:
        content = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)
        (self.directory / name).write_text(content, encoding="utf-8")

    def _write_json_exclusive(self, name: str, payload: Mapping[str, Any]) -> None:
        try:
            with (self.directory / name).open("x", encoding="utf-8") as artifact:
                json.dump(payload, artifact, indent=2, sort_keys=True)
                artifact.write("\n")
        except FileExistsError as exc:
            raise ConfigError(name, "ownership token is already consumed") from exc

    def write_environment(self, config: E2EConfig) -> None:
        self._require_role("parent", "environment.json")
        self.write_json(
            "environment.json",
            {
                **config.as_json(),
                "source_pins": _source_pin_rows(_source_pins()),
                "runtime_metadata": _runtime_metadata(),
            },
        )

    def write_parent_handoff(self, config: E2EConfig, token: ClaimToken) -> None:
        self._require_role("parent", PARENT_HANDOFF_FILE)
        payload: ParentHandoffPayload = {
            "schema_version": 1,
            "claim_token": token.value,
            "execution_contract": config.execution_contract(),
            "source_pins": _source_pin_rows(_source_pins()),
        }
        self._write_json_exclusive(PARENT_HANDOFF_FILE, payload)

    def claim_child_ownership(
        self, config: E2EConfig, token: ClaimToken
    ) -> ChildOwnershipPayload:
        self._require_role("child", CHILD_OWNER_FILE)
        payload: ChildOwnershipPayload = {
            "schema_version": 1,
            "claim_token": token.value,
            "pid": os.getpid(),
            "execution_contract": config.execution_contract(),
            "source_pins": _source_pin_rows(_source_pins()),
        }
        self._write_json_exclusive(CHILD_OWNER_FILE, payload)
        return payload

    def write_child_environment(
        self, config: E2EConfig, ownership: ChildOwnershipPayload
    ) -> None:
        self._require_role("child", CHILD_ENVIRONMENT_FILE)
        self.write_json(
            CHILD_ENVIRONMENT_FILE,
            {
                **config.as_json(),
                "source_pins": _source_pin_rows(_source_pins()),
                "runtime_metadata": _runtime_metadata(),
                "ownership": ownership,
            },
        )

    def write_required_empty_evidence(self) -> None:
        for name in (
            "wakes.jsonl",
            "clock_pairs.jsonl",
            "present_intervals.jsonl",
            "dispatch_intervals.jsonl",
            "camera_reads.jsonl",
        ):
            self.write_jsonl(name, ())
        (self.directory / "health.jsonl").write_text("", encoding="utf-8")
        self.write_json("teardown.json", {"cleanup_status": "not_run"})
        self.write_json(
            "thread_ids.json",
            {
                "schema_version": 1,
                "main": 0,
                "window_owner": 0,
                "preview_worker": 0,
                "camera_source": 0,
                "camera_thread": None,
                "camera_thread_claim": "not_applicable_synthetic_source",
            },
        )
        pins = _source_pins()
        self.write_json(
            "source_pins.json",
            {
                "schema_version": 1,
                "start": _source_pin_rows(pins),
                "end": _source_pin_rows(pins),
                "unchanged": True,
                "complete": source_pins_complete(pins),
            },
        )


def _record_to_row(record: Any) -> dict[str, Any]:
    if not isinstance(record, type) and is_dataclass(record):
        field_names = getattr(record, "__dataclass_fields__", {})
        return {name: getattr(record, name) for name in field_names}
    if isinstance(record, Mapping):
        return dict(record)
    raise ConfigError("evidence_queue", f"unsupported record type: {type(record)}")


def _drain_clock_evidence(clock: Any | None) -> list[dict[str, Any]]:
    if clock is None:
        return []
    drain = getattr(clock, "_drain_evidence", None)
    if not callable(drain):
        return []
    records = drain()
    return [_record_to_row(record) for record in records]


def _row_int(row: Mapping[str, Any], key: str, default: int = 0) -> int:
    try:
        return int(row[key])
    except (KeyError, TypeError, ValueError):
        return default


def _accounting_values(
    accounting: Mapping[str, Any],
) -> dict[str, int | bool] | None:
    balance_keys = (
        "worker_tick_published_count",
        "pending_tick_superseded_count",
        "main_dispatch_count",
        "stale_tick_dropped_count",
        "pending_tick_present_at_window_end",
    )
    diagnostic_keys = ("period_skipped_count", "blit_skipped_no_new_frame")
    counters: dict[str, int] = {}
    for key in (*balance_keys, *diagnostic_keys):
        value = accounting.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
        counters[key] = value
    explicit_status = accounting.get("latest_only_accounting_ok")
    if not isinstance(explicit_status, bool):
        return None
    return {
        **counters,
        "latest_only_accounting_ok": (
            explicit_status
            and latest_only_accounting_balanced(
                **{key: counters[key] for key in balance_keys}
            )
        ),
    }


def _interval_rows(
    entries_ns: Sequence[int],
    window_start_ns: int,
    window_end_ns: int,
) -> list[dict[str, int | float]]:
    return [
        {
            "start_ns": left,
            "end_ns": right,
            "interval_ns": right - left,
            "frequency_hz": NS_PER_S / (right - left),
        }
        for left, right in _endpoint_intervals(
            entries_ns,
            window_start_ns,
            window_end_ns,
        )
    ]


def _cadence_gap_rows(
    entries_ns: Sequence[int],
    *,
    stream: str,
    window_start_ns: int,
    window_end_ns: int,
    sequence_by_entry_ns: Mapping[int, int | None],
) -> list[dict[str, str | int | None]]:
    rows: list[dict[str, str | int | None]] = []
    for left, right in _endpoint_intervals(
        entries_ns,
        window_start_ns,
        window_end_ns,
    ):
        gap_ns = right - left
        if gap_ns < GAP_THRESHOLD_NS:
            continue
        rows.append(
            {
                "stream": stream,
                "clock_domain": "perf_counter",
                "start_ns": left,
                "end_ns": right,
                "gap_ns": gap_ns,
                "before_sequence": sequence_by_entry_ns.get(left),
                "after_sequence": sequence_by_entry_ns.get(right),
                "recovery": "next_entry_observed",
                "reason": "endpoint_interval_at_or_above_threshold",
            }
        )
    return rows


def _qpc_timestamp(row: Mapping[str, Any]) -> int:
    for key in ("qpc_ns", "timestamp_qpc", "emitted_qpc", "wake_qpc"):
        try:
            return int(row[key])
        except (KeyError, TypeError, ValueError):
            continue
    raise ConfigError("evidence_queue", "QPC evidence row has no QPC timestamp")


def _qpc_gap_rows(
    evidence_rows: Sequence[Mapping[str, Any]],
    *,
    record_type: str,
    stream: str,
) -> list[dict[str, str | int]]:
    selected = [row for row in evidence_rows if row.get("record_type") == record_type]
    selected.sort(key=_qpc_timestamp)
    rows: list[dict[str, str | int]] = []
    for left, right in zip(selected, selected[1:], strict=False):
        qpc_frequency_hz = _row_int(
            right,
            "qpc_frequency_hz",
            _row_int(left, "qpc_frequency_hz"),
        )
        if qpc_frequency_hz <= 0:
            raise ConfigError(
                "evidence_queue",
                "QPC gap evidence requires a positive qpc_frequency_hz",
            )
        gap_ticks = _qpc_timestamp(right) - _qpc_timestamp(left)
        gap_ns = math.ceil(gap_ticks * NS_PER_S / qpc_frequency_hz)
        if gap_ns < GAP_THRESHOLD_NS:
            continue
        rows.append(
            {
                "stream": stream,
                "clock_domain": "qpc",
                "start_ns": _qpc_timestamp(left),
                "end_ns": _qpc_timestamp(right),
                "gap_ns": gap_ns,
                "before_sequence": _row_int(left, "sequence"),
                "after_sequence": _row_int(right, "sequence"),
                "recovery": "next_wake_observed",
                "reason": "qpc_interval_at_or_above_threshold",
                "qpc_frequency_hz": qpc_frequency_hz,
            }
        )
    return rows


def _build_report(
    config: E2EConfig,
    harness: Any,
    window: Window,
    teardown: Mapping[str, Any],
    evidence_rows: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    if (
        harness.source is None
        or harness.instrumentation is None
        or harness.area is None
    ):
        raise HarnessStateError("harness was not started")
    instrumentation = harness.instrumentation
    contract = cadence_contract(config.configured_fps)
    nominal_end_ns = window.start_ns + int(config.measurement_s * NS_PER_S)
    dispatch_entries = instrumentation.dispatch_entries()
    present_entries = instrumentation.present_entries()
    dispatch = summarize_cadence(
        dispatch_entries,
        measurement_start_ns=window.start_ns,
        nominal_window_end_ns=nominal_end_ns,
        configured_measurement_s=config.measurement_s,
    )
    present = summarize_cadence(
        present_entries,
        measurement_start_ns=window.start_ns,
        nominal_window_end_ns=nominal_end_ns,
        configured_measurement_s=config.measurement_s,
    )
    overshoot_ns, overshoot_limit_ns, overshoot_ok = measurement_overshoot(
        window.start_ns,
        window.end_ns,
        config.measurement_s,
        config.configured_fps,
    )
    dispatch_interval_rows = _interval_rows(
        dispatch_entries,
        window.start_ns,
        nominal_end_ns,
    )
    present_interval_rows = _interval_rows(
        present_entries,
        window.start_ns,
        nominal_end_ns,
    )
    dispatch_sequence_by_entry = {
        record.dispatch_enter_ns: record.sequence
        for record in instrumentation.dispatch_records
    }
    present_sequence_by_entry = {
        record.present_enter_ns: record.sequence for record in instrumentation.presents
    }
    dispatch_gaps = _cadence_gap_rows(
        dispatch_entries,
        stream="dispatch",
        window_start_ns=window.start_ns,
        window_end_ns=nominal_end_ns,
        sequence_by_entry_ns=dispatch_sequence_by_entry,
    )
    present_gaps = _cadence_gap_rows(
        present_entries,
        stream="present",
        window_start_ns=window.start_ns,
        window_end_ns=nominal_end_ns,
        sequence_by_entry_ns=present_sequence_by_entry,
    )
    worker_tick_gaps = _qpc_gap_rows(
        evidence_rows,
        record_type="worker_tick",
        stream="worker_tick",
    )
    control_wake_gaps = _qpc_gap_rows(
        evidence_rows,
        record_type="control_wake",
        stream="control_wake",
    )
    clock_pairs = [
        dict(row) for row in evidence_rows if row.get("record_type") == "clock_pair"
    ]
    health_callbacks = [
        dict(row)
        for row in evidence_rows
        if row.get("record_type") == "health_callback"
    ]
    wake_rows = [
        dict(row)
        for row in evidence_rows
        if row.get("record_type") not in {"clock_pair", "health_callback"}
    ]
    wake_reason_counts = dict(
        Counter(
            str(row.get("reason", row.get("record_type", "unknown")))
            for row in wake_rows
        )
    )
    parsed_accounting = _accounting_values(harness.end_accounting)
    accounting = parsed_accounting or {
        "worker_tick_published_count": 0,
        "pending_tick_superseded_count": 0,
        "main_dispatch_count": 0,
        "stale_tick_dropped_count": 0,
        "pending_tick_present_at_window_end": 0,
        "latest_only_accounting_ok": False,
        "period_skipped_count": 0,
        "blit_skipped_no_new_frame": 0,
    }
    camera = harness.source.camera_summary()
    thread_ids = harness.thread_ids_payload()
    pins_unchanged = source_pins_unchanged(
        harness.start_pins,
        harness.end_pins,
    )
    pins_complete = source_pins_complete(harness.end_pins)
    functional_ok = bool(
        normal_teardown_evidence_ok(
            teardown,
            native_clock=harness.clock_mode == "high_resolution",
        )
        and camera["camera_read_error_count"] == 0
        and camera["camera_sequence_regression_count"] == 0
    )
    non_accounting_evidence_ok = bool(
        pins_unchanged and pins_complete and thread_ids_valid(thread_ids)
    )
    # 提示が1度も観測されない計測は cadence が黙って 0 になり、実行の
    # 証拠としては壊れている。ここでは性能基準（performance_reference）
    # ではなく機能判定に落とす。cadence_passed には入れないので、
    # 基準未満でも素直な実行は通る。
    evidence_ok = bool(
        present.count >= 2 or config.run_class is not RunClass.NATIVE_PRODUCTION
    ) and evidence_gate_passes(
        config.run_class.value,
        functional_ok=functional_ok,
        non_accounting_evidence_ok=non_accounting_evidence_ok,
        latest_only_accounting_ok=bool(accounting["latest_only_accounting_ok"]),
    )
    decision = decide_acceptance(
        run_class=config.run_class.value,
        clock_mode=harness.clock_mode,
        contract=contract,
        dispatch=dispatch,
        present=present,
        measurement_overshoot_ok=overshoot_ok,
        functional_ok=functional_ok,
        evidence_ok=evidence_ok,
        period_skipped_count=int(accounting["period_skipped_count"]),
        blit_skipped_no_new_frame=int(accounting["blit_skipped_no_new_frame"]),
    )
    status = "passed" if decision.test_passed else "failed"
    if config.run_class is RunClass.NATIVE_PRODUCTION and not decision.accepted:
        status = "red"
    report: dict[str, Any] = {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "test_id": config.test_id,
        "phase": config.phase.value,
        "configured_fps": config.configured_fps,
        "diagnostic_rate_hz": config.diagnostic_rate_hz,
        "run_class": config.run_class.value,
        "diagnostic_only": config.run_class is RunClass.DIAGNOSTIC,
        "clock_mode": harness.clock_mode,
        "dispatch_oracle": harness.dispatch_oracle,
        "target_mean_min_hz": contract.target_mean_min_hz,
        "target_mean_max_hz": contract.target_mean_max_hz,
        "target_p1_min_hz": contract.target_p1_min_hz,
        "cap_tolerance_hz": contract.cap_tolerance_hz,
        "cap_tolerance_semantics": contract.cap_tolerance_semantics,
        "measurement_start_ns": window.start_ns,
        "nominal_window_end_ns": nominal_end_ns,
        "actual_window_end_ns": window.end_ns,
        "measurement_overshoot_ns": overshoot_ns,
        "measurement_overshoot_limit_ns": overshoot_limit_ns,
        "measurement_overshoot_ok": overshoot_ok,
        "dispatch_summary": asdict(dispatch),
        "present_summary": asdict(present),
        "production_accepted": decision.production_accepted,
        "functional_accepted": decision.functional_accepted,
        "test_passed": decision.test_passed,
        "accepted": decision.accepted,
        "performance_reference": asdict(decision.performance_reference),
        "period_skipped_count": decision.period_skipped_count,
        "blit_skipped_no_new_frame": decision.blit_skipped_no_new_frame,
        # Derived from the dispatch interval stream, deliberately independent of
        # blit_skipped_no_new_frame so the two remain separate measurements.
        # N in-window events always yield exactly N-1 adjacent pairs, so the
        # event count is the only denominator that reports a lost dispatch.
        "suppressed_blit_interval_count": max(
            0,
            round(config.configured_fps * config.measurement_s) - dispatch.count,
        ),
        "worker_tick_published_count": accounting["worker_tick_published_count"],
        "pending_tick_superseded_count": accounting["pending_tick_superseded_count"],
        "main_dispatch_count": accounting["main_dispatch_count"],
        "stale_tick_dropped_count": accounting["stale_tick_dropped_count"],
        "pending_tick_present_at_window_end": accounting[
            "pending_tick_present_at_window_end"
        ],
        "latest_only_accounting_ok": accounting["latest_only_accounting_ok"],
        "wake_reason_counts": wake_reason_counts,
        "gap_threshold_ns": GAP_THRESHOLD_NS,
        "dispatch_gaps": dispatch_gaps,
        "present_gaps": present_gaps,
        "worker_tick_gaps": worker_tick_gaps,
        "control_wake_gaps": control_wake_gaps,
        **camera,
        "thread_ids": thread_ids,
        "source_pins_unchanged": pins_unchanged,
        "source_pins_complete": pins_complete,
        "artifact_manifest_path": ARTIFACT_MANIFEST_FILE,
        # Read off the source, never written as a literal. Both sources declare
        # these as class attributes -- False for the synthetic one, True for a
        # physical one -- so a real run cannot report itself as synthetic and a
        # synthetic run cannot claim a board. A literal here would make the two
        # runs indistinguishable no matter what the source measured.
        "physical_camera_evidence": bool(
            getattr(harness.source, "physical_camera_evidence", False)
        ),
        "physical_unique_frame_claim": bool(
            getattr(harness.source, "physical_unique_frame_claim", False)
        ),
        "compositor_or_scanout_proof": False,
        "status": status,
        "teardown": dict(teardown),
        "start_accounting_snapshot": harness.start_snapshot,
        "end_accounting_snapshot": harness.end_snapshot,
        "end_accounting": dict(harness.end_accounting),
    }
    artifacts: dict[str, Any] = {
        "wakes": wake_rows,
        "clock_pairs": clock_pairs,
        "present_intervals": present_interval_rows,
        "dispatch_intervals": dispatch_interval_rows,
        "camera_reads": [asdict(row) for row in harness.source.camera_records()],
        "health": [*harness.health_rows, *health_callbacks],
        "teardown": dict(teardown),
        "thread_ids": thread_ids,
        "source_pins": {
            "schema_version": 1,
            "start": _source_pin_rows(harness.start_pins),
            "end": _source_pin_rows(harness.end_pins),
            "unchanged": pins_unchanged,
            "complete": pins_complete,
        },
    }
    return report, artifacts


def _write_artifacts(
    writer: EvidenceWriter,
    report: Mapping[str, Any],
    artifacts: Mapping[str, Any],
) -> None:
    writer.write_jsonl("wakes.jsonl", artifacts["wakes"])
    writer.write_jsonl("clock_pairs.jsonl", artifacts["clock_pairs"])
    writer.write_jsonl("present_intervals.jsonl", artifacts["present_intervals"])
    writer.write_jsonl("dispatch_intervals.jsonl", artifacts["dispatch_intervals"])
    writer.write_jsonl("camera_reads.jsonl", artifacts["camera_reads"])
    writer.write_jsonl("health.jsonl", artifacts["health"])
    writer.write_json("teardown.json", artifacts["teardown"])
    writer.write_json("thread_ids.json", artifacts["thread_ids"])
    writer.write_json("source_pins.json", artifacts["source_pins"])
    writer.write_json("report.json", report)
    write_artifact_manifest(writer.directory)
    verify_artifact_manifest(writer.directory)


def _facade_attr(name: str, default: Any) -> Any:
    """互換ファサード preview_fps_support 経由の monkeypatch があれば優先する。"""
    facade = sys.modules.get("preview_fps_support")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    return default


def _get_capture_harness_cls() -> Any:
    from support.preview.capture_harness import RealCaptureHarness

    return _facade_attr("RealCaptureHarness", RealCaptureHarness)


def _get_zero_camera_evidence() -> Any:
    from support.preview.teardown import _zero_camera_evidence

    return _zero_camera_evidence


def _get_teardown_probe() -> Any:
    from support.preview.teardown import _run_teardown_probe

    return _facade_attr("_run_teardown_probe", _run_teardown_probe)


def _run_measurement(
    config: E2EConfig,
    writer: EvidenceWriter,
    *,
    harness_factory: Callable[[E2EConfig], Any] | None = None,
) -> dict[str, Any]:
    # ``harness_factory`` lets a caller that measures a physical board reuse this
    # driver verbatim -- the Tk root, the area, the clock, the teardown, the
    # failure path and the artifact layout -- while swapping only the source.
    # The default is today's behaviour, so every existing call site is untouched.
    # A second driver would drift from this one, which is why the seam is an
    # injected factory rather than a copied body.
    make_harness = harness_factory or _get_capture_harness_cls()
    match config.phase:
        case RunPhase.TEARDOWN:
            return _get_teardown_probe()(config, writer)
        case RunPhase.PRODUCTION | RunPhase.FALLBACK | RunPhase.DIAGNOSTIC:
            pass
        case unreachable:
            assert_never(unreachable)
    import tkinter as tk

    harness = make_harness(config)
    teardown: dict[str, Any]
    try:
        harness.start()
        window = harness.run_measurement()
        teardown = harness.close()
        harness.end_pins = _source_pins()
        evidence_rows = _drain_clock_evidence(harness.clock)
        report, artifacts = _build_report(
            config,
            harness,
            window,
            teardown,
            evidence_rows,
        )
        _write_artifacts(writer, report, artifacts)
        return report
    except (
        AssertionError,
        AttributeError,
        HarnessStateError,
        ImportError,
        OSError,
        TypeError,
        ValueError,
        tk.TclError,
    ) as exc:
        teardown = harness.close()
        harness.end_pins = _source_pins()
        pins = harness.end_pins
        report = _minimal_failure_report(
            config,
            {},
            start_pins=harness.start_pins,
            end_pins=pins,
        )
        camera_summary = (
            _get_zero_camera_evidence()()
            if harness.source is None
            else harness.source.camera_summary()
        )
        report.update(
            {
                "clock_mode": harness.clock_mode,
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "teardown": teardown,
                "thread_ids": harness.thread_ids_payload(),
                **camera_summary,
            }
        )
        writer.write_required_empty_evidence()
        writer.write_json("teardown.json", teardown)
        writer.write_json(
            "source_pins.json",
            {
                "schema_version": 1,
                "start": _source_pin_rows(harness.start_pins),
                "end": _source_pin_rows(pins),
                "unchanged": source_pins_unchanged(
                    harness.start_pins,
                    pins,
                ),
                "complete": source_pins_complete(pins),
            },
        )
        _write_artifacts(
            writer,
            report,
            {
                "wakes": [],
                "clock_pairs": [],
                "present_intervals": [],
                "dispatch_intervals": [],
                "camera_reads": [],
                "health": [],
                "teardown": teardown,
                "thread_ids": harness.thread_ids_payload(),
                "source_pins": {
                    "schema_version": 1,
                    "start": _source_pin_rows(harness.start_pins),
                    "end": _source_pin_rows(pins),
                    "unchanged": source_pins_unchanged(
                        harness.start_pins,
                        pins,
                    ),
                    "complete": source_pins_complete(pins),
                },
            },
        )
        raise


def _parse_required(name: str) -> str:
    raw = os.environ.get(name)
    if raw is None or not raw or raw != raw.strip():
        raise ConfigError(name, "is required and must be non-empty")
    return raw


def _parse_int(name: str, raw: str) -> int:
    if not raw.isdigit():
        raise ConfigError(name, "must be a base-10 integer")
    return int(raw)


def _parse_float(name: str, raw: str, *, positive: bool = True) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(name, "must be a finite number") from exc
    if not math.isfinite(value):
        raise ConfigError(name, "must be a finite number")
    if (positive and value <= 0.0) or (not positive and value < 0.0):
        qualifier = "positive" if positive else "nonnegative"
        raise ConfigError(name, f"must be a finite {qualifier} number")
    return value


def _parse_enum[T: StrEnum](name: str, raw: str, enum_type: type[T]) -> T:
    try:
        return enum_type(raw.lower())
    except ValueError as exc:
        raise ConfigError(name, f"unknown value: {raw}") from exc


def _gate_is_enabled() -> bool | None:
    raw = os.environ.get("POKECON_RUN_PREVIEW_FPS_E2E")
    if raw is None or raw == "0":
        return None
    if raw != "1":
        raise ConfigError("POKECON_RUN_PREVIEW_FPS_E2E", "must be exactly 0 or 1")
    return True


def load_config(expected_test_id: str | None = None) -> E2EConfig | None:
    if _gate_is_enabled() is None:
        return None
    phase = _parse_enum(
        "POKECON_FPS_PHASE", _parse_required("POKECON_FPS_PHASE"), RunPhase
    )
    run_class = _parse_enum(
        "POKECON_FPS_RUN_CLASS",
        _parse_required("POKECON_FPS_RUN_CLASS"),
        RunClass,
    )
    test_id = _parse_required("POKECON_FPS_TEST_ID")
    if expected_test_id is not None and test_id != expected_test_id:
        raise ConfigError("POKECON_FPS_TEST_ID", "does not match collected test")
    expected_contract = TEST_CONTRACTS.get(test_id)
    if expected_contract is None:
        raise ConfigError("POKECON_FPS_TEST_ID", f"unknown test: {test_id}")
    expected_phase, expected_run_class = expected_contract
    if phase is not expected_phase:
        raise ConfigError("POKECON_FPS_PHASE", "does not match test id")
    if run_class is not expected_run_class:
        raise ConfigError("POKECON_FPS_RUN_CLASS", "does not match test id")
    configured_fps = _parse_int(
        "POKECON_FPS_CONFIGURED_FPS",
        _parse_required("POKECON_FPS_CONFIGURED_FPS"),
    )
    if configured_fps not in PRODUCTION_FPS_VALUES:
        raise ConfigError(
            "POKECON_FPS_CONFIGURED_FPS",
            f"must be one of {PRODUCTION_FPS_VALUES}",
        )
    diagnostic_raw = os.environ.get("POKECON_FPS_DIAGNOSTIC_RATE_HZ", "")
    diagnostic_rate_hz = (
        None
        if not diagnostic_raw
        else _parse_float(
            "POKECON_FPS_DIAGNOSTIC_RATE_HZ",
            diagnostic_raw,
        )
    )
    if run_class is RunClass.DIAGNOSTIC:
        if diagnostic_rate_hz not in DIAGNOSTIC_RATES_HZ:
            raise ConfigError(
                "POKECON_FPS_DIAGNOSTIC_RATE_HZ",
                f"must be one of {DIAGNOSTIC_RATES_HZ}",
            )
        if configured_fps != 60:
            raise ConfigError(
                "POKECON_FPS_CONFIGURED_FPS",
                "diagnostic runs preserve configured FPS 60",
            )
    elif diagnostic_rate_hz is not None:
        raise ConfigError(
            "POKECON_FPS_DIAGNOSTIC_RATE_HZ",
            "is only valid for diagnostic runs",
        )
    source_hz = _parse_int(
        "POKECON_FPS_SOURCE_HZ",
        _parse_required("POKECON_FPS_SOURCE_HZ"),
    )
    if source_hz != SOURCE_HZ:
        raise ConfigError("POKECON_FPS_SOURCE_HZ", "must be exactly 180")
    positive_windows = phase is not RunPhase.TEARDOWN
    warmup_s = _parse_float(
        "POKECON_FPS_WARMUP_S",
        _parse_required("POKECON_FPS_WARMUP_S"),
        positive=positive_windows,
    )
    measurement_s = _parse_float(
        "POKECON_FPS_MEASUREMENT_S",
        _parse_required("POKECON_FPS_MEASUREMENT_S"),
        positive=positive_windows,
    )
    watchdog_timeout_s = _parse_float(
        "POKECON_FPS_WATCHDOG_TIMEOUT_S",
        _parse_required("POKECON_FPS_WATCHDOG_TIMEOUT_S"),
    )
    child_mode = _parse_enum(
        "POKECON_FPS_CHILD_MODE",
        _parse_required("POKECON_FPS_CHILD_MODE"),
        ChildMode,
    )
    evidence_dir = Path(_parse_required("POKECON_FPS_EVIDENCE_DIR"))
    if not evidence_dir.is_absolute():
        raise ConfigError("POKECON_FPS_EVIDENCE_DIR", "must be absolute")
    evidence_dir = evidence_dir.resolve()
    if evidence_dir == REPO_ROOT or REPO_ROOT in evidence_dir.parents:
        raise ConfigError(
            "POKECON_FPS_EVIDENCE_DIR",
            "must be outside the repository",
        )
    return E2EConfig(
        phase=phase,
        run_class=run_class,
        configured_fps=configured_fps,
        diagnostic_rate_hz=diagnostic_rate_hz,
        warmup_s=warmup_s,
        measurement_s=measurement_s,
        evidence_dir=evidence_dir,
        source_hz=source_hz,
        child_mode=child_mode,
        test_id=test_id,
        watchdog_timeout_s=watchdog_timeout_s,
    )


def claim_evidence_directory(directory: Path) -> None:
    directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir()
    except FileExistsError as exc:
        raise ConfigError(
            "POKECON_FPS_EVIDENCE_DIR",
            "must not already exist",
        ) from exc


def _new_claim_token() -> ClaimToken:
    return ClaimToken(secrets.token_urlsafe(32))


def _validate_entry_mode(config: E2EConfig, entry: Literal["parent", "child"]) -> None:
    expected = ChildMode.NORMAL if entry == "parent" else ChildMode.CHILD
    if config.child_mode is not expected:
        raise ConfigError(
            "POKECON_FPS_CHILD_MODE",
            f"{entry} entry requires {expected.value}",
        )


def _skip_without_gate() -> NoReturn:
    import pytest

    pytest.skip("set POKECON_RUN_PREVIEW_FPS_E2E=1 to run the real-Tk FPS E2E")


def _native_platform_available() -> bool:
    return os.name == "nt"


def _skip_non_windows_native(config: E2EConfig) -> None:
    native_available = _facade_attr(
        "_native_platform_available", _native_platform_available
    )
    if native_available() or config.run_class is RunClass.FALLBACK_FUNCTIONAL:
        return
    import pytest

    pytest.skip("native preview FPS runs require Windows and never substitute fallback")


def _parse_claim_token() -> ClaimToken:
    return ClaimToken(_parse_required(CLAIM_TOKEN_ENV))


def admit_child_run(config: E2EConfig) -> tuple[EvidenceWriter, ChildOwnershipPayload]:
    if not config.evidence_dir.is_dir():
        raise ConfigError(
            "POKECON_FPS_EVIDENCE_DIR",
            "must be claimed by parent before child entry",
        )
    token = _parse_claim_token()
    handoff_path = config.evidence_dir / PARENT_HANDOFF_FILE
    try:
        handoff = json.loads(handoff_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(PARENT_HANDOFF_FILE, "is unreadable or invalid") from exc
    if not isinstance(handoff, dict):
        raise ConfigError(PARENT_HANDOFF_FILE, "must contain an object")
    if handoff.get("schema_version") != 1:
        raise ConfigError(PARENT_HANDOFF_FILE, "unsupported schema version")
    if handoff.get("claim_token") != token.value:
        raise ConfigError(CLAIM_TOKEN_ENV, "does not match parent handoff")
    if handoff.get("execution_contract") != config.execution_contract():
        raise ConfigError(PARENT_HANDOFF_FILE, "execution contract mismatch")
    if handoff.get("source_pins") != _source_pin_rows(_source_pins()):
        raise ConfigError("source_pins", "parent handoff does not match sources")
    writer = EvidenceWriter(config.evidence_dir, role="child")
    return writer, writer.claim_child_ownership(config, token)


def _run_child_process(
    config: E2EConfig,
    token: ClaimToken,
) -> dict[str, Any]:
    env = os.environ.copy()
    env["POKECON_FPS_CHILD_MODE"] = ChildMode.CHILD.value
    env["POKECON_FPS_TEST_ID"] = config.test_id
    env["POKECON_FPS_PHASE"] = config.phase.value
    env[CLAIM_TOKEN_ENV] = token.value
    log_path = config.evidence_dir / f"{config.test_id}.child.log"
    started_ns = time.perf_counter_ns()
    timed_out = False
    escalation: str | None = None
    with log_path.open("w", encoding="utf-8") as child_log:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve())],
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=child_log,
            stderr=subprocess.STDOUT,
        )
        try:
            process.wait(timeout=config.watchdog_timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.terminate()
            try:
                process.wait(timeout=1.0)
                escalation = "terminate"
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1.0)
                escalation = "kill"
    return {
        "pid": process.pid,
        "returncode": process.returncode,
        "timed_out": timed_out,
        "escalation": escalation,
        "elapsed_ns": time.perf_counter_ns() - started_ns,
        "timeout_s": config.watchdog_timeout_s,
    }


def _minimal_failure_report(
    config: E2EConfig,
    process_result: Mapping[str, Any],
    *,
    start_pins: Mapping[str, FilePin],
    end_pins: Mapping[str, FilePin],
) -> dict[str, Any]:
    contract = cadence_contract(config.configured_fps)
    camera = _get_zero_camera_evidence()()
    report: dict[str, Any] = {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "test_id": config.test_id,
        "phase": config.phase.value,
        "configured_fps": config.configured_fps,
        "diagnostic_rate_hz": config.diagnostic_rate_hz,
        "run_class": config.run_class.value,
        "diagnostic_only": config.run_class is RunClass.DIAGNOSTIC,
        "clock_mode": "unavailable",
        "target_mean_min_hz": contract.target_mean_min_hz,
        "target_mean_max_hz": contract.target_mean_max_hz,
        "target_p1_min_hz": contract.target_p1_min_hz,
        "cap_tolerance_hz": contract.cap_tolerance_hz,
        "cap_tolerance_semantics": contract.cap_tolerance_semantics,
        "measurement_start_ns": 0,
        "nominal_window_end_ns": 0,
        "actual_window_end_ns": 0,
        "measurement_overshoot_ns": 0,
        "measurement_overshoot_limit_ns": measurement_overshoot(
            0, 0, 0.0, config.configured_fps
        )[1],
        "measurement_overshoot_ok": False,
        "dispatch_summary": asdict(CadenceResult(0, 0.0, 0.0)),
        "present_summary": asdict(CadenceResult(0, 0.0, 0.0)),
        "production_accepted": False,
        "functional_accepted": False,
        "test_passed": False,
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
        **camera,
        "thread_ids": {
            "schema_version": 1,
            "main": 0,
            "window_owner": 0,
            "preview_worker": 0,
            "camera_source": 0,
            "camera_thread": None,
            "camera_thread_claim": "not_applicable_synthetic_source",
        },
        "source_pins_unchanged": source_pins_unchanged(start_pins, end_pins),
        "source_pins_complete": source_pins_complete(end_pins),
        "artifact_manifest_path": ARTIFACT_MANIFEST_FILE,
        "physical_camera_evidence": False,
        "physical_unique_frame_claim": False,
        "compositor_or_scanout_proof": False,
        "status": "child-failed",
        "watchdog": dict(process_result),
    }
    return report


def _ensure_parent_artifacts(
    config: E2EConfig,
    writer: EvidenceWriter,
    process_result: Mapping[str, Any],
) -> None:
    end_pins = _source_pins()
    try:
        handoff = json.loads(
            (config.evidence_dir / PARENT_HANDOFF_FILE).read_text(encoding="utf-8")
        )
        start_pins = _source_pins_from_rows(handoff.get("source_pins"))
    except (ConfigError, OSError, json.JSONDecodeError, AttributeError):
        start_pins = _missing_source_pins()
    report_path = config.evidence_dir / "report.json"
    try:
        child_report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        child_report = None
    report_schema_version = (
        child_report.get("report_schema_version")
        if isinstance(child_report, dict)
        else None
    )
    child_failed = bool(
        process_result.get("timed_out") is True or process_result.get("returncode") != 0
    )
    accepted = child_report.get("accepted") if isinstance(child_report, dict) else None
    production_accepted = (
        child_report.get("production_accepted")
        if isinstance(child_report, dict)
        else None
    )
    acceptance_consistent = bool(
        isinstance(accepted, bool)
        and isinstance(production_accepted, bool)
        and (not child_failed or (accepted is False and production_accepted is False))
    )
    complete_child_report = bool(
        isinstance(child_report, dict)
        and type(report_schema_version) is int
        and report_schema_version == REPORT_SCHEMA_VERSION
        and REQUIRED_REPORT_FIELDS <= child_report.keys()
        and child_report.get("artifact_manifest_path") == ARTIFACT_MANIFEST_FILE
        and acceptance_consistent
    )
    report_replaced = not complete_child_report
    if report_replaced:
        writer.write_json(
            "report.json",
            _minimal_failure_report(
                config,
                process_result,
                start_pins=start_pins,
                end_pins=end_pins,
            ),
        )
    for name in (
        "wakes.jsonl",
        "clock_pairs.jsonl",
        "present_intervals.jsonl",
        "dispatch_intervals.jsonl",
        "camera_reads.jsonl",
        "health.jsonl",
    ):
        if not (config.evidence_dir / name).is_file():
            (config.evidence_dir / name).write_text("", encoding="utf-8")
    if not (config.evidence_dir / "teardown.json").is_file():
        writer.write_json(
            "teardown.json",
            {
                "cleanup_status": "synthesized_by_parent",
                "child_killed": bool(process_result["timed_out"]),
                "pending_teardown_proven": False,
            },
        )
    if not (config.evidence_dir / "thread_ids.json").is_file():
        writer.write_json(
            "thread_ids.json",
            {
                "schema_version": 1,
                "main": 0,
                "window_owner": 0,
                "preview_worker": 0,
                "camera_source": 0,
                "camera_thread": None,
                "camera_thread_claim": "not_applicable_synthetic_source",
            },
        )
    if not (config.evidence_dir / "source_pins.json").is_file():
        writer.write_json(
            "source_pins.json",
            {
                "schema_version": 1,
                "start": _source_pin_rows(start_pins),
                "end": _source_pin_rows(end_pins),
                "unchanged": source_pins_unchanged(start_pins, end_pins),
                "complete": source_pins_complete(end_pins),
            },
        )
    if report_replaced or not (config.evidence_dir / ARTIFACT_MANIFEST_FILE).is_file():
        write_artifact_manifest(config.evidence_dir)
    verify_artifact_manifest(config.evidence_dir)


def _report_passed(config: E2EConfig, report: Mapping[str, Any]) -> bool:
    match config.phase:
        case RunPhase.TEARDOWN:
            return report.get("test_passed") is True and report.get("accepted") is False
        case RunPhase.PRODUCTION | RunPhase.FALLBACK | RunPhase.DIAGNOSTIC:
            pass
        case unreachable_phase:
            assert_never(unreachable_phase)
    match config.run_class:
        case RunClass.NATIVE_PRODUCTION:
            # Cadence is a recorded performance reference, not a pass/fail gate.
            return report.get("functional_accepted") is True
        case RunClass.FALLBACK_FUNCTIONAL | RunClass.DIAGNOSTIC:
            return report.get("test_passed") is True and report.get("accepted") is False
        case unreachable_run_class:
            assert_never(unreachable_run_class)


def _run_parent(
    config: E2EConfig,
    writer: EvidenceWriter,
    token: ClaimToken,
) -> None:
    result = _run_child_process(config, token)
    writer.write_environment(config)
    writer.write_json("watchdog.json", result)
    _ensure_parent_artifacts(config, writer, result)
    report_path = config.evidence_dir / "report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AssertionError("child report is missing or invalid") from exc
    if result["timed_out"] or result["returncode"] != 0:
        raise AssertionError(
            f"preview FPS E2E is RED; retained evidence: {config.evidence_dir}"
        )
    passed = _report_passed(config, report)
    if not passed:
        raise AssertionError(
            f"preview FPS report did not satisfy {config.run_class.value}: "
            f"{config.evidence_dir}"
        )


def run_gated_test(test_id: str) -> None:
    config = load_config(test_id)
    if config is None:
        _skip_without_gate()
    _validate_entry_mode(config, "parent")
    _skip_non_windows_native(config)
    claim_evidence_directory(config.evidence_dir)
    token = _new_claim_token()
    writer = EvidenceWriter(config.evidence_dir, role="parent")
    writer.write_environment(config)
    writer.write_parent_handoff(config, token)
    _facade_attr("_run_parent", _run_parent)(config, writer, token)


def _run_child_from_environment() -> int:
    config = load_config()
    if config is None:
        return 0
    _validate_entry_mode(config, "child")
    writer, ownership = admit_child_run(config)
    writer.write_child_environment(config, ownership)
    report = _facade_attr("_run_measurement", _run_measurement)(config, writer)
    passed = _report_passed(config, report)
    if not passed:
        raise AssertionError(
            "production acceptance failed"
            if config.run_class is RunClass.NATIVE_PRODUCTION
            else "functional/diagnostic evidence failed"
        )
    return 0
