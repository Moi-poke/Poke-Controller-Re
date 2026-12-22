#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bcon_proc.py - bcon送出路の別プロセス化（Phase 2）.

IPC 層（`bcon_ipc.py`）と子ワーカー（`bcon_worker.py`）へ分離済み。
既存 import 経路およびサブプロセス起動口（`_worker_main`）互換のため
主要シンボルを再公開する。
"""

from __future__ import annotations

import atexit
import logging
import pickle
import queue
import secrets as secrets
import socket as socket
import subprocess as subprocess
import threading
import time
import weakref
from typing import Any

from pokecon.domain.transport.base import BCON_STATE, Transport
from pokecon.domain.transport.bcon import (
    IMU_INTERVAL_S as IMU_INTERVAL_S,
    BconTransport as BconTransport,
)
from pokecon.domain.transport.bcon_ipc import (
    PROC_ALIVE_POLL_S as PROC_ALIVE_POLL_S,
    PROC_BAUD_HUNT_MIN_TIMEOUT_S as PROC_BAUD_HUNT_MIN_TIMEOUT_S,
    PROC_HUNT_FIXED_S as PROC_HUNT_FIXED_S,
    PROC_HUNT_SLACK_S as PROC_HUNT_SLACK_S,
    PROC_HUNT_UPGRADE_S as PROC_HUNT_UPGRADE_S,
    PROC_IMU_BATCH_MAX as PROC_IMU_BATCH_MAX,
    PROC_IMU_CHUNKS_MAX as PROC_IMU_CHUNKS_MAX,
    PROC_IMU_INFLIGHT_MAX as PROC_IMU_INFLIGHT_MAX,
    PROC_IMU_MERGE_MAX as PROC_IMU_MERGE_MAX,
    PROC_IMU_WINDOW_S as PROC_IMU_WINDOW_S,
    PROC_PRESET_DESCRIPTION as PROC_PRESET_DESCRIPTION,
    PROC_PRESET_NAME as PROC_PRESET_NAME,
    PROC_RPC_MARGIN_S as PROC_RPC_MARGIN_S,
    _ALLOWED_CALLS as _ALLOWED_CALLS,
    _NO_IMU as _NO_IMU,
    _PeerGone as _PeerGone,
    _PopenHandle as _PopenHandle,
    _QueueLogWriter as _QueueLogWriter,
    _SocketQueue as _SocketQueue,
    _baud_hunt_rpc_timeout as _baud_hunt_rpc_timeout,
    _default_spawn as _default_spawn,
    _enable_tcp_nodelay as _enable_tcp_nodelay,
    _imu_plan_for_worker as _imu_plan_for_worker,
    _pack_frame as _pack_frame,
    _picklable as _picklable,
    _queue_get_nowait as _queue_get_nowait,
    _recv_framed as _recv_framed,
)
from pokecon.domain.transport.bcon_proc_imu import BconProcImuMixin
from pokecon.domain.transport.bcon_protocol import (
    T_PLAYER_INFO,
    T_RUMBLE,
    T_STATUS,
)
from pokecon.domain.transport.bcon_shared import (
    add_unique_listener,
    normalize_live_stats,
    normalize_status,
    notify_tx_listeners,
    remove_registered_listener,
    zero_status,
)
from pokecon.domain.transport.bcon_worker import _worker_main as _worker_main


class BconProcTransport(BconProcImuMixin, Transport):
    """別プロセスbconの親側プロキシ。操作面は本家と同一にする。

    Sender・BconSetup・スクリプトは本家と同じ呼び方で使える。
    子が死んだ呼出しは安全既定値（False/None/空）で返し、落とさない。
    """

    name = "switch-bcon"
    capability = BCON_STATE
    auto_start_live_worker = False
    #: is_open は子プロセスへの同期往復（timeout 付き）なので、8ms の送出
    #: ループからは問い合わせさせない（周期が崩れる）。
    is_open_is_local = False

    def __init__(
        self,
        logger: Any = None,
        use_len12: bool = False,
        _spawn: Any = None,
    ) -> None:
        self._logger = logger
        self._use_len12 = bool(use_len12)
        self._spawn = _spawn or _default_spawn
        self._worker: Any = None
        self._cmd_q: Any = None
        self._evt_q: Any = None
        self._call_seq = 0
        self._pending: dict[Any, tuple[threading.Event, dict]] = {}
        self._pending_lock = threading.Lock()
        self._subs: list[Any] = []
        self._subs_lock = threading.Lock()
        # 送信行の聞き手（入力ログ・記録・モニタ用）。本家と同一規律。
        self._tx_listeners: list[Any] = []
        self._tx_listener_ng: set[int] = set()
        # 直前に配った行。同一行の再送を削る基準。開き直しで戻す。
        self._tx_last_note: str | None = None
        self._hook_begin: Any = None
        self._hook_end: Any = None
        self._dispatch_thread: Any = None
        self._dispatch_stop = threading.Event()
        self._open_error: str | None = None
        self._opened = False
        self._dead = False
        # 常時計測の素朴な数え（H1切り分け用・永置）。
        # int/float/perf_counterだけで、per-frameのI/Oはしない。
        self._rpc_count = 0
        self._rpc_last_ms = 0.0
        self._rpc_max_ms = 0.0
        self._rpc_last_method = ""
        self._rpc_log_t = 0.0
        self._rx_fanout_total = 0
        self._rx_fanout_last = 0
        self._rx_cache_lock = threading.Lock()
        self._cached_status: dict[str, int] | None = None
        self._cached_player_info: bytes | None = None
        self._cached_rumble: bytes | None = None
        self._init_imu_state()
        try:
            self_ref = weakref.ref(self)

            def _cleanup_on_exit() -> None:
                inst = self_ref()
                if inst is not None:
                    inst._terminate_worker()

            # strong reference を atexit に渡すと再生成したインスタンスが GC されないため weakref 化。
            self._atexit_cb: Any = _cleanup_on_exit
            atexit.register(_cleanup_on_exit)
        except Exception:
            pass

    # -- 寿命 ----------------------------------------------------------

    def _clear_rx_cache(self) -> None:
        """親側 RX キャッシュを接続境界・死亡時に消す。"""
        with self._rx_cache_lock:
            self._cached_status = None
            self._cached_player_info = None
            self._cached_rumble = None

    def _note_rx_cache(self, ftype: int, payload: bytes) -> None:
        """子から転送された RX フレームを親側キャッシュへ反映する。"""
        if ftype == T_STATUS:
            if len(payload) != 7:
                return
            status = {
                "flags": int(payload[0]) & 0xFF,
                "last_seq": int(payload[1]) & 0xFF,
                "err_crc": int.from_bytes(payload[2:4], "little") & 0xFFFF,
                "err_drop": int.from_bytes(payload[4:6], "little") & 0xFFFF,
                "errcode": int(payload[6]) & 0xFF,
            }
            with self._rx_cache_lock:
                self._cached_status = status
        elif ftype == T_PLAYER_INFO:
            with self._rx_cache_lock:
                self._cached_player_info = payload
        elif ftype == T_RUMBLE:
            with self._rx_cache_lock:
                self._cached_rumble = payload

    def _worker_alive(self) -> bool:
        try:
            return (
                self._worker is not None
                and not self._dead
                and bool(self._worker.is_alive())
            )
        except Exception:
            return False

    def _mark_dead(self) -> None:
        self._dead = True
        self._opened = False
        self._clear_rx_cache()
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for event, _box in pending:
            try:
                event.set()
            except Exception:
                pass
        self._reset_imu_delivery()

    def _warn(self, msg: str) -> None:
        """親側の失敗理由を残す。振る舞いは変えない（落とさない）。"""
        try:
            if self._logger is not None:
                self._logger.warning(msg)
        except Exception:
            pass
        try:
            logging.getLogger(__name__).warning(msg)
        except Exception:
            pass

    def _terminate_worker_for_test(self) -> None:
        """検査用：残骸処理を bypass して子だけ殺す（crash再現）。"""
        worker = self._worker
        try:
            if worker is not None:
                worker.terminate()
        except Exception:
            pass

    def _terminate_worker(self) -> None:
        self._reset_imu_delivery()
        worker, cmd_q, evt_q = self._worker, self._cmd_q, self._evt_q
        self._worker = None
        self._cmd_q = None
        self._evt_q = None
        try:
            if worker is not None:
                try:
                    if cmd_q is not None:
                        cmd_q.put(("stop",))
                except Exception:
                    pass
                try:
                    if bool(worker.is_alive()):
                        worker.join(timeout=2.0)
                except Exception:
                    pass
                try:
                    if bool(worker.is_alive()):
                        worker.terminate()
                        worker.join(timeout=2.0)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            self._dispatch_stop.set()
        except Exception:
            pass
        dispatch_thread = self._dispatch_thread
        if (
            dispatch_thread is not None
            and dispatch_thread is not threading.current_thread()
        ):
            try:
                if bool(dispatch_thread.is_alive()):
                    dispatch_thread.join(timeout=1.0)
            except Exception:
                pass
        for closer in (cmd_q, evt_q):
            try:
                if closer is not None:
                    closer.close()
            except Exception:
                pass

    def _spawn_worker(self) -> bool:
        """子を起こす。起動済みなら何もしない。"""
        if self._worker_alive():
            self._dead = False
            return True
        self._terminate_worker()
        self._dispatch_stop.clear()
        try:
            handle, cmd_q, evt_q = self._spawn(
                _worker_main, {"use_len12": self._use_len12}
            )
        except Exception as e:
            self._open_error = str(e)
            self._warn(f"proc送出子の起動に失敗しました: {e!r}")
            return False
        self._worker = handle
        self._cmd_q = cmd_q
        self._evt_q = evt_q
        self._dead = False
        try:
            start = getattr(handle, "start", None)
            if callable(start):
                start()
        except Exception as e:
            self._open_error = str(e)
            self._warn(f"proc送出子の開始に失敗しました: {e!r}")
            self._mark_dead()
            return False
        if not self._worker_alive():
            self._warn(
                "proc送出子が起動しませんでした（子stdoutはDEVNULLのため詳細は起動例外を参照）"
            )
            self._mark_dead()
            return False
        self._dispatch_thread = threading.Thread(
            target=self._dispatch_loop, name="BconProcDispatch", daemon=True
        )
        self._dispatch_thread.start()
        return True

    def proc_alive(self) -> bool:
        """子が応答するか（起動確認用）。"""
        if not self._worker_alive():
            return False
        ok, _result = self._call("live_loop_running", (), timeout=3.0)
        return bool(ok)

    def _dispatch_loop(self) -> None:
        """子evtの配達。購読・print・hook・replyを捌く。

        rxは全購読者へ扇状配達する。帰属付けの選別はしない。
        他の購読者がlive/状態確認で全ftypeを要するため、削ると壊れる。
        後片付けは購読側（BconSetupの取込後始末）の責務であり、配達側で
        勝手に外さない。
        """
        evt_q = self._evt_q
        while not self._dispatch_stop.is_set():
            try:
                evt = evt_q.get(timeout=PROC_ALIVE_POLL_S)
            except queue.Empty:
                continue
            except _PeerGone:
                self._mark_dead()
                break
            except Exception:
                break
            try:
                kind = evt[0] if isinstance(evt, tuple) and evt else ""
            except Exception:
                continue
            try:
                if kind == "rx":
                    _, ftype, payload, seq = evt
                    ftype_i = int(ftype)
                    payload_b = bytes(payload)
                    seq_i = int(seq)
                    self._note_rx_cache(ftype_i, payload_b)
                    with self._subs_lock:
                        subs = list(self._subs)
                    # 配達数の数え（H3切り分け用・intだけ・I/Oなし）。
                    try:
                        self._rx_fanout_total += 1
                        self._rx_fanout_last = len(subs)
                    except Exception:
                        pass
                    for func in subs:
                        try:
                            func((ftype_i, payload_b, seq_i))
                        except Exception:
                            pass
                elif kind == "tx":
                    row = evt[1] if len(evt) > 1 else ""
                    try:
                        self._notify_tx(str(row))
                    except Exception:
                        pass
                elif kind == "log":
                    print(evt[1] if len(evt) > 1 else "")
                elif kind == "hook":
                    _, which, row, show = evt
                    hook = self._hook_begin if which == "begin" else self._hook_end
                    if hook is not None:
                        try:
                            hook(str(row), bool(show))
                        except Exception:
                            pass
                elif kind == "reply":
                    _, call_id, ok, result = evt
                    with self._pending_lock:
                        entry = self._pending.pop(call_id, None)
                    if entry is not None:
                        event, box = entry
                        box["ok"] = bool(ok)
                        box["result"] = result
                        try:
                            event.set()
                        except Exception:
                            pass
                elif kind == "imu_ack":
                    # 子がIMUフレームを処理し終えた。ack待ちを減らし、
                    # 畳んであったサンプルがあれば1フレームだけ流す。
                    _, ack_seq = evt[:2]
                    ok = bool(evt[2]) if len(evt) > 2 else True
                    self._on_imu_ack(ack_seq, ok)
                # 未知evtは無視する。
            except Exception:
                continue

    def _note_rpc(self, method: str, ms: float) -> None:
        # RPC往復の写し（H1切り分け用・int/floatだけ・I/Oなし）。
        # 遅い往復だけdebugへ間引きで出す（既定では出ない）。
        try:
            value = float(ms)
            self._rpc_count += 1
            self._rpc_last_ms = value
            self._rpc_last_method = str(method)
            if value > float(self._rpc_max_ms):
                self._rpc_max_ms = value
            if value >= 100.0:
                now = time.perf_counter()
                if now - float(self._rpc_log_t) >= 5.0:
                    self._rpc_log_t = now
                    logging.getLogger(__name__).debug(
                        "bcon-proc RPC遅延 %s=%.1fms", method, value
                    )
        except Exception:
            pass

    def rpc_stats(self) -> dict[str, Any]:
        # 直近の往復写し。呼ぶだけで線に触れない。
        try:
            return {
                "count": int(self._rpc_count),
                "last_ms": float(self._rpc_last_ms),
                "max_ms": float(self._rpc_max_ms),
                "last_method": str(self._rpc_last_method),
                "rx_fanout_total": int(self._rx_fanout_total),
                "rx_fanout_last": int(self._rx_fanout_last),
            }
        except Exception:
            return {
                "count": 0,
                "last_ms": 0.0,
                "max_ms": 0.0,
                "last_method": "",
                "rx_fanout_total": 0,
                "rx_fanout_last": 0,
            }

    def _send_and_wait(
        self,
        make_msg: Any,
        wait_s: float,
        *,
        check_picklable: bool = False,
        mark_dead_on_put_error: bool = True,
    ) -> tuple[str, dict[str, Any], Exception | None]:
        """call_id 採番→送信→応答待ちの共通手順。

        戻り値は (status, box, error)。
        status は "ok" / "not_picklable" / "put_error" / "timeout"。
        """
        cmd_q = self._cmd_q
        if cmd_q is None:
            return "put_error", {}, RuntimeError("worker queue closed")
        with self._pending_lock:
            self._call_seq += 1
            call_id = self._call_seq
            event = threading.Event()
            box: dict[str, Any] = {}
            self._pending[call_id] = (event, box)
        msg = make_msg(call_id)
        try:
            if isinstance(cmd_q, _SocketQueue):
                try:
                    blob = _pack_frame(msg)
                except (pickle.PicklingError, TypeError, AttributeError) as err:
                    with self._pending_lock:
                        self._pending.pop(call_id, None)
                    return "not_picklable", {}, err
                cmd_q.put_raw(blob)
            else:
                if check_picklable and not _picklable(msg):
                    with self._pending_lock:
                        self._pending.pop(call_id, None)
                    return "not_picklable", {}, None
                cmd_q.put(msg)
        except Exception as err:
            with self._pending_lock:
                self._pending.pop(call_id, None)
            if mark_dead_on_put_error:
                self._mark_dead()
            return "put_error", {}, err
        if not event.wait(wait_s):
            with self._pending_lock:
                self._pending.pop(call_id, None)
            return "timeout", box, None
        return "ok", box, None

    def _call(
        self,
        method: str,
        args: tuple = (),
        timeout: float | None = None,
        margin: float | None = None,
    ) -> tuple[bool, Any]:
        """子へ会話opを送り応答を待つ。(成否, 結果)を返す。"""
        if not self._worker_alive():
            return False, None
        started = time.perf_counter()
        limit = float(timeout) if timeout else 10.0
        extra = PROC_RPC_MARGIN_S if margin is None else float(margin)
        status, box, _err = self._send_and_wait(
            lambda cid: ("call", cid, method, tuple(args)),
            limit + extra,
            check_picklable=True,
        )
        if status in ("not_picklable", "put_error"):
            return False, None
        if status == "timeout":
            if not self._worker_alive():
                self._mark_dead()
            self._note_rpc(method, (time.perf_counter() - started) * 1000.0)
            return False, None
        self._note_rpc(method, (time.perf_counter() - started) * 1000.0)
        return bool(box.get("ok", False)), box.get("result")

    # -- Transport操作面 -------------------------------------------------

    def open(
        self,
        portNum: int,
        portName: str = "",
        baudrate: int = 1000000,
        **extra: Any,
    ) -> bool:
        """子を起こして線を開く。成否を返す。"""
        self._open_error = None
        try:
            num = int(portNum)
        except (TypeError, ValueError, OverflowError):
            self._open_error = f"ポート番号が不正です: {portNum!r}"
            self._warn(self._open_error)
            return False
        try:
            rate = int(baudrate)
        except (TypeError, ValueError, OverflowError):
            self._open_error = f"通信速度の指定が不正です: {baudrate!r}"
            self._warn(self._open_error)
            return False
        if rate <= 0:
            self._open_error = f"通信速度の指定が不正です: {rate}"
            self._warn(self._open_error)
            return False
        name = portName.strip() if isinstance(portName, str) else ""
        _ = extra
        label = f"{name or num} {rate}bps"
        if not self._spawn_worker():
            self._open_error = (
                self._open_error or "BCON 子プロセスを起動できませんでした。"
            )
            self._warn(f"bcon-procの子を起こせませんでした({label})")
            return False
        # openの応答待ちの間に積んだIMUを、開いた後の線へ遅れて流さない。
        # hold扱いにしてIMUループのsource読みも止める（成功時に解除）。
        with self._imu_tx_lock:
            self._imu_hold = True
            self._clear_imu_mailbox_locked()
        limit = 10.0 + PROC_RPC_MARGIN_S
        status, box, err = self._send_and_wait(
            lambda cid: ("open", cid, num, name, rate),
            limit,
        )
        if status == "put_error":
            self._open_error = str(err)
            self._warn(f"bcon-procのopen指示を子へ送れませんでした({label}): {err!r}")
            return False
        if status != "ok":
            self._open_error = "BCON 子プロセスの open 応答がタイムアウトしました。"
            self._mark_dead()
            self._warn(
                f"bcon-procのopen応答待ちがtimeoutしました({label} {limit}s待機): "
                "子の起動クラッシュの可能性（子stdoutはDEVNULL）"
            )
            return False
        result = box.get("result")
        ok = (
            bool(box.get("ok"))
            and isinstance(result, dict)
            and result.get("opened") is True
        )
        if isinstance(result, dict):
            error = result.get("error")
            self._open_error = str(error) if error is not None else None
        else:
            self._open_error = "BCON 子プロセスの open 応答が不正です。"
        self._opened = ok
        if ok:
            self._clear_rx_cache()
            self._tx_last_note = None
            with self._imu_tx_lock:
                self._clear_imu_mailbox_locked()
                self._imu_inflight.clear()
                self._imu_hold = False
        if not ok:
            self._clear_rx_cache()
            self._warn(f"bcon-procのopenが子で失敗しました({label}): {box!r}")
            self._terminate_worker()
        return ok

    def last_open_error(self) -> str | None:
        return self._open_error

    def hold_input(self, hold: bool) -> bool:
        """入力を抑止する。hold中/解除直後に古い角度を送らない。"""
        want = bool(hold)
        if want:
            with self._imu_tx_lock:
                self._clear_imu_mailbox_locked()
                self._imu_hold = True
        ok = self._rpc_bool("hold_input", (want,), 3.0)
        if not want and ok:
            with self._imu_tx_lock:
                self._imu_hold = False
        return ok

    def current_baud(self) -> int | None:
        ok, value = self._call("current_baud", (), timeout=3.0)
        return int(value) if ok and isinstance(value, int) and value > 0 else None

    def close(self) -> None:
        """線を閉じて子を畳む。二重安全。例外は投げない。"""
        # 閉じる間にIMUループが生き残っていても、新しいIMUを積まない。
        with self._imu_tx_lock:
            self._imu_hold = True
        try:
            # 親側のIMUループを先に止める（子を畳むとRPCが失敗し続ける）。
            self.stop_imu_loop()
        except Exception:
            pass
        try:
            if self._worker_alive():
                self._send_and_wait(
                    lambda cid: ("close", cid),
                    5.0,
                    mark_dead_on_put_error=False,
                )
        except Exception:
            pass
        finally:
            self._opened = False
            self._clear_rx_cache()
            self._terminate_worker()

    def is_open(self) -> bool:
        """開いているか。子の応答で確かめる。"""
        if not self._worker_alive() or not self._opened:
            return False
        ok, result = self._call("is_open", (), timeout=3.0)
        if not ok:
            return False
        return bool(result)

    def isOpened(self) -> bool:
        """後方互換の別名。"""
        try:
            return bool(self.is_open())
        except Exception:
            return False

    def send_row(self, row: str, measure_perf: bool = True) -> None:
        """姿勢行を子へ積む（fire-and-forget）。例外は投げない。"""
        try:
            if not self._worker_alive():
                return
            text = row if isinstance(row, str) else ""
            self._cmd_q.put(("stage", text, bool(measure_perf)))
        except Exception:
            try:
                self._mark_dead()
            except Exception:
                pass

    def flush_pending(self) -> None:
        """子のloopを起こして即送させる。"""
        try:
            if not self._worker_alive():
                return
            self._cmd_q.put(("poke",))
        except Exception:
            pass

    def add_listener(self, func: Any) -> bool:
        """送信行を受け取る相手を足す。入力ログはここへ繋ぐ。"""
        return add_unique_listener(
            self._subs_lock, self._tx_listeners, func, self._tx_listener_ng
        )

    def remove_listener(self, func: Any) -> None:
        """聞き手を外す。外したら苦情の記録も消す（付け直せる）。"""
        remove_registered_listener(
            self._subs_lock, self._tx_listeners, func, self._tx_listener_ng
        )

    def _notify_tx(self, row: str) -> None:
        """子から届いた行の写しを聞き手へ配る。聞き手が落ちても止めない。"""

        def _set_note(val: str) -> None:
            self._tx_last_note = val

        notify_tx_listeners(
            self._subs_lock,
            self._tx_listeners,
            self._tx_listener_ng,
            row,
            lambda: self._tx_last_note,
            _set_note,
            logging.getLogger(__name__).warning,
        )

    def set_hooks(self, on_write_begin: Any = None, on_write_end: Any = None) -> None:
        """親側で保持し、子からのhook転送で呼ぶ。"""
        self._hook_begin = on_write_begin
        self._hook_end = on_write_end

    def get_raw_serial(self) -> None:
        """bcon本家と同様に渡さない（None）。"""
        return None

    def subscribe_rx(self, func: Any) -> Any:
        """受信フレームごとの購読。子が全frameを転送する。"""
        if callable(func):
            with self._subs_lock:
                if func not in self._subs:
                    self._subs.append(func)

        def _unsub() -> None:
            try:
                with self._subs_lock:
                    if func in self._subs:
                        self._subs.remove(func)
            except Exception:
                pass

        return _unsub

    # -- 会話op（子へRPC。引数・戻りは本家と同一形） -----------------------

    def _rpc_bool(self, method: str, args: tuple, timeout: float) -> bool:
        ok, result = self._call(method, args, timeout=timeout)
        return bool(ok and result)

    def _rpc_bytes(self, method: str, timeout: float = 3.0) -> bytes:
        ok, result = self._call(method, (), timeout=timeout)
        if not ok or result is None:
            return b""
        try:
            return bytes(result)
        except Exception:
            return b""

    def _rpc_optional_dict(
        self, method: str, args: tuple[Any, ...], timeout: float
    ) -> dict[str, int] | None:
        ok, result = self._call(method, args, timeout=timeout)
        if not ok or not isinstance(result, dict):
            return None
        return {str(k): v for k, v in result.items()}

    def _rpc_optional_float(
        self, method: str, args: tuple[Any, ...], timeout: float
    ) -> float | None:
        ok, result = self._call(method, args, timeout=timeout)
        if not ok or result is None:
            return None
        try:
            return float(result)
        except (TypeError, ValueError):
            return None

    def _rpc_limit_bool(
        self, method: str, timeout: Any, *, default: float = 1.0, extra_s: float = 3.0
    ) -> bool:
        try:
            limit = float(timeout)
        except (TypeError, ValueError):
            limit = default
        return self._rpc_bool(method, (limit,), limit + extra_s)

    def hello(self, timeout: float = 3.0, quiet: bool = False) -> bool:
        return self._rpc_bool("hello", (timeout, quiet), timeout)

    def ping(self, timeout: float = 1.0, quiet: bool = False) -> float | None:
        return self._rpc_optional_float("ping", (timeout, quiet), timeout)

    def live_loop_running(self) -> bool:
        return self._rpc_bool("live_loop_running", (), 3.0)

    def start_live_loop(self, interval_s: float = 1.0 / 120.0) -> bool:
        return self._rpc_bool("start_live_loop", (interval_s,), 5.0)

    def stop_live_loop(self) -> bool:
        return self._rpc_bool("stop_live_loop", (), 5.0)

    def hello_established(self) -> bool:
        return self._rpc_bool("hello_established", (), 3.0)

    def send_keyboard(self, report: bytes) -> bool:
        """8Bレポートを子の BconTransport へ渡し、子の write 成否を返す。

        返信不要の専用キュー op ではなく会話op（RPC）で往復する。キーボードは
        1文字あたり押下と離鍵の2レポートで最大20回/秒程度しか出ないため、
        IMU(200Hz)と違って往復のコストは許容できる。True は「子が線へ
        1フレーム書けた」で、Switch が入力として受理したことまでは保証しない
        （ファームの取りこぼし・キー配列は別問題）。子の _input_hold・
        _hello_established・write失敗はそのまま False になる。
        子がbaud hunt等で詰まっている間は待つ（上限2.0＋余裕5.0秒）。
        timeout時も子のキューに残ったcallは後で実行され得る（投入型と同じ）。
        """
        try:
            if len(report) != 8:
                return False
            body = bytes(report)
            if len(body) != 8:
                return False
        except Exception:
            return False
        return self._rpc_bool("send_keyboard", (body,), 2.0)

    def live_stats(self) -> dict[str, Any]:
        ok, result = self._call("live_stats", (), timeout=3.0)
        return normalize_live_stats(result) if ok else normalize_live_stats(None)

    def wait_rx(self, prefixes: Any, timeout: float = 0.5) -> str | None:
        """v1 では子へ転送しない（設計: 2026-09-22-bcon-proc-phase2.md:211）。"""
        if not getattr(self, "_wait_rx_warned", False):
            self._wait_rx_warned = True
            self._logger.error(
                "wait_rx は switch-bcon（別プロセス）では未対応です（設計で v1 除外）"
            )
        return None

    def rx_dead(self) -> bool:
        """子側の受信ポンプが諦めたか。RPC 越しに問う。"""
        return self._rpc_bool("rx_dead", (), 3.0)

    def last_rumble(self) -> bytes:
        """直近RUMBLE payloadの写し。親側キャッシュ優先、未受信時はRPC。"""
        if not self._worker_alive():
            return b""
        with self._rx_cache_lock:
            cached = self._cached_rumble
        if cached is not None:
            return cached
        return self._rpc_bytes("last_rumble")

    def last_status(self) -> dict[str, int]:
        """直近STATUSの写し。親側キャッシュ優先、未受信時はRPC。"""
        if not self._worker_alive():
            return zero_status()
        with self._rx_cache_lock:
            cached = self._cached_status
        if cached is not None:
            return dict(cached)
        ok, result = self._call("last_status", (), timeout=3.0)
        return normalize_status(result) if ok else normalize_status(None)

    def last_player_info(self) -> bytes:
        """直近PLAYER_INFO payloadの写し。親側キャッシュ優先、未受信時はRPC。"""
        if not self._worker_alive():
            return b""
        with self._rx_cache_lock:
            cached = self._cached_player_info
        if cached is not None:
            return cached
        return self._rpc_bytes("last_player_info")

    def request_status(
        self, timeout: float = 1.0, quiet: bool = False
    ) -> dict[str, int] | None:
        result = self._rpc_optional_dict("request_status", (timeout, quiet), timeout)
        if result is not None:
            with self._rx_cache_lock:
                self._cached_status = normalize_status(result)
        return result

    def baud_hunt(self, candidates: Any = None, timeout_per: float = 0.5) -> int | None:
        """子で scan し、lock 後の上位rate昇格まで含む結果を返す。"""
        ok, result = self._call(
            "baud_hunt",
            (candidates, timeout_per),
            timeout=_baud_hunt_rpc_timeout(candidates, timeout_per),
        )
        if not ok or result is None:
            return None
        try:
            return int(result)
        except (TypeError, ValueError):
            return None

    def set_baud_index(self, index: int, timeout: float = 2.0) -> bool:
        return self._rpc_bool("set_baud_index", (index, timeout), timeout)

    def set_wired_mode(self, enable: bool, timeout: float = 1.0) -> bool:
        rpc_timeout = (
            max(1.0, float(timeout) if isinstance(timeout, (int, float)) else 1.0)
            + _baud_hunt_rpc_timeout(None, 0.5)
            + 1.5
        )
        return self._rpc_bool("set_wired_mode", (enable, timeout), rpc_timeout)

    def set_emulate_mode(self, role: int, timeout: float = 1.0) -> bool:
        rpc_timeout = (
            max(1.0, float(timeout) if isinstance(timeout, (int, float)) else 1.0)
            + _baud_hunt_rpc_timeout(None, 0.5)
            + 1.5
        )
        return self._rpc_bool("set_emulate_mode", (role, timeout), rpc_timeout)

    def send_beacon(self, timeout: float = 2.0) -> dict[str, int] | None:
        return self._rpc_optional_dict("send_beacon", (timeout,), timeout)

    def send_config(self, type_: int, payload: bytes) -> bool:
        try:
            args = (int(type_) & 0xFF, bytes(payload))
        except (TypeError, ValueError):
            return False
        return self._rpc_bool("send_config", args, 5.0)

    def request_color(self, timeout: float = 1.0) -> bytes | None:
        try:
            limit = float(timeout)
        except (TypeError, ValueError):
            limit = 1.0
        ok, result = self._call("request_color", (limit,), timeout=limit)
        if not ok or result is None:
            return None
        try:
            payload = bytes(result)
        except (TypeError, ValueError):
            return None
        return payload if len(payload) == 12 else None

    def request_bootsel(self, timeout: float = 1.0) -> bool:
        """BOOTSEL突入を子へ要求する。失敗はFalse（例外は投げない）。"""
        return self._rpc_limit_bool("request_bootsel", timeout)

    def request_reconnect(self, timeout: float = 1.0) -> bool:
        """待機状態の明示解除を子へ要求する。失敗はFalse（例外は投げない）。"""
        return self._rpc_limit_bool("request_reconnect", timeout)
