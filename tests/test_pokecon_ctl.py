"""tools/pokecon_ctl.py の --json 契約と終了コード（0 / 1 / 2）を実サブプロセスで検証する。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from pokecon.domain.control_protocol import (
    ControlLogRing,
    ControlOperationError,
    InputActionsRequest,
    InputHoldRequest,
    InputNeutralRequest,
    InputPostureRequest,
    InputTrajectoryRequest,
    RunCommandRequest,
)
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

        # readonly サーバに対する control は 403 mode_readonly（終了コード 1）
        ro_ctrl = _run_ctl("control", "reload", "--app-dir", str(app_dir), "--json")
        assert ro_ctrl.returncode == 1
        ro_data = json.loads(ro_ctrl.stdout)
        assert ro_data["ok"] is False
        assert ro_data["error"]["code"] == "mode_readonly"
    finally:
        server.stop()


class _CliWriteProvider:
    def __init__(self) -> None:
        self.runs: list[RunCommandRequest] = []
        self.actions: list[str] = []
        self.input_reqs: list[InputActionsRequest] = []
        self.posture_reqs: list[InputPostureRequest] = []
        self.hold_reqs: list[InputHoldRequest] = []
        self.trajectory_reqs: list[InputTrajectoryRequest] = []
        self.neutral_reqs: list[InputNeutralRequest] = []

    def run_command(self, request: RunCommandRequest) -> dict[str, Any]:
        if request.target == "要引数" and "count" not in request.answers:
            raise ControlOperationError(
                "input_required",
                "実行時引数が不足しています",
                status=400,
                details={"missing": [{"key": "count", "kind": "int"}]},
            )
        self.runs.append(request)
        return {
            "status": "started",
            "name": request.target,
            "max_seconds": request.max_seconds,
            "inputs": dict(request.answers),
        }

    def control_command(self, action: str) -> dict[str, Any]:
        self.actions.append(action)
        return {"action": action}

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        self.input_reqs.append(request)
        return {
            "status": "ok",
            "source": "ai_control",
            "steps_executed": len(request.steps),
            "elapsed_ms": 2.0,
            "posture": {"btn": 0, "hat": 8, "lx": 128, "ly": 128, "rx": 128, "ry": 128},
        }

    def set_input_posture(self, request: InputPostureRequest) -> dict[str, Any]:
        self.posture_reqs.append(request)
        return {
            "status": "active",
            "source": "ai_control",
            "ttl_ms": request.ttl_ms,
            "deadman_armed": True,
            "posture": {
                "btn": sum(int(b) for b in request.buttons),
                "hat": int(request.hat) if request.hat is not None else 8,
                "lx": request.left_stick[0],
                "ly": request.left_stick[1],
                "rx": request.right_stick[0],
                "ry": request.right_stick[1],
            },
        }

    def input_hold(self, request: InputHoldRequest) -> dict[str, Any]:
        self.hold_reqs.append(request)
        return {
            "status": "ok",
            "interrupted": False,
            "source": "ai_control",
            "duration_ms": request.duration_ms,
            "held_ms": 1.0,
            "deadman_refreshes": 0,
            "posture": {"btn": 0, "hat": 8, "lx": 128, "ly": 128, "rx": 128, "ry": 128},
        }

    def input_trajectory(self, request: InputTrajectoryRequest) -> dict[str, Any]:
        self.trajectory_reqs.append(request)
        return {
            "status": "ok",
            "interrupted": False,
            "source": "ai_control",
            "waypoints_total": len(request.waypoints),
            "waypoints_completed": len(request.waypoints),
            "samples_sent": len(request.waypoints),
            "deadman_refreshes": 0,
            "elapsed_ms": 2.0,
            "posture": {"btn": 0, "hat": 8, "lx": 128, "ly": 128, "rx": 128, "ry": 128},
        }

    def input_neutral(self, request: InputNeutralRequest) -> dict[str, Any]:
        self.neutral_reqs.append(request)
        return {
            "status": "neutral",
            "source": "ai_control",
            "scope": "all" if request.clear_all else "ai_control",
            "was_holding": True,
            "deadman_cancelled": True,
            "posture": {"btn": 0, "hat": 8, "lx": 128, "ly": 128, "rx": 128, "ry": 128},
        }


def test_pokecon_ctl_run_and_control_commands(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _CliProvider(app_dir)
    writer = _CliWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="cli_rw",
        write_provider=writer,
    )
    server.start()
    try:
        # --allow-input なしは実行せず終了コード 1
        no_allow = _run_ctl(
            "run",
            "サンプル",
            "--max-seconds",
            "10",
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert no_allow.returncode == 1
        assert json.loads(no_allow.stdout)["error"]["code"] == "input_not_allowed"

        # 壊れた --answers ファイルは終了コード 2
        bad_ans = tmp_path / "bad.json"
        bad_ans.write_text("[1, 2, 3]", encoding="utf-8")
        bad_res = _run_ctl(
            "run",
            "要引数",
            "--max-seconds",
            "10",
            "--allow-input",
            "--answers",
            str(bad_ans),
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert bad_res.returncode == 2
        assert json.loads(bad_res.stdout)["error"]["code"] == "invalid_answers_file"

        # 引数不足時は input_required と details.missing を返す
        missing = _run_ctl(
            "run",
            "要引数",
            "--max-seconds",
            "10",
            "--allow-input",
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert missing.returncode == 1
        missing_json = json.loads(missing.stdout)
        assert missing_json["error"]["code"] == "input_required"
        assert missing_json["error"]["details"]["missing"][0]["key"] == "count"

        # 正しい --answers ファイルで開始成功
        ans_file = tmp_path / "answers.json"
        ans_file.write_text('{"count": 4}', encoding="utf-8")
        ok_run = _run_ctl(
            "run",
            "要引数",
            "--max-seconds",
            "20",
            "--allow-input",
            "--answers",
            str(ans_file),
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert ok_run.returncode == 0, ok_run.stderr
        ok_data = json.loads(ok_run.stdout)
        assert ok_data["ok"] is True
        assert ok_data["data"]["inputs"] == {"count": 4}

        # control reload / stop
        reloaded = _run_ctl("control", "reload", "--app-dir", str(app_dir), "--json")
        assert reloaded.returncode == 0, reloaded.stderr
        assert json.loads(reloaded.stdout)["data"]["action"] == "reload"

        stopped = _run_ctl("control", "stop", "--app-dir", str(app_dir), "--json")
        assert stopped.returncode == 0, stopped.stderr
        assert json.loads(stopped.stdout)["data"]["action"] == "stop"
        assert writer.actions == ["reload", "stop"]

        # input: --allow-input なしは拒否
        no_inp_allow = _run_ctl(
            "input", "--press", "A", "--app-dir", str(app_dir), "--json"
        )
        assert no_inp_allow.returncode == 1
        assert json.loads(no_inp_allow.stdout)["error"]["code"] == "input_not_allowed"

        # input: Level 1 (allow_direct_input=False) では 403 mode_direct_input_disabled
        denied_lvl1 = _run_ctl(
            "input",
            "--press",
            "A",
            "--allow-input",
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert denied_lvl1.returncode == 1
        assert (
            json.loads(denied_lvl1.stdout)["error"]["code"]
            == "mode_direct_input_disabled"
        )
    finally:
        server.stop()

    server_di = ControlServer(
        provider,
        base_dir=app_dir,
        profile="cli_di",
        write_provider=writer,
        allow_direct_input=True,
    )
    server_di.start()
    try:
        # input: --return-frame + --out で画像をファイル保存し data_base64 は JSON から省略
        rf_out = tmp_path / "after_input.jpg"
        inp_ok = _run_ctl(
            "input",
            "--press",
            "A,B",
            "--left-stick",
            "UP",
            "--duration-ms",
            "50",
            "--allow-input",
            "--return-frame",
            "--out",
            str(rf_out),
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert inp_ok.returncode == 0, inp_ok.stderr
        inp_json = json.loads(inp_ok.stdout)
        assert inp_json["ok"] is True
        assert inp_json["data"]["steps_executed"] == 1
        assert rf_out.is_file()
        assert "data_base64" not in inp_json["data"]["frame"]
        assert inp_json["data"]["frame"]["out"] == str(rf_out)

        # posture & neutral
        pos_ok = _run_ctl(
            "posture",
            "--ttl-ms",
            "300",
            "--buttons",
            "A",
            "--left-stick",
            "200,255",
            "--allow-input",
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert pos_ok.returncode == 0, pos_ok.stderr
        pos_json = json.loads(pos_ok.stdout)
        assert pos_json["data"]["status"] == "active"
        assert pos_json["data"]["posture"]["lx"] == 200
        assert pos_json["data"]["posture"]["ly"] == 255

        # hold: --allow-input なしは拒否、ありは成功
        no_hold_allow = _run_ctl(
            "hold", "--duration-ms", "500", "--app-dir", str(app_dir), "--json"
        )
        assert no_hold_allow.returncode == 1
        assert json.loads(no_hold_allow.stdout)["error"]["code"] == "input_not_allowed"

        hold_ok = _run_ctl(
            "hold",
            "--duration-ms",
            "800",
            "--buttons",
            "B",
            "--left-stick",
            "UP",
            "--allow-input",
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert hold_ok.returncode == 0, hold_ok.stderr
        hold_json = json.loads(hold_ok.stdout)
        assert hold_json["data"]["status"] == "ok"
        assert hold_json["data"]["duration_ms"] == 800

        # trajectory: --allow-input なしは拒否、ありは成功
        no_traj_allow = _run_ctl(
            "trajectory",
            "--waypoints-json",
            '[{"left_stick":"UP","duration_ms":100}]',
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert no_traj_allow.returncode == 1
        assert json.loads(no_traj_allow.stdout)["error"]["code"] == "input_not_allowed"

        traj_ok = _run_ctl(
            "trajectory",
            "--waypoints-json",
            '[{"left_stick":"UP","duration_ms":100},{"left_stick":"RIGHT","duration_ms":100}]',
            "--interpolate",
            "--interval-ms",
            "16",
            "--allow-input",
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert traj_ok.returncode == 0, traj_ok.stderr
        traj_json = json.loads(traj_ok.stdout)
        assert traj_json["data"]["status"] == "ok"
        assert traj_json["data"]["waypoints_completed"] == 2

        neu_ok = _run_ctl("neutral", "--app-dir", str(app_dir), "--json")
        assert neu_ok.returncode == 0, neu_ok.stderr
        assert json.loads(neu_ok.stdout)["data"]["status"] == "neutral"

        # GET /v1/frame --diff-crop: 1回目は baseline、画面変更後の 2回目は差分切り出し
        diff1_out = tmp_path / "diff1.jpg"
        f1 = _run_ctl(
            "frame",
            "--diff-crop",
            "--out",
            str(diff1_out),
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert f1.returncode == 0, f1.stderr
        f1_data = json.loads(f1.stdout)["data"]
        assert f1_data["diff_crop"] is False
        assert f1_data["diff_mode"] == "baseline"

        provider.frame = provider.frame.copy()
        provider.frame[20:40, 40:60] = (240, 240, 240)
        diff2_out = tmp_path / "diff2.jpg"
        f2 = _run_ctl(
            "frame",
            "--diff-crop",
            "--out",
            str(diff2_out),
            "--app-dir",
            str(app_dir),
            "--json",
        )
        assert f2.returncode == 0, f2.stderr
        f2_data = json.loads(f2.stdout)["data"]
        assert f2_data["diff_crop"] is True
        assert f2_data["width"] < 128
        assert diff2_out.is_file()
    finally:
        server_di.stop()


def test_pokecon_ctl_wait_accepts_timeout_s_alias() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("pokecon_ctl_mod", str(CTL))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    parser = mod._build_parser()
    ns = parser.parse_args(["wait", "--job-id", "j1", "--timeout-s", "12.5"])
    assert ns.wait_timeout == 12.5
    ns2 = parser.parse_args(["wait", "--job-id", "j1", "--wait-timeout", "7.0"])
    assert ns2.wait_timeout == 7.0
