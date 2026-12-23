"""ext 互換の MQTT 通信 Mixin（paho-mqtt 遅延 import・GUI 非依存）.

``paho-mqtt`` が未導入の環境では起動時エラーにせず、実際に MQTT API が呼ばれた
時点で回復可能なエラー（``MqttDependencyError``）として導入手順を案内する。
受信待機は ``threading.Event`` の短間隔ポーリングで ``_stop_event`` に連動する。
"""

from __future__ import annotations

import importlib
import threading
import time
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain.recovery import RecoverableError

_DEFAULT_MQTT_BROKER = "mqtt.beebotte.com"
_DEFAULT_MQTT_PORT = 1883
_MQTT_WAIT_SLICE_S = 0.05


class MqttDependencyError(RecoverableError, ImportError):
    """``paho-mqtt`` が未導入のため MQTT 機能を利用できない."""

    title = "MQTT ライブラリ（paho-mqtt）が見つかりません"
    auto_attempts = 0

    def __init__(self, message: str = "", *, hint: str = "") -> None:
        RecoverableError.__init__(self, message, hint=hint)


def _import_paho_client() -> Any:
    """``paho.mqtt.client`` を遅延 import する。無ければ MqttDependencyError."""
    try:
        return importlib.import_module("paho.mqtt.client")
    except ImportError as exc:
        raise MqttDependencyError(
            "MQTT 通信には paho-mqtt が必要です。",
            hint=(
                "ターミナルで `uv pip install paho-mqtt` などを実行して"
                " paho-mqtt を導入してから再試行してください。"
            ),
        ) from exc


def _create_mqtt_client(paho_client: Any, client_id: str) -> Any:
    """paho-mqtt v1 / v2 の双方に対応する Client インスタンスを生成する."""
    cb_enum = getattr(paho_client, "CallbackAPIVersion", None)
    if cb_enum is not None and hasattr(cb_enum, "VERSION2"):
        return paho_client.Client(
            callback_api_version=cb_enum.VERSION2,
            client_id=client_id,
        )
    return paho_client.Client(client_id=client_id)


class MqttMixin:
    """``PythonCommand`` へ重ねる MQTT 通信 Mixin（ext 互換）."""

    _stop_event: threading.Event
    checkIfAlive: Callable[[], bool]

    def _ensure_mqtt_state(self) -> None:
        if not hasattr(self, "_mqtt_broker_address"):
            self._mqtt_broker_address: str = _DEFAULT_MQTT_BROKER
        if not hasattr(self, "_mqtt_port"):
            self._mqtt_port: int = _DEFAULT_MQTT_PORT
        if not hasattr(self, "_mqtt_id"):
            self._mqtt_id: str = ""
        if not hasattr(self, "_mqtt_pub_token"):
            self._mqtt_pub_token: str = ""
        if not hasattr(self, "_mqtt_sub_token"):
            self._mqtt_sub_token: str = ""
        if not hasattr(self, "_mqtt_client_id"):
            self._mqtt_client_id: str = ""

    def mqtt_change_broker_address(
        self, broker_address: str, port: int | None = None
    ) -> None:
        """MQTT ブローカーアドレス（任意でポート番号）を設定する."""
        self._ensure_mqtt_state()
        addr = str(broker_address).strip()
        if not addr:
            raise ValueError("MQTT ブローカーアドレスが空です。")
        self._mqtt_broker_address = addr
        if port is not None:
            num = int(port)
            if not 1 <= num <= 65535:
                raise ValueError(f"ポート番号は 1〜65535 の範囲です: {port!r}")
            self._mqtt_port = num

    def mqtt_change_id(self, id: str) -> None:
        """MQTT チャンネル／トピック接頭辞 ID を設定する."""
        self._ensure_mqtt_state()
        self._mqtt_id = str(id).strip()

    def mqtt_change_pub_token(self, pub_token: str) -> None:
        """Publish 用の認証トークンを設定する."""
        self._ensure_mqtt_state()
        self._mqtt_pub_token = str(pub_token).strip()

    def mqtt_change_sub_token(self, sub_token: str) -> None:
        """Subscribe 用の認証トークンを設定する."""
        self._ensure_mqtt_state()
        self._mqtt_sub_token = str(sub_token).strip()

    def mqtt_change_clientId(self, clientId: str) -> None:
        """MQTT クライアント ID を設定する."""
        self._ensure_mqtt_state()
        self._mqtt_client_id = str(clientId).strip()

    def _resolve_mqtt_topic(self, roomid: str, topic: str | None) -> str:
        if topic is not None and str(topic).strip():
            return str(topic).strip()
        room = str(roomid).strip()
        if not room:
            raise ValueError("roomid または topic を指定してください。")
        if self._mqtt_id and "/" not in room:
            return f"{self._mqtt_id}/{room}"
        return room

    def mqtt_transmit_message(
        self,
        roomid: str,
        message: str,
        *,
        topic: str | None = None,
        qos: int = 0,
        timeout: float = 5.0,
    ) -> bool:
        """MQTT ブローカーへメッセージを 1 件 Publish する（ext 互換）."""
        self._ensure_mqtt_state()
        resolved_topic = self._resolve_mqtt_topic(roomid, topic)
        paho_client = _import_paho_client()
        client = _create_mqtt_client(paho_client, self._mqtt_client_id)
        if self._mqtt_pub_token:
            client.username_pw_set(self._mqtt_pub_token)

        connected = False
        try:
            client.connect(
                self._mqtt_broker_address,
                self._mqtt_port,
                keepalive=60,
            )
            connected = True
            client.loop_start()
            info = client.publish(resolved_topic, payload=str(message), qos=int(qos))
            wait_pub = getattr(info, "wait_for_publish", None)
            if callable(wait_pub):
                wait_pub(timeout=max(0.1, float(timeout)))
            return True
        except MqttDependencyError:
            raise
        except Exception as exc:
            logger.warning(f"MQTT 送信に失敗しました ({resolved_topic}): {exc}")
            return False
        finally:
            if connected:
                try:
                    client.loop_stop()
                except Exception:
                    pass
                try:
                    client.disconnect()
                except Exception:
                    pass

    def mqtt_receive_message(
        self,
        roomid: str,
        *,
        topic: str | None = None,
        timeout: float | None = None,
        show_msg: bool = False,
    ) -> str | None:
        """MQTT トピックを購読し、1 件受信するまで待機して文字列を返す（ext 互換）."""
        self._ensure_mqtt_state()
        resolved_topic = self._resolve_mqtt_topic(roomid, topic)
        paho_client = _import_paho_client()
        client = _create_mqtt_client(paho_client, self._mqtt_client_id)
        if self._mqtt_sub_token:
            client.username_pw_set(self._mqtt_sub_token)

        got = threading.Event()
        box: dict[str, str] = {}

        def _on_message(_client: Any, _userdata: Any, msg: Any) -> None:
            raw = getattr(msg, "payload", b"")
            if isinstance(raw, (bytes, bytearray)):
                text = raw.decode("utf-8", errors="replace")
            else:
                text = str(raw)
            box["value"] = text
            got.set()

        client.on_message = _on_message
        connected = False
        try:
            client.connect(
                self._mqtt_broker_address,
                self._mqtt_port,
                keepalive=60,
            )
            connected = True
            client.subscribe(resolved_topic)
            client.loop_start()

            deadline = (
                None if timeout is None else time.monotonic() + max(0.0, float(timeout))
            )
            stop_ev = getattr(self, "_stop_event", None)
            check_alive = getattr(self, "checkIfAlive", None)

            while not got.wait(_MQTT_WAIT_SLICE_S):
                if stop_ev is not None and stop_ev.is_set() and callable(check_alive):
                    check_alive()
                if deadline is not None and time.monotonic() >= deadline:
                    return None

            value = box.get("value", "")
            if show_msg:
                print(value)
            return value
        except MqttDependencyError:
            raise
        finally:
            if connected:
                try:
                    client.loop_stop()
                except Exception:
                    pass
                try:
                    client.disconnect()
                except Exception:
                    pass
