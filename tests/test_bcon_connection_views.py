"""接続の写しから作る表示と操作可否を、Tk・実ポートなしで確認する。"""

from collections.abc import Callable
from dataclasses import replace
from queue import Queue
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from typing import Any

import pytest
from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.domain.transport.bcon_baud import baud_label_for_index
from pokecon.domain.ui_inbox import UiInbox
from pokecon.ui.BconSetup import BconSetup
from pokecon.ui.serial_panel import SerialPanel


class Value:
    def __init__(self, value: Any) -> None:
        self.value = value

    def get(self) -> Any:
        return self.value

    def set(self, value: Any) -> None:
        self.value = value


class Widget(dict[str, Any]):
    def configure(self, **kwargs: Any) -> None:
        self.update(kwargs)

    config = configure


class Lamps:
    def __init__(self) -> None:
        self.colors: dict[int, str] = {}

    def itemconfigure(self, item: int, **kwargs: Any) -> None:
        self.colors[item] = kwargs["fill"]


class Runner:
    """接続操作の可否を、テストから変更できる実行状態で答える。"""

    def __init__(self) -> None:
        self.state = "idle"

    def is_busy(self) -> bool:
        return self.state != "idle"


class SnapshotService:
    """画面へ渡すのは写しだけ。存在しない RPC を呼べばその場で失敗する。"""

    def __init__(self, snapshot: ConnectionSnapshot) -> None:
        self.snapshot = snapshot
        self.requests: list[tuple[str, Any]] = []

    def connection_snapshot(self) -> ConnectionSnapshot:
        return self.snapshot

    @staticmethod
    def uses_bcon(name: str) -> bool:
        return name in {"bcon", "switch-bcon", "switch-bcon-proc"}

    def change_bcon_baud(self, index: int) -> bool:
        self.requests.append(("baud", index))
        return True

    def hunt_bcon_baud(self) -> bool:
        self.requests.append(("hunt", None))
        return True

    def request_connect(self, **kwargs: Any) -> bool:
        self.requests.append(("connect", kwargs))
        return True

    def request_switch_transport(self, *args: Any, **kwargs: Any) -> bool:
        self.requests.append(("transport", args))
        return True

    def run_bcon_operation(self, *args: Any, **kwargs: Any) -> bool:
        self.requests.append(("maintenance", args))
        return True


def serial_view(service: Any) -> Any:
    runner = Runner()
    inbox = UiInbox()
    settings = SimpleNamespace(
        bcon_baud_index=Value(3),
        setting_path="unused",
        baud_rate=Value("9600"),
        com_port_name=Value("test-port"),
    )
    host: Any = SerialPanel(
        serial_provider=lambda: service,
        runner_provider=lambda: runner,
        inbox_provider=lambda: inbox,
        settings_provider=lambda: settings,
        transport_name_var=Value("switch-bcon"),
        is_closing=lambda: False,
        keyboard_enabled_getter=lambda: bool(host.is_use_keyboard.get()),
        gamepad_enabled_getter=lambda: bool(host.is_use_gamepad.get()),
    )
    host._connection_view = replace(service.connection_snapshot(), phase="disconnected")
    host._pending_transport_switch = None
    host.bcon_baud = Value(baud_label_for_index(3))
    host.baud_rate = Value("9600")
    host.com_port_name = Value("test-port")
    host.com_port = Value(0)
    host.com_port_text = Value("test device")
    host._com_port_map = {"test device": "test-port"}
    host.is_use_keyboard = Value(False)
    host.is_use_gamepad = Value(False)
    host._gamepad_active = Event()
    for name in (
        "com_port_cb",
        "transport_cb",
        "reloadComPort",
        "disconnectComPort",
        "refreshComPort",
        "baud_rate_cb",
        "bcon_hunt_button",
        "connection_details",
        "connection_result",
        "com_port_notice",
        "cb_use_keyboard",
        "cb_use_gamepad",
        "transport_description",
    ):
        setattr(host, name, Widget())
    host.saved_indices = []
    host._on_setting_changed = lambda: host.saved_indices.append(
        host.settings.bcon_baud_index.get()
    )
    host._update_title = lambda: None
    host._unbindKeyboardFocus = lambda: None
    host._clearGamepadMirror = lambda: None
    host._refresh_bcon_tab = lambda: None
    host._refresh_bcon_rows = lambda: None
    return host


DETAIL_BUTTONS = (
    "_btn_cap",
    "_btn_beacon",
    "_btn_reconnect",
    "_btn_status",
    "_btn_ping",
    "_btn_winfo",
    "_btn_w0",
    "_btn_w1",
    "_btn_e0",
    "_btn_e1",
    "_btn_e2",
    "_btn_bootsel",
    "_btn_keys",
    "_btn_color",
    "_btn_kb_send",
    "_btn_kb_release",
    "_btn_connect",
    "_btn_hunt",
    "_btn_retry_quick",
    "_btn_hunt_quick",
)


def detail_view(service: SnapshotService) -> Any:
    view: Any = BconSetup.__new__(BconSetup)
    view._service = service
    view._snapshot = service.snapshot
    view._unsupported = set()
    # 初回の本体色取得が済んだ画面で、状態通知による表示更新を確認する。
    view._color_loaded = True
    view._command_busy = lambda: False
    view._keyboard_enabled = lambda: False
    view._visible = True
    view._visibility_revision = 0
    view._closed = False
    view._capture_deadline_id = None
    view._capture_saved_seen = False
    view.inbox = UiInbox()
    view._queue = Queue()
    view._lamp_items = [0, 1, 2, 3]
    view._lamp_canvas = Lamps()
    for name in (
        *DETAIL_BUTTONS,
        "_summary",
        "_result",
        "_actual_baud",
        "_busy_label",
        "_imu_label",
        "_controller_type_label",
        "_vib_label",
        "_seconds_input",
        "_kb_text",
        "_kb_interval_input",
        "_kb_focus_note",
        "_kb_mode_note",
    ):
        setattr(view, name, Widget())
    view._color_entries = [Widget() for _ in range(4)]
    view.lines = []
    view._append = view.lines.append
    return view


def ready_snapshot(**changes: Any) -> ConnectionSnapshot:
    return replace(
        ConnectionSnapshot(
            generation=1,
            phase="ready",
            transport_name="switch-bcon",
            port_name="test-port",
            baud=1000000,
            opened=True,
            hello_ack=(4, 1, 2, 0),
        ),
        **changes,
    )


@pytest.mark.parametrize(
    ("role", "expected"),
    [(0, "Pro Con"), (1, "Joy-Con L"), (2, "Joy-Con R"), (3, "不明"), (255, "不明")],
)
def test_controller_type_uses_received_role_only(role: int, expected: str) -> None:
    service = SnapshotService(
        ready_snapshot(controller_role=role, hello_ack=(4, 0, 16, 0))
    )
    detail = detail_view(service)
    detail._render_summary()
    assert detail._controller_type_label["text"] == expected


def test_controller_type_clears_through_restart_and_reloads_actual_role() -> None:
    service = SnapshotService(
        ready_snapshot(controller_role=0, hello_ack=(4, 0, 16, 0))
    )
    detail = detail_view(service)
    cases: list[tuple[dict[str, Any], str]] = [
        ({}, "Pro Con"),
        ({"phase": "restarting"}, "—"),
        ({"phase": "failed"}, "—"),
        ({"phase": "disconnected", "opened": False}, "—"),
        ({"phase": "ready", "opened": True, "controller_role": None}, "未確認"),
        ({"controller_role": 2}, "Joy-Con R"),
    ]
    for changes, expected in cases:
        service.snapshot = replace(service.snapshot, **changes)
        detail._apply_snapshot(service.snapshot)
        assert detail._controller_type_label["text"] == expected


@pytest.mark.parametrize(
    ("ack", "expected"),
    [((4, 0, 15, 0), "未対応（FW 0.16 以降）"), ((4, 0, 16, 0), "未確認")],
)
def test_controller_type_never_defaults_missing_response_to_procon(
    ack: tuple[int, int, int, int], expected: str
) -> None:
    service = SnapshotService(ready_snapshot(hello_ack=ack))
    detail = detail_view(service)
    detail._render_summary()
    assert detail._controller_type_label["text"] == expected


def test_baud_settings_commit_only_after_confirmed_snapshot() -> None:
    service = SnapshotService(ready_snapshot())
    host = serial_view(service)
    host.bcon_baud.set(baud_label_for_index(4))
    host.applyBaudRate()
    assert host.settings.bcon_baud_index.get() == 3
    assert host.saved_indices == []
    service.snapshot = replace(service.snapshot, phase="hello", baud=None)
    host._apply_connection_snapshot(service.snapshot)
    assert host.settings.bcon_baud_index.get() == 3
    service.snapshot = replace(service.snapshot, phase="ready", baud=2000000)
    host._apply_connection_snapshot(service.snapshot)
    assert host.settings.bcon_baud_index.get() == 4
    assert host.saved_indices == [4]
    service.snapshot = replace(service.snapshot, phase="failed", baud=None)
    host._apply_connection_snapshot(service.snapshot)
    assert host.settings.bcon_baud_index.get() == 4
    assert host.saved_indices == [4]
    assert "不明" in host.connection_details["text"]


def test_disconnected_baud_choice_is_saved_for_next_connection() -> None:
    service = SnapshotService(ConnectionSnapshot(transport_name="switch-bcon"))
    host = serial_view(service)
    host.bcon_baud.set(baud_label_for_index(4))
    host.applyBaudRate()
    assert host.settings.bcon_baud_index.get() == 4
    assert host._currentBaudRate() == 2000000
    assert host.saved_indices == [4]
    assert service.requests == []


def test_switch_details_live_in_the_bcon_tab_and_the_serial_tab_keeps_a_summary() -> (
    None
):
    """LED・振動は BCON タブへ集約し、シリアル側は Switch 側の要約だけにする。"""
    from pokecon.domain.bcon_status import (
        STATUS_FLAG_SWITCH_READY,
        STATUS_FLAG_USB_MOUNTED,
        STATUS_FLAG_WIRED,
    )

    service = SnapshotService(
        ready_snapshot(
            player_info=b"\x0f\x03",
            rumble=b"\xff\xff",
            status=(
                STATUS_FLAG_WIRED | STATUS_FLAG_USB_MOUNTED | STATUS_FLAG_SWITCH_READY,
                1,
                0,
                0,
                0,
            ),
            status_received_at=100.0,
        )
    )
    host = serial_view(service)
    detail = detail_view(service)
    host._apply_connection_snapshot(service.snapshot)
    detail._apply_snapshot(service.snapshot)
    from pokecon.ui.BconSetup import PLAYER_LAMP_ON_COLOR

    assert set(detail._lamp_canvas.colors.values()) == {PLAYER_LAMP_ON_COLOR}
    assert "L=255 R=255" in detail._vib_label["text"]
    old = service.snapshot
    service.snapshot = ConnectionSnapshot(generation=2, transport_name="switch-bcon")
    host._apply_connection_snapshot(service.snapshot)
    detail._apply_snapshot(service.snapshot)
    assert set(detail._lamp_canvas.colors.values()) == {""}
    host._apply_connection_snapshot(old)
    detail._apply_snapshot(old)
    assert host._connection_view == service.snapshot
    assert detail._snapshot == service.snapshot
    assert set(detail._lamp_canvas.colors.values()) == {""}


@pytest.mark.parametrize("link_mode", ["bt", "wired"])
def test_player_lamps_clear_when_switch_link_drops(link_mode: str) -> None:
    """FW が player_info を保持したままでも Switch リンク断で LED を消灯する。"""
    from pokecon.domain.bcon_status import (
        STATUS_FLAG_BT_CONNECTED,
        STATUS_FLAG_USB_MOUNTED,
        STATUS_FLAG_WIRED,
    )
    from pokecon.ui.BconSetup import PLAYER_LAMP_ON_COLOR

    if link_mode == "bt":
        active_flags, dropped_flags = STATUS_FLAG_BT_CONNECTED, 0x00
    else:
        active_flags, dropped_flags = (
            STATUS_FLAG_WIRED | STATUS_FLAG_USB_MOUNTED,
            STATUS_FLAG_WIRED,
        )

    service = SnapshotService(
        ready_snapshot(
            player_info=b"\x0f\x03",
            status=(active_flags, 1, 0, 0, 0),
            status_received_at=100.0,
        )
    )
    detail = detail_view(service)
    detail._apply_snapshot(service.snapshot)
    assert set(detail._lamp_canvas.colors.values()) == {PLAYER_LAMP_ON_COLOR}

    service.snapshot = replace(
        service.snapshot,
        status=(dropped_flags, 2, 0, 0, 0),
        status_received_at=101.0,
    )
    detail._apply_snapshot(service.snapshot)
    assert set(detail._lamp_canvas.colors.values()) == {""}


@pytest.mark.parametrize(("flags", "mode"), [(0x20, "有線"), (0, "無線")])
def test_status_freshness_is_display_only(
    monkeypatch: pytest.MonkeyPatch, flags: int, mode: str
) -> None:
    monkeypatch.setattr("pokecon.ui.serial_panel.time.monotonic", lambda: 100.0)
    service = SnapshotService(
        ready_snapshot(status=(flags, 7, 0, 0, 0), status_received_at=99.0)
    )
    host = serial_view(service)
    detail = detail_view(service)
    host._apply_connection_snapshot(service.snapshot)
    detail._apply_snapshot(service.snapshot)
    fresh = detail._summary["text"]
    assert "STATUS:" in fresh
    monkeypatch.setattr("pokecon.ui.serial_panel.time.monotonic", lambda: 104.0)
    host._render_connection_summary()
    detail._render_summary()
    assert detail._summary["text"] != fresh
    assert "更新停止" in detail._summary["text"]
    assert service.snapshot.phase == "ready"
    assert service.requests == []


def test_closed_detail_disables_sending_and_direct_callback_cannot_submit() -> None:
    service = SnapshotService(ConnectionSnapshot())
    detail = detail_view(service)
    detail._set_busy()
    assert all(getattr(detail, name)["state"] == "disabled" for name in DETAIL_BUTTONS)
    for callback in (
        detail._on_ping,
        detail._on_status,
        detail._on_bootsel,
        detail._on_color,
    ):
        callback()
    assert service.requests == []
    assert not detail._queue.empty()


def test_runner_busy_guards_handlers_and_preserves_settings(capsys: Any) -> None:
    service = SnapshotService(ready_snapshot())
    host = serial_view(service)
    host.runner.state = "running"
    host.bcon_baud.set(baud_label_for_index(4))
    host.applyBaudRate()
    host.activateSerial()
    host.huntBconBaud()
    host.applyTransport()
    host.onComPortSelected()
    assert host.settings.bcon_baud_index.get() == 3
    assert host.saved_indices == []
    assert service.requests == []
    assert "コマンドを停止してから変更してください。" in capsys.readouterr().out
    host._refresh_connection_controls()
    assert host.reloadComPort["state"] == "disabled"
    assert host.disconnectComPort["state"] == "normal"
    detail = detail_view(service)
    detail._command_busy = lambda: True
    detail._on_ping()
    detail._set_busy()
    assert detail._btn_ping["state"] == "disabled"
    assert service.requests == []


@pytest.mark.parametrize("ports", [[], [("other-port", "other device")]])
def test_refresh_never_replaces_missing_saved_port_or_opens_another(
    monkeypatch: pytest.MonkeyPatch, ports: list[tuple[str, str]]
) -> None:
    service = SnapshotService(ConnectionSnapshot())
    host = serial_view(service)
    monkeypatch.setattr(
        "pokecon.ui.serial_panel.WindowUtils.listComPorts", lambda: ports
    )
    monkeypatch.setattr(
        "pokecon.ui.serial_panel.fit_combo_width", lambda *args, **kwargs: None
    )
    host.refreshComPorts()
    host.activateSerial()
    assert host.settings.com_port_name.get() == "test-port"
    assert host.com_port_name.get() == ""
    assert host.reloadComPort["state"] == "disabled"
    assert host.saved_indices == []
    assert service.requests == []


def test_worker_snapshot_delivery_waits_for_gui_drain_and_drops_after_close() -> None:
    service = SnapshotService(ready_snapshot())
    host = serial_view(service)
    detail = detail_view(service)
    before = host._connection_view

    def deliver() -> None:
        host._queue_connection_snapshot(service.snapshot)
        detail._receive_snapshot(service.snapshot)

    worker = Thread(target=deliver)
    worker.start()
    worker.join(5)
    assert not worker.is_alive()
    assert host._connection_view == before
    assert detail._lamp_canvas.colors == {}
    host.inbox.drain()
    detail.inbox.drain()
    assert host._connection_view.phase == "ready"
    assert not detail._lamp_canvas.colors  # 未取得は枠線のみ
    host.inbox.close()
    detail.inbox.close()
    service.snapshot = replace(service.snapshot, phase="disconnected", opened=False)
    deliver()
    assert host.inbox.drain() == detail.inbox.drain() == 0
    assert host._connection_view.phase == "ready"


def test_transport_switch_reopens_using_destination_saved_baud(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pokecon.domain.serial import sender as Sender
    from pokecon.domain.transport.bcon_protocol import T_HELLO, T_HELLO_ACK
    from pokecon.domain.transport.text_serial import TextSerialTransport
    from pokecon.runtime.serial_service import SerialService
    from test_bcon_connection_lifecycle import ControlledWire

    class ReplyWire(ControlledWire):
        def write(self, data: bytes) -> int:
            count = super().write(data)
            if len(data) >= 2 and data[1] == T_HELLO:
                self.inject(T_HELLO_ACK, bytes([4, 1, 0, 0]))
            return count

    opened_rates: list[int] = []

    def open_wire(*args: Any, **kwargs: Any) -> ControlledWire:
        rate = int(args[1] if len(args) > 1 else kwargs["baudrate"])
        opened_rates.append(rate)
        return ReplyWire(rate)

    from pokecon.domain.transport import BconTransport, registry

    class FakeInprocBcon(BconTransport):
        name = "switch-bcon"

    monkeypatch.setattr("pokecon.domain.transport.bcon.serial.Serial", open_wire)
    monkeypatch.setitem(registry._REGISTRY["switch-bcon"], "factory", FakeInprocBcon)
    service = SerialService(
        notify_user=lambda text: None, base_dir=".", input_log_emit=None
    )
    service.sender = Sender.Sender(
        is_show_serial=False, transport=TextSerialTransport()
    )
    changed = Event()
    host = serial_view(service)
    host.transport_name.set("legacy_text")
    host.settings.bcon_baud_index.set(4)

    def receive(snapshot: ConnectionSnapshot) -> None:
        host._queue_connection_snapshot(snapshot)
        changed.set()

    unsubscribe = service.subscribe_connection(receive)

    def drain_until(predicate: Callable[[ConnectionSnapshot], bool]) -> None:
        deadline = monotonic() + 5
        while True:
            # 通知は状態そのものではない。解除してから箱と現在値を確認する。
            changed.clear()
            host.inbox.drain()
            host._queue_connection_snapshot(service.connection_snapshot())
            host.inbox.drain()
            if predicate(host._connection_view):
                return
            remaining = deadline - monotonic()
            assert remaining > 0, service.connection_snapshot()
            # 待機の成否で判定せず、期限切れでも最後に状態と箱を確認する。
            changed.wait(remaining)

    try:
        assert service.connect(0, "test-port", 9600, False, "")[0]
        drain_until(lambda snapshot: snapshot.phase == "ready")
        for destination, rate in (("switch-bcon", 2000000), ("legacy_text", 9600)):
            before = service.connection_snapshot().generation
            host.transport_name.set(destination)
            host.applyTransport()

            def _advanced(snapshot: Any, _before: int = before) -> bool:
                return bool(snapshot.generation > _before and snapshot.phase == "ready")

            drain_until(_advanced)
            assert host._connection_view.baud == rate
        assert opened_rates == [9600, 2000000, 9600]
    finally:
        unsubscribe()
        host.inbox.close()
        service.shutdown()


class CountingWidget(Widget):
    """configure された回数を数える画面代役。cget は最後に入れた値を返す。"""

    def __init__(self) -> None:
        super().__init__()
        self.writes = 0

    def configure(self, **kwargs: Any) -> None:
        self.writes += 1
        super().configure(**kwargs)

    def cget(self, key: str) -> Any:
        return self.get(key, "")


def counting_detail_view(service: SnapshotService) -> Any:
    detail = detail_view(service)
    widgets = {
        name: CountingWidget()
        for name in (*DETAIL_BUTTONS, "_busy_label", "_seconds_input")
    }
    for name, widget in widgets.items():
        setattr(detail, name, widget)
    detail._color_entries = [CountingWidget() for _ in range(4)]
    return detail, widgets


def test_repeated_busy_refresh_does_not_rewrite_unchanged_widgets() -> None:
    # Given: 接続済みの写しを映した画面。
    service = SnapshotService(ready_snapshot())
    detail, widgets = counting_detail_view(service)
    detail._set_busy()
    after_first = {name: widget.writes for name, widget in widgets.items()}
    # 見出しの操作文は空のままなので、初回から書き換えない。
    assert widgets["_busy_label"].writes == 0

    # When: 同じ写しのまま可否を見直す（PLAYER_INFO のたびに起きる）。
    detail._set_busy()

    # Then: 変わっていない部品へ configure を積まない（再描画で tick が落ちる）。
    assert {name: widget.writes for name, widget in widgets.items()} == after_first
    assert all(widgets[name].writes > 0 for name in DETAIL_BUTTONS)

    # When: 操作が始まって可否が変わった。
    service.snapshot = replace(service.snapshot, operation="状態確認中")
    detail._set_busy()

    # Then: 変わる部品だけ書き換える。
    assert widgets["_btn_ping"].writes == after_first["_btn_ping"] + 1
    assert widgets["_busy_label"].writes == 0
    assert detail._btn_ping["state"] == "disabled"
