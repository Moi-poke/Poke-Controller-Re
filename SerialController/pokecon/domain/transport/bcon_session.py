"""BconTransport の会話層（HELLO/PING/STATUS/BAUD/CONFIG）Mixin。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pokecon.domain.transport.bcon_protocol import (
    BAUD_TABLE,
    BOOTSEL_MAGIC,
    DEFAULT_BAUD_INDEX,
    PROTO_VER,
    RESULT_DOWNGRADED,
    RESULT_OK,
    RESULT_UNSUPPORTED,
    T_BAUD_SET,
    T_BEACON_START,
    T_BOOTSEL,
    T_COLOR_GET,
    T_COLOR_INFO,
    T_EMULATE_MODE,
    T_HELLO,
    T_HELLO_ACK,
    T_NEUTRAL,
    T_PING,
    T_PONG,
    T_RECONNECT,
    T_STATUS,
    T_STATUS_REQ,
    T_WIRED_MODE,
    BconParser,
    frame_build,
)
from pokecon.domain.transport.bcon_shared import parse_clamped_timeout

BCON_DEFAULT_BAUDRATE = BAUD_TABLE[DEFAULT_BAUD_INDEX]

# Switch-bcon の HUNT_DWELL_MS (150ms) x 4 slot に対応。
HUNT_PRIME_S = 0.7
HUNT_PRIME_GAP_S = 0.005
HUNT_QUICK_HELLO_S = 0.15
HUNT_UPGRADE_CONFIRM_S = 0.5

EMULATE_ROLE_NAMES = ("Pro Controller", "Joy-Con (L)", "Joy-Con (R)")
_STATUS_FLAG_WIRED = 0x20
# FW v0.15 等の即時 STATUS なし再起動（約500ms後）後にボーハントを始めるまでの待機。
_REBOOT_SETTLE_S = 0.6


class BconSessionMixin:
    """HELLO / PING / STATUS / BAUD / CONFIG 会話を担う Mixin。"""

    if TYPE_CHECKING:
        ser: Any
        _logger: Any
        _lock: threading.RLock
        _write_lock: threading.Lock
        _rx_lock: threading.Lock
        _rx_waiters: list[tuple[tuple[int, ...], threading.Event, dict[str, Any]]]
        _parser: BconParser
        _tx_hold: bool
        _hello_established: bool
        _last_good_baud: int
        _last_status: dict[str, int]
        _last_player_info: bytes
        _last_rumble: bytes
        _live_pending: tuple[bytes, str, bool] | None
        _live_latest: tuple[bytes, str] | None
        _live_rtt_ms: float | None
        _on_write_begin: Callable[..., None] | None
        _on_write_end: Callable[..., None] | None

        def _take_seq(self) -> int: ...
        def _current_baud(self) -> int | None: ...
        def _set_baud(self, baudrate: int) -> bool: ...
        def _ensure_rx_ready(
            self, action: str, *, quiet: bool = False, announce: bool = True
        ) -> bool: ...
        def _write_frame(
            self,
            frame: bytes,
            row_note: str,
            measure: bool,
            begin: Callable[..., None] | None,
            end: Callable[..., None] | None,
            ser: Any,
        ) -> bool: ...
        def _send_neutral_once(self) -> None: ...
        def _gui(self, msg: str, quiet: bool, *, info: bool = False) -> None: ...

    def _send_session_frame(self, type_: int, payload: bytes, row_note: str) -> bool:
        """会話系フレームを原子的に採番・組立・送出する。"""
        with self._write_lock:
            with self._lock:
                ser = self.ser
                begin = self._on_write_begin
                end = self._on_write_end
            if ser is None:
                return False
            try:
                frame = frame_build(type_, payload, self._take_seq())
            except ValueError as exc:
                self._logger.warning(f"bconフレーム組立失敗({row_note}): {exc!r}")
                return False
            return self._write_frame(frame, row_note, False, begin, end, ser)

    def _send_and_wait_frame(
        self,
        want: tuple[int, ...],
        type_: int,
        payload: bytes,
        row_note: str,
        limit: float,
        *,
        match_seq: bool = False,
        via_session_helper: bool = False,
    ) -> tuple[bool, tuple[int, bytes, int] | None]:
        """waiter を先に登録してから送信し、応答フレームを待つ。"""
        found: dict[str, Any] = {}
        done = threading.Event()
        entry = (want, done, found)
        with self._rx_lock:
            self._rx_waiters.append(entry)
        try:
            if via_session_helper and not match_seq:
                if not self._send_session_frame(type_, payload, row_note):
                    return False, None
            else:
                with self._write_lock:
                    with self._lock:
                        ser = self.ser
                        begin = self._on_write_begin
                        end = self._on_write_end
                    if ser is None:
                        return False, None
                    sent_seq = self._take_seq()
                    if match_seq:
                        found["match_seq"] = sent_seq & 0xFF
                    try:
                        frame = frame_build(type_, payload, sent_seq)
                    except ValueError as exc:
                        self._logger.warning(
                            f"bconフレーム組立失敗({row_note}): {exc!r}"
                        )
                        return False, None
                    t0 = time.perf_counter()
                    if not self._write_frame(frame, row_note, False, begin, end, ser):
                        return False, None
                    found["t0"] = t0
            if done.wait(limit):
                return True, found.get("frame")
            return True, None
        finally:
            with self._rx_lock:
                if entry in self._rx_waiters:
                    self._rx_waiters.remove(entry)

    def hello(self, timeout: float = 3.0, quiet: bool = False) -> bool:
        """HELLO(ver=4) を送り HELLO_ACK を確認する。"""
        with self._write_lock:
            with self._lock:
                self._hello_established = False
                self._live_pending = None
                self._live_latest = None
        limit = parse_clamped_timeout(timeout, nan_value=0.0, min_s=0.0, max_s=10.0)
        if limit is None:
            self._logger.warning(f"bconのhello待ちが不正です: {timeout!r}")
            return False
        if not self._ensure_rx_ready("HELLOを送りません", quiet=quiet):
            return False
        if limit <= 0.0:
            self._logger.warning("bconのHELLO待ちが0のため送らずFalseを返します。")
            return False

        deadline = time.perf_counter() + limit
        attempt = 0
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0.0:
                break
            attempt += 1
            sent_ok, got = self._send_and_wait_frame(
                (T_HELLO_ACK,),
                T_HELLO,
                bytes([PROTO_VER, 0x01]),
                "bcon:HELLO",
                min(0.5, remaining),
                via_session_helper=True,
            )
            if not sent_ok:
                self._gui("bconのHELLO送出に失敗しました。", quiet)
                return False
            if got is None:
                continue
            payload = got[1]
            if len(payload) != 4:
                self._logger.warning(f"bconのHELLO_ACK長が不正です: {len(payload)}")
                continue
            adopted, major, minor, result = (int(b) & 0xFF for b in payload)
            if adopted == PROTO_VER and result == RESULT_OK:
                with self._lock:
                    self._hello_established = True
                    rate = self._current_baud()
                    if rate is not None:
                        self._last_good_baud = rate
                self._logger.info(f"bconのHELLOが通りました(v{major}.{minor})。")
                return True
            if adopted == PROTO_VER and result == RESULT_DOWNGRADED:
                msg = (
                    f"bconがDOWNGRADEDで返しました(v{major}.{minor})。"
                    "PCはver=4専用のため入力送信を止めます。"
                )
            elif result == RESULT_UNSUPPORTED or adopted != PROTO_VER:
                msg = (
                    f"bconの版が合いません(adopted=0x{adopted:02X} v{major}.{minor} "
                    f"RESULT=0x{result:02X})。PCはver=4で送っています。入力送信を止めます。"
                )
            else:
                msg = (
                    f"bconのHELLO応答が想定外です(adopted=0x{adopted:02X} "
                    f"v{major}.{minor} RESULT=0x{result:02X})。入力送信を止めます。"
                )
            self._gui(msg, quiet)
            self._send_neutral_once()
            return False

        self._gui(
            f"bconのHELLO_ACKが来ませんでした({attempt}回再送・{limit:.1f}s)。"
            "再huntへ回してください(baud_hunt)。",
            quiet,
        )
        return False

    def ping(self, timeout: float = 1.0, quiet: bool = False) -> float | None:
        """PING を送り PONG の SEQ エコーで RTT 秒を返す。"""
        limit = parse_clamped_timeout(timeout, nan_value=0.0, min_s=0.0, max_s=5.0)
        if limit is None:
            self._logger.warning(f"bconのping待ちが不正です: {timeout!r}")
            return None
        if not self._ensure_rx_ready("PINGを送りません", quiet=quiet):
            return None
        if limit <= 0.0:
            self._logger.warning("bconのPING待ちが0のため送らずNoneを返します。")
            return None

        found: dict[str, Any] = {}
        done = threading.Event()
        entry = ((T_PONG,), done, found)
        with self._rx_lock:
            self._rx_waiters.append(entry)
        try:
            with self._write_lock:
                with self._lock:
                    ser = self.ser
                    begin = self._on_write_begin
                    end = self._on_write_end
                if ser is None:
                    return None
                sent_seq = self._take_seq()
                found["match_seq"] = sent_seq & 0xFF
                frame = frame_build(T_PING, b"", sent_seq)
                t0 = time.perf_counter()
                found["t0"] = t0
                if not self._write_frame(frame, "bcon:PING", False, begin, end, ser):
                    return None
            if done.wait(limit):
                rtt = time.perf_counter() - float(found["t0"])
                with self._lock:
                    self._live_rtt_ms = rtt * 1000.0
                return rtt
        finally:
            with self._rx_lock:
                if entry in self._rx_waiters:
                    self._rx_waiters.remove(entry)
        self._gui(f"bconのPONGが来ませんでした({limit:.1f}s)。", quiet)
        return None

    def last_status(self) -> dict[str, int]:
        with self._lock:
            return dict(self._last_status)

    def hello_established(self) -> bool:
        with self._lock:
            return bool(self._hello_established)

    def last_player_info(self) -> bytes:
        with self._lock:
            return bytes(self._last_player_info)

    def last_rumble(self) -> bytes:
        with self._lock:
            return bytes(self._last_rumble)

    def request_status(
        self, timeout: float = 1.0, quiet: bool = False
    ) -> dict[str, int] | None:
        limit = parse_clamped_timeout(timeout, nan_value=0.0, min_s=0.0, max_s=5.0)
        if limit is None:
            self._logger.warning(f"bconの状態確認待ちが不正です: {timeout!r}")
            return None
        if not self._ensure_rx_ready("状態確認を送りません", quiet=quiet):
            return None
        if limit <= 0.0:
            self._logger.warning("bconの状態確認待ちが0のため送らずNoneを返します。")
            return None
        sent_ok, frame = self._send_and_wait_frame(
            (T_STATUS,), T_STATUS_REQ, b"", "bcon:STATUS_REQ", limit
        )
        if not sent_ok:
            self._gui("bconの状態確認送出に失敗しました。", quiet)
            return None
        if frame is None:
            if self.hello_established():
                self._gui(f"bconのSTATUSが来ませんでした({limit:.1f}s)。", quiet)
            else:
                self._logger.debug(
                    f"HELLO確立前のSTATUS欠落を抑えました({limit:.1f}s)。"
                )
            return None
        return self.last_status()

    def _prime_hunt(self, seconds: float = HUNT_PRIME_S) -> None:
        """現 rate で NEUTRAL を流し、hunt 中の Pico を確定させる。"""
        end = time.perf_counter() + max(0.0, float(seconds))
        while time.perf_counter() < end:
            if not self._send_session_frame(T_NEUTRAL, b"", "bcon:HUNT"):
                return
            time.sleep(HUNT_PRIME_GAP_S)

    def baud_hunt(
        self,
        candidates: list[int] | tuple[int, ...] | None = None,
        timeout_per: float = 0.5,
    ) -> int | None:
        """last-good 先頭 + 降順 sweep で探索し、2 連続 HELLO 成功で lock する。"""
        per = parse_clamped_timeout(
            timeout_per, nan_value=0.5, min_s=0.1, max_s=2.0, fallback=0.5
        )
        assert per is not None
        if not self._ensure_rx_ready("baud huntしません"):
            return None
        if candidates is None:
            with self._lock:
                last_good = int(self._last_good_baud)
            all_rates = sorted(set(BAUD_TABLE.values()), reverse=True)
            order = [last_good] + [r for r in all_rates if r != last_good]
        else:
            try:
                raw_list = list(candidates)
            except TypeError:
                self._gui(f"bconのhunt候補が不正です: {candidates!r}", False)
                return None
            order = []
            seen: set[int] = set()
            for item in raw_list:
                try:
                    value = int(item)
                except (TypeError, ValueError):
                    continue
                rate = int(BAUD_TABLE[value]) if value in BAUD_TABLE else value
                if rate > 0 and rate not in seen:
                    order.append(rate)
                    seen.add(rate)
            if not order:
                self._gui(f"bconのhunt候補が空です: {candidates!r}", False)
                return None

        initial_rate = self._current_baud()
        was_ready = self.hello_established()
        self._logger.info(
            f"bconのbaud huntを始めます(候補={order})。STATE送出を抑えます。"
        )
        with self._write_lock:
            with self._lock:
                previous_hold = self._tx_hold
                self._tx_hold = True
                self._live_pending = None
                self._live_latest = None
        locked: int | None = None
        try:
            for rate in order:
                if not self._set_baud(rate):
                    continue
                with self._lock:
                    self._parser = BconParser()
                if not self.hello(timeout=min(per, HUNT_QUICK_HELLO_S), quiet=True):
                    self._prime_hunt()
                    if not self.hello(timeout=per, quiet=True):
                        continue
                if not self.hello(timeout=per, quiet=True):
                    continue
                with self._lock:
                    self._last_good_baud = int(rate)
                locked = int(rate)
                break
        finally:
            with self._write_lock:
                with self._lock:
                    self._tx_hold = previous_hold

        if locked is None and was_ready and initial_rate is not None:
            if self._confirm_hunted_baud(initial_rate, per) and self.hello(
                timeout=per, quiet=True
            ):
                self._gui(
                    f"探索では応答を得られませんでしたが、元の{initial_rate}bpsでHELLOを再確認しました。",
                    False,
                    info=True,
                )
                return initial_rate
        if locked is None:
            self._gui(
                f"bconのbaud huntに失敗しました(候補={order})。配線・電源を確認してください。",
                False,
            )
            return None
        return self._upgrade_hunted_baud(locked)

    def _confirm_hunted_baud(self, rate: int, timeout: float) -> bool:
        if self._current_baud() != rate:
            if not self._set_baud(rate):
                return False
            with self._lock:
                self._parser = BconParser()
        if self.hello(timeout=timeout, quiet=True):
            return True
        self._prime_hunt()
        return self.hello(timeout=timeout, quiet=True)

    def _upgrade_hunted_baud(self, locked: int) -> int | None:
        target = int(BAUD_TABLE[DEFAULT_BAUD_INDEX])
        if locked >= target:
            self._gui(
                f"bconのbaudを{locked}bpsでlockしました(2連続有効)。", False, info=True
            )
            return locked
        self._logger.info(f"bconのbaudを{locked}bpsから{target}bpsへ引き上げます。")
        if self.set_baud_index(DEFAULT_BAUD_INDEX):
            with self._lock:
                self._last_good_baud = target
            self._gui(
                f"bconのbaudを{target}bpsでlockしました({locked}bpsから引き上げ・HELLOでadopt確認)。",
                False,
                info=True,
            )
            return target
        if self._confirm_hunted_baud(locked, HUNT_UPGRADE_CONFIRM_S):
            with self._lock:
                self._last_good_baud = locked
            self._gui(
                f"bconのbaudを{locked}bpsのまま採用しました({target}bpsへ引き上げできず、旧rateでHELLO確認済み)。",
                False,
            )
            return locked
        self._gui(
            f"bconのbaudを{target}bpsへ引き上げられず、{locked}bpsでの復帰もHELLOで確認できませんでした。"
            "配線・電源を確認して再huntしてください。",
            False,
        )
        return None

    def set_baud_index(self, index: int, timeout: float = 2.0) -> bool:
        try:
            idx = int(index)
        except (TypeError, ValueError):
            self._gui(f"bconのbaud指定が不正です: {index!r}", False)
            return False
        if idx not in BAUD_TABLE:
            self._gui(f"bconのbaud指定が範囲外です: {index!r}(0-4)。", False)
            return False
        limit = parse_clamped_timeout(
            timeout, nan_value=2.0, min_s=0.2, max_s=5.0, fallback=2.0
        )
        assert limit is not None
        if not self._ensure_rx_ready("baud切替しません"):
            return False
        old_rate = self._current_baud()
        if old_rate is None:
            self._gui("bconの現在baudが取れないため切替しません。", False)
            return False
        new_rate = int(BAUD_TABLE[idx])
        if old_rate == new_rate:
            self._logger.info(f"bconのbaudは既に{new_rate}bpsです。")
            return True

        deadline = time.perf_counter() + limit
        with self._write_lock:
            with self._lock:
                previous_hold = self._tx_hold
                self._tx_hold = True
                self._live_pending = None
                self._live_latest = None
        try:
            sent_ok, frame = self._send_and_wait_frame(
                (T_STATUS,),
                T_BAUD_SET,
                bytes([idx & 0xFF]),
                "bcon:BAUD_SET",
                min(0.8, limit),
            )
            if not sent_ok:
                self._gui("bconのBAUD_SET送出に失敗しました。", False)
                return False
            if frame is None:
                self._gui("bconのBAUD_SET応答(STATUS)が来ないため切替しません。", False)
                return False
            time.sleep(0.1)
            if not self._set_baud(new_rate):
                self._gui(f"bconのhost側を{new_rate}bpsへ切替えられません。", False)
                return False
            with self._lock:
                self._parser = BconParser()
            # Core1 の guard 開始は ACK と非同期のため NEUTRAL を流して再同期する。
            self._prime_hunt(min(0.15, max(0.0, deadline - time.perf_counter())))
            remaining = deadline - time.perf_counter()
            if remaining > 0 and self.hello(timeout=remaining, quiet=True):
                with self._lock:
                    self._last_good_baud = new_rate
                self._gui(
                    f"bconのbaudを{new_rate}bpsへ切替えました"
                    "(HELLOでadopt確認。Pico側はadopt後にBCBRへ永続保存します)。",
                    False,
                    info=True,
                )
                return True
            self._set_baud(old_rate)
            with self._lock:
                self._parser = BconParser()
            self._gui(
                f"bconの新baud({new_rate}bps)でadopt確認できないため{old_rate}bpsへ戻す設定を行いました。"
                "HELLO による確認が必要です。",
                False,
            )
            return False
        finally:
            with self._write_lock:
                with self._lock:
                    self._tx_hold = previous_hold

    def _run_status_command(
        self,
        *,
        frame_type: int,
        payload: bytes,
        row_note: str,
        timeout: float,
        default_timeout: float,
        not_ready_action: str,
        timeout_label: str,
        send_fail_msg: str | None = None,
        retry: bool = False,
    ) -> bool:
        limit = parse_clamped_timeout(
            timeout,
            nan_value=default_timeout,
            min_s=0.1,
            max_s=5.0,
            fallback=default_timeout,
        )
        assert limit is not None
        if not self._ensure_rx_ready(not_ready_action):
            return False
        if retry:
            if not self._send_until_status(frame_type, payload, limit, row_note):
                self._gui(f"{timeout_label}({limit:.1f}s)。", False)
                return False
            return True
        sent_ok, frame = self._send_and_wait_frame(
            (T_STATUS,), frame_type, payload, row_note, limit
        )
        if not sent_ok:
            if send_fail_msg:
                self._gui(send_fail_msg, False)
            return False
        if frame is None:
            self._gui(f"{timeout_label}({limit:.1f}s)。", False)
            return False
        return True

    def _run_reboot_mode_command(
        self,
        *,
        frame_type: int,
        payload: bytes,
        row_note: str,
        timeout: float,
        not_ready_action: str,
        send_fail_msg: str,
        timeout_label: str,
        expected_wired: bool | None = None,
    ) -> tuple[bool, bool]:
        limit = parse_clamped_timeout(
            timeout, nan_value=1.0, min_s=0.1, max_s=5.0, fallback=1.0
        )
        assert limit is not None
        if not self._ensure_rx_ready(not_ready_action):
            return False, False
        sent_ok, frame = self._send_and_wait_frame(
            (T_STATUS,), frame_type, payload, row_note, limit
        )
        if not sent_ok:
            self._gui(send_fail_msg, False)
            return False, False
        if frame is not None:
            with self._lock:
                self._hello_established = False
            return True, False
        # FW v0.15 等は即時 STATUS なしで約 500ms 後に自発再起動するため待機後に再探索。
        with self._lock:
            self._hello_established = False
        time.sleep(_REBOOT_SETTLE_S)
        if self.baud_hunt() is not None:
            st = self.request_status(timeout=0.5, quiet=True)
            if expected_wired is None:
                return True, True
            if (
                st is not None
                and bool(int(st.get("flags", 0)) & _STATUS_FLAG_WIRED) == expected_wired
            ):
                return True, True
        self._gui(f"{timeout_label}({limit:.1f}s)。", False)
        return False, False

    def set_wired_mode(self, enable: bool, timeout: float = 1.0) -> bool:
        flag = bool(enable)
        mode_label = "有線" if flag else "無線"
        ok, recovered = self._run_reboot_mode_command(
            frame_type=T_WIRED_MODE,
            payload=bytes([0x01 if flag else 0x00]),
            row_note="bcon:WIRED_MODE",
            timeout=timeout,
            not_ready_action=f"{mode_label}切替しません",
            send_fail_msg=f"bconの{mode_label}切替送出に失敗しました。",
            timeout_label=f"bconの{mode_label}切替応答が来ませんでした",
            expected_wired=flag,
        )
        if not ok:
            return False
        if recovered:
            note = f"bconを{mode_label}へ切替えました（再起動後の復帰を確認）。"
        elif flag:
            note = (
                "bconを有線へ切替えました。Flash保存・約500ms後自発再起動します。"
                "再起動中のSTATE送出は止め、復帰後に再HELLOからやり直してください。"
            )
        else:
            note = (
                "bconを無線へ切替えました。Flash保存・約500ms後自発再起動します。"
                "再起動中のSTATE送出は止め、復帰後に再HELLOからやり直してください。"
            )
        self._gui(note, False, info=recovered)
        return True

    def set_emulate_mode(self, role: int, timeout: float = 1.0) -> bool:
        try:
            role_value = int(role)
        except (TypeError, ValueError):
            role_value = -1
        if role_value not in (0, 1, 2):
            self._gui(f"bconの種別切替は0-2で指定してください: {role!r}", False)
            return False
        ok, recovered = self._run_reboot_mode_command(
            frame_type=T_EMULATE_MODE,
            payload=bytes([role_value]),
            row_note="bcon:EMULATE_MODE",
            timeout=timeout,
            not_ready_action="種別切替しません",
            send_fail_msg="bconの種別切替送出に失敗しました。",
            timeout_label="bconの種別切替応答が来ませんでした",
        )
        if not ok:
            return False
        name = EMULATE_ROLE_NAMES[role_value]
        if recovered:
            note = f"bconを{name}へ切替えました（再起動後の復帰を確認）。"
        else:
            note = (
                f"bconを{name}へ切替えました。Flash保存・約500ms後自発再起動します。"
                "再起動中のSTATE送出は止め、復帰後に再HELLOからやり直してください。"
            )
        self._gui(note, False, info=recovered)
        return True

    def _send_until_status(
        self, type_: int, payload: bytes, limit: float, label: str
    ) -> bool:
        found: dict[str, Any] = {}
        done = threading.Event()
        entry = ((T_STATUS,), done, found)
        with self._rx_lock:
            self._rx_waiters.append(entry)
        try:
            deadline = time.monotonic() + limit
            while not done.is_set():
                if time.monotonic() >= deadline:
                    return False
                if not self._send_session_frame(type_, payload, label):
                    return False
                done.wait(0.08)
            return True
        finally:
            with self._rx_lock:
                if entry in self._rx_waiters:
                    self._rx_waiters.remove(entry)

    def request_bootsel(self, timeout: float = 1.0) -> bool:
        if not self._run_status_command(
            frame_type=T_BOOTSEL,
            payload=bytes([BOOTSEL_MAGIC]),
            row_note="bcon:BOOTSEL",
            timeout=timeout,
            default_timeout=1.0,
            not_ready_action="BOOTSEL要求しません",
            timeout_label="bconのBOOTSEL応答が来ませんでした",
            retry=True,
        ):
            return False
        self._logger.info("bconへBOOTSEL突入を要求しました。")
        return True

    def request_reconnect(self, timeout: float = 1.0) -> bool:
        if not self._run_status_command(
            frame_type=T_RECONNECT,
            payload=b"",
            row_note="bcon:RECONNECT",
            timeout=timeout,
            default_timeout=1.0,
            not_ready_action="再接続要求しません",
            timeout_label="bconの再接続応答が来ませんでした",
            retry=True,
        ):
            return False
        self._logger.info("bconへ再接続を要求しました。")
        return True

    def send_config(self, type_: int, payload: bytes) -> bool:
        try:
            kind = int(type_) & 0xFF
            body = bytes(payload)
        except (TypeError, ValueError):
            return False
        return self._send_session_frame(kind, body, f"bcon:0x{kind:02X}")

    def request_color(self, timeout: float = 1.0) -> bytes | None:
        limit = parse_clamped_timeout(
            timeout, nan_value=1.0, min_s=0.0, max_s=5.0, fallback=1.0
        )
        assert limit is not None
        if limit <= 0.0 or not self._ensure_rx_ready("", announce=False):
            return None
        sent_ok, frame = self._send_and_wait_frame(
            (T_COLOR_INFO,), T_COLOR_GET, b"", "bcon:COLOR_GET", limit
        )
        if not sent_ok or frame is None:
            return None
        payload = bytes(frame[1])
        return payload if len(payload) == 12 else None

    def send_beacon(self, timeout: float = 2.0) -> dict[str, int] | None:
        if not self._run_status_command(
            frame_type=T_BEACON_START,
            payload=b"",
            row_note="bcon:BEACON_START",
            timeout=timeout,
            default_timeout=2.0,
            not_ready_action="BEACONを送りません",
            send_fail_msg="bconのBEACON送出に失敗しました。",
            timeout_label="bconのBEACON応答が来ませんでした",
        ):
            return None
        return self.last_status()
