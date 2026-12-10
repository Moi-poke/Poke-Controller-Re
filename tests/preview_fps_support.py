"""Compatibility facade for preview FPS test harness (split under tests/support/preview/)."""

from __future__ import annotations

import time as time

from support.preview.capture_harness import *  # noqa: F403
from support.preview.instrumentation import *  # noqa: F403
from support.preview.models import *  # noqa: F403
from support.preview.reporting import *  # noqa: F403
from support.preview.reporting import (  # noqa: F401
    _accounting_values,
    _build_report,
    _cadence_gap_rows,
    _drain_clock_evidence,
    _endpoint_intervals,
    _ensure_parent_artifacts,
    _gate_is_enabled,
    _interval_rows,
    _minimal_failure_report,
    _missing_source_pins,
    _native_platform_available,
    _new_claim_token,
    _parse_claim_token,
    _parse_enum,
    _parse_float,
    _parse_int,
    _parse_required,
    _qpc_gap_rows,
    _qpc_timestamp,
    _record_to_row,
    _report_passed,
    _root_exists,
    _root_is_destroyed,
    _row_int,
    _run_child_from_environment,
    _run_child_process,
    _run_measurement,
    _run_parent,
    _runtime_metadata,
    _skip_non_windows_native,
    _skip_without_gate,
    _source_paths,
    _source_pin_rows,
    _source_pins,
    _source_pins_from_rows,
    _start_capture_and_get_clock,
    _tk_delay_ms,
    _validate_entry_mode,
    _write_artifacts,
)
from support.preview.teardown import *  # noqa: F403
from support.preview.teardown import (  # noqa: F401
    _TeardownDependencies,
    _ZeroHeightPane,
    _clock_worker_alive,
    _pending_after_ids,
    _run_teardown_probe,
    _unavailable_teardown_result,
    _write_teardown_result,
    _zero_camera_evidence,
)
from support.preview.win32_fake import *  # noqa: F403

if __name__ == "__main__":
    raise SystemExit(_run_child_from_environment())
