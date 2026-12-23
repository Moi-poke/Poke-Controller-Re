"""Phase 4: ext 互換通信 API（Socket / MQTT）の単体検査.

実機・外部ネットワーク不要。Socket は 127.0.0.1 のエフェメラルポート実ループバックで、
MQTT は未導入時の RecoverableError と偽 paho.mqtt.client 経由の送受信・停止割込みを検証する。
"""

from __future__ import annotations

import builtins
import socket
import sys
import threading
import types
from types import SimpleNamespace
from typing import Any

import pytest
from Commands.PythonCommandBase import PythonCommand, StopThread
from pokecon.domain.comm import MqttDependencyError
from pokecon.domain.recovery import RecoverableError


class _CommCmd(PythonCommand):
    def do(self) -> None:
        pass


class _LoopbackServer:
    """127.0.0.1:0 で待ち受け、受信データ記録と任意応答を行うテスト用 TCP サーバー."""

    def __init__(self) -> None:
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(4)
        self.port: int = int(self._srv.getsockname()[1])
        self._ready = threading.Event()
        self.peer: socket.socket | None = None
        self.received: list[bytes] = []
        self._thread = threading.Thread(target=self._accept_one, daemon=True)
        self._thread.start()

    def _accept_one(self) -> None:
        try:
            self._srv.settimeout(5.0)
            conn, _ = self._srv.accept()
            conn.settimeout(2.0)
            self.peer = conn
        except OSError:
            pass
        finally:
            self._ready.set()

    def wait_client(self) -> socket.socket:
        assert self._ready.wait(3.0), "クライアント接続が来ませんでした"
        assert self.peer is not None
        return self.peer

    def close(self) -> None:
        for sock in (self.peer, self._srv):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# Socket 通信（実ループバック）
# ---------------------------------------------------------------------------


def test_socket_loopback_transmit_and_header_filtering(
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = _LoopbackServer()
    cmd = _CommCmd()
    try:
        cmd.socket_change_ipaddr("127.0.0.1")
        cmd.socket_change_port(server.port)
        assert cmd.socket_connect() is True
        peer = server.wait_client()

        assert cmd.socket_transmit_message("HELLO:1\n") is True
        assert peer.recv(1024) == b"HELLO:1\n"

        # 複数行から目的ヘッダのみを拾う（先頭の NOISE は読み飛ばす）
        peer.sendall(b"NOISE:0\nREADY:42\nNEXT:99\n")
        got = cmd.socket_receive_message("READY:", show_msg=True, timeout=2.0)
        assert got == "READY:42"
        assert "READY:42" in capsys.readouterr().out

        # バッファに残った NEXT:99 を socket_receive_message2 で拾う
        got2 = cmd.socket_receive_message2(["OK:", "NEXT:"], timeout=2.0)
        assert got2 == "NEXT:99"

        # タイムアウト時は None を返す
        assert cmd.socket_receive_message("NEVER:", timeout=0.12) is None
    finally:
        cmd._cleanup()
        assert getattr(cmd, "_socket_conn", None) is None
        server.close()


def test_socket_receive_stops_promptly_on_stop_request() -> None:
    server = _LoopbackServer()
    cmd = _CommCmd()
    try:
        assert cmd.socket_connect("127.0.0.1", server.port) is True
        server.wait_client()

        def trigger_stop() -> None:
            cmd.sendStopRequest()

        timer = threading.Timer(0.08, trigger_stop)
        timer.start()
        try:
            with pytest.raises(StopThread):
                cmd.socket_receive_message("WAIT_FOREVER:")
        finally:
            timer.cancel()
    finally:
        cmd.socket_disconnect()
        server.close()


def test_socket_alive_toggle_and_validation() -> None:
    cmd = _CommCmd()
    with pytest.raises(ValueError, match="IP"):
        cmd.socket_change_ipaddr("   ")
    with pytest.raises(ValueError, match="ポート"):
        cmd.socket_change_port(70000)
    with pytest.raises(ValueError, match="ポート"):
        cmd.socket_change_port(0)

    cmd.socket_change_alive(False)
    assert cmd.socket_connect("127.0.0.1", 49152) is False
    assert cmd.socket_transmit_message("ignored") is False
    assert cmd.socket_receive_message("HDR", timeout=0.05) is None


# ---------------------------------------------------------------------------
# MQTT 通信（未導入時エラー & 偽 paho-mqtt クライアント）
# ---------------------------------------------------------------------------


def test_mqtt_missing_paho_raises_recoverable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = builtins.__import__

    def deny_paho(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "paho" or name.startswith("paho."):
            raise ImportError("No module named 'paho'")
        return real_import(name, *args, **kwargs)

    for key in list(sys.modules):
        if key == "paho" or key.startswith("paho."):
            monkeypatch.delitem(sys.modules, key, raising=False)
    monkeypatch.setattr(builtins, "__import__", deny_paho)

    cmd = _CommCmd()
    with pytest.raises(MqttDependencyError) as exc_info:
        cmd.mqtt_transmit_message("room1", "ping")
    assert isinstance(exc_info.value, RecoverableError)
    assert "paho-mqtt" in exc_info.value.hint


def _install_fake_paho(
    monkeypatch: pytest.MonkeyPatch,
    *,
    deliver_payload: bytes | None = None,
    deliver_delay_s: float = 0.02,
) -> list[Any]:
    instances: list[Any] = []

    class FakePublishInfo:
        def __init__(self) -> None:
            self.waited = False

        def wait_for_publish(self, timeout: float | None = None) -> None:
            _ = timeout
            self.waited = True

    class FakeClient:
        def __init__(
            self,
            callback_api_version: Any = None,
            client_id: str = "",
        ) -> None:
            self.callback_api_version = callback_api_version
            self.client_id = client_id
            self.auth: tuple[str, str | None] | None = None
            self.connected_to: tuple[str, int, int] | None = None
            self.published: list[tuple[str, str, int]] = []
            self.subscribed: list[str] = []
            self.loop_started = False
            self.loop_stopped = False
            self.disconnected = False
            self.on_message: Any = None
            instances.append(self)

        def username_pw_set(self, username: str, password: str | None = None) -> None:
            self.auth = (username, password)

        def connect(self, host: str, port: int = 1883, keepalive: int = 60) -> None:
            self.connected_to = (host, port, keepalive)

        def loop_start(self) -> None:
            self.loop_started = True
            if deliver_payload is not None and callable(self.on_message):
                cb = self.on_message
                timer = threading.Timer(
                    deliver_delay_s,
                    lambda: cb(self, None, SimpleNamespace(payload=deliver_payload)),
                )
                timer.daemon = True
                timer.start()

        def loop_stop(self) -> None:
            self.loop_stopped = True

        def disconnect(self) -> None:
            self.disconnected = True

        def publish(
            self, topic: str, payload: str = "", qos: int = 0
        ) -> FakePublishInfo:
            self.published.append((topic, payload, qos))
            return FakePublishInfo()

        def subscribe(self, topic: str) -> None:
            self.subscribed.append(topic)

    paho_pkg = types.ModuleType("paho")
    mqtt_pkg = types.ModuleType("paho.mqtt")
    client_mod = types.ModuleType("paho.mqtt.client")
    client_mod.Client = FakeClient  # type: ignore[attr-defined]
    client_mod.CallbackAPIVersion = SimpleNamespace(VERSION2="v2")  # type: ignore[attr-defined]
    mqtt_pkg.client = client_mod  # type: ignore[attr-defined]
    paho_pkg.mqtt = mqtt_pkg  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "paho", paho_pkg)
    monkeypatch.setitem(sys.modules, "paho.mqtt", mqtt_pkg)
    monkeypatch.setitem(sys.modules, "paho.mqtt.client", client_mod)
    return instances


def test_mqtt_transmit_and_receive_with_fake_client(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    instances = _install_fake_paho(monkeypatch, deliver_payload="色違い発見".encode())
    cmd = _CommCmd()
    cmd.mqtt_change_broker_address("broker.local", port=1884)
    cmd.mqtt_change_id("channelA")
    cmd.mqtt_change_pub_token("token:pub123")
    cmd.mqtt_change_sub_token("token:sub456")
    cmd.mqtt_change_clientId("pokecon-re-1")

    assert cmd.mqtt_transmit_message("room1", "START", qos=1) is True
    pub_client = instances[0]
    assert pub_client.connected_to == ("broker.local", 1884, 60)
    assert pub_client.client_id == "pokecon-re-1"
    assert pub_client.auth == ("token:pub123", None)
    assert pub_client.published == [("channelA/room1", "START", 1)]
    assert pub_client.loop_stopped and pub_client.disconnected

    got = cmd.mqtt_receive_message("room1", timeout=2.0, show_msg=True)
    assert got == "色違い発見"
    assert "色違い発見" in capsys.readouterr().out
    sub_client = instances[1]
    assert sub_client.auth == ("token:sub456", None)
    assert sub_client.subscribed == ["channelA/room1"]
    assert sub_client.loop_stopped and sub_client.disconnected


def test_mqtt_receive_timeout_and_stop_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_paho(monkeypatch, deliver_payload=None)
    cmd = _CommCmd()
    assert cmd.mqtt_receive_message("room1", timeout=0.12) is None

    timer = threading.Timer(0.08, cmd.sendStopRequest)
    timer.start()
    try:
        with pytest.raises(StopThread):
            cmd.mqtt_receive_message("room1")
    finally:
        timer.cancel()
