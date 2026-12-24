"""tools/pokecon_ctl.py の --json 契約と終了コード（0 / 1 / 2）を実サブプロセスで検証する。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from pokecon.domain.control_protocol import ControlLogRing
from pokecon.runtime.control_server import ControlServer

ROOT = Path(__file__).resolve().parent.parent
CTL = ROOT / "tools" / "pokecon_ctl.py"


class _CliProvider:
    def __init__(self, app_dir: Path) -> None:
        self._app_dir = app_dir
        self.ring = ControlLogRing(capacity=50)
        self.ring.append("main", "日本語ログ確認")
        self.frame = np.full((64, 128, 3), (30, 180, 40), dtype=np.uint8)

    def get_app_dir(self) -> str:
        return str(self._app_dir)

    def get_state(self) -> dict[str, Any]:
        return {"profile": "cli_test", "connection": {"phase": "disconnected"}}

    def list_commands(
        self, *, tag: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        return [
            {
                "name": "サンプル",
                "kind": "python",
                "tags": ["demo"],
                "inputs": [],
                "file": "Sample.py",
            }
        ]

    def get_logs(
        self, *, tab: str = "main", since: int = 0, limit: int = 200
    ) -> dict[str, Any]:
        return self.ring.read(tab=tab, since=since, limit=limit)

    def get_latest_frame(self) -> tuple[Any | None, float]:
        return self.frame, 1700000100.5


def _run_ctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CTL), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def test_pokecon_ctl_end_to_end_json_contract(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    # インスタンス未起動時は discovery_failed で終了コード 1
    no_inst = _run_ctl("state", "--app-dir", str(app_dir), "--json")
    assert no_inst.returncode == 1
    parsed_err = json.loads(no_inst.stdout)
    assert parsed_err["ok"] is False
    assert parsed_err["error"]["code"] == "discovery_failed"

    # 引数エラーは終了コード 2
    bad_arg = _run_ctl(
        "logs", "--tab", "invalid_tab", "--app-dir", str(app_dir), "--json"
    )
    assert bad_arg.returncode == 2

    provider = _CliProvider(app_dir)
    server = ControlServer(provider, base_dir=app_dir, profile="cli_test")
    server.start()
    try:
        inst = _run_ctl("instances", "--app-dir", str(app_dir), "--json")
        assert inst.returncode == 0, inst.stderr
        inst_data = json.loads(inst.stdout)
        assert inst_data["ok"] is True
        assert len(inst_data["data"]) == 1
        assert "token" not in inst_data["data"][0]

        logs = _run_ctl("logs", "--app-dir", str(app_dir), "--json")
        assert logs.returncode == 0, logs.stderr
        logs_data = json.loads(logs.stdout)
        assert logs_data["data"]["entries"][0]["text"] == "日本語ログ確認"

        out_img = tmp_path / "out" / "cap.png"
        fr = _run_ctl(
            "frame",
            "--app-dir",
            str(app_dir),
            "--format",
            "png",
            "--max-width",
            "64",
            "--out",
            str(out_img),
            "--json",
        )
        assert fr.returncode == 0, fr.stderr
        fr_data = json.loads(fr.stdout)
        assert fr_data["ok"] is True
        assert fr_data["data"]["width"] == 64
        assert out_img.is_file()
    finally:
        server.stop()
