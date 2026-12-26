#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pokecon_ctl doctor（環境・接続・Control API 一括診断）のテスト。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pokecon.runtime.control_server import ControlServer

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import pokecon_ctl  # noqa: E402


class _DoctorProvider:
    def __init__(self) -> None:
        self._frame = np.zeros((72, 128, 3), dtype=np.uint8)

    def get_state(self) -> dict[str, Any]:
        return {
            "profile": "doc_prof",
            "camera": {"opened": True, "width": 128, "height": 72},
            "serial": {"opened": False, "port": "COM3"},
            "running": False,
        }

    def list_commands(self) -> list[dict[str, Any]]:
        return []

    def get_logs(
        self, tab: str = "main", since: int = 0, limit: int = 200
    ) -> dict[str, Any]:
        return {"tab": tab, "since": since, "next_seq": since, "lines": []}

    def get_frame(self) -> tuple[np.ndarray | None, float]:
        return self._frame, 1.0


def test_doctor_offline_returns_warn_and_human_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    rc = pokecon_ctl.main(["doctor", "--app-dir", str(app_dir), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    data = payload["data"]
    assert data["overall"] == "warn"
    assert data["instances"] == []
    assert any(
        c["name"] == "instances" and c["status"] == "warn" for c in data["checks"]
    )

    rc_txt = pokecon_ctl.main(["doctor", "--app-dir", str(app_dir)])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "Poke-Controller Re: doctor" in txt
    assert "[WARN] instances:" in txt


def test_doctor_online_reports_control_api_camera_and_serial(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app_dir = tmp_path / "app"
    server = ControlServer(_DoctorProvider(), base_dir=app_dir, profile="doc_prof")
    server.start()
    try:
        rc = pokecon_ctl.main(["doctor", "--app-dir", str(app_dir), "--json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        data = payload["data"]
        # serial が未接続なので overall は warn、control_api と camera は ok
        assert data["overall"] == "warn"
        assert data["control_api"]["profile"] == "doc_prof"
        assert data["control_api"]["latency_ms"] >= 0.0
        by_name = {c["name"]: c for c in data["checks"]}
        assert by_name["control_api"]["status"] == "ok"
        assert by_name["camera"]["status"] == "ok"
        assert by_name["serial"]["status"] == "warn"
    finally:
        server.stop()


def test_doctor_missing_app_dir_returns_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "does_not_exist"
    rc = pokecon_ctl.main(["doctor", "--app-dir", str(missing), "--json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["data"]["overall"] == "fail"
