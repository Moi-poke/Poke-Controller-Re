"""ControlServer と ControlClient の実ソケット結合テスト（認証・Origin 拒否・全読み取り API）。"""

from __future__ import annotations

import base64
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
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
from pokecon.runtime.control_client import (
    ControlApiError,
    ControlClient,
    estimate_input_actions_timeout_s,
    estimate_input_hold_timeout_s,
    estimate_input_trajectory_timeout_s,
)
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


class _FakeWriteProvider:
    def __init__(self) -> None:
        self.runs: list[RunCommandRequest] = []
        self.actions: list[str] = []
        self.input_action_reqs: list[InputActionsRequest] = []
        self.posture_reqs: list[InputPostureRequest] = []
        self.hold_reqs: list[InputHoldRequest] = []
        self.trajectory_reqs: list[InputTrajectoryRequest] = []
        self.neutral_reqs: list[InputNeutralRequest] = []
        self.busy = False
        self.require_input = False

    def run_command(self, request: RunCommandRequest) -> dict[str, Any]:
        if self.busy:
            raise ControlOperationError("busy", "別コマンド実行中です", status=409)
        if self.require_input and "count" not in request.answers:
            raise ControlOperationError(
                "input_required",
                "引数が不足しています",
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
        return {"action": action, "ok": True}

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        self.input_action_reqs.append(request)
        return {
            "status": "ok",
            "source": "ai_control",
            "steps_executed": len(request.steps),
            "elapsed_ms": 1.0,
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


def test_control_server_readonly_rejects_write_endpoints(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=None)
    server = ControlServer(provider, base_dir=app_dir, profile="ro_only")
    rec = server.start()
    try:
        assert rec.mode == "readonly"
        client = ControlClient.from_record(rec)
        with pytest.raises(ControlApiError) as exc_run:
            client.run_command("A連打", max_seconds=10, allow_input=True)
        assert exc_run.value.status == 403
        assert exc_run.value.code == "mode_readonly"

        with pytest.raises(ControlApiError) as exc_ctrl:
            client.control_command("reload")
        assert exc_ctrl.value.status == 403
        assert exc_ctrl.value.code == "mode_readonly"

        with pytest.raises(ControlApiError) as exc_inp:
            client.input_actions([{"press": "A"}], allow_input=True)
        assert exc_inp.value.status == 403
        assert exc_inp.value.code == "mode_readonly"

        with pytest.raises(ControlApiError) as exc_pos:
            client.input_posture(ttl_ms=200, allow_input=True, buttons=["A"])
        assert exc_pos.value.status == 403
        assert exc_pos.value.code == "mode_readonly"

        with pytest.raises(ControlApiError) as exc_hold:
            client.input_hold(duration_ms=500, allow_input=True, buttons=["B"])
        assert exc_hold.value.status == 403
        assert exc_hold.value.code == "mode_readonly"

        with pytest.raises(ControlApiError) as exc_traj:
            client.input_trajectory(
                [{"left_stick": "UP", "duration_ms": 100}], allow_input=True
            )
        assert exc_traj.value.status == 403
        assert exc_traj.value.code == "mode_readonly"

        with pytest.raises(ControlApiError) as exc_neu:
            client.input_neutral()
        assert exc_neu.value.status == 403
        assert exc_neu.value.code == "mode_readonly"
    finally:
        server.stop()


def test_control_server_readwrite_run_and_control(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=None)
    writer = _FakeWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="rw_prof",
        write_provider=writer,
    )
    rec = server.start()
    try:
        assert rec.mode == "readwrite"
        client = ControlClient.from_record(rec)
        assert client.health()["mode"] == "readwrite"

        # allow_input=False はサーバ側のプロトコル検証で 400 拒否
        with pytest.raises(ControlApiError) as exc_unallowed:
            client.run_command("A連打", max_seconds=10, allow_input=False)
        assert exc_unallowed.value.status == 400
        assert exc_unallowed.value.code == "input_not_allowed"

        # input_required と details の伝播
        writer.require_input = True
        with pytest.raises(ControlApiError) as exc_missing:
            client.run_command("A連打", max_seconds=10, allow_input=True)
        assert exc_missing.value.status == 400
        assert exc_missing.value.code == "input_required"
        assert exc_missing.value.details == {
            "missing": [{"key": "count", "kind": "int"}]
        }

        # answers 指定で開始成功
        started = client.run_command(
            "A連打", max_seconds=15.0, allow_input=True, answers={"count": 3}
        )
        assert started["status"] == "started"
        assert started["inputs"] == {"count": 3}
        assert len(writer.runs) == 1

        # busy 時は 409
        writer.busy = True
        with pytest.raises(ControlApiError) as exc_busy:
            client.run_command("A連打", max_seconds=10, allow_input=True)
        assert exc_busy.value.status == 409
        assert exc_busy.value.code == "busy"

        # control エンドポイント（stop / pause / resume / reload）
        for act in ("pause", "resume", "stop", "reload"):
            res = client.control_command(act)
            assert res["action"] == act
        assert writer.actions == ["pause", "resume", "stop", "reload"]
    finally:
        server.stop()


def test_control_server_realtime_input_return_frame_and_keepalive(
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "app"
    frame = _make_sample_frame_and_template(app_dir)
    provider = _FakeProvider(app_dir, frame=frame)
    writer = _FakeWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="rt_prof",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        with ControlClient.from_record(rec) as client:
            # 1) input/actions + return_frame=True で 1 往復に画像を同時返却
            res_a = client.input_actions(
                [{"buttons": ["A"], "duration_ms": 20, "wait_ms": 10}],
                allow_input=True,
                return_frame={"format": "png", "max_width": 80},
            )
            assert res_a["steps_executed"] == 1
            assert isinstance(res_a["frame"], dict)
            assert res_a["frame"]["width"] == 80
            assert res_a["frame"]["mime_type"] == "image/png"
            decoded = base64.b64decode(res_a["frame"]["data_base64"])
            assert decoded.startswith(b"\x89PNG")

            # Keep-Alive 接続（同じ HTTPConnection）が維持されていること
            conn1 = client._conn
            assert conn1 is not None

            # 2) HOME ボタンは allow_system_buttons 無しで 403 forbidden_button
            with pytest.raises(ControlApiError) as exc_sys:
                client.input_actions([{"buttons": ["HOME"]}], allow_input=True)
            assert exc_sys.value.status == 403
            assert exc_sys.value.code == "forbidden_button"

            # 3) input/posture + return_frame=True
            res_p = client.input_posture(
                ttl_ms=300,
                allow_input=True,
                buttons=["B"],
                left_stick="UP",
                return_frame=True,
            )
            assert res_p["status"] == "active"
            assert res_p["ttl_ms"] == 300
            assert res_p["posture"]["ly"] == 255
            assert res_p["frame"]["mime_type"] == "image/jpeg"

            # 4) input/neutral
            res_n = client.input_neutral(clear_all=False, return_frame=True)
            assert res_n["status"] == "neutral"
            assert res_n["scope"] == "ai_control"
            assert res_n["frame"]["mime_type"] == "image/jpeg"

            # 複数リクエスト後も同じ Keep-Alive ソケットが再利用されている
            assert client._conn is conn1
    finally:
        server.stop()


class _FrameChangingWriter(_FakeWriteProvider):
    """input_actions のたびに provider.frame を指定フレームへ切り替える疑似 writer。"""

    def __init__(
        self, provider: _FakeProvider, frames_after_call: list[np.ndarray]
    ) -> None:
        super().__init__()
        self._provider = provider
        self._frames_after_call = frames_after_call
        self.calls = 0

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        result = super().input_actions(request)
        if self.calls < len(self._frames_after_call):
            self._provider.frame = self._frames_after_call[self.calls]
        self.calls += 1
        return result


def _block_frame() -> np.ndarray:
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    frame[40:80, 60:100] = (255, 255, 255)
    return frame


def test_expect_change_retries_until_frame_changes(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    black = np.zeros((120, 160, 3), dtype=np.uint8)
    provider = _FakeProvider(app_dir, frame=black.copy())
    # 1回目は画面が変わらず、リトライで変わる
    writer = _FrameChangingWriter(provider, [black.copy(), _block_frame()])
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="expect_prof",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        res = client.input_actions(
            [
                {
                    "press": "A",
                    "duration_ms": 10,
                    "expect_change": True,
                    "expect_retries": 2,
                    "verify_settle_ms": 10,
                }
            ],
            allow_input=True,
        )
        assert writer.calls == 2
        assert res["steps"] == [
            {"index": 0, "expect_change": True, "attempts": 2, "changed": True}
        ]
    finally:
        server.stop()


class _LaggyProvider(_FakeProvider):
    """pending フレームへの切替が stale_reads 回だけ遅れる疑似 provider。"""

    def __init__(self, app_dir: Path, frame: np.ndarray) -> None:
        super().__init__(app_dir, frame=frame)
        self.pending_frame: np.ndarray | None = None
        self.stale_reads = 0

    def get_latest_frame(self) -> tuple[Any | None, float]:
        if self.pending_frame is not None:
            if self.stale_reads > 0:
                self.stale_reads -= 1
                return self.frame, 1700000000.25
            self.frame = self.pending_frame
            self.pending_frame = None
        return self.frame, 1700000000.25


class _PendingWriter(_FakeWriteProvider):
    """初回呼び出しで provider へ遅れて反映されるフレームを仕掛ける writer。"""

    def __init__(self, provider: _LaggyProvider, pending: np.ndarray) -> None:
        super().__init__()
        self._provider = provider
        self._pending = pending
        self.calls = 0

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        result = super().input_actions(request)
        self.calls += 1
        if self.calls == 1:
            self._provider.pending_frame = self._pending
            self._provider.stale_reads = 1
        return result


def test_expect_change_recheck_avoids_double_send_on_capture_lag(
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "app"
    black = np.zeros((120, 160, 3), dtype=np.uint8)
    provider = _LaggyProvider(app_dir, black.copy())
    writer = _PendingWriter(provider, _block_frame())
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="expect_lag",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        res = client.input_actions(
            [
                {
                    "press": "A",
                    "duration_ms": 10,
                    "expect_change": True,
                    "expect_retries": 2,
                    "verify_settle_ms": 10,
                }
            ],
            allow_input=True,
        )
        # 1回目の判定では遅延フレームで無変化に見えるが、再確認で変化が見つかり再送しない
        assert writer.calls == 1
        assert res["steps"] == [
            {"index": 0, "expect_change": True, "attempts": 1, "changed": True}
        ]
    finally:
        server.stop()


def test_expect_change_reports_unchanged_after_retries(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    black = np.zeros((120, 160, 3), dtype=np.uint8)
    provider = _FakeProvider(app_dir, frame=black.copy())
    writer = _FrameChangingWriter(provider, [black.copy(), black.copy()])
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="expect_ng",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        res = client.input_actions(
            [
                {
                    "press": "A",
                    "duration_ms": 10,
                    "expect_change": True,
                    "expect_retries": 1,
                    "verify_settle_ms": 10,
                },
                {"press": "B", "duration_ms": 10},
            ],
            allow_input=True,
        )
        # expect ステップは 1+1 回、通常ステップは 1 回
        assert writer.calls == 3
        assert res["steps"][0]["attempts"] == 2
        assert res["steps"][0]["changed"] is False
        assert res["steps"][1]["expect_change"] is False
        assert res["steps"][1]["changed"] is None
    finally:
        server.stop()


def test_estimate_input_actions_timeout_s() -> None:
    # 通常ステップは実行時間＋余裕5秒
    assert estimate_input_actions_timeout_s([{"duration_ms": 80}]) == pytest.approx(
        5.08
    )
    # 検証ステップは（押下＋待機＋検証待機）×試行回数＋バックオフ＋再確認250msを worst-case で見積もる
    assert estimate_input_actions_timeout_s(
        [
            {
                "duration_ms": 80,
                "wait_ms": 120,
                "expect_change": True,
                "expect_retries": 1,
                "verify_settle_ms": 350,
            }
        ]
    ) == pytest.approx(6.55)
    # settle_ms も加算される
    assert estimate_input_actions_timeout_s(
        [{"duration_ms": 100}], settle_ms=300, return_frame_settle_ms=200
    ) == pytest.approx(5.6)
    # 入力なし待機ステップの duration_ms 既定は 0
    assert estimate_input_actions_timeout_s([{"wait_ms": 100}]) == pytest.approx(5.1)


class _SlowWriter(_FakeWriteProvider):
    """input_actions の応答が遅い（長押し相当）writer。"""

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
        time.sleep(0.8)
        return super().input_actions(request)


def test_input_actions_waits_beyond_short_client_timeout(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=None)
    writer = _SlowWriter()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="slow_prof",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        # クライアント既定タイムアウト0.2秒でも、見積り＋明示timeout_sで応答を待てる
        client = ControlClient.from_record(rec, timeout=0.2)
        res = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            timeout_s=10,
        )
        assert res["steps_executed"] == 1
    finally:
        server.stop()


def test_return_frame_diff_crop(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    black = np.zeros((120, 160, 3), dtype=np.uint8)
    provider = _FakeProvider(app_dir, frame=black.copy())
    writer = _FrameChangingWriter(provider, [_block_frame(), _block_frame()])
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="diff_prof",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        res = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame={"diff_crop": True, "max_width": 640},
        )
        frame_meta = res["frame"]
        assert frame_meta["diff_crop"] is True
        assert frame_meta["diff_bbox"] == [36, 16, 124, 104]
        assert frame_meta["width"] == 88
        assert frame_meta["height"] == 88
        assert frame_meta["diff_ratio"] == pytest.approx(1600 / 19200)

        # 変化なしの場合は全体フレームへフォールバックする
        res2 = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame={"diff_crop": True, "max_width": 640},
        )
        assert res2["frame"]["diff_crop"] is False
        assert res2["frame"]["diff_bbox"] is None
        assert res2["frame"]["width"] == 160
    finally:
        server.stop()


def test_frame_source_meta_blank_and_camera_opened(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    black = np.zeros((120, 160, 3), dtype=np.uint8)
    provider = _FakeProvider(app_dir, frame=black.copy())
    writer = _FakeWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="srcmeta_prof",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        _raw, hdrs = client.frame(fmt="jpeg", max_width=80)
        assert hdrs.get("x-camera-opened") == "true"
        assert hdrs.get("x-frame-blank") == "true"

        res = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame=True,
        )
        assert res["frame"]["camera_opened"] is True
        assert res["frame"]["blank"] is True

        # 非黒フレームでは blank=False
        provider.frame = _block_frame()
        res2 = client.input_neutral(return_frame=True)
        assert res2["frame"]["blank"] is False
        assert res2["frame"]["camera_opened"] is True
    finally:
        server.stop()


def test_control_server_delegates_to_supports_step_verify_writer(
    tmp_path: Path,
) -> None:
    class _NativeVerifyWriter(_FakeWriteProvider):
        supports_step_verify = True

        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
            self.calls += 1
            return {
                "status": "ok",
                "source": "ai_control",
                "steps_executed": len(request.steps),
                "elapsed_ms": 5.0,
                "posture": {},
                "steps": [
                    {
                        "index": i,
                        "expect_change": s.expect_change,
                        "attempts": 1,
                        "changed": True if s.expect_change else None,
                    }
                    for i, s in enumerate(request.steps)
                ],
            }

    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=np.zeros((120, 160, 3), dtype=np.uint8))
    writer = _NativeVerifyWriter()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="native_verify",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        res = client.input_actions(
            [
                {"press": "A", "expect_change": True, "verify_settle_ms": 10},
                {"press": "B", "duration_ms": 10},
            ],
            allow_input=True,
        )
        # サーバ側でステップ分割せず、アダプタへ 1 回で委譲される
        assert writer.calls == 1
        assert res["steps"][0]["changed"] is True
    finally:
        server.stop()


def test_return_frame_diff_crop_copies_baseline_against_inplace_update(
    tmp_path: Path,
) -> None:
    class _InPlaceWriter(_FakeWriteProvider):
        def __init__(self, provider: _FakeProvider) -> None:
            super().__init__()
            self._provider = provider

        def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
            # 共有メモリ上のインプレース更新を模擬（コピーしていなければ差分 0 になる）
            assert self._provider.frame is not None
            self._provider.frame[40:80, 60:100] = (255, 255, 255)
            return super().input_actions(request)

    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=np.zeros((120, 160, 3), dtype=np.uint8))
    writer = _InPlaceWriter(provider)
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="diff_copy",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        res = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame={"diff_crop": True, "max_width": 640},
        )
        assert res["frame"]["diff_crop"] is True
        assert res["frame"]["diff_bbox"] == [36, 16, 124, 104]
    finally:
        server.stop()


def test_control_server_hold_trajectory_and_timeout_estimates(tmp_path: Path) -> None:
    assert estimate_input_hold_timeout_s(
        12000, return_frame_settle_ms=200
    ) == pytest.approx(17.2)
    assert estimate_input_trajectory_timeout_s(
        [{"duration_ms": 400}, {"duration_ms": 600}], return_frame_settle_ms=100
    ) == pytest.approx(6.1)

    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=_block_frame())
    writer = _FakeWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="hold_traj",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        with ControlClient.from_record(rec) as client:
            res_h = client.input_hold(
                duration_ms=1200,
                allow_input=True,
                buttons=["B"],
                left_stick="UP",
                return_frame=True,
            )
            assert res_h["status"] == "ok"
            assert res_h["duration_ms"] == 1200
            assert res_h["frame"]["mime_type"] == "image/jpeg"
            assert len(writer.hold_reqs) == 1
            assert writer.hold_reqs[0].left_stick == (128, 255)

            res_t = client.input_trajectory(
                [
                    {"left_stick": "UP", "duration_ms": 100},
                    {"left_stick": "RIGHT", "duration_ms": 100},
                    {"left_stick": "DOWN", "duration_ms": 100},
                ],
                allow_input=True,
                interpolate=True,
                interval_ms=16,
                return_frame=True,
            )
            assert res_t["status"] == "ok"
            assert res_t["waypoints_completed"] == 3
            assert res_t["frame"]["mime_type"] == "image/jpeg"
            assert len(writer.trajectory_reqs) == 1
            assert writer.trajectory_reqs[0].interpolate is True
            assert writer.trajectory_reqs[0].interval_ms == 16

            # HOME ボタンは allow_system_buttons 無しで 403 forbidden_button
            with pytest.raises(ControlApiError) as exc_sys:
                client.input_hold(duration_ms=300, allow_input=True, buttons=["HOME"])
            assert exc_sys.value.status == 403
            assert exc_sys.value.code == "forbidden_button"
    finally:
        server.stop()


def test_diff_crop_multi_region_tile_primary_and_ae_compensation(
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "app"
    base = np.full((360, 640, 3), (40, 40, 40), dtype=np.uint8)
    # 画面左上（入力欄相当）と右下（キーボードフォーカス相当）の遠い 2 領域が同時に変化
    two_spots = base.copy()
    two_spots[20:50, 30:110] = (230, 230, 230)
    two_spots[290:320, 520:570] = (230, 230, 230)

    # AE による全体輝度変動（+18）＋局所変化 1 箇所
    ae_plus_spot = np.clip(base.astype(np.int16) + 18, 0, 255).astype(np.uint8)
    ae_plus_spot[150:190, 280:340] = (240, 240, 240)

    # 純粋な AE 全体輝度変動（+15 のみ、局所変化なし）
    ae_only = np.clip(base.astype(np.int16) + 15, 0, 255).astype(np.uint8)

    provider = _FakeProvider(app_dir, frame=base.copy())
    writer = _FrameChangingWriter(
        provider, [two_spots, two_spots, ae_plus_spot, ae_only]
    )
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="diff_adv",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        client = ControlClient.from_record(rec)
        # 1) 遠い 2 領域 -> auto が tile 合成を選び、面積が 40% 以下に収まる
        res_tile = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame={"diff_crop": True, "diff_mode": "auto", "max_width": 640},
        )
        fm_tile = res_tile["frame"]
        assert fm_tile["diff_crop"] is True
        assert fm_tile["diff_mode"] == "tile"
        assert fm_tile["diff_area_ratio"] < 0.40
        assert len(fm_tile["diff_regions"]) == 2
        assert len(fm_tile["diff_tiles"]) == 2

        # 2) primary モード -> 最大クラスタ 1 領域のみ切り出し
        provider.frame = base.copy()
        res_pri = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame={"diff_crop": True, "diff_mode": "primary", "max_width": 640},
        )
        fm_pri = res_pri["frame"]
        assert fm_pri["diff_crop"] is True
        assert fm_pri["diff_mode"] == "primary"
        assert len(fm_pri["diff_regions"]) == 1
        assert fm_pri["diff_area_ratio"] < 0.15

        # 3) AE 輝度シフト(+18) + 局所変化 -> AE シフト相殺して局所領域だけ切り出す
        provider.frame = base.copy()
        res_ae = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame={"diff_crop": True, "max_width": 640},
        )
        fm_ae = res_ae["frame"]
        assert fm_ae["diff_crop"] is True
        assert fm_ae["diff_ae_shift"] == pytest.approx(18.0)
        assert fm_ae["diff_area_ratio"] < 0.15

        # 4) 純粋な AE シフト(+15) のみ -> 誤検出せず全体フォールバック
        provider.frame = base.copy()
        res_ae_only = client.input_actions(
            [{"press": "A", "duration_ms": 10}],
            allow_input=True,
            return_frame={"diff_crop": True, "max_width": 640},
        )
        fm_ae_only = res_ae_only["frame"]
        assert fm_ae_only["diff_crop"] is False
        assert fm_ae_only["width"] == 640
    finally:
        server.stop()


def test_get_frame_diff_crop_and_reset(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    base = np.zeros((180, 320, 3), dtype=np.uint8)
    provider = _FakeProvider(app_dir, frame=base.copy())
    server = ControlServer(provider, base_dir=app_dir, profile="get_diff")
    rec = server.start()
    try:
        with ControlClient.from_record(rec) as client:
            # 1回目: 初回ベースライン取得（全体返却）
            _raw1, hdr1 = client.frame(max_width=640, diff_crop=True)
            assert hdr1.get("x-diff-crop") == "false"
            assert hdr1.get("x-diff-mode") == "baseline"
            assert int(hdr1["x-frame-width"]) == 320

            # 2回目: 局所変化あり -> 差分領域のみ返却
            changed = base.copy()
            changed[50:80, 100:140] = (255, 255, 255)
            provider.frame = changed
            _raw2, hdr2 = client.frame(max_width=640, diff_crop=True)
            assert hdr2.get("x-diff-crop") == "true"
            assert int(hdr2["x-frame-width"]) < 320
            assert hdr2.get("x-diff-bbox") is not None

            # 3回目: diff_reset=True -> 全体ベースラインを再取得
            _raw3, hdr3 = client.frame(max_width=640, diff_crop=True, diff_reset=True)
            assert hdr3.get("x-diff-crop") == "false"
            assert hdr3.get("x-diff-mode") == "baseline"
            assert int(hdr3["x-frame-width"]) == 320
    finally:
        server.stop()


def test_timeout_s_short_override_and_may_have_executed(tmp_path: Path) -> None:
    class _SlowAllWriter(_FakeWriteProvider):
        def input_actions(self, request: InputActionsRequest) -> dict[str, Any]:
            time.sleep(0.45)
            return super().input_actions(request)

        def set_input_posture(self, request: InputPostureRequest) -> dict[str, Any]:
            time.sleep(0.45)
            return super().set_input_posture(request)

        def control_command(self, action: str) -> dict[str, Any]:
            time.sleep(0.45)
            return super().control_command(action)

    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=None)
    writer = _SlowAllWriter()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="to_short",
        write_provider=writer,
        allow_direct_input=True,
    )
    rec = server.start()
    try:
        with ControlClient.from_record(rec, timeout=5.0) as client:
            # 短縮 timeout_s はそのまま尊重され、POST タイムアウト時は may_have_executed=True を返す
            with pytest.raises(ControlApiError) as exc_a:
                client.input_actions(
                    [{"press": "A", "duration_ms": 10}],
                    allow_input=True,
                    timeout_s=0.08,
                )
            assert exc_a.value.code == "timeout"
            assert exc_a.value.details is not None
            assert exc_a.value.details["may_have_executed"] is True

            with pytest.raises(ControlApiError) as exc_p:
                client.input_posture(
                    ttl_ms=300, allow_input=True, buttons=["A"], timeout_s=0.08
                )
            assert exc_p.value.code == "timeout"
            assert exc_p.value.details is not None
            assert exc_p.value.details["may_have_executed"] is True

            with pytest.raises(ControlApiError) as exc_c:
                client.control_command("reload", timeout_s=0.08)
            assert exc_c.value.code == "timeout"
            assert exc_c.value.details is not None
            assert exc_c.value.details["may_have_executed"] is True

            # timeout_s 省略時は自動見積り（5s+）により正常完了する
            ok_res = client.input_actions(
                [{"press": "A", "duration_ms": 10}], allow_input=True
            )
            assert ok_res["steps_executed"] == 1
    finally:
        server.stop()


def test_level1_blocks_direct_input_but_allows_neutral(tmp_path: Path) -> None:
    app_dir = tmp_path / "app"
    provider = _FakeProvider(app_dir, frame=None)
    writer = _FakeWriteProvider()
    server = ControlServer(
        provider,
        base_dir=app_dir,
        profile="lvl1_prof",
        write_provider=writer,
        allow_direct_input=False,
    )
    rec = server.start()
    try:
        assert rec.mode == "readwrite"
        with ControlClient.from_record(rec) as client:
            with pytest.raises(ControlApiError) as exc_di:
                client.input_actions([{"press": "A"}], allow_input=True)
            assert exc_di.value.status == 403
            assert exc_di.value.code == "mode_direct_input_disabled"
            assert "--control-api-direct-input" in str(exc_di.value)

            # 安全解除の neutral は Level 1 でも許可
            neu = client.input_neutral()
            assert neu["status"] == "neutral"
    finally:
        server.stop()
