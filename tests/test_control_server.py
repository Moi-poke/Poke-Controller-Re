"""ControlServer と ControlClient の実ソケット結合テスト（認証・Origin 拒否・全読み取り API）。"""

from __future__ import annotations

import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from pokecon.domain.control_protocol import ControlLogRing
from pokecon.runtime.control_client import ControlApiError, ControlClient
from pokecon.runtime.control_server import ControlServer


class _FakeProvider:
    def __init__(self, app_dir: Path, frame: np.ndarray | None = None) -> None:
        self._app_dir = app_dir
        self.frame = frame
        self.ring = ControlLogRing(capacity=100)
        self.ring.append("main", "起動完了", level="info")
        self.ring.append("problem", "警告テスト", level="warning", pin=True)

    def get_app_dir(self) -> str:
        return str(self._app_dir)

    def get_state(self) -> dict[str, Any]:
        return {
            "app_name": "Poke-Controller Re:",
            "app_version": "0.1.0",
            "profile": "testprof",
            "connection": {
                "phase": "ready",
                "opened": True,
                "port": "COM3",
                "transport": "switch-bcon",
            },
            "camera": {
                "opened": self.frame is not None,
                "resolution": [160, 120] if self.frame is not None else None,
            },
            "execution": {"running_command": "", "paused": False},
            "manual_input": {"keyboard_window_active": False, "gamepad_active": False},
        }

    def list_commands(
        self, *, tag: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        items = [
            {
                "name": "A連打",
                "kind": "python",
                "tags": ["basic"],
                "inputs": [],
                "file": "Commands/PythonCommands/MashA.py",
            },
            {
                "name": "タマゴ孵化",
                "kind": "blockly",
                "tags": ["breed"],
                "inputs": [],
                "file": "Commands/PythonCommands/Hatch.py",
            },
        ]
        if tag:
            items = [it for it in items if tag in it["tags"]]
        if query:
            items = [it for it in items if query in it["name"]]
        return items

    def get_logs(
        self, *, tab: str = "main", since: int = 0, limit: int = 200
    ) -> dict[str, Any]:
        return self.ring.read(tab=tab, since=since, limit=limit)

    def get_latest_frame(self) -> tuple[Any | None, float]:
        if self.frame is None:
            return None, 0.0
        return self.frame, 1700000000.25


def _make_sample_frame_and_template(app_dir: Path) -> np.ndarray:
    # 160x120 の青背景に特徴付き赤い 20x20 矩形を配置し、テンプレとして保存する
    frame = np.full((120, 160, 3), (200, 50, 20), dtype=np.uint8)
    frame[30:50, 40:60] = (10, 10, 240)  # BGR 赤
    # TM_CCOEFF_NORMED の分散を確保するため中央に白十字を描く
    frame[38:42, 44:56] = (255, 255, 255)
    frame[34:46, 48:52] = (255, 255, 255)
    # HSV テスト用に別の純赤領域も用意する
    frame[70:90, 90:110] = (10, 10, 240)
    tpl_dir = app_dir / "Template" / "test_pack"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", frame[30:50, 40:60])
    assert ok
    (tpl_dir / "red_box.png").write_bytes(bytes(buf))
    return frame


def test_control_server_auth_origin_and_readonly_endpoints(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    frame = _make_sample_frame_and_template(app_dir)
    provider = _FakeProvider(app_dir, frame=frame)
    server = ControlServer(provider, base_dir=app_dir, profile="testprof")
    rec = server.start()
    try:
        # 1. トークンなし -> 401
        req_unauth = urllib.request.Request(rec.origin + "/v1/health", method="GET")
        with pytest.raises(urllib.error.HTTPError) as exc_unauth:
            urllib.request.urlopen(req_unauth, timeout=3.0)
        assert exc_unauth.value.code == 401

        # 2. Origin ヘッダ付き -> 403
        req_origin = urllib.request.Request(
            rec.origin + "/v1/health",
            method="GET",
            headers={
                "Authorization": f"Bearer {rec.token}",
                "Origin": "http://evil.example",
            },
        )
        with pytest.raises(urllib.error.HTTPError) as exc_origin:
            urllib.request.urlopen(req_origin, timeout=3.0)
        assert exc_origin.value.code == 403

        # 3. 正規クライアント経由での全読み取りエンドポイント検証
        client = ControlClient.from_record(rec)
        health = client.health()
        assert health["profile"] == "testprof"
        assert health["mode"] == "readonly"

        state = client.state()
        assert state["connection"]["port"] == "COM3"

        cmds = client.commands(tag="breed")
        assert [c["name"] for c in cmds] == ["タマゴ孵化"]

        logs = client.logs(tab="main", since=0, limit=10)
        assert [e["text"] for e in logs["entries"]] == ["起動完了"]

        raw_img, hdrs = client.frame(fmt="jpeg", max_width=80, quality=80)
        assert raw_img[:2] == b"\xff\xd8"
        assert hdrs["x-frame-width"] == "80"
        assert hdrs["x-source-width"] == "160"

        tpl_res = client.vision_eval(
            {
                "kind": "template",
                "template": "test_pack/red_box.png",
                "threshold": 0.9,
                "use_gray": False,
            }
        )
        assert tpl_res["matched"] is True
        assert tpl_res["rect"]["x"] == 40
        assert tpl_res["rect"]["y"] == 30

        hsv_res = client.vision_eval(
            {
                "kind": "hsv",
                "lower": [0, 150, 150],
                "upper": [10, 255, 255],
                "ratio": 0.9,
                "crop": [90, 70, 110, 90],
            }
        )
        assert hsv_res["matched"] is True
        assert hsv_res["ratio"] >= 0.95
    finally:
        server.stop()


def test_control_server_no_frame_returns_404(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=None)
    server = ControlServer(provider, base_dir=app_dir, profile="noframe")
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        with pytest.raises(ControlApiError) as exc_info:
            client.frame()
        assert exc_info.value.status == 404
        assert exc_info.value.code == "no_frame"
    finally:
        server.stop()
