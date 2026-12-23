"""ext 互換の通信 Mixin サブパッケージ（Socket / MQTT・GUI 非依存）."""

from __future__ import annotations

from pokecon.domain.comm.mqtt_mixin import MqttDependencyError, MqttMixin
from pokecon.domain.comm.socket_mixin import SocketMixin


class CommMixin(SocketMixin, MqttMixin):
    """Socket と MQTT の通信 API を束ねた Mixin."""

    def _cleanup_comm(self) -> None:
        self._cleanup_socket()


__all__ = [
    "CommMixin",
    "MqttDependencyError",
    "MqttMixin",
    "SocketMixin",
]
