"""bcon バイナリを pyserial で送る in-process 実装（RX ポンプ・120Hz/200Hz ループ統合）。

``bcon.serial.Serial`` はテストの差し替え口として維持する。
ロック順は常に ``_write_lock`` → ``_lock``（逆順取得禁止）。
"""

from __future__ import annotations

import struct
import threading
import time
from collections.abc import Callable
from logging import DEBUG, NullHandler, getLogger
from typing import Any

import serial
from pokecon.domain.procon_color import describe_bcon_errcode
from pokecon.domain.serial.bcon_mapping import (
    state_to_len8,
    state_to_len12,
    wire_row_to_state,
)
from pokecon.domain.transport.base import BCON_STATE, Transport
from pokecon.domain.transport.bcon_protocol import (
    BAUD_TABLE,
    DEFAULT_BAUD_INDEX,
    T_IMU_SAMPLE,
    T_KEYBOARD,
    T_NEUTRAL,
    T_PLAYER_INFO,
    T_PONG,
    T_RUMBLE,
    T_STATE,
    T_STATUS,
    BconParser,
    frame_build,
)
from pokecon.domain.transport.bcon_session import (
    BCON_DEFAULT_BAUDRATE as BCON_DEFAULT_BAUDRATE,
    EMULATE_ROLE_NAMES as EMULATE_ROLE_NAMES,
    HUNT_PRIME_GAP_S as HUNT_PRIME_GAP_S,
    HUNT_PRIME_S as HUNT_PRIME_S,
    HUNT_QUICK_HELLO_S as HUNT_QUICK_HELLO_S,
    HUNT_UPGRADE_CONFIRM_S as HUNT_UPGRADE_CONFIRM_S,
    BconSessionMixin,
)
from pokecon.domain.transport.bcon_shared import (
    IMU_INTERVAL_S as IMU_INTERVAL_S,
    LIVE_INTERVAL_S as LIVE_INTERVAL_S,
    add_unique_listener,
    clamp_imu_tuple,
    decode_status_payload,
    notify_imu_listeners,
    notify_tx_listeners,
    parse_clamped_timeout,
    precise_timer,
    remove_registered_listener,
    zero_status,
)

BCON_READ_TIMEOUT = 0.05
BCON_WRITE_TIMEOUT = 0.2
BconFrame = tuple[int, bytes, int]

_PACK_IMU = struct.Struct("<6h").pack
_POSTURE_TO_WIRE = (2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15)


def _s_row_to_wire_row(row: str) -> str:
    """Pico 式 S 行（姿勢空間）を Modified の wire 行へ読み替える。"""
    parts = row.strip().split()
    if len(parts) != 7 or parts[0].upper() != "S":
        raise ValueError(f"bconへ送れないS行形式です: {row!r}")
    try:
        posture = int(parts[1], 16)
    except ValueError:
        raise ValueError(f"bconへ送れないS行形式です: {row!r}") from None
    wire = 0x0003
    bits = posture & 0x3FFF
    for bit in range(14):
        if bits & (1 << bit):
            wire |= 1 << _POSTURE_TO_WIRE[bit]
    return f"{wire:x} {parts[2]} {parts[3]} {parts[4]} {parts[5]} {parts[6]}"


def _is_s_row(text: str) -> bool:
    upper = text.upper()
    return upper.startswith("S ") or upper == "S"


def decode_rumble(payload: bytes) -> tuple[int, int]:
    """RUMBLE payload（2B: 左・右 0-255）をタプルへ変換する。"""
    try:
        data = bytes(payload)
    except (TypeError, ValueError):
        return (0, 0)
    if len(data) < 2:
        return (0, 0)
    return (int(data[0]) & 0xFF, int(data[1]) & 0xFF)


class BconTransport(BconSessionMixin, Transport):
    """Switch-bcon 用シリアル直結トランスポート。"""

    is_open_is_local = True
    name = "switch-bcon-inproc"
    capability = BCON_STATE
    auto_start_live_worker = False

    def __init__(self, logger: Any = None, use_len12: bool = False) -> None:
        self._logger = logger if logger is not None else getLogger(__name__)
        if logger is None:
            self._logger.addHandler(NullHandler())
            self._logger.setLevel(DEBUG)
            self._logger.propagate = True

        self.ser: Any = None
        self.use_len12 = bool(use_len12)
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._tx_seq = 0
        self._tx_hold = False
        self._input_hold = False
        self._hello_established = False
        self._last_good_baud = int(BAUD_TABLE[DEFAULT_BAUD_INDEX])
        self._last_open_error = ""

        self._tx_listeners: list[Callable[[str], None]] = []
        self._tx_last_note: str | None = None
        self._tx_listener_ng: set[int] = set()
        self._on_write_begin: Callable[..., None] | None = None
        self._on_write_end: Callable[..., None] | None = None

        # RX 状態
        self._parser = BconParser()
        self._rx_lock = threading.Lock()
        self._rx_subs: list[Callable[[BconFrame], None]] = []
        self._rx_waiters: list[
            tuple[tuple[int, ...], threading.Event, dict[str, Any]]
        ] = []
        self._rx_stop = threading.Event()
        self._rx_thread: threading.Thread | None = None
        self._rx_dead = False
        self._rx_last_seq: int | None = None
        self._rx_seq_gap = 0
        self._last_status = zero_status()
        self._last_player_info = b""
        self._last_rumble = b""
        self._last_frame_by_type: dict[int, tuple[BconFrame, float]] = {}

        # 120Hz live loop 状態
        self._live_stop = threading.Event()
        self._live_wake = threading.Event()
        self._live_thread: threading.Thread | None = None
        self._live_pending: tuple[bytes, str, bool] | None = None
        self._live_latest: tuple[bytes, str] | None = None
        self._live_sent = 0
        self._live_merged = 0
        self._live_dropped = 0
        self._live_rtt_ms: float | None = None

        # 200Hz IMU loop 状態
        self._imu_lock = threading.Lock()
        self._imu_listeners: list[
            Callable[[tuple[int, int, int, int, int, int]], None]
        ] = []
        self._imu_stop: threading.Event | None = None
        self._imu_thread: threading.Thread | None = None
        self._imu_gen = 0
        self._imu_owner = ""
        self._imu_sent = 0
        self._imu_dropped = 0
        self._imu_err = 0

    # -- 基本状態・フック ---------------------------------------------------

    def _take_seq(self) -> int:
        seq = self._tx_seq & 0xFF
        self._tx_seq = (self._tx_seq + 1) & 0xFF
        return seq

    def _reset_session_state(self) -> None:
        self._parser = BconParser()
        self._hello_established = False
        self._tx_hold = False
        self._input_hold = False
        self._tx_last_note = None
        self._rx_dead = False
        self._rx_last_seq = None
        self._rx_seq_gap = 0
        self._last_status = zero_status()
        self._last_player_info = b""
        self._last_rumble = b""
        self._last_frame_by_type.clear()
        self._live_pending = None
        self._live_latest = None

    def _gui(self, msg: str, quiet: bool, *, info: bool = False) -> None:
        if quiet:
            self._logger.debug(msg)
            return
        print(msg)
        if info:
            self._logger.info(msg)
        else:
            self._logger.warning(msg)

    def _current_baud(self) -> int | None:
        with self._lock:
            ser = self.ser
        if ser is None:
            return None
        try:
            rate = int(getattr(ser, "baudrate", 0))
        except (TypeError, ValueError):
            return None
        return rate if rate > 0 else None

    def current_baud(self) -> int | None:
        return self._current_baud()

    def _set_baud(self, baudrate: int) -> bool:
        with self._lock:
            ser = self.ser
        if ser is None:
            return False
        try:
            ser.baudrate = int(baudrate)
            return True
        except Exception as exc:
            self._logger.warning(f"baudrate変更失敗({baudrate}): {exc!r}")
            return False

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

    # -- 開閉 ---------------------------------------------------------------

    def open(
        self,
        portNum: int,
        portName: str = "",
        baudrate: int = BCON_DEFAULT_BAUDRATE,
        **extra: Any,
    ) -> bool:
        _ = extra
        with self._write_lock:
            with self._lock:
                self._last_open_error = ""
        try:
            port_num = int(portNum)
            baud = int(baudrate)
        except (TypeError, ValueError):
            msg = (
                f"bconのポート/ボーレートが不正です: port={portNum!r} baud={baudrate!r}"
            )
            self._logger.warning(msg)
            with self._lock:
                self._last_open_error = msg
            return False
        if baud <= 0:
            msg = f"bconのボーレートが不正です: {baud!r}"
            self._logger.warning(msg)
            with self._lock:
                self._last_open_error = msg
            return False

        target = portName or f"COM{port_num}"
        self.close()
        try:
            ser = serial.Serial(
                port=target,
                baudrate=baud,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=BCON_READ_TIMEOUT,
                write_timeout=BCON_WRITE_TIMEOUT,
            )
        except Exception as exc:
            msg = f"bconを開けませんでした({target} @ {baud}): {exc}"
            self._logger.warning(msg)
            with self._lock:
                self._last_open_error = msg
            return False

        with self._write_lock:
            with self._lock:
                self.ser = ser
                self._reset_session_state()
                self._last_good_baud = baud
        self.start_rx_pump()
        return True

    def close(self) -> None:
        self.stop_imu_loop()
        self.stop_live_loop()
        self.stop_rx_pump()
        with self._write_lock:
            with self._lock:
                ser = self.ser
                self.ser = None
                self._reset_session_state()
        if ser is not None:
            try:
                ser.close()
            except Exception as exc:
                self._logger.debug(f"serial.closeで例外: {exc!r}")

    def is_open(self) -> bool:
        with self._lock:
            ser = self.ser
        if ser is None:
            return False
        return bool(getattr(ser, "is_open", True))

    def hold_input(self, hold: bool) -> bool:
        want = bool(hold)
        with self._write_lock:
            with self._lock:
                if not want and not self._hello_established:
                    return False
                self._input_hold = want
                if want:
                    self._live_pending = None
                    self._live_latest = None
        return True

    # -- 書き込み共通 -------------------------------------------------------

    def _write_frame(
        self,
        frame: bytes,
        row_note: str,
        measure: bool,
        begin: Callable[..., None] | None,
        end: Callable[..., None] | None,
        ser: Any,
    ) -> bool:
        is_input_row = not row_note.startswith("bcon:")
        if is_input_row and begin is not None:
            begin(row_note, bool(measure))
        try:
            written = ser.write(frame)
        except Exception as exc:
            self._logger.warning(f"bcon書込失敗({row_note}): {exc!r}")
            return False
        if written is not None and int(written) != len(frame):
            self._logger.warning(f"bcon短書込({row_note}): {written}/{len(frame)}")
            return False
        if is_input_row and end is not None:
            end(row_note, bool(measure))
        if is_input_row:
            notify_tx_listeners(
                self._lock,
                self._tx_listeners,
                self._tx_listener_ng,
                row_note,
                lambda: self._tx_last_note,
                lambda val: setattr(self, "_tx_last_note", val),
                self._logger.warning,
            )
        return True

    def _send_neutral_once(self) -> None:
        self._send_session_frame(T_NEUTRAL, b"", "bcon:NEUTRAL")

    # -- 入力送信（STATE / KEYBOARD / IMU） ---------------------------------

    def _can_send_input(self) -> bool:
        return not self._tx_hold and not self._input_hold and self._hello_established

    def _encode_state_payload(self, row: str) -> bytes | None:
        text = row.strip()
        if not text:
            return None
        wire_row = _s_row_to_wire_row(text) if _is_s_row(text) else text
        state = wire_row_to_state(wire_row)
        return state_to_len12(state) if self.use_len12 else state_to_len8(state)

    def send_row(self, row: str, measure_perf: bool = True) -> bool:
        try:
            payload = self._encode_state_payload(row)
        except ValueError as exc:
            self._logger.warning(str(exc))
            return False
        if payload is None:
            return False

        if self.live_loop_running():
            with self._lock:
                if not self._can_send_input():
                    self._live_dropped += 1
                    return False
                if self._live_pending is not None:
                    self._live_merged += 1
                self._live_pending = (payload, row, bool(measure_perf))
                self._live_latest = (payload, row)
            self._live_wake.set()
            return True

        with self._lock:
            if not self._can_send_input():
                self._live_dropped += 1
                return False
        with self._write_lock:
            with self._lock:
                if not self._can_send_input():
                    self._live_dropped += 1
                    return False
                ser = self.ser
                begin = self._on_write_begin
                end = self._on_write_end
            if ser is None:
                return False
            frame = frame_build(T_STATE, payload, self._take_seq())
            ok = self._write_frame(frame, row, measure_perf, begin, end, ser)
            if ok:
                with self._lock:
                    self._live_sent += 1
                    self._live_latest = (payload, row)
            return ok

    def flush_pending(self) -> None:
        if self.live_loop_running():
            self._live_wake.set()

    def send_keyboard(self, report: bytes) -> bool:
        if not isinstance(report, (bytes, bytearray)) or len(report) != 8:
            self._logger.warning(f"KEYBOARDレポートが不正です: {type(report).__name__}")
            return False
        body = bytes(report)
        with self._lock:
            if not self._can_send_input():
                return False
        with self._write_lock:
            with self._lock:
                if not self._can_send_input():
                    return False
                ser = self.ser
                begin = self._on_write_begin
                end = self._on_write_end
            if ser is None:
                return False
            frame = frame_build(T_KEYBOARD, body, self._take_seq())
            return self._write_frame(frame, "bcon:KEYBOARD", False, begin, end, ser)

    def send_imu(self, ax: int, ay: int, az: int, gx: int, gy: int, gz: int) -> bool:
        sample = clamp_imu_tuple((ax, ay, az, gx, gy, gz))
        payload = _PACK_IMU(*sample)
        with self._lock:
            if not self._can_send_input():
                self._imu_dropped += 1
                return False
        with self._write_lock:
            with self._lock:
                if not self._can_send_input():
                    self._imu_dropped += 1
                    return False
                ser = self.ser
                begin = self._on_write_begin
                end = self._on_write_end
            if ser is None:
                return False
            frame = frame_build(T_IMU_SAMPLE, payload, self._take_seq())
            ok = self._write_frame(frame, "bcon:IMU", False, begin, end, ser)
        if ok:
            with self._imu_lock:
                self._imu_sent += 1
            notify_imu_listeners(self._imu_lock, self._imu_listeners, sample)
        else:
            with self._imu_lock:
                self._imu_err += 1
        return ok

    # -- 120Hz live loop ----------------------------------------------------

    def start_live_loop(self, interval_s: float = LIVE_INTERVAL_S) -> bool:
        with self._lock:
            if self._live_thread is not None and self._live_thread.is_alive():
                return True
            self._live_stop.clear()
            self._live_wake.clear()
            t = threading.Thread(
                target=self._live_loop_run,
                args=(max(0.001, float(interval_s)),),
                name="BconLive120",
                daemon=True,
            )
            self._live_thread = t
            t.start()
        return True

    def stop_live_loop(self) -> bool:
        with self._lock:
            t = self._live_thread
            self._live_stop.set()
            self._live_wake.set()
        if t is not None and t is not threading.current_thread():
            t.join(timeout=1.0)
        with self._lock:
            if self._live_thread is t and (t is None or not t.is_alive()):
                self._live_thread = None
            return self._live_thread is None

    def live_loop_running(self) -> bool:
        with self._lock:
            return self._live_thread is not None and self._live_thread.is_alive()

    def live_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "sent": self._live_sent,
                "merged": self._live_merged,
                "dropped": self._live_dropped,
                "seq_gap": self._rx_seq_gap,
                "err_crc": int(self._last_status.get("err_crc", 0)),
                "err_drop": int(self._last_status.get("err_drop", 0)),
                "rtt_ms": self._live_rtt_ms,
            }

    def _live_loop_run(self, interval_s: float) -> None:
        last_sent_at = 0.0
        while not self._live_stop.is_set():
            self._live_wake.wait(timeout=interval_s)
            self._live_wake.clear()
            if self._live_stop.is_set():
                break
            now = time.perf_counter()
            with self._write_lock:
                with self._lock:
                    if not self._can_send_input():
                        continue
                    item = self._live_pending
                    if item is not None:
                        self._live_pending = None
                        payload, row_note, measure = item
                    elif (
                        self._live_latest is not None
                        and now - last_sent_at >= interval_s * 0.5
                    ):
                        # Windows 待ちジッタ（±1ms）で実効 120Hz が半減しないよう 0.5 周期で再送。
                        payload, row_note = self._live_latest
                        measure = False
                    else:
                        continue
                    ser = self.ser
                    begin = self._on_write_begin
                    end = self._on_write_end
                if ser is None:
                    continue
                frame = frame_build(T_STATE, payload, self._take_seq())
                ok = self._write_frame(frame, row_note, measure, begin, end, ser)
                if ok:
                    last_sent_at = time.perf_counter()
                    with self._lock:
                        self._live_sent += 1

    # -- 200Hz IMU loop -----------------------------------------------------

    def add_imu_listener(
        self, func: Callable[[tuple[int, int, int, int, int, int]], None]
    ) -> bool:
        return add_unique_listener(self._imu_lock, self._imu_listeners, func)

    def remove_imu_listener(
        self, func: Callable[[tuple[int, int, int, int, int, int]], None]
    ) -> None:
        remove_registered_listener(self._imu_lock, self._imu_listeners, func)

    def start_imu_loop(
        self,
        source: Callable[[], tuple[int, int, int, int, int, int] | None],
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
            stopping = self._imu_stop is not None and self._imu_stop.is_set()
            if alive and not replace and not stopping:
                return True
            if self._imu_stop is not None:
                self._imu_stop.set()
            self._imu_gen += 1
            gen = self._imu_gen
            stop = threading.Event()
            self._imu_stop = stop
            self._imu_owner = str(owner)
            t = threading.Thread(
                target=self._imu_loop_run,
                args=(gen, stop, source, max(0.001, float(interval_s))),
                name="bcon-imu-loop",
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
        source: Callable[[], tuple[int, int, int, int, int, int] | None],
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
                    with self._imu_lock:
                        self._imu_err += 1
                    sample = None
                with self._imu_lock:
                    if self._imu_gen != gen or stop.is_set():
                        return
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

    # -- RX ポンプ / 分配 ---------------------------------------------------

    def subscribe_rx(self, func: Callable[[BconFrame], None]) -> Callable[[], None]:
        with self._rx_lock:
            if func not in self._rx_subs:
                self._rx_subs.append(func)

        def _unsub() -> None:
            with self._rx_lock:
                if func in self._rx_subs:
                    self._rx_subs.remove(func)

        return _unsub

    def rx_dead(self) -> bool:
        return bool(self._rx_dead)

    def rx_pump_running(self) -> bool:
        with self._rx_lock:
            return self._rx_thread is not None and self._rx_thread.is_alive()

    def start_rx_pump(self) -> bool:
        with self._rx_lock:
            if self._rx_thread is not None and self._rx_thread.is_alive():
                return True
            if self.ser is None:
                return False
            self._rx_stop.clear()
            self._rx_dead = False
            t = threading.Thread(target=self._rx_loop, name="BconRxPump", daemon=True)
            self._rx_thread = t
            t.start()
        return True

    def stop_rx_pump(self) -> None:
        with self._rx_lock:
            t = self._rx_thread
            self._rx_stop.set()
        if t is not None and t is not threading.current_thread():
            t.join(timeout=0.5)
        with self._rx_lock:
            if self._rx_thread is t:
                self._rx_thread = None

    def _ensure_rx_ready(
        self, action: str, *, quiet: bool = False, announce: bool = True
    ) -> bool:
        if not self.is_open():
            if announce and action:
                self._gui(f"bconが開いていないため{action}。", quiet)
            return False
        if not self.rx_pump_running() and not self.start_rx_pump():
            if announce and action:
                self._gui(f"bconの受信を開始できないため{action}。", quiet)
            return False
        return True

    def wait_rx(
        self,
        types: int | tuple[int, ...],
        timeout: float = 1.0,
    ) -> BconFrame | None:
        want = (types,) if isinstance(types, int) else tuple(types)
        limit = parse_clamped_timeout(timeout, nan_value=0.0, min_s=0.0, max_s=10.0)
        if limit is None or limit <= 0.0:
            return None
        found: dict[str, Any] = {}
        done = threading.Event()
        entry = (want, done, found)
        with self._rx_lock:
            self._rx_waiters.append(entry)
        try:
            return found.get("frame") if done.wait(limit) else None
        finally:
            with self._rx_lock:
                if entry in self._rx_waiters:
                    self._rx_waiters.remove(entry)

    def _note_rx_seq(self, seq: int) -> None:
        seq_b = int(seq) & 0xFF
        with self._lock:
            if self._rx_last_seq is not None and seq_b != (
                (self._rx_last_seq + 1) & 0xFF
            ):
                self._rx_seq_gap += 1
            self._rx_last_seq = seq_b

    def _note_status_frame(self, payload: bytes) -> None:
        decoded = decode_status_payload(payload)
        if decoded is None:
            return
        with self._lock:
            old_err = int(self._last_status.get("errcode", 0))
            self._last_status = decoded
        errcode = decoded["errcode"]
        if errcode != 0 and errcode != old_err:
            desc = describe_bcon_errcode(errcode)
            if not self.hello_established():
                self._logger.debug(
                    f"HELLO確立前のSTATUS異常を抑えました(errcode=0x{errcode:02X} {desc})"
                )
                return
            msg = (
                f"bconのSTATUS異常を検出しました(errcode=0x{errcode:02X} {desc} "
                f"flags=0x{decoded['flags']:02X} err_crc={decoded['err_crc']} "
                f"err_drop={decoded['err_drop']})。正常復帰で0へ戻ります。"
            )
            print(msg)
            self._logger.warning(msg)

    def _dispatch_rx(self, frame: BconFrame) -> None:
        raw: Any = frame
        if not isinstance(raw, (tuple, list)) or len(raw) < 3:
            return
        try:
            ftype = int(raw[0]) & 0xFF
        except (TypeError, ValueError):
            return
        now = time.perf_counter()
        with self._lock:
            self._last_frame_by_type[ftype] = (frame, now)
            if ftype == T_PLAYER_INFO:
                self._last_player_info = bytes(frame[1])
            elif ftype == T_RUMBLE:
                self._last_rumble = bytes(frame[1])
        self._note_rx_seq(frame[2])
        if ftype == T_STATUS:
            self._note_status_frame(frame[1])

        with self._rx_lock:
            subs = list(self._rx_subs)
            waiters = list(self._rx_waiters)
        for func in subs:
            try:
                func(frame)
            except Exception:
                self._logger.debug("rx購読者で例外", exc_info=True)
        for want, done, found in waiters:
            if ftype not in want:
                continue
            expected_seq = found.get("match_seq")
            if expected_seq is not None and ftype == T_PONG:
                payload = frame[1]
                if len(payload) != 1 or (int(payload[0]) & 0xFF) != expected_seq:
                    continue
            found.setdefault("frame", frame)
            done.set()

    def _rx_loop(self) -> None:
        """in_waiting 先読みで RTT 量子化を避けて受信する。"""
        streak = 0
        while not self._rx_stop.is_set():
            ser = self.ser
            if ser is None:
                break
            try:
                waiting = getattr(ser, "in_waiting", None)
                if waiting is None:
                    chunk = ser.read(64)
                else:
                    available = int(waiting() if callable(waiting) else waiting)
                    if available <= 0:
                        time.sleep(0.001)
                        streak = 0
                        continue
                    chunk = ser.read(min(available, 64))
            except Exception:
                streak += 1
                if streak <= 3:
                    time.sleep(0.02)
                    continue
                self._rx_dead = True
                self._logger.error(
                    "rx読み取りが続けて失敗。ポンプを止めます", exc_info=True
                )
                print("受信が止まりました（シリアル接続を確認してください）")
                break
            streak = 0
            if not chunk:
                continue
            for frame in self._parser.feed(bytes(chunk)):
                self._dispatch_rx(frame)
