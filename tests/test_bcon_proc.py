"""クリーンルーム BCON 別プロセス送出（JSON IPC・事前トークン認証）の検証。

他テストが ``from test_bcon_proc import _fake_spawn, _open_proc_with_scripted_ser``
で再利用できるよう、インメモリ双方向チャネルで本物の ``_worker_main`` を動かす
``_fake_spawn`` とスクリプト疑似シリアルを提供する。
"""

from __future__ import annotations

import queue
import socket
import threading
import time
from typing import Any

import pytest
from pokecon.domain.transport import bcon as _bcon, bcon_proc, bcon_worker
from pokecon.domain.transport.bcon_protocol import (
    PROTO_VER,
    T_HELLO,
    T_HELLO_ACK,
    T_PLAYER_INFO,
    T_STATUS,
    T_STATUS_REQ,
    frame_build,
)


class _MemChannel:
    """_JsonChannel と同じ send / recv / close 契約のインメモリ双方向チャネル。"""

    def __init__(
        self,
        tx: queue.Queue[dict[str, Any] | None],
        rx: queue.Queue[dict[str, Any] | None],
    ) -> None:
        self._tx = tx
        self._rx = rx
        self._closed = False

    def send(self, msg: dict[str, Any]) -> None:
        if self._closed:
            raise bcon_worker._PeerGone("closed")
        self._tx.put(msg)

    def recv(self, timeout: float | None = None) -> dict[str, Any]:
        try:
            item = self._rx.get(timeout=timeout)
        except queue.Empty as exc:
            raise bcon_worker._PeerGone("timeout") from exc
        if item is None:
            raise bcon_worker._PeerGone("EOF")
        return item

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._tx.put(None)


def _mem_channel_pair() -> tuple[_MemChannel, _MemChannel]:
    a_to_b: queue.Queue[dict[str, Any] | None] = queue.Queue()
    b_to_a: queue.Queue[dict[str, Any] | None] = queue.Queue()
    return _MemChannel(a_to_b, b_to_a), _MemChannel(b_to_a, a_to_b)


class _ThreadHandle:
    def __init__(self, thread: threading.Thread, worker_ch: _MemChannel) -> None:
        self._thread = thread
        self._worker_ch = worker_ch

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout=timeout)

    def terminate(self) -> None:
        self._worker_ch.close()


def _fake_spawn(*args: Any) -> tuple[Any, Any]:
    """``_spawn(cfg)``（および旧 2 引数呼出）互換で本物の _worker_main を起動する。"""
    cfg = args[-1] if args and isinstance(args[-1], dict) else {}
    parent_ch, worker_ch = _mem_channel_pair()
    t = threading.Thread(
        target=bcon_worker._worker_main,
        args=(worker_ch, cfg),
        name="FakeBconWorker",
        daemon=True,
    )
    t.start()
    return _ThreadHandle(t, worker_ch), parent_ch


class _FakeSerial:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.is_open = True
        self.written: list[bytes] = []
        self.baudrate = int(kwargs.get("baudrate", 1_000_000))

    def read(self, n: int = 1) -> bytes:
        _ = n
        time.sleep(0.001)
        return b""

    @property
    def in_waiting(self) -> int:
        return 0

    def write(self, data: bytes) -> int:
        self.written.append(bytes(data))
        return len(data)

    def close(self) -> None:
        self.is_open = False


class _ScriptedSer(_FakeSerial):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._chunks: list[bytes] = []
        self._lock = threading.Lock()
        self.on_write: Any = None

    def push(self, chunk: bytes) -> None:
        with self._lock:
            self._chunks.append(bytes(chunk))

    @property
    def in_waiting(self) -> int:
        with self._lock:
            return sum(len(c) for c in self._chunks)

    def read(self, n: int = 1) -> bytes:
        _ = n
        with self._lock:
            if self._chunks:
                return self._chunks.pop(0)
        return b""

    def write(self, data: bytes) -> int:
        self.written.append(bytes(data))
        if callable(self.on_write):
            self.on_write(bytes(data), self)
        return len(data)


def _open_proc_with_scripted_ser(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[bcon_proc.BconProcTransport, _ScriptedSer, threading.Event, Any]:
    created: list[_ScriptedSer] = []
    stop = threading.Event()

    def _factory(*args: Any, **kwargs: Any) -> _ScriptedSer:
        ser = _ScriptedSer(*args, **kwargs)

        def _respond(frame: bytes, s: _ScriptedSer) -> None:
            if len(frame) < 5:
                return
            ftype = frame[1]
            seq = frame[-2]
            if ftype == T_HELLO:
                s.push(frame_build(T_HELLO_ACK, bytes([PROTO_VER, 1, 2, 0]), seq))
            elif ftype == T_STATUS_REQ:
                s.push(frame_build(T_STATUS, bytes([0xC3, seq, 0, 0, 0, 0, 0]), seq))

        ser.on_write = _respond
        created.append(ser)
        return ser

    monkeypatch.setattr(_bcon.serial, "Serial", _factory)
    made = bcon_proc.BconProcTransport(_spawn=_fake_spawn)
    assert made.open(3, "COM3", 1_000_000) is True
    assert created
    return made, created[0], stop, made._proc


def test_json_channel_roundtrips_bytes_and_primitives_without_pickle() -> None:
    s1, s2 = socket.socketpair()
    c1, c2 = bcon_worker._JsonChannel(s1), bcon_worker._JsonChannel(s2)
    try:
        payload = {
            "op": "rx",
            "type": T_PLAYER_INFO,
            "payload": b"\x01\x1f",
            "seq": 7,
            "nested": [b"\xab\xcd", 123, True, None],
        }
        c1.send(payload)
        got = c2.recv(timeout=2.0)
        assert got == payload
        assert isinstance(got["payload"], bytes)
    finally:
        c1.close()
        c2.close()


def test_json_channel_raises_peer_gone_on_eof() -> None:
    s1, s2 = socket.socketpair()
    c1, c2 = bcon_worker._JsonChannel(s1), bcon_worker._JsonChannel(s2)
    c1.close()
    try:
        with pytest.raises(bcon_worker._PeerGone):
            c2.recv(timeout=1.0)
    finally:
        c2.close()


def test_proc_proxy_opens_hello_status_and_forwards_tx_rx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made, ser, _stop, _worker = _open_proc_with_scripted_ser(monkeypatch)
    try:
        assert made.is_open() is True
        assert made.hello(timeout=2.0) is True
        assert made.hello_established() is True

        rx_seen: list[tuple[int, bytes, int]] = []
        made.subscribe_rx(rx_seen.append)
        ser.push(frame_build(T_PLAYER_INFO, b"\x01\x1f", 9))

        st = made.request_status(timeout=1.0)
        assert st is not None and st["flags"] == 0xC3
        deadline = time.monotonic() + 2.0
        while (
            not any(f[0] == T_PLAYER_INFO for f in rx_seen)
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert made.last_player_info() == b"\x01\x1f"

        tx_seen: list[str] = []
        made.add_listener(tx_seen.append)
        made.send_row("0 8 80 80 80 80")
        deadline = time.monotonic() + 2.0
        while not tx_seen and time.monotonic() < deadline:
            time.sleep(0.01)
        assert tx_seen == ["0 8 80 80 80 80"]
    finally:
        made.close()
    assert made.is_open() is False


def test_proc_worker_rejects_disallowed_rpc() -> None:
    parent_ch, worker_ch = _mem_channel_pair()
    t = threading.Thread(
        target=bcon_worker._worker_main, args=(worker_ch, {}), daemon=True
    )
    t.start()
    try:
        parent_ch.send(
            {"op": "call", "cid": 1, "method": "close", "args": [], "kwargs": {}}
        )
        reply = parent_ch.recv(timeout=2.0)
        assert reply["op"] == "reply" and reply["ok"] is False
        assert "disallowed" in str(reply["result"])
        parent_ch.send({"op": "stop"})
    finally:
        parent_ch.close()
        t.join(timeout=2.0)


def test_proc_imu_backpressure_merges_and_resets_on_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made, _ser, _stop, _worker = _open_proc_with_scripted_ser(monkeypatch)
    try:
        assert made.hello(timeout=2.0) is True
        # inflight が上限に達したとき mailbox へ合算される
        with made._imu_lock:
            made._imu_inflight = {1: time.monotonic(), 2: time.monotonic()}
        assert made.send_imu(10, 0, 4096, 100, 0, 0) is True
        assert made.send_imu(20, 0, 4096, 200, 0, 0) is True
        with made._imu_lock:
            assert len(made._imu_mailbox) == 2
        assert made.hold_input(True) is True
        with made._imu_lock:
            assert len(made._imu_mailbox) == 0
            assert len(made._imu_inflight) == 0
    finally:
        made.close()


def test_spawn_worker_real_subprocess_json_auth_and_close() -> None:
    """実サブプロセス起動＋事前トークン認証＋open 失敗/close クリーン終了。"""
    proc, chan = bcon_worker.spawn_worker_process({"use_len12": False})
    try:
        chan.send(
            {
                "op": "call",
                "cid": 1,
                "method": "is_open",
                "args": [],
                "kwargs": {},
            }
        )
        reply = chan.recv(timeout=5.0)
        assert reply["op"] == "reply"
        assert reply["ok"] is True
        assert reply["result"] is False
        chan.send({"op": "stop"})
    finally:
        chan.close()
        proc.join(timeout=5.0)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=2.0)
    assert not proc.is_alive()


def test_baud_hunt_rpc_timeout_scales_with_candidates() -> None:
    short = bcon_worker._baud_hunt_rpc_timeout([1000000], 0.5)
    assert short >= bcon_worker.PROC_BAUD_HUNT_MIN_TIMEOUT_S
    long = bcon_worker._baud_hunt_rpc_timeout([115200] * 20, 2.0)
    assert long > short
