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
import queue
import secrets as secrets
import socket as socket
import subprocess as subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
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
    _picklable as _picklable,
    _queue_get_nowait as _queue_get_nowait,
    _recv_framed as _recv_framed,
)
from pokecon.domain.transport.bcon_shared import (
    add_unique_listener,
    clamp_imu_tuple,
    imu_combine as _imu_combine,
    normalize_live_stats,
    normalize_status,
    notify_imu_listeners,
    notify_tx_listeners,
    precise_timer as _precise_timer,
    remove_registered_listener,
)
from pokecon.domain.transport.bcon_worker import _worker_main as _worker_main


class BconProcTransport(Transport):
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
        # IMU loopは親側で回す（sourceはコールバックのため子へ渡せない）。
        self._imu_loop_thread: threading.Thread | None = None
        self._imu_loop_stop = threading.Event()
        self._imu_gen = 0
        # いまループを回している持ち主（"panel" / "macro:<id>" / ""）。
        self._imu_owner = ""
        self._imu_lock = threading.Lock()
        self._imu_stats_lock = threading.Lock()
        self._imu_sent = 0
        self._imu_dropped = 0
        self._imu_coalesced = 0
        self._imu_frames = 0
        self._imu_delivered = 0
        self._imu_stale = 0
        # 子のack待ちIMUフレーム番号。子が詰まっている間はここが増えず、
        # 新しいサンプルは下のメールボックスへ畳まれる（FIFOを伸ばさない）。
        self._imu_tx_lock = threading.Lock()
        self._imu_inflight: set[int] = set()
        self._imu_seq = 0
        self._imu_mailbox: deque[tuple[float, tuple[int, int, int, int, int, int]]] = (
            deque()
        )
        # hold中は子へIMUを積まない（解除時に古い角度を送らない）。
        self._imu_hold = False
        # 親が投入したIMUサンプルを配る相手（Blocklyの記録など）。
        self._imu_listeners: list[
            Callable[[tuple[int, int, int, int, int, int]], None]
        ] = []
        try:
            atexit.register(self._terminate_worker)
        except Exception:
            pass

    # -- 寿命 ----------------------------------------------------------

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
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for event, _box in pending:
            try:
                event.set()
            except Exception:
                pass
        self._reset_imu_delivery()

    def _reset_imu_delivery(self) -> None:
        """子の入れ替え・死亡でIMUの持ち越しを捨てる。

        メールボックスに残ったサンプルはもう線へ出せない（子が死んだ/
        作り直された）。黙って消さず stale として数える。
        """
        with self._imu_tx_lock:
            stale = len(self._imu_mailbox)
            self._imu_mailbox.clear()
            self._imu_inflight.clear()
            self._imu_hold = False
        if stale:
            with self._imu_stats_lock:
                self._imu_stale += int(stale)
                self._imu_coalesced = max(0, self._imu_coalesced - int(stale))

    def _drop_imu_mailbox(self) -> int:
        """合算待ちだけを捨てる（ack待ちのフレームは取り消せない）。"""
        with self._imu_tx_lock:
            stale = len(self._imu_mailbox)
            self._imu_mailbox.clear()
        if stale:
            with self._imu_stats_lock:
                self._imu_stale += int(stale)
                self._imu_coalesced = max(0, self._imu_coalesced - int(stale))
        return int(stale)

    def _send_imu_reset(self) -> None:
        """子側の繰越角度を捨てる（stop/startの境目で使う）。"""
        try:
            cmd_q = self._cmd_q
            if cmd_q is not None and self._worker_alive():
                cmd_q.put(("imu_reset",))
        except Exception:
            pass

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
        for closer in (cmd_q, evt_q):
            try:
                if closer is not None:
                    closer.close()
            except Exception:
                pass
        try:
            self._dispatch_stop.set()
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
                            func((int(ftype), bytes(payload), int(seq)))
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
        if not _picklable(args):
            return False, None
        started = time.perf_counter()
        with self._pending_lock:
            self._call_seq += 1
            call_id = self._call_seq
            event = threading.Event()
            box: dict = {}
            self._pending[call_id] = (event, box)
        try:
            self._cmd_q.put(("call", call_id, method, tuple(args)))
        except Exception:
            with self._pending_lock:
                self._pending.pop(call_id, None)
            self._mark_dead()
            return False, None
        limit = float(timeout) if timeout else 10.0
        extra = PROC_RPC_MARGIN_S if margin is None else float(margin)
        if not event.wait(limit + extra):
            with self._pending_lock:
                self._pending.pop(call_id, None)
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
        with self._pending_lock:
            self._call_seq += 1
            call_id = self._call_seq
            event = threading.Event()
            box: dict = {}
            self._pending[call_id] = (event, box)
        try:
            self._cmd_q.put(("open", call_id, num, name, rate))
        except Exception as e:
            self._open_error = str(e)
            with self._pending_lock:
                self._pending.pop(call_id, None)
            self._mark_dead()
            self._warn(f"bcon-procのopen指示を子へ送れませんでした({label}): {e!r}")
            return False
        limit = 10.0 + PROC_RPC_MARGIN_S
        if not event.wait(limit):
            self._open_error = "BCON 子プロセスの open 応答がタイムアウトしました。"
            with self._pending_lock:
                self._pending.pop(call_id, None)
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
            self._tx_last_note = None
            with self._imu_tx_lock:
                self._clear_imu_mailbox_locked()
                self._imu_inflight.clear()
                self._imu_hold = False
        if not ok:
            self._warn(f"bcon-procのopenが子で失敗しました({label}): {box!r}")
            self._terminate_worker()
        return ok

    def last_open_error(self) -> str | None:
        return self._open_error

    def _clear_imu_mailbox_locked(self) -> None:
        """合算メールボックスを空にし、捨てた件数を stale へ移す（_imu_tx_lock 保持）。"""
        stale = len(self._imu_mailbox)
        if not stale:
            return
        self._imu_mailbox.clear()
        with self._imu_stats_lock:
            self._imu_stale += int(stale)
            self._imu_coalesced = max(0, self._imu_coalesced - int(stale))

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
                with self._pending_lock:
                    self._call_seq += 1
                    call_id = self._call_seq
                    event = threading.Event()
                    box: dict = {}
                    self._pending[call_id] = (event, box)
                try:
                    self._cmd_q.put(("close", call_id))
                    event.wait(5.0)
                except Exception:
                    pass
                finally:
                    with self._pending_lock:
                        self._pending.pop(call_id, None)
        except Exception:
            pass
        finally:
            self._opened = False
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

    def _emit_imu_locked(self, vals: tuple[int, int, int, int, int, int]) -> bool:
        """IMUフレームを1本だけ子へ積む（呼び側が `_imu_tx_lock` を持つ）。"""
        cmd_q = self._cmd_q
        if cmd_q is None:
            return False
        self._imu_seq += 1
        seq = self._imu_seq
        try:
            cmd_q.put(("imu", *vals, seq))
        except Exception:
            return False
        self._imu_inflight.add(seq)
        with self._imu_stats_lock:
            self._imu_frames += 1
        return True

    def _expire_imu_mailbox_locked(self, now: float) -> None:
        """子の停止中に古くなった合算待ちを、復帰時にも再生しない。"""
        expired = 0
        while self._imu_mailbox and now - self._imu_mailbox[0][0] > PROC_IMU_WINDOW_S:
            self._imu_mailbox.popleft()
            expired += 1
        if expired:
            with self._imu_stats_lock:
                self._imu_stale += expired
                self._imu_coalesced -= expired

    def _on_imu_ack(self, seq: Any, delivered: bool = True) -> None:
        """子がIMUフレームを処理し終えた合図。ack待ちを減らして再開する。

        子がRPCで詰まっている間はackが来ないので、`_imu_inflight` が
        上限に達したままになり、新しいサンプルは送らずメールボックスへ
        畳まれる。ackが戻った時点で畳んだ1フレームだけを流す（40本の
        古いフレームを一気に書かせない）。

        未知・重複・前世代のackは何もしない。それでメールボックスを
        押し出すと、新しい世代の最初の1フレームを古い合図で送ってしまう。
        """
        try:
            seq_i = int(seq)
        except (TypeError, ValueError):
            return
        with self._imu_tx_lock:
            if seq_i not in self._imu_inflight:
                # 前の世代・重複・未知のack。新しい世代のメールボックスを
                # これで押し出さない（flushの引き金にしない）。
                return
            self._imu_inflight.discard(seq_i)
            if delivered:
                with self._imu_stats_lock:
                    self._imu_delivered += 1
            self._expire_imu_mailbox_locked(time.monotonic())
            if (
                self._imu_mailbox
                and not self._imu_hold
                and len(self._imu_inflight) < PROC_IMU_INFLIGHT_MAX
                and self._worker_alive()
            ):
                merged = _imu_combine([sample for _, sample in self._imu_mailbox])
                if self._emit_imu_locked(merged):
                    self._imu_mailbox.clear()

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

    def send_imu(
        self,
        ax: int,
        ay: int,
        az: int,
        gx: int,
        gy: int,
        gz: int,
    ) -> bool:
        """子のIMU送出キューへ載せる（返信待ちはしない）。

        子がRPCで詰まっている間は、線へ出すのを最大
        `PROC_IMU_INFLIGHT_MAX` フレームで止め、残りは加速度=最新・
        ジャイロ=和として最大 `PROC_IMU_MERGE_MAX` 件・実時間100msまで
        メールボックスへ畳む。200ms止まっても40本の古いIMUを書かない。
        100msを超えた古いサンプルは stale として数えて捨てる（FWも
        100ms超の古い動きを捨てる前提）。合計角度が厳密に残るのは
        窓の内側だけで、cap/hold/stop/open で捨てた分は戻らない。
        これは遅延を有界にするための不可避な取引。

        統計（`imu_stats`）の意味:
        - sent: 受理した入力サンプル数（200Hzの入力そのもの）
        - coalesced: 合算待ち/合算フレームとして残っている受理サンプル数
          （staleへ転じた分はここから差し引く）
        - frames: 子へ積んだIMUフレーム数（畳んだ分は1）
        - delivered: 子が線へ出せたとackしたフレーム数
        - dropped: 受理しなかった入力（死んでいる・hold中・不正値）
        - stale: cap/hold/stop/open/死亡で捨てたサンプル（coalescedから移る）

        受理サンプルは sent = 単独フレームで出した数 + coalesced + stale。
        """
        try:
            vals = clamp_imu_tuple(
                (int(ax), int(ay), int(az), int(gx), int(gy), int(gz))
            )
        except (TypeError, ValueError):
            with self._imu_stats_lock:
                self._imu_dropped += 1
            return False
        with self._imu_tx_lock:
            if self._imu_hold or not self._worker_alive():
                with self._imu_stats_lock:
                    self._imu_dropped += 1
                return False
            now = time.monotonic()
            self._expire_imu_mailbox_locked(now)
            if len(self._imu_inflight) < PROC_IMU_INFLIGHT_MAX:
                if not self._emit_imu_locked(vals):
                    with self._imu_stats_lock:
                        self._imu_dropped += 1
                    return False
            else:
                if len(self._imu_mailbox) >= PROC_IMU_MERGE_MAX:
                    self._imu_mailbox.popleft()
                    with self._imu_stats_lock:
                        self._imu_stale += 1
                        # staleへ転じた分は「畳んで残った」数から外す。
                        if self._imu_coalesced > 0:
                            self._imu_coalesced -= 1
                self._imu_mailbox.append((now, vals))
                with self._imu_stats_lock:
                    self._imu_coalesced += 1
            with self._imu_stats_lock:
                self._imu_sent += 1
        # 記録・プレビュー用の聞き手には入力サンプルを1件も欠かさず配る。
        # 線への畳み込みは下流（子）の都合であり、記録の角度積分を変えない。
        self._notify_imu(vals)
        return True

    def _notify_imu(self, sample: tuple[int, int, int, int, int, int]) -> None:
        """投入済みのIMUサンプルを聞き手へ配る。例外は外へ出さない。"""
        notify_imu_listeners(self._imu_stats_lock, self._imu_listeners, sample)

    def add_imu_listener(self, func: Any) -> bool:
        """投入したIMUサンプルを受け取る相手を足す（Blocklyの記録用）。"""
        return add_unique_listener(self._imu_stats_lock, self._imu_listeners, func)

    def remove_imu_listener(self, func: Any) -> None:
        """IMU の聞き手を外す。例外は投げない。"""
        remove_registered_listener(self._imu_stats_lock, self._imu_listeners, func)

    def imu_loop_running(self) -> bool:
        thread = self._imu_loop_thread
        return bool(thread is not None and thread.is_alive())

    def imu_loop_owner(self) -> str:
        """いまIMUループを回している持ち主。空なら誰も回していない。"""
        try:
            with self._imu_lock:
                return str(self._imu_owner)
        except Exception:
            return ""

    def start_imu_loop(
        self,
        source: Any,
        interval_s: float = IMU_INTERVAL_S,
        *,
        replace: bool = False,
        owner: str = "",
    ) -> bool:
        """親側でサンプルを読み、子のIMUキューへ載せる。

        source は関数のため子プロセスへ渡せない。送出は子が行うので、
        親は読むだけの薄いループを持つ。

        replace=True は、既に動いていても source を差し替える（マクロの
        ジャイロ再生が、パネルの送出を引き継ぐ用途）。

        停止要求中に旧スレッドが生き残っていても（stopのjoinが0.5秒で
        諦めた場合）、世代を進めて新しいsourceで起こす。旧スレッドは
        自分の世代でないと気づき次第抜けるため「開始したのに送出0」に
        ならない。
        """
        with self._imu_lock:
            thread = self._imu_loop_thread
            if (
                thread is not None
                and thread.is_alive()
                and not self._imu_loop_stop.is_set()
                and not replace
            ):
                return True
            self._imu_gen += 1
            generation = self._imu_gen
            self._imu_owner = str(owner)
            # 新しい持ち主の開始に、前の持ち主が畳んだ角度を持ち越さない。
            self._drop_imu_mailbox()
            self._send_imu_reset()
            stop = threading.Event()
            self._imu_loop_stop = stop
            worker = threading.Thread(
                target=self._imu_loop_run,
                args=(generation, stop, source, float(interval_s)),
                name="bcon-proc-imu",
                daemon=True,
            )
            self._imu_loop_thread = worker
            worker.start()
        return True

    def _imu_loop_run(
        self,
        generation: int,
        stop: threading.Event,
        source: Any,
        interval_s: float,
    ) -> None:
        _precise_timer(True)
        try:
            deadline = time.perf_counter()
            while not stop.is_set():
                deadline += interval_s
                with self._imu_lock:
                    if self._imu_gen != generation:
                        break
                try:
                    # 本家と同じくhold中はsourceを読まない（PC側の未送出
                    # 角度を進めない。記録にも残さない）。
                    with self._imu_tx_lock:
                        held = self._imu_hold
                    sample = None if held else source()
                except Exception:
                    sample = None
                if sample is not None:
                    with self._imu_lock:
                        if self._imu_gen != generation:
                            break
                    try:
                        self.send_imu(*sample)
                    except Exception:
                        pass
                remain = deadline - time.perf_counter()
                if remain > 0:
                    stop.wait(remain)
                else:
                    deadline = time.perf_counter()
        finally:
            _precise_timer(False)

    def stop_imu_loop(self, owner: str | None = None) -> bool:
        """止まるまで待つ（上限0.5秒）。死んでいなければ handle を残す。

        owner を渡したときは、いまの持ち主が一致する場合だけ止める
        （パネルの停止でマクロの再生を巻き込まない・その逆も避ける）。

        joinを打ち切ってもhandleを消さないのは、startが「まだ生きている
        旧スレッド」を把握して世代を進めるため。停止イベントは世代ごとに
        別物なので、旧スレッドが次世代の開始で生き返ることはない。
        """
        with self._imu_lock:
            if owner is not None and self._imu_owner != str(owner):
                return False
            stop = self._imu_loop_stop
            thread = self._imu_loop_thread
            self._imu_owner = ""
            # 停止後に古い合算を流さない。ack待ちの数フレーム（<=10ms）は
            # 停止指示より先に子が処理するので、ここでは畳んだ分だけ捨てる。
            # startとの順序が入れ替わらないよう、世代の錠の中で送る。
            self._drop_imu_mailbox()
            self._send_imu_reset()
        stop.set()
        if thread is None:
            return True
        thread.join(0.5)
        alive = thread.is_alive()
        if not alive:
            with self._imu_lock:
                if self._imu_loop_thread is thread:
                    self._imu_loop_thread = None
        return not alive

    def imu_stats(self) -> dict[str, int]:
        with self._imu_stats_lock:
            return {
                "sent": int(self._imu_sent),
                "dropped": int(self._imu_dropped),
                "coalesced": int(self._imu_coalesced),
                "frames": int(self._imu_frames),
                "delivered": int(self._imu_delivered),
                "stale": int(self._imu_stale),
            }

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
        """直近RUMBLE payloadの写し。未受信・失敗は空。例外は投げない。"""
        return self._rpc_bytes("last_rumble")

    def last_status(self) -> dict[str, int]:
        ok, result = self._call("last_status", (), timeout=3.0)
        return normalize_status(result) if ok else normalize_status(None)

    def last_player_info(self) -> bytes:
        return self._rpc_bytes("last_player_info")

    def request_status(
        self, timeout: float = 1.0, quiet: bool = False
    ) -> dict[str, int] | None:
        return self._rpc_optional_dict("request_status", (timeout, quiet), timeout)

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
        return self._rpc_bool("set_wired_mode", (enable, timeout), timeout)

    def set_emulate_mode(self, role: int, timeout: float = 1.0) -> bool:
        return self._rpc_bool("set_emulate_mode", (role, timeout), timeout)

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
