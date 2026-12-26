#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Control API `/v1/blockly/*`・シングルトン共有・CLI・MCP 3 ツールの統合検証。"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pokecon.domain.control_protocol import (
    ControlLogRing,
    RunCommandRequest,
)
from pokecon.runtime.blockly import (
    TrialRunnerBridge,
    get_shared_blockly_stack,
    reset_shared_blockly_stack,
)
from pokecon.runtime.control_client import ControlApiError, ControlClient
from pokecon.runtime.control_server import ControlServer
from pokecon.ui.blockly.server import BlocklyServer

ROOT = Path(__file__).resolve().parent.parent
MCP = ROOT / "tools" / "pokecon_mcp.py"
CTL = ROOT / "tools" / "pokecon_ctl.py"


class _ReadProv:
    def __init__(self, app_dir: Path) -> None:
        self._app_dir = app_dir
        self._ring = ControlLogRing(capacity=16)

    def get_app_dir(self) -> str:
        return str(self._app_dir)

    def get_state(self) -> dict[str, Any]:
        return {"profile": "b_test", "connection": {"opened": True}}

    def list_commands(
        self, *, tag: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        return []

    def get_logs(
        self, *, tab: str = "main", since: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        return self._ring.read(tab=tab, since=since, limit=limit)

    def get_latest_frame(self) -> tuple[Any | None, float]:
        return np.zeros((64, 64, 3), dtype=np.uint8), 1.0


class _WriteProv:
    def __init__(self) -> None:
        self.reloads = 0

    def reload_commands(self) -> None:
        self.reloads += 1

    def run_command(self, request: RunCommandRequest) -> dict[str, Any]:
        return {"status": "started", "name": request.target}

    def control_command(self, action: str) -> dict[str, Any]:
        return {"action": action}

    def input_actions(self, request: Any) -> dict[str, Any]:
        return {"status": "ok"}

    def input_posture(self, request: Any) -> dict[str, Any]:
        return {"status": "ok"}

    def input_hold(self, request: Any) -> dict[str, Any]:
        return {"status": "ok"}

    def input_trajectory(self, request: Any) -> dict[str, Any]:
        return {"status": "ok"}

    def input_neutral(self, request: Any) -> dict[str, Any]:
        return {"status": "ok"}


def _sample_doc(stem: str = "SharedDemo", name: str = "共有テスト") -> dict[str, Any]:
    return {
        "format": 2,
        "meta": {
            "stem": stem,
            "name": name,
            "tags": ["blockly"],
            "scope": {"kind": "standalone", "pack": ""},
            "requires": [],
            "updatedBy": "human",
        },
        "inputs": [],
        "workspace": {
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "root",
                        "fields": {"NAME": name},
                        "inputs": {
                            "DO": {
                                "block": {
                                    "type": "pokecon_wait",
                                    "id": "w1",
                                    "fields": {"SEC": 0.02},
                                }
                            }
                        },
                    }
                ],
            }
        },
    }


def _install_fake_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    keys_mod = types.ModuleType("Commands.Keys")
    keys_mod.Button = type("Button", (), {"A": "A"})  # type: ignore[attr-defined]
    keys_mod.Hat = type("Hat", (), {"TOP": "TOP"})  # type: ignore[attr-defined]
    keys_mod.Direction = type("Direction", (), {"UP": "UP"})  # type: ignore[attr-defined]
    keys_mod.Stick = type("Stick", (), {"LEFT": "LEFT", "RIGHT": "RIGHT"})  # type: ignore[attr-defined]

    class _Base:
        def __init__(self, _cam: Any = None, _gui: Any = None) -> None:
            self.alive = True
            self.paused_total = 0.0

        def pause(self) -> None:
            pass

        def resume(self) -> None:
            pass

        def checkIfAlive(self) -> bool:
            return True

        def wait(self, sec: float) -> None:
            time.sleep(min(0.02, max(0.0, sec)))

    base_mod = types.ModuleType("Commands.PythonCommandBase")
    base_mod.ImageProcPythonCommand = _Base  # type: ignore[attr-defined]
    base_mod.ImageProcAudioPythonCommand = _Base  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "Commands.Keys", keys_mod)
    monkeypatch.setitem(sys.modules, "Commands.PythonCommandBase", base_mod)


def test_singleton_shared_between_blockly_server_and_control_server(
    tmp_path: Path,
) -> None:
    # Given: 同一 app_dir の共有スタックを使う BlocklyServer と ControlServer
    reset_shared_blockly_stack(tmp_path)
    stack = get_shared_blockly_stack(tmp_path)
    bsrv = BlocklyServer(
        tmp_path,
        service=stack.service,
        trial_manager=stack.trial_manager,
        record_manager=stack.record_manager,
        preferred_port=0,
    )
    csrv = ControlServer(
        _ReadProv(tmp_path),
        base_dir=tmp_path,
        profile="b_shared",
        write_provider=_WriteProv(),
        write_discovery_file=False,
        blockly_stack=stack,
    )
    bsrv.start()
    rec = csrv.start()
    sub_id, q = stack.service.live_hub.subscribe(
        active_key=("standalone", "", "SharedDemo")
    )
    try:
        client = ControlClient(rec.origin, rec.token)
        with client:
            saved = client.blockly_save(_sample_doc())
            assert saved["stem"] == "SharedDemo"

            # When: Control API からパッチを送る（ブラウザが同ワークスペースを開いている状態）
            patched = client.blockly_patch(
                "SharedDemo",
                [{"op": "set_field", "blockId": "w1", "field": "SEC", "value": 0.5}],
                base_revision=saved["revision"],
                summary="待機秒を変更",
            )
            # Then: 同一 LiveHub へ session_saved に続けて patch_applied が届き、未保存 dirty=True になる
            assert patched["dirty"] is True
            ev_save = q.get(timeout=2.0)
            assert ev_save["event"] == "session_saved"
            ev_patch = q.get(timeout=2.0)
            assert ev_patch["event"] == "patch_applied"
            assert ev_patch["data"]["patch"]["summary"] == "待機秒を変更"
    finally:
        stack.service.live_hub.unsubscribe(sub_id)
        csrv.stop()
        bsrv.stop()
        reset_shared_blockly_stack(tmp_path)


def test_control_api_readonly_blocks_writes_and_trial_default_300s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_cmd(monkeypatch)
    reset_shared_blockly_stack(tmp_path)
    stack = get_shared_blockly_stack(tmp_path)

    # Level 0: read OK / write 403
    csrv_ro = ControlServer(
        _ReadProv(tmp_path),
        base_dir=tmp_path,
        profile="b_ro",
        write_discovery_file=False,
        blockly_stack=stack,
    )
    rec_ro = csrv_ro.start()
    try:
        with ControlClient(rec_ro.origin, rec_ro.token) as client:
            schema = client.blockly_schema()
            assert "categories" in schema
            assert client.blockly_list() == {"workspaces": []}
            prev = client.blockly_preview(_sample_doc())
            assert "class SharedDemo" in prev["code"]
            with pytest.raises(ControlApiError) as exc_info:
                client.blockly_save(_sample_doc())
            assert exc_info.value.status == 403
    finally:
        csrv_ro.stop()

    # Level 1: trial start defaults to maxSeconds=300 and supports 0=unlimited
    threads: list[threading.Thread] = []

    def _start(cls: type, _inputs: dict[str, Any]) -> str | None:
        inst = cls(None)
        t = threading.Thread(target=inst.do, daemon=True)
        threads.append(t)
        t.start()
        return None

    stack.trial_manager.set_bridge(TrialRunnerBridge(start_command=_start))
    csrv_rw = ControlServer(
        _ReadProv(tmp_path),
        base_dir=tmp_path,
        profile="b_rw",
        write_provider=_WriteProv(),
        write_discovery_file=False,
        blockly_stack=stack,
    )
    rec_rw = csrv_rw.start()
    try:
        with ControlClient(rec_rw.origin, rec_rw.token) as client:
            st_def = client.blockly_trial_start(document=_sample_doc())
            assert st_def["maxSeconds"] == 300.0
            threads[-1].join(timeout=2.0)
            st_after = client.blockly_trial_status(run_id=st_def["runId"])
            assert st_after["status"] == "finished"

            st_unl = client.blockly_trial_start(document=_sample_doc(), max_seconds=0.0)
            assert st_unl["maxSeconds"] == 0.0
            threads[-1].join(timeout=2.0)
    finally:
        csrv_rw.stop()
        reset_shared_blockly_stack(tmp_path)


def test_mcp_three_blockly_tools_and_cli_smoke(tmp_path: Path) -> None:
    reset_shared_blockly_stack(tmp_path)
    stack = get_shared_blockly_stack(tmp_path)
    csrv = ControlServer(
        _ReadProv(tmp_path),
        base_dir=tmp_path,
        profile="b_mcp",
        write_provider=_WriteProv(),
        write_discovery_file=True,
        blockly_stack=stack,
    )
    csrv.start()
    try:
        # CLI smoke: blockly list
        cli = subprocess.run(
            [
                sys.executable,
                str(CTL),
                "blockly",
                "list",
                "--app-dir",
                str(tmp_path),
                "--profile",
                "b_mcp",
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        assert cli.returncode == 0, cli.stderr
        assert json.loads(cli.stdout)["ok"] is True

        # MCP E2E (Level 1): pokecon_blockly_read + pokecon_blockly_patch + pokecon_blockly_trial
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "pokecon_blockly_patch",
                    "arguments": {
                        "profile": "b_mcp",
                        "action": "save",
                        "document": _sample_doc(),
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "pokecon_blockly_read",
                    "arguments": {"profile": "b_mcp", "action": "list"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "pokecon_blockly_trial",
                    "arguments": {"profile": "b_mcp", "action": "status"},
                },
            },
        ]
        stdin_text = "\n".join(json.dumps(r) for r in reqs) + "\n"
        mcp_proc = subprocess.run(
            [
                sys.executable,
                str(MCP),
                "--app-dir",
                str(tmp_path),
                "--enable-write",
            ],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert mcp_proc.returncode == 0, mcp_proc.stderr
        lines = [
            json.loads(line) for line in mcp_proc.stdout.splitlines() if line.strip()
        ]
        by_id = {m["id"]: m for m in lines if "id" in m}
        tool_names = {t["name"] for t in by_id[2]["result"]["tools"]}
        assert {
            "pokecon_blockly_read",
            "pokecon_blockly_patch",
            "pokecon_blockly_trial",
        }.issubset(tool_names)
        assert by_id[3]["result"]["isError"] is False
        assert by_id[4]["result"]["isError"] is False
        assert by_id[5]["result"]["isError"] is False
    finally:
        csrv.stop()
        reset_shared_blockly_stack(tmp_path)


def test_control_api_returns_400_on_invalid_patch_and_unicode_run_id(
    tmp_path: Path,
) -> None:
    reset_shared_blockly_stack(tmp_path)
    stack = get_shared_blockly_stack(tmp_path)
    csrv = ControlServer(
        _ReadProv(tmp_path),
        base_dir=tmp_path,
        profile="b_err",
        write_provider=_WriteProv(),
        write_discovery_file=False,
        blockly_stack=stack,
    )
    rec = csrv.start()
    try:
        with ControlClient(rec.origin, rec.token) as client:
            with pytest.raises(ControlApiError) as exc_info:
                client._request_json(
                    "POST",
                    "/v1/blockly/patch",
                    payload={
                        "scope": "standalone",
                        "stem": "NoSuch",
                        "ops": [{"op": "bad"}],
                        "baseRevision": "abc",
                    },
                )
            assert exc_info.value.status == 400
            # Unicode 数字 '²' を含む query でもクラッシュせず idle を返す
            st = client._request_json("GET", "/v1/blockly/trial/status?runId=%C2%B2")
            assert st["status"] == "idle"
            # ControlOperationError（ValueError 継承）の code/status が握り潰されないこと
            with pytest.raises(ControlApiError) as doc_err:
                client.blockly_trial_start(document={"format": 99})
            assert doc_err.value.status == 400
            assert doc_err.value.code == "invalid_document"

            class _FakeTr:
                def add_listener(self, _fn: Any) -> bool:
                    return True

                def remove_listener(self, _fn: Any) -> None:
                    pass

            stack.record_manager.start(_FakeTr())
            try:
                with pytest.raises(ControlApiError) as busy_err:
                    client.blockly_trial_start(document=_sample_doc())
                assert busy_err.value.status == 409
                assert busy_err.value.code == "recording_busy"
            finally:
                stack.record_manager.abort()
    finally:
        csrv.stop()
        reset_shared_blockly_stack(tmp_path)
