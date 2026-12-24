"""AppControlAdapter の UiInbox 委譲・コマンド解決・POKECON_INPUTS・期限停止・制御操作を検証する。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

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
    InputNeutralRequest,
    InputPostureRequest,
    RunCommandRequest,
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
    # 1) 別スレッドから呼び出し、GUI 側スレッドの inbox.drain() で完了する
    app = _FakeApp(with_inbox=True)
    assert app.inbox is not None
    adapter = AppControlAdapter(
        app, base_dir=tmp_path, log_ring=ControlLogRing(20), gui_timeout=1.0
    )
    stop_pump = threading.Event()

    def _pump_loop() -> None:
        assert app.inbox is not None
        while not stop_pump.is_set():
            app.inbox.drain()
            time.sleep(0.01)

    pump_thread = threading.Thread(target=_pump_loop, daemon=True)
    pump_thread.start()
    try:
        res = adapter.control_command("reload")
        assert res["action"] == "reload"
        assert app.command_panel.reload_calls == 1
    finally:
        stop_pump.set()
        pump_thread.join(timeout=1.0)

    # 2) drain が回っていない場合は 504 gui_timeout
    slow_adapter = AppControlAdapter(
        app, base_dir=tmp_path, log_ring=ControlLogRing(20), gui_timeout=0.05
    )
    with pytest.raises(ControlOperationError) as exc_to:
        slow_adapter.control_command("reload")
    assert exc_to.value.status == 504
    assert exc_to.value.code == "gui_timeout"

    # 3) inbox.close() 後は 503 app_closing
    app.inbox.close()
    with pytest.raises(ControlOperationError) as exc_close:
        adapter.control_command("reload")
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
