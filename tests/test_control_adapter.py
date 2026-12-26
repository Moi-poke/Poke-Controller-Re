"""AppControlAdapter の UiInbox 委譲・コマンド解決・POKECON_INPUTS・期限停止・制御操作を検証する。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pokecon.app.control_adapter import AppControlAdapter
from pokecon.domain.Keys import Button, Hat
from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.domain.control_protocol import (
    AI_CONTROL_SOURCE,
    STICK_CENTER,
    ControlLogRing,
    ControlOperationError,
    InputActionStep,
    InputActionsRequest,
    InputHoldRequest,
    InputNeutralRequest,
    InputPostureRequest,
    InputTrajectoryRequest,
    RunCommandRequest,
    TrajectoryWaypoint,
)
from pokecon.domain.serial.sender import Sender
from pokecon.domain.transport.base import Transport
from pokecon.domain.ui_inbox import UiInbox


class _CmdBasic:
    NAME = "A連打"
    TAGS = ["basic"]


class _CmdWithInputs:
    NAME = "回数指定"
    TAGS = ["auto"]
    POKECON_INPUTS = [
        {"key": "count", "kind": "int", "title": "回数", "min": 1, "max": 99},
        {
            "key": "dry",
            "kind": "bool",
            "title": "試し",
            "default": False,
        },
    ]


class _CmdDupMcu:
    NAME = "A連打"


class _FakeRunner:
    def __init__(self) -> None:
        self.state = "idle"
        self.running_command: Any = None
        self._busy = False

    def is_busy(self) -> bool:
        return self._busy or self.state != "idle"


class _FakePanel:
    def __init__(self, app: _FakeApp) -> None:
        self._app = app
        self.py_classes: list[type] = [_CmdBasic, _CmdWithInputs]
        self.mcu_classes: list[type] = []
        self.started_calls: list[tuple[type, dict[str, Any]]] = []
        self.stop_event = threading.Event()
        self.stop_calls = 0
        self.esc_stop_calls = 0
        self.reload_calls = 0
        self.start_error: str | None = None

    def start_external_command(
        self, cmd_class: type, input_values: dict[str, Any] | None = None
    ) -> str | None:
        if self.start_error is not None:
            return self.start_error
        inst = cmd_class()
        self.started_calls.append((cmd_class, dict(input_values or {})))
        self._app.runner.running_command = inst
        self._app.runner.state = "running"
        self._app._running_command = str(getattr(cmd_class, "NAME", cmd_class.__name__))
        return None

    def stopPlay(self) -> None:
        self.stop_calls += 1
        self._app.runner.state = "idle"
        self._app.runner.running_command = None
        self._app._running_command = ""
        self.stop_event.set()

    def StopCommandWithEsc(self) -> None:
        self.esc_stop_calls += 1
        self._app.runner.state = "idle"
        self._app.runner.running_command = None
        self._app._running_command = ""

    def set_running_paused(self, paused: bool) -> None:
        self._app._paused = bool(paused)

    def reloadCommands(self) -> None:
        self.reload_calls += 1


class _FakeApp:
    def __init__(self, *, with_inbox: bool = False) -> None:
        self.app_name = "Poke-Controller Re:"
        self.app_version = "0.1.0"
        self.profile = "switch1"
        self._running_command = ""
        self._paused = False
        self.runner = _FakeRunner()
        self.command_panel = _FakePanel(self)
        self.serial: Any = None
        self.camera = None
        self.controller = None
        self.inbox: UiInbox | None = UiInbox() if with_inbox else None


def test_adapter_list_commands_and_state_snapshot(tmp_path: Path) -> None:
    app = _FakeApp()
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))

    cmds = adapter.list_commands()
    by_name = {c["name"]: c for c in cmds}
    assert set(by_name) == {"A連打", "回数指定"}
    inp = {f["key"]: f for f in by_name["回数指定"]["inputs"]}
    assert inp["count"]["required"] is True
    assert inp["dry"]["required"] is False
    assert inp["dry"]["default"] is False

    state = adapter.get_state()
    assert state["profile"] == "switch1"
    assert state["execution"]["runner_state"] == "idle"
    assert state["execution"]["busy"] is False


def test_adapter_run_command_resolution_inputs_and_busy(tmp_path: Path) -> None:
    app = _FakeApp()
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        # 未知のコマンド -> 404
        with pytest.raises(ControlOperationError) as exc_nf:
            adapter.run_command(RunCommandRequest(target="存在しない", max_seconds=5.0))
        assert exc_nf.value.status == 404
        assert exc_nf.value.code == "command_not_found"

        # 必須 POKECON_INPUTS 不足 -> 400 input_required
        with pytest.raises(ControlOperationError) as exc_req:
            adapter.run_command(RunCommandRequest(target="回数指定", max_seconds=5.0))
        assert exc_req.value.status == 400
        assert exc_req.value.code == "input_required"
        assert exc_req.value.details is not None
        missing_keys = {m["key"] for m in exc_req.value.details["missing"]}
        assert missing_keys == {"count", "dry"}

        # input_policy="default" なら既定値のある dry は自動補完され、count 指定のみで開始できる
        started = adapter.run_command(
            RunCommandRequest(
                target="_CmdWithInputs",
                max_seconds=30.0,
                answers={"count": 7},
                input_policy="default",
            )
        )
        assert started["status"] == "started"
        assert started["name"] == "回数指定"
        assert started["inputs"] == {"count": 7, "dry": False}

        # 実行中の重ね起動 -> 409 busy
        with pytest.raises(ControlOperationError) as exc_busy:
            adapter.run_command(RunCommandRequest(target="A連打", max_seconds=5.0))
        assert exc_busy.value.status == 409
        assert exc_busy.value.code == "busy"
    finally:
        adapter.cancel_timers()


def test_adapter_ambiguous_name_returns_409(tmp_path: Path) -> None:
    app = _FakeApp()
    app.command_panel.mcu_classes = [_CmdDupMcu]
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        with pytest.raises(ControlOperationError) as exc_amb:
            adapter.run_command(RunCommandRequest(target="A連打", max_seconds=5.0))
        assert exc_amb.value.status == 409
        assert exc_amb.value.code == "ambiguous_command"
        assert exc_amb.value.details is not None
        assert len(exc_amb.value.details["matches"]) == 2

        # class_name 指定なら一意に解決できる
        res = adapter.run_command(
            RunCommandRequest(target="_CmdDupMcu", max_seconds=5.0)
        )
        assert res["kind"] == "mcu"
    finally:
        adapter.cancel_timers()


def test_adapter_deadline_timer_stops_only_launched_command(tmp_path: Path) -> None:
    app = _FakeApp()
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        # 1) 期限到来で該当コマンドを自動停止する
        adapter.run_command(RunCommandRequest(target="A連打", max_seconds=0.05))
        assert app.command_panel.stop_event.wait(timeout=2.0) is True
        assert app.command_panel.stop_calls == 1
        assert app.runner.state == "idle"

        # 2) 期限前に別コマンドへ差し替わっていたら停止しない
        app.command_panel.stop_event.clear()
        adapter.run_command(RunCommandRequest(target="A連打", max_seconds=0.08))
        app.runner.running_command = object()
        time.sleep(0.15)
        assert app.command_panel.stop_calls == 1
    finally:
        adapter.cancel_timers()


def test_adapter_control_actions_pause_resume_stop_reload(tmp_path: Path) -> None:
    app = _FakeApp()
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        # 停止中の pause -> 409 not_running
        with pytest.raises(ControlOperationError) as exc_nr:
            adapter.control_command("pause")
        assert exc_nr.value.status == 409
        assert exc_nr.value.code == "not_running"

        # 待機中の reload -> 成功
        reloaded = adapter.control_command("reload")
        assert reloaded["action"] == "reload"
        assert reloaded["python_count"] == 2
        assert app.command_panel.reload_calls == 1

        # 開始後は pause / resume が通り、reload は 409 busy、stop で停止
        adapter.run_command(RunCommandRequest(target="A連打", max_seconds=30.0))
        assert adapter.control_command("pause")["paused"] is True
        assert adapter.control_command("resume")["paused"] is False

        with pytest.raises(ControlOperationError) as exc_busy:
            adapter.control_command("reload")
        assert exc_busy.value.status == 409
        assert exc_busy.value.code == "busy"

        stopped = adapter.control_command("stop")
        assert stopped["was_running"] is True
        assert stopped["runner_state"] == "idle"
        assert app.command_panel.esc_stop_calls == 1
    finally:
        adapter.cancel_timers()


def test_adapter_gui_inbox_dispatch_close_and_timeout(tmp_path: Path) -> None:
    # Given: GUI スレッド上で作成した adapter と inbox
    app = _FakeApp(with_inbox=True)
    assert app.inbox is not None
    adapter = AppControlAdapter(
        app, base_dir=tmp_path, log_ring=ControlLogRing(20), gui_timeout=1.0
    )

    def _call_in_worker(target: AppControlAdapter, *, pump: bool) -> dict[str, Any]:
        # 同一スレッドの高速経路を避け、別スレッドからの inbox 委譲を検証する。
        result: list[dict[str, Any]] = []
        error: list[BaseException] = []
        done = threading.Event()

        def _worker() -> None:
            try:
                result.append(target.control_command("reload"))
            except BaseException as exc:
                error.append(exc)
            finally:
                done.set()

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        if pump:
            while not done.is_set():
                assert app.inbox is not None
                app.inbox.drain()
                time.sleep(0.01)
        thread.join(timeout=1.0)
        assert not thread.is_alive()
        if error:
            raise error[0]
        return result[0]

    # 1) 別スレッドから呼び出し、GUI 側スレッドの inbox.drain() で完了する
    res = _call_in_worker(adapter, pump=True)
    assert res["action"] == "reload"
    assert app.command_panel.reload_calls == 1

    # 2) drain が回っていない場合は 504 gui_timeout
    slow_adapter = AppControlAdapter(
        app, base_dir=tmp_path, log_ring=ControlLogRing(20), gui_timeout=0.05
    )
    with pytest.raises(ControlOperationError) as exc_to:
        _call_in_worker(slow_adapter, pump=False)
    assert exc_to.value.status == 504
    assert exc_to.value.code == "gui_timeout"

    # 3) inbox.close() 後は 503 app_closing
    app.inbox.close()
    with pytest.raises(ControlOperationError) as exc_close:
        _call_in_worker(adapter, pump=False)
    assert exc_close.value.status == 503
    assert exc_close.value.code == "app_closing"


class _FakeTransport(Transport):
    name = "fake_legacy"

    def __init__(self, *, opened: bool = True) -> None:
        self._opened = opened
        self.rows: list[str] = []

    def open(self, port: str | int, baud: int = 9600) -> bool:
        self._opened = True
        return True

    def close(self) -> None:
        self._opened = False

    def is_open(self) -> bool:
        return self._opened

    def send_row(self, row: str, measure_perf: bool = True) -> None:
        self.rows.append(row)

    def flush_pending(self) -> None:
        pass


class _FakeSerial:
    def __init__(self, sender: Sender, *, opened: bool = True) -> None:
        self.sender = sender
        self._opened = opened

    def is_open(self) -> bool:
        return self._opened

    def connection_snapshot(self) -> ConnectionSnapshot:
        return ConnectionSnapshot(
            phase="ready" if self._opened else "disconnected",
            transport_name="fake_legacy",
            port_name="COM9",
            opened=self._opened,
            player_info=b"\x01\x02",
        )


def test_adapter_realtime_input_with_real_sender_and_deadman(tmp_path: Path) -> None:
    transport = _FakeTransport(opened=True)
    sender = Sender(False, if_print=False, transport=transport)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))

    try:
        # connection_snapshot() が get_state に正しく反映されること
        st = adapter.get_state()
        assert st["connection"]["phase"] == "ready"
        assert st["connection"]["opened"] is True
        assert st["connection"]["port"] == "COM9"
        assert st["connection"]["bcon_player_led"] == "0102"

        # 1) input_actions: 押下 → 解放まで自動完了し、Sender が中立へ戻る
        res_a = adapter.input_actions(
            InputActionsRequest(
                steps=(
                    InputActionStep(
                        buttons=(Button.A,),
                        hat=Hat.TOP,
                        left_stick=(128, 255),
                        duration_ms=20,
                        wait_ms=0,
                    ),
                )
            )
        )
        assert res_a["status"] == "ok"
        assert res_a["source"] == AI_CONTROL_SOURCE
        assert res_a["steps_executed"] == 1
        assert len(transport.rows) >= 2
        snap_after = sender.snapshot()
        assert snap_after["btn"] == 0
        assert snap_after["hat"] == int(Hat.CENTER)
        assert snap_after["lx"] == STICK_CENTER
        assert snap_after["ly"] == STICK_CENTER

        # 2) set_input_posture: 姿勢保持 + ttl_ms デッドマン満了で自動解放
        res_p = adapter.set_input_posture(
            InputPostureRequest(
                buttons=(Button.B, Button.ZL),
                hat=Hat.RIGHT,
                left_stick=(255, 128),
                right_stick=(STICK_CENTER, STICK_CENTER),
                ttl_ms=80,
            )
        )
        assert res_p["status"] == "active"
        assert res_p["deadman_armed"] is True
        assert sender.snapshot()["btn"] == int(Button.B | Button.ZL)
        assert sender.snapshot()["hat"] == int(Hat.RIGHT)
        assert sender.snapshot()["lx"] == 255
        assert AI_CONTROL_SOURCE in sender.getOwners()["btn"]

        # デッドマン満了待ち
        deadline = time.monotonic() + 1.5
        while sender.snapshot()["btn"] != 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert sender.snapshot()["btn"] == 0
        assert sender.snapshot()["hat"] == int(Hat.CENTER)
        assert sender.snapshot()["lx"] == STICK_CENTER

        # 3) input_neutral で保持中の posture を即時解放（他所有者は残す）
        sender.pressButtons([Button.Y], source="keyboard")
        adapter.set_input_posture(
            InputPostureRequest(
                buttons=(Button.A,),
                hat=None,
                left_stick=(STICK_CENTER, STICK_CENTER),
                right_stick=(STICK_CENTER, STICK_CENTER),
                ttl_ms=2000,
            )
        )
        assert sender.snapshot()["btn"] == int(Button.Y | Button.A)
        neu = adapter.input_neutral(InputNeutralRequest(clear_all=False))
        assert neu["deadman_cancelled"] is True
        assert sender.snapshot()["btn"] == int(Button.Y)

        # clear_all=True で全所有者解放
        adapter.input_neutral(InputNeutralRequest(clear_all=True))
        assert sender.snapshot()["btn"] == 0
    finally:
        adapter.cancel_timers()


def test_adapter_realtime_input_guards_disconnected_busy_and_arbitration(
    tmp_path: Path,
) -> None:
    transport = _FakeTransport(opened=False)
    sender = Sender(False, if_print=False, transport=transport)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=False)
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))

    try:
        # 未接続時は 409 not_connected
        with pytest.raises(ControlOperationError) as exc_nc:
            adapter.input_actions(
                InputActionsRequest(steps=(InputActionStep(buttons=(Button.A,)),))
            )
        assert exc_nc.value.status == 409
        assert exc_nc.value.code == "not_connected"

        # 接続状態へ変更し、runner 実行中は 409 busy
        transport._opened = True
        app.serial._opened = True
        app.runner.state = "running"
        with pytest.raises(ControlOperationError) as exc_busy:
            adapter.set_input_posture(
                InputPostureRequest(
                    buttons=(Button.A,),
                    hat=None,
                    left_stick=(STICK_CENTER, STICK_CENTER),
                    right_stick=(STICK_CENTER, STICK_CENTER),
                    ttl_ms=200,
                )
            )
        assert exc_busy.value.status == 409
        assert exc_busy.value.code == "busy"

        # 人の操作優先（arbitration mode="human"）で人が触った直後は 409 arbitration_rejected
        app.runner.state = "idle"
        sender.setArbitration(mode="human", cooldown=5.0)
        sender.pressButtons([Button.X], source="keyboard")
        with pytest.raises(ControlOperationError) as exc_arb:
            adapter.input_actions(
                InputActionsRequest(steps=(InputActionStep(buttons=(Button.A,)),))
            )
        assert exc_arb.value.status == 409
        assert exc_arb.value.code == "arbitration_rejected"
    finally:
        adapter.cancel_timers()


def _make_block_frame() -> np.ndarray:
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    frame[40:80, 60:100] = (255, 255, 255)
    return frame


class _StickMirrorCamera:
    """スティックが傾いている間だけ変化フレームを返し、解放すると黒（中央）に戻る疑似カメラ。"""

    def __init__(self, sender: Sender) -> None:
        self._sender = sender
        self._seq = 1
        self._black = np.zeros((120, 160, 3), dtype=np.uint8)
        self._tilted = _make_block_frame()

    def isOpened(self) -> bool:
        return True

    def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray, int]:
        # protocol の UP (y=255) は Sender/HID では ly=0（画面上向き）へ反転される
        tilted = self._sender.snapshot()["ly"] == 0
        frame = self._tilted if tilted else self._black
        self._seq += 1
        return (frame.copy() if copy else frame), self._seq

    def frame_seq(self) -> int:
        return self._seq


def test_adapter_expect_change_verifies_while_held_stick_tilt(tmp_path: Path) -> None:
    transport = _FakeTransport(opened=True)
    sender = Sender(False, if_print=False, transport=transport)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    app.camera = _StickMirrorCamera(sender)  # type: ignore[assignment]
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        # 1) 保持中だけ変化するスティック傾け -> 解放前の保持中判定で changed=True, attempts=1
        res = adapter.input_actions(
            InputActionsRequest(
                steps=(
                    InputActionStep(
                        left_stick=(STICK_CENTER, 255),
                        duration_ms=120,
                        expect_change=True,
                        expect_retries=2,
                        verify_settle_ms=10,
                    ),
                )
            )
        )
        assert res["steps"] == [
            {"index": 0, "expect_change": True, "attempts": 1, "changed": True}
        ]
        # 解放後は中央へ戻っている
        assert sender.snapshot()["ly"] == STICK_CENTER

        # 2) 画面が変化しない静止カメラ -> 再送後に changed=False, attempts=2
        class _StaticCam:
            def __init__(self) -> None:
                self._buf = np.zeros((120, 160, 3), dtype=np.uint8)
                self._seq = 10

            def isOpened(self) -> bool:
                return True

            def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray, int]:
                return (self._buf.copy() if copy else self._buf), self._seq

            def frame_seq(self) -> int:
                return self._seq

        app.camera = _StaticCam()  # type: ignore[assignment]
        res_ng = adapter.input_actions(
            InputActionsRequest(
                steps=(
                    InputActionStep(
                        buttons=(Button.A,),
                        duration_ms=10,
                        expect_change=True,
                        expect_retries=1,
                        verify_settle_ms=10,
                    ),
                )
            )
        )
        assert res_ng["steps"] == [
            {"index": 0, "expect_change": True, "attempts": 2, "changed": False}
        ]
    finally:
        adapter.cancel_timers()


class _DelayedSeqCamera:
    """入力送信から delay_s 後に新フレーム世代を公開する疑似カメラ（共有メモリ破壊防止も確認）。"""

    def __init__(self, *, delay_s: float) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._buf = np.zeros((120, 160, 3), dtype=np.uint8)
        self._seq = 1
        self._delay_s = delay_s
        self._scheduled = False
        self._timer: threading.Timer | None = None

    def isOpened(self) -> bool:
        return True

    def trigger_delayed_change(self) -> None:
        with self._lock:
            if self._scheduled:
                return
            self._scheduled = True

        def _publish() -> None:
            with self._cond:
                # 共有メモリのインプレース上書きを模擬
                self._buf[40:80, 60:100] = (255, 255, 255)
                self._seq += 1
                self._cond.notify_all()

        self._timer = threading.Timer(self._delay_s, _publish)
        self._timer.daemon = True
        self._timer.start()

    def cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()

    def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray, int]:
        with self._lock:
            return (self._buf.copy() if copy else self._buf), self._seq

    def frame_seq(self) -> int:
        with self._lock:
            return self._seq


class _DelayedSeqCameraWithWait(_DelayedSeqCamera):
    """camera_thread 相当の wait_for_frame() を持つ疑似カメラ。"""

    def wait_for_frame(self, after_seq: int, timeout: float) -> int:
        with self._cond:
            self._cond.wait_for(lambda: self._seq != after_seq, timeout=timeout)
            return self._seq


class _TriggeringTransport(_FakeTransport):
    def __init__(self, cam: _DelayedSeqCamera) -> None:
        super().__init__(opened=True)
        self._cam = cam
        self.press_rows = 0

    def send_row(self, row: str, measure_perf: bool = True) -> None:
        super().send_row(row, measure_perf=measure_perf)
        if not row.startswith("0x0003 8 80 80 80 80"):
            self.press_rows += 1
            self._cam.trigger_delayed_change()


@pytest.mark.parametrize("with_wait_fn", [True, False])
def test_adapter_expect_change_waits_for_frame_seq_on_lag(
    tmp_path: Path, with_wait_fn: bool
) -> None:
    cam: _DelayedSeqCamera = (
        _DelayedSeqCameraWithWait(delay_s=0.06)
        if with_wait_fn
        else _DelayedSeqCamera(delay_s=0.06)
    )
    transport = _TriggeringTransport(cam)
    sender = Sender(False, if_print=False, transport=transport)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    app.camera = cam  # type: ignore[assignment]
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        # verify_settle_ms=5ms と極端に短くても frame_seq 待ちにより誤再送しない
        res = adapter.input_actions(
            InputActionsRequest(
                steps=(
                    InputActionStep(
                        buttons=(Button.A,),
                        duration_ms=10,
                        expect_change=True,
                        expect_retries=2,
                        verify_settle_ms=5,
                    ),
                )
            )
        )
        assert res["steps"] == [
            {"index": 0, "expect_change": True, "attempts": 1, "changed": True}
        ]
        assert transport.press_rows == 1
    finally:
        cam.cancel()
        adapter.cancel_timers()


def test_adapter_hold_refreshes_deadman_and_neutral_interrupts(tmp_path: Path) -> None:
    transport = _FakeTransport(opened=True)
    sender = Sender(False, if_print=False, transport=transport)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        # 1) 通常保持（550ms -> 400ms 間隔のデッドマン自動更新が少なくとも 1 回走り、終了後に中立）
        res = adapter.input_hold(
            InputHoldRequest(
                buttons=(Button.B,),
                hat=None,
                left_stick=(STICK_CENTER, 255),
                right_stick=(STICK_CENTER, STICK_CENTER),
                duration_ms=550,
            )
        )
        assert res["status"] == "ok"
        assert res["interrupted"] is False
        assert res["deadman_refreshes"] >= 1
        assert sender.snapshot()["btn"] == 0
        assert sender.snapshot()["ly"] == STICK_CENTER

        # 2) 長時間保持中に別スレッドから neutral で即時中断・同時実行は 409 busy
        holder_result: dict[str, Any] = {}

        def _run_hold() -> None:
            holder_result.update(
                adapter.input_hold(
                    InputHoldRequest(
                        buttons=(),
                        hat=None,
                        left_stick=(255, STICK_CENTER),
                        right_stick=(STICK_CENTER, STICK_CENTER),
                        duration_ms=5000,
                    )
                )
            )

        t = threading.Thread(target=_run_hold, daemon=True)
        t.start()
        deadline = time.monotonic() + 1.0
        while sender.snapshot()["lx"] != 255 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sender.snapshot()["lx"] == 255

        # 進行中に別 hold を呼ぶと 409 busy
        with pytest.raises(ControlOperationError) as exc_busy:
            adapter.input_hold(
                InputHoldRequest(
                    buttons=(Button.A,),
                    hat=None,
                    left_stick=(STICK_CENTER, STICK_CENTER),
                    right_stick=(STICK_CENTER, STICK_CENTER),
                    duration_ms=200,
                )
            )
        assert exc_busy.value.status == 409
        assert exc_busy.value.code == "busy"

        t_neu = time.monotonic()
        neu = adapter.input_neutral(InputNeutralRequest(clear_all=False))
        t.join(timeout=1.0)
        elapsed_interrupt = time.monotonic() - t_neu
        assert not t.is_alive()
        assert elapsed_interrupt < 0.5
        assert neu["interrupted_active"] is True
        assert holder_result["status"] == "interrupted"
        assert holder_result["interrupted"] is True
        assert holder_result["held_ms"] < 2000.0
        assert sender.snapshot()["lx"] == STICK_CENTER
    finally:
        adapter.cancel_timers()


def test_adapter_trajectory_interpolate_and_neutral_interrupt(tmp_path: Path) -> None:
    transport = _FakeTransport(opened=True)
    sender = Sender(False, if_print=False, transport=transport)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        # 1) 線形補間付き連続軌跡（終了後に中立復帰）
        res = adapter.input_trajectory(
            InputTrajectoryRequest(
                waypoints=(
                    TrajectoryWaypoint(left_stick=(128, 255), duration_ms=100),
                    TrajectoryWaypoint(left_stick=(255, 128), duration_ms=100),
                    TrajectoryWaypoint(left_stick=(128, 0), duration_ms=40),
                ),
                interpolate=True,
                interval_ms=20,
            )
        )
        assert res["status"] == "ok"
        assert res["interrupted"] is False
        assert res["waypoints_completed"] == 3
        assert res["samples_sent"] >= 4
        assert sender.snapshot()["lx"] == STICK_CENTER
        assert sender.snapshot()["ly"] == STICK_CENTER

        # 2) 長い軌跡の途中で neutral 即時中断
        traj_result: dict[str, Any] = {}

        def _run_traj() -> None:
            traj_result.update(
                adapter.input_trajectory(
                    InputTrajectoryRequest(
                        waypoints=(
                            TrajectoryWaypoint(left_stick=(0, 128), duration_ms=3000),
                            TrajectoryWaypoint(left_stick=(255, 128), duration_ms=3000),
                        ),
                        interpolate=True,
                        interval_ms=20,
                    )
                )
            )

        t = threading.Thread(target=_run_traj, daemon=True)
        t.start()
        deadline = time.monotonic() + 1.0
        while sender.snapshot()["lx"] != 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sender.snapshot()["lx"] == 0

        neu = adapter.input_neutral(InputNeutralRequest(clear_all=False))
        t.join(timeout=1.0)
        assert not t.is_alive()
        assert neu["interrupted_active"] is True
        assert traj_result["status"] == "interrupted"
        assert traj_result["waypoints_completed"] == 0
        assert sender.snapshot()["lx"] == STICK_CENTER
    finally:
        adapter.cancel_timers()


def test_adapter_input_actions_expect_change_neutral_interrupts(tmp_path: Path) -> None:
    # 画面が変化しないカメラ + 長め verify_settle_ms でも neutral で即中断できる
    class _StaticCam:
        def __init__(self) -> None:
            self._buf = np.zeros((120, 160, 3), dtype=np.uint8)
            self._seq = 1

        def isOpened(self) -> bool:
            return True

        def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray, int]:
            return (self._buf.copy() if copy else self._buf), self._seq

        def frame_seq(self) -> int:
            return self._seq

    transport = _FakeTransport(opened=True)
    sender = Sender(False, if_print=False, transport=transport)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    app.camera = _StaticCam()  # type: ignore[assignment]
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    try:
        out: dict[str, Any] = {}

        def _run_act() -> None:
            out.update(
                adapter.input_actions(
                    InputActionsRequest(
                        steps=(
                            InputActionStep(
                                buttons=(Button.A,),
                                duration_ms=1500,
                                expect_change=True,
                                expect_retries=2,
                                verify_settle_ms=1500,
                            ),
                        )
                    )
                )
            )

        t = threading.Thread(target=_run_act, daemon=True)
        t.start()
        deadline = time.monotonic() + 1.0
        while sender.snapshot()["btn"] == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sender.snapshot()["btn"] == int(Button.A)

        t0 = time.monotonic()
        neu = adapter.input_neutral(InputNeutralRequest(clear_all=False))
        t.join(timeout=1.0)
        assert not t.is_alive()
        assert time.monotonic() - t0 < 0.5
        assert neu["interrupted_active"] is True
        assert out["status"] == "interrupted"
        assert out["interrupted"] is True
        assert sender.snapshot()["btn"] == 0
    finally:
        adapter.cancel_timers()


def test_direct_input_rejected_with_recording_busy_while_blockly_recording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: 接続済み・idle だが Blockly で操作記録中
    from pokecon.ui.blockly import launcher as blockly_launcher

    tr = _FakeTransport(opened=True)
    sender = Sender(False, if_print=False, transport=tr)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    monkeypatch.setattr(blockly_launcher, "is_blockly_recording", lambda: True)

    try:
        # When/Then: 直接入力 4 種はすべて 409 recording_busy で拒否される
        for call in (
            lambda: adapter.input_actions(
                InputActionsRequest(
                    steps=(InputActionStep(buttons=(Button.A,), duration_ms=50),)
                )
            ),
            lambda: adapter.set_input_posture(
                InputPostureRequest(
                    buttons=(Button.A,),
                    hat=None,
                    left_stick=(STICK_CENTER, STICK_CENTER),
                    right_stick=(STICK_CENTER, STICK_CENTER),
                    ttl_ms=500,
                )
            ),
            lambda: adapter.input_hold(
                InputHoldRequest(
                    buttons=(Button.A,),
                    hat=None,
                    left_stick=(STICK_CENTER, STICK_CENTER),
                    right_stick=(STICK_CENTER, STICK_CENTER),
                    duration_ms=100,
                )
            ),
            lambda: adapter.input_trajectory(
                InputTrajectoryRequest(
                    waypoints=(
                        TrajectoryWaypoint(left_stick=(128, 255), duration_ms=50),
                    )
                )
            ),
        ):
            with pytest.raises(ControlOperationError) as exc_info:
                call()
            assert exc_info.value.status == 409
            assert exc_info.value.code == "recording_busy"

        # And: input_neutral は安全停止のため記録中でも拒否されない
        neu = adapter.input_neutral(InputNeutralRequest(clear_all=True))
        assert neu["status"] == "neutral"
    finally:
        adapter.cancel_timers()


def test_direct_input_active_and_injected_blockly_stack_guard(
    tmp_path: Path,
) -> None:
    # Given: 共有 Blockly スタックを注入し、ui.blockly.launcher へ依存しない adapter
    class _FakeRecordMgr:
        def __init__(self) -> None:
            self.recording = False

    class _FakeStack:
        def __init__(self) -> None:
            self.record_manager = _FakeRecordMgr()

    tr = _FakeTransport(opened=True)
    sender = Sender(False, if_print=False, transport=tr)
    app = _FakeApp()
    app.serial = _FakeSerial(sender, opened=True)
    adapter = AppControlAdapter(app, base_dir=tmp_path, log_ring=ControlLogRing(20))
    stack = _FakeStack()
    adapter.set_blockly_stack(stack)

    try:
        assert adapter.is_direct_input_active() is False
        adapter.set_input_posture(
            InputPostureRequest(
                buttons=(Button.A,),
                hat=None,
                left_stick=(STICK_CENTER, STICK_CENTER),
                right_stick=(STICK_CENTER, STICK_CENTER),
                ttl_ms=500,
            )
        )
        assert adapter.is_direct_input_active() is True
        adapter.input_neutral(InputNeutralRequest(clear_all=True))
        assert adapter.is_direct_input_active() is False

        # And: 注入スタックの recording=True でも直接入力は 409 recording_busy で拒否される
        stack.record_manager.recording = True
        with pytest.raises(ControlOperationError) as exc_info:
            adapter.set_input_posture(
                InputPostureRequest(
                    buttons=(Button.A,),
                    hat=None,
                    left_stick=(STICK_CENTER, STICK_CENTER),
                    right_stick=(STICK_CENTER, STICK_CENTER),
                    ttl_ms=500,
                )
            )
        assert exc_info.value.status == 409
        assert exc_info.value.code == "recording_busy"
    finally:
        adapter.cancel_timers()
