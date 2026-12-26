"""tools/pokecon_mcp.py の常駐 stdio JSON-RPC 2.0 E2E と MCP image ブロック返却を検証する。"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
from pokecon.domain.control_protocol import (
    ControlLogRing,
    InputActionsRequest,
    InputHoldRequest,
    InputNeutralRequest,
    InputPostureRequest,
    InputTrajectoryRequest,
    RunCommandRequest,
)
from pokecon.runtime.control_server import ControlServer

ROOT = Path(__file__).resolve().parent.parent
MCP = ROOT / "tools" / "pokecon_mcp.py"


class _McpReadProvider:
    def __init__(self, app_dir: Path) -> None:
        self._app_dir = app_dir
        self.ring = ControlLogRing(capacity=50)
        self.ring.append("main", "MCPテストログ")
        self.frame = np.full((96, 160, 3), (40, 120, 220), dtype=np.uint8)

    def get_app_dir(self) -> str:
        return str(self._app_dir)

    def get_state(self) -> dict[str, Any]:
        return {
            "profile": "mcp_test",
            "connection": {"phase": "ready", "opened": True},
            "camera": {"opened": True, "resolution": [160, 96]},
            "execution": {"running_command": "", "paused": False, "busy": False},
        }

    def list_commands(
        self, *, tag: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        return [
            {
                "name": "A連打",
                "kind": "python",
                "tags": ["basic"],
                "inputs": [],
                "file": "MashA.py",
            }
        ]

    def get_logs(
        self, *, tab: str = "main", since: int = 0, limit: int = 200
    ) -> dict[str, Any]:
        return self.ring.read(tab=tab, since=since, limit=limit)

    def get_latest_frame(self) -> tuple[Any | None, float]:
        return self.frame, 1700000200.25


class _McpWriteProvider:
    def __init__(self) -> None:
        self.input_calls = 0
        self.posture_calls = 0
        self.hold_calls = 0
        self.trajectory_calls = 0
        self.neutral_calls = 0

    def run_command(self, request: RunCommandRequest) -> dict[str, Any]:
        return {
            "status": "started",
            "name": request.target,
            "max_seconds": request.max_seconds,
        }

    def control_command(self, action: str) -> dict[str, Any]:
        return {"action": action}

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        self.input_calls += 1
        return {
            "status": "ok",
            "source": "ai_control",
            "steps_executed": len(request.steps),
            "elapsed_ms": 1.5,
            "posture": {"btn": 0, "hat": 8, "lx": 128, "ly": 128, "rx": 128, "ry": 128},
        }

    def set_input_posture(self, request: InputPostureRequest) -> dict[str, Any]:
        self.posture_calls += 1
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
        self.hold_calls += 1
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
        self.trajectory_calls += 1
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
        self.neutral_calls += 1
        return {
            "status": "neutral",
            "source": "ai_control",
            "scope": "all" if request.clear_all else "ai_control",
            "was_holding": True,
            "deadman_cancelled": True,
            "posture": {"btn": 0, "hat": 8, "lx": 128, "ly": 128, "rx": 128, "ry": 128},
        }


def _run_mcp_session(
    app_dir: Path,
    messages: list[dict[str, Any]],
    *,
    enable_write: bool = False,
    enable_direct_input: bool = False,
    enable_gemini: bool = False,
) -> list[dict[str, Any]]:
    cmd = [sys.executable, str(MCP), "--app-dir", str(app_dir)]
    if enable_write:
        cmd.append("--enable-write")
    if enable_direct_input:
        cmd.append("--enable-direct-input")
    if enable_gemini:
        cmd.append("--enable-gemini")
    stdin_payload = (
        "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"
    )
    proc = subprocess.run(
        cmd,
        cwd=ROOT,
        input=stdin_payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    # 並行ディスパッチ下では JSON-RPC 応答順が前後し得るため id 順へ整列して返す
    resps = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    resps.sort(key=lambda r: int(r["id"]) if isinstance(r.get("id"), int) else -1)
    return resps


def test_pokecon_mcp_readonly_and_write_disabled(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _McpReadProvider(app_dir)
    writer = _McpWriteProvider()
    server = ControlServer(
        provider, base_dir=app_dir, profile="mcp_ro", write_provider=writer
    )
    server.start()
    try:
        resps = _run_mcp_session(
            app_dir,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "pokecon_state", "arguments": {}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_frame",
                        "arguments": {"format": "png", "max_width": 80},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_actions",
                        "arguments": {
                            "actions": [{"press": "A"}],
                            "allow_input": True,
                        },
                    },
                },
            ],
            enable_write=False,
        )
        assert [r["id"] for r in resps] == [1, 2, 3, 4, 5]
        assert resps[0]["result"]["serverInfo"]["name"] == "pokecon-ctl"

        # 読み取り専用（Level 0）時は 16 ツールのみ公開
        tool_names = [t["name"] for t in resps[1]["result"]["tools"]]
        assert len(tool_names) == 16
        assert "pokecon_record_frames" in tool_names
        assert "pokecon_frame" in tool_names
        assert "pokecon_request_status" in tool_names
        assert "pokecon_wait" in tool_names
        assert "pokecon_report" in tool_names
        assert "pokecon_queue_list" in tool_names
        assert "pokecon_describe" in tool_names
        assert "pokecon_vision_template_multi" in tool_names
        assert "pokecon_replay" in tool_names
        assert "pokecon_vision_gemini" not in tool_names
        assert "pokecon_input_actions" not in tool_names
        assert "pokecon_log_write" not in tool_names

        # pokecon_state
        state_res = resps[2]["result"]
        assert state_res["isError"] is False
        state_data = json.loads(state_res["content"][0]["text"])
        assert state_data["profile"] == "mcp_test"

        # pokecon_frame は text メタ + image ブロックを返す
        frame_res = resps[3]["result"]
        assert frame_res["isError"] is False
        assert len(frame_res["content"]) == 2
        assert frame_res["content"][1]["type"] == "image"
        assert frame_res["content"][1]["mimeType"] == "image/png"
        assert base64.b64decode(frame_res["content"][1]["data"]).startswith(b"\x89PNG")

        # --enable-write 無しでは書き込みツール呼出を拒否
        denied = resps[4]["result"]
        assert denied["isError"] is True
        assert (
            json.loads(denied["content"][0]["text"])["code"] == "direct_input_disabled"
        )
        assert writer.input_calls == 0
    finally:
        server.stop()


def test_pokecon_mcp_enable_write_realtime_loop_and_image_return(
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "app"
    provider = _McpReadProvider(app_dir)
    writer = _McpWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="mcp_rw",
        write_provider=writer,
        allow_direct_input=True,
    )
    server.start()
    try:
        resps = _run_mcp_session(
            app_dir,
            [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_actions",
                        "arguments": {
                            "actions": [{"buttons": ["A"], "duration_ms": 30}],
                            "allow_input": True,
                            "return_frame": {"format": "jpeg", "max_width": 80},
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_posture",
                        "arguments": {
                            "ttl_ms": 250,
                            "buttons": ["ZL"],
                            "left_stick": "UP",
                            "allow_input": True,
                            "return_frame": True,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_hold",
                        "arguments": {
                            "duration_ms": 300,
                            "buttons": ["B"],
                            "left_stick": "UP",
                            "allow_input": True,
                            "return_frame": True,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_trajectory",
                        "arguments": {
                            "waypoints": [
                                {"left_stick": "UP", "duration_ms": 50},
                                {"left_stick": "RIGHT", "duration_ms": 50},
                            ],
                            "interpolate": True,
                            "interval_ms": 20,
                            "allow_input": True,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_neutral",
                        "arguments": {},
                    },
                },
            ],
            enable_direct_input=True,
        )
        assert [r["id"] for r in resps] == [1, 2, 3, 4, 5, 6]

        # --enable-direct-input 単体指定時は累積階層で 32 ツール公開（Level 1 も自動包含、gemini はオプトイン）
        tool_names = [t["name"] for t in resps[0]["result"]["tools"]]
        assert len(tool_names) == 32
        assert "pokecon_input_actions" in tool_names
        assert "pokecon_input_posture" in tool_names
        assert "pokecon_hold" in tool_names
        assert "pokecon_input_trajectory" in tool_names
        assert "pokecon_input_neutral" in tool_names
        assert "pokecon_log_write" in tool_names
        assert "pokecon_template_add" in tool_names
        assert "pokecon_region_add" in tool_names
        assert "pokecon_queue_add" in tool_names
        assert "pokecon_queue_clear" in tool_names
        assert "pokecon_queue_resume" in tool_names
        assert "pokecon_promote" in tool_names
        assert "pokecon_replay" in tool_names
        assert "pokecon_run_command" in tool_names
        assert "pokecon_vision_gemini" not in tool_names

        # Level 1 での input_neutral(all=True) は拒否され、--enable-gemini 時のみ gemini が公開される
        lvl1_resps = _run_mcp_session(
            app_dir,
            [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_neutral",
                        "arguments": {"all": True},
                    },
                },
            ],
            enable_write=True,
            enable_gemini=True,
        )
        lvl1_names = [t["name"] for t in lvl1_resps[0]["result"]["tools"]]
        assert "pokecon_vision_gemini" in lvl1_names
        assert len(lvl1_names) == 29  # Level 0(16) + Level 1(12) + gemini(1)
        assert lvl1_resps[1]["result"]["isError"] is True
        assert (
            json.loads(lvl1_resps[1]["result"]["content"][0]["text"])["code"]
            == "direct_input_disabled"
        )

        # input_actions + return_frame -> MCP image ブロックが分離返却される
        act_res = resps[1]["result"]
        assert act_res["isError"] is False
        assert len(act_res["content"]) == 2
        act_meta = json.loads(act_res["content"][0]["text"])
        assert act_meta["steps_executed"] == 1
        assert "data_base64" not in act_meta["frame"]
        assert act_res["content"][1]["type"] == "image"
        assert act_res["content"][1]["mimeType"] == "image/jpeg"
        assert base64.b64decode(act_res["content"][1]["data"]).startswith(b"\xff\xd8")

        # input_posture + return_frame
        pos_res = resps[2]["result"]
        assert pos_res["isError"] is False
        assert len(pos_res["content"]) == 2
        pos_meta = json.loads(pos_res["content"][0]["text"])
        assert pos_meta["posture"]["ly"] == 255
        assert pos_res["content"][1]["type"] == "image"

        # pokecon_hold + return_frame
        hold_res = resps[3]["result"]
        assert hold_res["isError"] is False
        assert len(hold_res["content"]) == 2
        hold_meta = json.loads(hold_res["content"][0]["text"])
        assert hold_meta["duration_ms"] == 300
        assert hold_res["content"][1]["type"] == "image"

        # pokecon_input_trajectory
        traj_res = resps[4]["result"]
        assert traj_res["isError"] is False
        traj_meta = json.loads(traj_res["content"][0]["text"])
        assert traj_meta["waypoints_completed"] == 2

        # input_neutral
        neu_res = resps[5]["result"]
        assert neu_res["isError"] is False
        assert json.loads(neu_res["content"][0]["text"])["status"] == "neutral"

        assert writer.input_calls == 1
        assert writer.posture_calls == 1
        assert writer.hold_calls == 1
        assert writer.trajectory_calls == 1
        assert writer.neutral_calls == 1
    finally:
        server.stop()


def test_pokecon_mcp_expect_change_and_diff_crop_meta(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _McpReadProvider(app_dir)
    writer = _McpWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="mcp_expect",
        write_provider=writer,
        allow_direct_input=True,
    )
    server.start()
    try:
        resps = _run_mcp_session(
            app_dir,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_actions",
                        "arguments": {
                            "actions": [
                                {
                                    "buttons": ["A"],
                                    "duration_ms": 20,
                                    "expect_change": True,
                                    "expect_retries": 1,
                                    "verify_settle_ms": 10,
                                }
                            ],
                            "allow_input": True,
                            "timeout_s": 30,
                            "return_frame": {"diff_crop": True, "max_width": 640},
                        },
                    },
                }
            ],
            enable_direct_input=True,
        )
        result = resps[0]["result"]
        assert result["isError"] is False
        meta = json.loads(result["content"][0]["text"])
        # 静止画なので検証リトライで2回実行され、changed=False が返る
        assert writer.input_calls == 2
        assert meta["steps"] == [
            {"index": 0, "expect_change": True, "attempts": 2, "changed": False}
        ]
        # 変化なしのため差分クロップは全体へフォールバックする
        assert meta["frame"]["diff_crop"] is False
        assert meta["frame"]["width"] == 160
    finally:
        server.stop()


def test_pokecon_mcp_frame_diff_crop_and_unified_timeout_s(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _McpReadProvider(app_dir)
    provider.frame = np.zeros((120, 160, 3), dtype=np.uint8)

    class _SlowPostureWriter(_McpWriteProvider):
        def set_input_posture(self, request: InputPostureRequest) -> dict[str, Any]:
            import time

            time.sleep(0.35)
            return super().set_input_posture(request)

        def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
            provider.frame = provider.frame.copy()
            provider.frame[40:60, 60:80] = (255, 255, 255)
            return super().input_actions(request)

    writer = _SlowPostureWriter()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="mcp_diff_to",
        write_provider=writer,
        allow_direct_input=True,
    )
    server.start()
    try:
        resps = _run_mcp_session(
            app_dir,
            [
                # 1) 初回 pokecon_frame diff_crop -> baseline
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_frame",
                        "arguments": {"diff_crop": True, "max_width": 640},
                    },
                },
                # 2) 画面を局所変化させる
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_actions",
                        "arguments": {
                            "actions": [{"buttons": ["A"], "duration_ms": 10}],
                            "allow_input": True,
                        },
                    },
                },
                # 3) 2回目の pokecon_frame diff_crop -> 差分領域のみ返却
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_frame",
                        "arguments": {"diff_crop": True, "max_width": 640},
                    },
                },
                # 4) 短縮 timeout_s を明示すると尊重され code="timeout" + may_have_executed=True
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_input_posture",
                        "arguments": {
                            "ttl_ms": 300,
                            "buttons": ["A"],
                            "allow_input": True,
                            "timeout_s": 0.08,
                        },
                    },
                },
            ],
            enable_direct_input=True,
        )
        assert [r["id"] for r in resps] == [1, 2, 3, 4]
        meta1 = json.loads(resps[0]["result"]["content"][0]["text"])
        assert meta1["diff_crop"] is False
        assert meta1["diff_mode"] == "baseline"
        assert meta1["width"] == 160

        meta3 = json.loads(resps[2]["result"]["content"][0]["text"])
        assert meta3["diff_crop"] is True
        assert meta3["width"] < 160
        assert meta3["diff_bbox"] is not None
        assert len(meta3["diff_regions"]) == 1

        err4 = resps[3]["result"]
        assert err4["isError"] is True
        err4_body = json.loads(err4["content"][0]["text"])
        assert err4_body["code"] == "timeout"
        assert err4_body["details"]["may_have_executed"] is True
        assert err4_body["details"]["request_id"]
    finally:
        server.stop()


def test_pokecon_mcp_request_status_log_write_and_template_multi(
    tmp_path: Path,
) -> None:
    import cv2

    tmpl_dir = tmp_path / "Template"
    tmpl_dir.mkdir(parents=True, exist_ok=True)
    tmpl_img = np.zeros((16, 16, 3), dtype=np.uint8)
    tmpl_img[:, :8] = 240
    cv2.imwrite(str(tmpl_dir / "hit.png"), tmpl_img)
    miss_img = np.zeros((16, 16, 3), dtype=np.uint8)
    miss_img[:8, :] = 240
    cv2.imwrite(str(tmpl_dir / "miss.png"), miss_img)

    frame = np.zeros((64, 64, 3), dtype=np.uint8)
    frame[10:26, 10:26] = tmpl_img
    writer = _McpWriteProvider()
    logged: list[dict[str, Any]] = []

    def _write_log(
        message: str, *, level: str = "info", source: str = "ai_control"
    ) -> dict[str, Any]:
        rec = {"status": "ok", "source": source, "level": level, "text": message}
        logged.append(rec)
        return rec

    writer.write_log = _write_log  # type: ignore[attr-defined]
    provider = _McpReadProvider(tmp_path)
    provider.frame = frame
    server = ControlServer(
        provider,
        base_dir=tmp_path,
        profile="mcp_ext",
        write_provider=writer,
    )
    server.start()
    try:
        resps = _run_mcp_session(
            tmp_path,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_log_write",
                        "arguments": {"message": "テスト進捗", "level": "result"},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_vision_template_multi",
                        "arguments": {
                            "templates": ["hit.png", "miss.png"],
                            "threshold": 0.9,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_request_status",
                        "arguments": {},
                    },
                },
            ],
            enable_write=True,
        )
        log_res = json.loads(resps[0]["result"]["content"][0]["text"])
        assert log_res["status"] == "ok"
        assert log_res["request_id"]
        assert logged and logged[0]["text"] == "テスト進捗"

        tm_res = json.loads(resps[1]["result"]["content"][0]["text"])
        assert tm_res["kind"] == "template_multi"
        assert tm_res["any_matched"] is True
        assert tm_res["matched_templates"] == ["hit.png"]
        assert tm_res["best"]["template"] == "hit.png"

        req_res = json.loads(resps[2]["result"]["content"][0]["text"])
        assert any(
            r["request_id"] == log_res["request_id"] for r in req_res["requests"]
        )
    finally:
        server.stop()


def test_pokecon_mcp_describe_template_add_and_region_add(tmp_path: Path) -> None:
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    frame[10:30, 10:30] = 240
    provider = _McpReadProvider(tmp_path)
    provider.frame = frame
    writer = _McpWriteProvider()
    server = ControlServer(
        provider,
        base_dir=tmp_path,
        profile="mcp_p2",
        write_provider=writer,
        allow_direct_input=False,
    )
    server.start()
    try:
        resps = _run_mcp_session(
            tmp_path,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_template_add",
                        "arguments": {"name": "box", "crop": [10, 10, 30, 30]},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_region_add",
                        "arguments": {
                            "name": "title_area",
                            "rect": [0, 0, 1280, 200],
                            "ocr": False,
                        },
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "pokecon_describe", "arguments": {}},
                },
            ],
            enable_write=True,
        )
        t_res = json.loads(resps[0]["result"]["content"][0]["text"])
        assert t_res["pack"] == "_draft"
        assert Path(t_res["path"]).is_file()

        r_res = json.loads(resps[1]["result"]["content"][0]["text"])
        assert r_res["region"] == "title_area"
        assert Path(r_res["path"]).is_file()

        d_res = json.loads(resps[2]["result"]["content"][0]["text"])
        assert d_res["scene"] == "unknown"
        assert "_draft" in d_res["packs_checked"]
    finally:
        server.stop()


def test_pokecon_mcp_record_frames_and_replay_roundtrip(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _McpReadProvider(app_dir)
    writer = _McpWriteProvider()
    server = ControlServer(
        provider, base_dir=app_dir, profile="mcp_rec", write_provider=writer
    )
    server.start()
    try:
        out_dir = tmp_path / "recorded"
        resps1 = _run_mcp_session(
            app_dir,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_record_frames",
                        "arguments": {
                            "out_dir": str(out_dir),
                            "duration_s": 0.3,
                            "fps": 10.0,
                            "max_frames": 2,
                        },
                    },
                },
            ],
            enable_write=False,
        )
        assert resps1[0]["result"]["isError"] is False
        rec_res = json.loads(resps1[0]["result"]["content"][0]["text"])
        assert rec_res["frame_count"] == 2
        assert Path(rec_res["out_dir"]).is_dir()

        resps2 = _run_mcp_session(
            app_dir,
            [
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "pokecon_replay",
                        "arguments": {"frames_dir": str(out_dir), "max_frames": 2},
                    },
                },
            ],
            enable_write=False,
        )
        assert resps2[0]["result"]["isError"] is False, resps2[0]
        rep_res = json.loads(resps2[0]["result"]["content"][0]["text"])
        assert rep_res["frames_total"] == 2
    finally:
        server.stop()
