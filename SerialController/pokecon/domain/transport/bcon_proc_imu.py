#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bcon_proc_imu.py - BconProcTransport の親側 IMU ループ・メールボックス流量制御 Mixin."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pokecon.domain.transport.bcon_ipc import (
    PROC_IMU_INFLIGHT_MAX,
    PROC_IMU_MERGE_MAX,
    PROC_IMU_WINDOW_S,
)
from pokecon.domain.transport.bcon_shared import (
    IMU_INTERVAL_S,
    add_unique_listener,
    clamp_imu_tuple,
    imu_combine,
    notify_imu_listeners,
    precise_timer,
    remove_registered_listener,
)


class BconProcImuMixin:
    """別プロセス BCON の親側 IMU 送出・合算メールボックス・200Hz ループ Mixin."""

    if TYPE_CHECKING:
        _cmd_q: Any
        _imu_loop_thread: threading.Thread | None
        _imu_loop_stop: threading.Event
        _imu_gen: int
        _imu_owner: str
        _imu_lock: threading.Lock
        _imu_stats_lock: threading.Lock
        _imu_sent: int
        _imu_dropped: int
        _imu_coalesced: int
        _imu_frames: int
        _imu_delivered: int
        _imu_stale: int
        _imu_tx_lock: threading.Lock
        _imu_inflight: set[int]
        _imu_seq: int
        _imu_mailbox: deque[tuple[float, tuple[int, int, int, int, int, int]]]
        _imu_hold: bool
        _imu_listeners: list[Callable[[tuple[int, int, int, int, int, int]], None]]

        def _worker_alive(self) -> bool: ...

    def _init_imu_state(self) -> None:
        """親側 IMU ループ・メールボックス・統計の内部状態を初期化する。"""
        # IMU loopは親側で回す（sourceはコールバックのため子へ渡せない）。
        self._imu_loop_thread = None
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
        self._imu_inflight = set()
        self._imu_seq = 0
        self._imu_mailbox = deque()
        # hold中は子へIMUを積まない（解除時に古い角度を送らない）。
        self._imu_hold = False
        # 親が投入したIMUサンプルを配る相手（Blocklyの記録など）。
        self._imu_listeners = []

    def _clear_imu_mailbox_locked(self) -> int:
        """合算メールボックスを空にし、捨てた件数を stale へ移す（_imu_tx_lock 保持）。"""
        stale = len(self._imu_mailbox)
        if not stale:
            return 0
        self._imu_mailbox.clear()
        with self._imu_stats_lock:
            self._imu_stale += int(stale)
            self._imu_coalesced = max(0, self._imu_coalesced - int(stale))
        return int(stale)

    def _reset_imu_delivery(self) -> None:
        """子の入れ替え・死亡でIMUの持ち越しを捨てる。"""
        with self._imu_tx_lock:
            self._clear_imu_mailbox_locked()
            self._imu_inflight.clear()
            self._imu_hold = False

    def _drop_imu_mailbox(self) -> int:
        """合算待ちだけを捨てる（ack待ちのフレームは取り消せない）。"""
        with self._imu_tx_lock:
            return self._clear_imu_mailbox_locked()

    def _send_imu_reset(self) -> None:
        """子側の繰越角度を捨てる（stop/startの境目で使う）。"""
        try:
            cmd_q = self._cmd_q
            if cmd_q is not None and self._worker_alive():
                cmd_q.put(("imu_reset",))
        except Exception:
            pass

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
                self._imu_coalesced = max(0, self._imu_coalesced - expired)

    def _on_imu_ack(self, seq: Any, delivered: bool = True) -> None:
        """子がIMUフレームを処理し終えた合図。ack待ちを減らして再開する。"""
        try:
            seq_i = int(seq)
        except (TypeError, ValueError):
            return
        with self._imu_tx_lock:
            if seq_i not in self._imu_inflight:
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
                merged = imu_combine([sample for _, sample in self._imu_mailbox])
                if self._emit_imu_locked(merged):
                    self._imu_mailbox.clear()

    def send_imu(
        self,
        ax: int,
        ay: int,
        az: int,
        gx: int,
        gy: int,
        gz: int,
    ) -> bool:
        """子のIMU送出キューへ載せる（返信待ちはしない）。"""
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
                        if self._imu_coalesced > 0:
                            self._imu_coalesced -= 1
                self._imu_mailbox.append((now, vals))
                with self._imu_stats_lock:
                    self._imu_coalesced += 1
            with self._imu_stats_lock:
                self._imu_sent += 1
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
        """親側でサンプルを読み、子のIMUキューへ載せる。"""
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
        precise_timer(True)
        try:
            deadline = time.perf_counter()
            while not stop.is_set():
                deadline += interval_s
                with self._imu_lock:
                    if self._imu_gen != generation:
                        break
                try:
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
            precise_timer(False)

    def stop_imu_loop(self, owner: str | None = None) -> bool:
        """止まるまで待つ（上限0.5秒）。死んでいなければ handle を残す。"""
        with self._imu_lock:
            if owner is not None and self._imu_owner != str(owner):
                return False
            stop = self._imu_loop_stop
            thread = self._imu_loop_thread
            self._imu_owner = ""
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
