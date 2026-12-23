"""別プロセス BCON 送出の親側プロキシ（JSON IPC・pickle 不使用）。

120Hz STATE / 200Hz IMU のシリアル送出を子プロセスへ隔離しつつ、
``BconTransport`` と同一の公開メソッドを提供する。
"""

from __future__ import annotations

import atexit
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable
from logging import DEBUG, NullHandler, getLogger
from typing import Any

from pokecon.domain.transport.base import BCON_STATE, Transport
from pokecon.domain.transport.bcon_protocol import (
    T_PLAYER_INFO,
    T_RUMBLE,
    T_STATUS,
)
from pokecon.domain.transport.bcon_shared import (
    IMU_INTERVAL_S,
    add_unique_listener,
    clamp_imu_tuple,
    decode_status_payload,
    imu_combine,
    normalize_live_stats,
    notify_imu_listeners,
    notify_tx_listeners,
    precise_timer,
    remove_registered_listener,
    zero_live_stats,
    zero_status,
)
from pokecon.domain.transport.bcon_worker import (
    PROC_IMU_INFLIGHT_MAX as PROC_IMU_INFLIGHT_MAX,
    PROC_IMU_MERGE_MAX as PROC_IMU_MERGE_MAX,
    PROC_IMU_WINDOW_S as PROC_IMU_WINDOW_S,
    PROC_PRESET_DESCRIPTION as PROC_PRESET_DESCRIPTION,
    PROC_PRESET_NAME as PROC_PRESET_NAME,
    PROC_RPC_MARGIN_S as PROC_RPC_MARGIN_S,
    _ALLOWED_CALLS as _ALLOWED_CALLS,
    _JsonChannel,
    _PeerGone,
    _ProcessHandle,
    _baud_hunt_rpc_timeout as _baud_hunt_rpc_timeout,
    spawn_worker_process,
)

ImuSample = tuple[int, int, int, int, int, int]


def _atexit_close(ref: weakref.ReferenceType[BconProcTransport]) -> None:
    obj = ref()
    if obj is not None:
        obj.close()


class BconProcTransport(Transport):
    """別プロセス BCON の親側プロキシ。"""

    is_open_is_local = False
    name = PROC_PRESET_NAME
    capability = BCON_STATE
    auto_start_live_worker = False

    def __init__(
        self, logger: Any = None, use_len12: bool = False, _spawn: Any = None
    ) -> None:
        self._logger = logger if logger is not None else getLogger(__name__)
        if logger is None:
            self._logger.addHandler(NullHandler())
            self._logger.setLevel(DEBUG)
            self._logger.propagate = True

        self.use_len12 = bool(use_len12)
        self._spawn_fn = _spawn if _spawn is not None else spawn_worker_process
        self._lock = threading.RLock()
        self._proc: _ProcessHandle | None = None
        self._chan: _JsonChannel | None = None
        self._dispatch_thread: threading.Thread | None = None
        self._dispatch_stop = threading.Event()

        self._opened = False
        self._dead = False
        self._last_open_error = ""

        # RPC 待ちテーブル
        self._rpc_lock = threading.Lock()
        self._rpc_next_id = 1
        self._rpc_pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}

        # フック・購読者・RX キャッシュ
        self._on_write_begin: Callable[..., None] | None = None
        self._on_write_end: Callable[..., None] | None = None
        self._tx_listeners: list[Callable[[str], None]] = []
        self._tx_last_note: str | None = None
        self._tx_listener_ng: set[int] = set()
        self._rx_lock = threading.Lock()
        self._rx_subs: list[Callable[[tuple[int, bytes, int]], None]] = []
        self._last_status = zero_status()
        self._last_player_info = b""
        self._last_rumble = b""

        # 親側 200Hz IMU ループ + inflight/合算バックプレッシャ
        self._imu_lock = threading.Lock()
        self._imu_listeners: list[Callable[[ImuSample], None]] = []
        self._imu_stop: threading.Event | None = None
        self._imu_thread: threading.Thread | None = None
        self._imu_gen = 0
        self._imu_owner = ""
        self._imu_hold = False
        self._imu_seq = 0
        self._imu_inflight: dict[int, float] = {}
        self._imu_mailbox: deque[ImuSample] = deque()
        self._imu_sent = 0
        self._imu_dropped = 0

        atexit.register(_atexit_close, weakref.ref(self))

    # -- プロセス・ディスパッチ管理 -----------------------------------------

    def _clear_rx_cache(self) -> None:
        with self._lock:
            self._last_status = zero_status()
            self._last_player_info = b""
            self._last_rumble = b""

    def _mark_dead(self, reason: str = "") -> None:
        with self._lock:
            self._dead = True
            self._opened = False
            self._clear_rx_cache()
        if reason:
            self._logger.warning(f"bconワーカー切断: {reason}")
        self._reset_imu_delivery()
        with self._rpc_lock:
            for event, box in self._rpc_pending.values():
                box.setdefault("ok", False)
                box.setdefault("result", reason or "worker dead")
                event.set()
            self._rpc_pending.clear()

    def _spawn_worker(self) -> bool:
        cfg = {"use_len12": self.use_len12}
        try:
            proc, chan = self._spawn_fn(cfg)
        except Exception as exc:
            msg = f"bconワーカープロセスを起動できませんでした: {exc}"
            self._logger.warning(msg)
            with self._lock:
                self._last_open_error = msg
            return False
        self._dispatch_stop.clear()
        with self._lock:
            self._proc = proc
            self._chan = chan
            self._dead = False
            t = threading.Thread(
                target=self._dispatch_loop,
                args=(chan,),
                name="BconProcDispatch",
                daemon=True,
            )
            self._dispatch_thread = t
            t.start()
        return True

    def _terminate_worker(self) -> None:
        with self._lock:
            chan = self._chan
            proc = self._proc
            disp = self._dispatch_thread
            self._chan = None
            self._proc = None
            self._dispatch_thread = None
            self._dispatch_stop.set()
        if chan is not None:
            try:
                chan.send({"op": "stop"})
            except _PeerGone:
                pass
            chan.close()
        if proc is not None:
            proc.join(timeout=2.0)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=2.0)
        if disp is not None and disp is not threading.current_thread():
            disp.join(timeout=1.0)
        self._reset_imu_delivery()

    def _dispatch_loop(self, chan: _JsonChannel) -> None:
        while not self._dispatch_stop.is_set():
            try:
                msg = chan.recv(timeout=None)
            except _PeerGone:
                if not self._dispatch_stop.is_set():
                    self._mark_dead("worker EOF")
                return
            except Exception as exc:
                self._logger.debug(f"bcon IPC受信で例外: {exc!r}")
                continue
            self._handle_event(msg)

    def _handle_event(self, msg: dict[str, Any]) -> None:
        op = msg.get("op")
        if op == "reply":
            cid = int(msg.get("cid", -1))
            with self._rpc_lock:
                entry = self._rpc_pending.pop(cid, None)
            if entry is not None:
                event, box = entry
                box["ok"] = bool(msg.get("ok", False))
                box["result"] = msg.get("result")
                event.set()
            return
        if op == "rx":
            ftype = int(msg["type"]) & 0xFF
            payload = bytes(msg["payload"])
            seq = int(msg["seq"]) & 0xFF
            with self._lock:
                if ftype == T_STATUS:
                    decoded = decode_status_payload(payload)
                    if decoded is not None:
                        self._last_status = decoded
                elif ftype == T_PLAYER_INFO:
                    self._last_player_info = payload
                elif ftype == T_RUMBLE:
                    self._last_rumble = payload
            with self._rx_lock:
                subs = list(self._rx_subs)
            frame = (ftype, payload, seq)
            for func in subs:
                try:
                    func(frame)
                except Exception:
                    self._logger.debug("rx購読者で例外", exc_info=True)
            return
        if op == "tx":
            notify_tx_listeners(
                self._lock,
                self._tx_listeners,
                self._tx_listener_ng,
                msg.get("row", ""),
                lambda: self._tx_last_note,
                lambda val: setattr(self, "_tx_last_note", val),
                self._logger.warning,
            )
            return
        if op == "hook":
            with self._lock:
                fn = (
                    self._on_write_begin
                    if msg.get("kind") == "begin"
                    else self._on_write_end
                )
            if fn is not None:
                try:
                    fn(str(msg.get("row", "")), bool(msg.get("show", False)))
                except Exception:
                    pass
            return
        if op == "log":
            text = str(msg.get("text", ""))
            if text:
                print(text)
            return
        if op == "imu_ack":
            self._on_imu_ack(int(msg.get("seq", 0)))

    def _send_raw(self, msg: dict[str, Any]) -> bool:
        with self._lock:
            chan = self._chan
            dead = self._dead
        if chan is None or dead:
            return False
        try:
            chan.send(msg)
            return True
        except _PeerGone:
            self._mark_dead("send failed")
            return False

    def _rpc(self, msg: dict[str, Any], timeout: float) -> tuple[bool, Any]:
        with self._lock:
            chan = self._chan
            dead = self._dead
        if chan is None or dead:
            return False, None
        event = threading.Event()
        box: dict[str, Any] = {}
        with self._rpc_lock:
            cid = self._rpc_next_id
            self._rpc_next_id += 1
            self._rpc_pending[cid] = (event, box)
        payload = dict(msg)
        payload["cid"] = cid
        try:
            chan.send(payload)
        except _PeerGone:
            with self._rpc_lock:
                self._rpc_pending.pop(cid, None)
            self._mark_dead("rpc send failed")
            return False, None
        if not event.wait(max(0.1, float(timeout))):
            with self._rpc_lock:
                self._rpc_pending.pop(cid, None)
            return False, None
        return bool(box.get("ok", False)), box.get("result")

    def _worker_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.is_alive() and not self._dead

    def proc_alive(self) -> bool:
        return self._worker_alive()

    def isOpened(self) -> bool:
        return self.is_open()

    def rpc_stats(self) -> dict[str, Any]:
        return {"alive": self._worker_alive(), "opened": self.is_open()}

    def _call(
        self,
        method: str,
        args: tuple[Any, ...] | list[Any] = (),
        timeout: float | None = None,
        margin: float | None = None,
    ) -> tuple[bool, Any]:
        base_timeout = 2.0 if timeout is None else float(timeout)
        extra_margin = PROC_RPC_MARGIN_S if margin is None else float(margin)
        return self._rpc(
            {"op": "call", "method": method, "args": list(args), "kwargs": {}},
            timeout=base_timeout + extra_margin,
        )

    def _call_val(
        self,
        method: str,
        args: tuple[Any, ...] | list[Any] = (),
        *,
        timeout: float | None = None,
        default: Any = None,
    ) -> Any:
        ok, result = self._call(method, tuple(args), timeout=timeout)
        return result if ok else default

    # -- Transport 基本 -----------------------------------------------------

    def last_open_error(self) -> str:
        with self._lock:
            return self._last_open_error

    def get_raw_serial(self) -> Any:
        return None

    def set_hooks(
        self,
        on_write_begin: Callable[..., None] | None = None,
        on_write_end: Callable[..., None] | None = None,
    ) -> None:
        with self._lock:
            self._on_write_begin = on_write_begin
            self._on_write_end = on_write_end

    def add_listener(self, func: Callable[[str], None]) -> bool:
        return add_unique_listener(
            self._lock, self._tx_listeners, func, self._tx_listener_ng
        )

    def remove_listener(self, func: Callable[[str], None]) -> None:
        remove_registered_listener(
            self._lock, self._tx_listeners, func, self._tx_listener_ng
        )

    def subscribe_rx(
        self, func: Callable[[tuple[int, bytes, int]], None]
    ) -> Callable[[], None]:
        with self._rx_lock:
            if func not in self._rx_subs:
                self._rx_subs.append(func)

        def _unsub() -> None:
            with self._rx_lock:
                if func in self._rx_subs:
                    self._rx_subs.remove(func)

        return _unsub

    def open(
        self,
        portNum: int,
        portName: str = "",
        baudrate: int = 1_000_000,
        **extra: Any,
    ) -> bool:
        _ = extra
        self.close()
        with self._lock:
            self._last_open_error = ""
        if not self._spawn_worker():
            return False
        ok, result = self._rpc(
            {
                "op": "open",
                "port_num": int(portNum),
                "port_name": str(portName),
                "baudrate": int(baudrate),
            },
            timeout=15.0,
        )
        if not ok or not isinstance(result, list) or len(result) < 2:
            msg = f"bconワーカーのopen応答を受けられませんでした({portName or portNum})"
            self._logger.warning(msg)
            with self._lock:
                self._last_open_error = msg
            self._terminate_worker()
            return False
        opened, err = bool(result[0]), str(result[1])
        if not opened:
            msg = err or f"bconを開けませんでした({portName or portNum})"
            self._logger.warning(msg)
            with self._lock:
                self._last_open_error = msg
            self._terminate_worker()
            return False
        with self._lock:
            self._opened = True
            self._dead = False
            self._clear_rx_cache()
        with self._imu_lock:
            self._imu_hold = False
        self._reset_imu_delivery()
        return True

    def close(self) -> None:
        with self._imu_lock:
            self._imu_hold = True
        self.stop_imu_loop()
        with self._lock:
            chan = self._chan
            self._opened = False
            self._clear_rx_cache()
        if chan is not None:
            self._rpc({"op": "close"}, timeout=5.0)
        self._terminate_worker()

    def is_open(self) -> bool:
        with self._lock:
            return self._opened and not self._dead

    # -- 入力・会話 API（BconTransport と同一面） ---------------------------

    def send_row(self, row: str, measure_perf: bool = True) -> bool:
        if not self.is_open():
            return False
        return self._send_raw(
            {"op": "stage", "row": str(row), "measure": bool(measure_perf)}
        )

    def flush_pending(self) -> None:
        if self.is_open():
            self._send_raw({"op": "poke"})

    def send_keyboard(self, report: bytes) -> bool:
        if not isinstance(report, (bytes, bytearray)) or len(report) != 8:
            return False
        ok, res = self._call("send_keyboard", (bytes(report),), timeout=2.0)
        return bool(ok and res is True)

    def hello(self, timeout: float = 3.0, quiet: bool = False) -> bool:
        return bool(
            self._call_val("hello", (timeout, quiet), timeout=timeout, default=False)
        )

    def hello_established(self) -> bool:
        if not self.is_open():
            return False
        return bool(self._call_val("hello_established", (), timeout=1.0, default=False))

    def ping(self, timeout: float = 1.0, quiet: bool = False) -> float | None:
        res = self._call_val("ping", (timeout, quiet), timeout=timeout, default=None)
        return float(res) if res is not None else None

    def request_status(
        self, timeout: float = 1.0, quiet: bool = False
    ) -> dict[str, int] | None:
        res = self._call_val(
            "request_status", (timeout, quiet), timeout=timeout, default=None
        )
        return dict(res) if isinstance(res, dict) else None

    def request_color(self, timeout: float = 1.0) -> bytes | None:
        res = self._call_val("request_color", (timeout,), timeout=timeout, default=None)
        return bytes(res) if isinstance(res, (bytes, bytearray)) else None

    def last_status(self) -> dict[str, int]:
        with self._lock:
            return dict(self._last_status)

    def last_player_info(self) -> bytes:
        with self._lock:
            return bytes(self._last_player_info)

    def last_rumble(self) -> bytes:
        with self._lock:
            return bytes(self._last_rumble)

    def rx_dead(self) -> bool:
        if not self.is_open():
            return True
        return bool(self._call_val("rx_dead", (), timeout=1.0, default=True))

    def baud_hunt(
        self,
        candidates: list[int] | tuple[int, ...] | None = None,
        timeout_per: float = 0.5,
    ) -> int | None:
        limit = _baud_hunt_rpc_timeout(candidates, timeout_per)
        ok, res = self._call(
            "baud_hunt",
            (list(candidates) if candidates is not None else None, timeout_per),
            timeout=limit,
        )
        return int(res) if ok and isinstance(res, int) else None

    def set_baud_index(self, index: int, timeout: float = 2.0) -> bool:
        return bool(
            self._call_val(
                "set_baud_index", (index, timeout), timeout=timeout, default=False
            )
        )

    def set_wired_mode(self, enable: bool, timeout: float = 1.0) -> bool:
        limit = max(1.0, float(timeout)) + _baud_hunt_rpc_timeout() + 1.5
        return bool(
            self._call_val(
                "set_wired_mode", (bool(enable), timeout), timeout=limit, default=False
            )
        )

    def set_emulate_mode(self, role: int, timeout: float = 1.0) -> bool:
        limit = max(1.0, float(timeout)) + _baud_hunt_rpc_timeout() + 1.5
        return bool(
            self._call_val(
                "set_emulate_mode", (role, timeout), timeout=limit, default=False
            )
        )

    def send_beacon(self, timeout: float = 2.0) -> dict[str, int] | None:
        res = self._call_val("send_beacon", (timeout,), timeout=timeout, default=None)
        return dict(res) if isinstance(res, dict) else None

    def send_config(self, type_: int, payload: bytes) -> bool:
        return bool(
            self._call_val(
                "send_config", (int(type_), bytes(payload)), timeout=2.0, default=False
            )
        )

    def request_bootsel(self, timeout: float = 1.0) -> bool:
        return bool(
            self._call_val(
                "request_bootsel", (timeout,), timeout=timeout, default=False
            )
        )

    def request_reconnect(self, timeout: float = 1.0) -> bool:
        return bool(
            self._call_val(
                "request_reconnect", (timeout,), timeout=timeout, default=False
            )
        )

    def start_live_loop(self, interval_s: float = 1.0 / 120.0) -> bool:
        return bool(
            self._call_val("start_live_loop", (interval_s,), timeout=2.0, default=False)
        )

    def stop_live_loop(self) -> bool:
        return bool(self._call_val("stop_live_loop", (), timeout=2.0, default=False))

    def live_loop_running(self) -> bool:
        if not self.is_open():
            return False
        return bool(self._call_val("live_loop_running", (), timeout=1.0, default=False))

    def live_stats(self) -> dict[str, Any]:
        if not self.is_open():
            return zero_live_stats()
        res = self._call_val("live_stats", (), timeout=1.0, default=None)
        return normalize_live_stats(res)

    def hold_input(self, hold: bool) -> bool:
        want = bool(hold)
        with self._imu_lock:
            self._imu_hold = want
            if want:
                self._imu_mailbox.clear()
                self._imu_inflight.clear()
        if want:
            self._send_raw({"op": "imu_reset"})
        return bool(self._call_val("hold_input", (want,), timeout=2.0, default=False))

    def current_baud(self) -> int | None:
        if not self.is_open():
            return None
        res = self._call_val("current_baud", (), timeout=1.0, default=None)
        return int(res) if isinstance(res, int) else None

    def wait_rx(
        self,
        types: int | tuple[int, ...],
        timeout: float = 1.0,
    ) -> tuple[int, bytes, int] | None:
        _ = (types, timeout)
        if self._logger is not None:
            self._logger.error(
                "BconProcTransport.wait_rx は未対応です（subscribe_rx を使用）"
            )
        return None

    # -- IMU（親側 200Hz ループ＋inflight/合算バックプレッシャ） -------------

    def _reset_imu_delivery(self) -> None:
        with self._imu_lock:
            self._imu_inflight.clear()
            self._imu_mailbox.clear()

    def _on_imu_ack(self, seq: int) -> None:
        pending: ImuSample | None = None
        pending_seq = 0
        with self._imu_lock:
            self._imu_inflight.pop(int(seq), None)
            if self._imu_hold or not self._imu_mailbox:
                return
            if len(self._imu_inflight) >= PROC_IMU_INFLIGHT_MAX:
                return
            merged = imu_combine(self._imu_mailbox)
            self._imu_mailbox.clear()
            self._imu_seq += 1
            pending_seq = self._imu_seq
            self._imu_inflight[pending_seq] = time.monotonic()
            pending = merged
        if pending is not None:
            self._send_raw({"op": "imu", "sample": list(pending), "seq": pending_seq})

    def send_imu(self, ax: int, ay: int, az: int, gx: int, gy: int, gz: int) -> bool:
        if not self.is_open():
            return False
        sample = clamp_imu_tuple((ax, ay, az, gx, gy, gz))
        now = time.monotonic()
        send_seq = 0
        to_send: ImuSample | None = None
        with self._imu_lock:
            if self._imu_hold:
                return False
            expired = [
                k
                for k, t0 in self._imu_inflight.items()
                if now - t0 > PROC_IMU_WINDOW_S
            ]
            for k in expired:
                self._imu_inflight.pop(k, None)
            if len(self._imu_inflight) >= PROC_IMU_INFLIGHT_MAX:
                if len(self._imu_mailbox) >= PROC_IMU_MERGE_MAX:
                    self._imu_mailbox.popleft()
                self._imu_mailbox.append(sample)
                return True
            if self._imu_mailbox:
                self._imu_mailbox.append(sample)
                to_send = imu_combine(self._imu_mailbox)
                self._imu_mailbox.clear()
            else:
                to_send = sample
            self._imu_seq += 1
            send_seq = self._imu_seq
            self._imu_inflight[send_seq] = now
        ok = self._send_raw({"op": "imu", "sample": list(to_send), "seq": send_seq})
        if ok:
            notify_imu_listeners(self._imu_lock, self._imu_listeners, sample)
        else:
            with self._imu_lock:
                self._imu_inflight.pop(send_seq, None)
        return ok

    def add_imu_listener(self, func: Callable[[ImuSample], None]) -> bool:
        return add_unique_listener(self._imu_lock, self._imu_listeners, func)

    def remove_imu_listener(self, func: Callable[[ImuSample], None]) -> None:
        remove_registered_listener(self._imu_lock, self._imu_listeners, func)

    def start_imu_loop(
        self,
        source: Callable[[], ImuSample | None],
        interval_s: float = IMU_INTERVAL_S,
        *,
        replace: bool = False,
        owner: str = "",
    ) -> bool:
        src: Any = source
        if not callable(src):
            return False
        with self._imu_lock:
            alive = self._imu_thread is not None and self._imu_thread.is_alive()
            if alive and not replace:
                return False
            if self._imu_stop is not None:
                self._imu_stop.set()
            self._imu_gen += 1
            gen = self._imu_gen
            stop = threading.Event()
            self._imu_stop = stop
            self._imu_owner = str(owner)
            self._imu_hold = False
            t = threading.Thread(
                target=self._imu_loop_run,
                args=(gen, stop, source, max(0.001, float(interval_s))),
                name="bcon-proc-imu-loop",
                daemon=True,
            )
            self._imu_thread = t
            t.start()
        return True

    def stop_imu_loop(self, *, owner: str = "") -> bool:
        with self._imu_lock:
            if owner and self._imu_owner and self._imu_owner != owner:
                return False
            stop = self._imu_stop
            t = self._imu_thread
            if stop is not None:
                stop.set()
            self._imu_gen += 1
            self._imu_owner = ""
        if t is not None and t is not threading.current_thread():
            t.join(timeout=0.5)
        with self._imu_lock:
            if self._imu_thread is t and (t is None or not t.is_alive()):
                self._imu_thread = None
                self._imu_stop = None
            return self._imu_thread is None

    def imu_loop_running(self) -> bool:
        with self._imu_lock:
            return self._imu_thread is not None and self._imu_thread.is_alive()

    def imu_loop_owner(self) -> str:
        with self._imu_lock:
            return self._imu_owner

    def imu_stats(self) -> dict[str, int]:
        with self._imu_lock:
            return {
                "sent": self._imu_sent,
                "dropped": self._imu_dropped,
            }

    def _imu_loop_run(
        self,
        gen: int,
        stop: threading.Event,
        source: Callable[[], ImuSample | None],
        interval_s: float,
    ) -> None:
        precise_timer(True)
        try:
            next_t = time.perf_counter()
            while not stop.is_set():
                with self._imu_lock:
                    if self._imu_gen != gen:
                        return
                try:
                    sample = source()
                except Exception as exc:
                    self._logger.debug(f"IMU sourceで例外: {exc!r}")
                    sample = None
                if sample is not None:
                    self.send_imu(*sample)
                next_t += interval_s
                wait_s = next_t - time.perf_counter()
                if wait_s > 0:
                    stop.wait(wait_s)
                else:
                    next_t = time.perf_counter()
        finally:
            precise_timer(False)
