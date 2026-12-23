"""BconProcTransport.open() の失敗道は WARNING を出す（黙って False にしない）。"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Any

from pokecon.domain.transport import bcon_proc, bcon_worker


class _AliveHandle:
    def __init__(self) -> None:
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def terminate(self) -> None:
        self._alive = False

    def join(self, timeout: float | None = None) -> None:
        _ = timeout


class _SilentChannel:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._closed = threading.Event()

    def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)

    def recv(self, timeout: float | None = None) -> dict[str, Any]:
        _ = timeout
        self._closed.wait(5.0)
        raise bcon_worker._PeerGone("closed")

    def close(self) -> None:
        self._closed.set()


class _ReplyChannel(_SilentChannel):
    def __init__(self, reply: dict[str, Any]) -> None:
        super().__init__()
        self._reply = reply
        self._out: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def send(self, msg: dict[str, Any]) -> None:
        super().send(msg)
        if msg.get("op") == "open":
            resp = dict(self._reply)
            resp["cid"] = msg["cid"]
            self._out.put(resp)

    def recv(self, timeout: float | None = None) -> dict[str, Any]:
        try:
            item = self._out.get(timeout=timeout)
        except queue.Empty as exc:
            raise bcon_worker._PeerGone("empty") from exc
        if item is None:
            raise bcon_worker._PeerGone("closed")
        return item

    def close(self) -> None:
        self._closed.set()
        self._out.put(None)


def test_spawn_worker_logs_spawn_exception(caplog: Any) -> None:
    def _boom(_cfg: dict[str, Any]) -> Any:
        raise RuntimeError("proc child did not connect")

    made = bcon_proc.BconProcTransport(_spawn=_boom)
    try:
        with caplog.at_level(
            logging.WARNING, logger="pokecon.domain.transport.bcon_proc"
        ):
            assert made._spawn_worker() is False
    finally:
        made.close()
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("proc child did not connect" in r.getMessage() for r in warnings)


def test_open_logs_event_wait_timeout(caplog: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(bcon_proc, "PROC_RPC_MARGIN_S", -9.9)
    made = bcon_proc.BconProcTransport(
        _spawn=lambda _cfg: (_AliveHandle(), _SilentChannel())
    )
    try:
        with caplog.at_level(
            logging.WARNING, logger="pokecon.domain.transport.bcon_proc"
        ):
            assert made.open(3, "COM3", 1000000) is False
    finally:
        made.close()
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("COM3" in r.getMessage() for r in warnings)


def test_open_logs_child_result_false(caplog: Any) -> None:
    chan = _ReplyChannel({"op": "reply", "ok": True, "result": [False, "port busy"]})
    made = bcon_proc.BconProcTransport(_spawn=lambda _cfg: (_AliveHandle(), chan))
    try:
        with caplog.at_level(
            logging.WARNING, logger="pokecon.domain.transport.bcon_proc"
        ):
            assert made.open(3, "COM3", 1000000) is False
    finally:
        made.close()
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("port busy" in r.getMessage() for r in warnings)
