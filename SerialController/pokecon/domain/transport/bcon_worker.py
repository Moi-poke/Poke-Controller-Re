"""Subprocess worker loop for BconProcTransport."""

from __future__ import annotations

import sys
import traceback
from collections import deque
from typing import Any

from pokecon.domain.transport.bcon import BconTransport
from pokecon.domain.transport.bcon_ipc import (
    PROC_IMU_BATCH_MAX,
    _ALLOWED_CALLS,
    _NO_IMU,
    _PeerGone,
    _QueueLogWriter,
    _imu_plan_for_worker,
    _queue_get_nowait,
)
from pokecon.domain.transport.bcon_shared import (
    imu_sample_of as _imu_sample_of,
    precise_timer as _precise_timer,
)


def _create_worker_transport(cfg: dict) -> Any | None:
    """子プロセス用の BconTransport インスタンスを生成する。"""
    try:
        facade = sys.modules.get("pokecon.domain.transport.bcon_proc")
        transport_cls = (
            getattr(facade, "BconTransport", BconTransport)
            if facade is not None
            else BconTransport
        )
        return transport_cls(
            logger=None, use_len12=bool((cfg or {}).get("use_len12", False))
        )
    except Exception:
        traceback.print_exc()
        return None


def _wire_worker_callbacks(transport: Any, evt_q: Any) -> None:
    """rx/tx/hook コールバックを evt_q 転送へ結線する。"""

    def _forward_frame(frame: Any) -> None:
        # 全転送を残す。選別は親の購読側で行い、ここで削らない。
        try:
            ftype = int(frame[0]) & 0xFF
            payload = bytes(frame[1])
            seq = int(frame[2]) & 0xFF
        except (TypeError, ValueError, IndexError):
            return
        try:
            evt_q.put(("rx", ftype, payload, seq))
        except Exception:
            pass

    def _hook_begin(row: Any, show: Any = True) -> None:
        try:
            evt_q.put(("hook", "begin", str(row), bool(show)))
        except Exception:
            pass

    def _hook_end(row: Any, show: Any = True) -> None:
        try:
            evt_q.put(("hook", "end", str(row), bool(show)))
        except Exception:
            pass

    def _forward_tx(row: Any) -> None:
        try:
            evt_q.put(("tx", str(row)))
        except Exception:
            pass

    for fn in (
        lambda: transport.set_hooks(_hook_begin, _hook_end),
        lambda: transport.subscribe_rx(_forward_frame),
        lambda: transport.add_listener(_forward_tx),
    ):
        try:
            fn()
        except Exception:
            pass


def _reply_worker(evt_q: Any, call_id: Any, ok: bool, result: Any) -> None:
    try:
        evt_q.put(("reply", call_id, bool(ok), result))
    except Exception:
        pass


def _ack_worker_imu(evt_q: Any, seq: Any, ok: bool) -> None:
    """IMUフレームの処理完了を親へ返す（親のack待ち枠を空ける）。"""
    if seq is None:
        return
    try:
        evt_q.put(("imu_ack", int(seq), bool(ok)))
    except Exception:
        pass


def _drain_imu_batch(
    cmd_q: Any, evt_q: Any, incoming: Any, pending: deque[Any]
) -> tuple[list[tuple[int, int, int, int, int, int]], list[int], bool]:
    """到着済みの IMU をまとめて吸い出し、非 IMU は pending 先頭へ戻す。"""
    samples: list[tuple[int, int, int, int, int, int]] = []
    seqs: list[int] = []
    peer_gone = False
    while True:
        sample = _imu_sample_of(incoming)
        seq: int | None = None
        if isinstance(incoming, tuple) and len(incoming) >= 8:
            try:
                seq = int(incoming[7])
            except (TypeError, ValueError):
                seq = None
        if sample is None:
            _ack_worker_imu(evt_q, seq, False)
            break
        samples.append(sample)
        if seq is not None:
            seqs.append(seq)
        if len(samples) >= PROC_IMU_BATCH_MAX:
            break
        try:
            incoming = _queue_get_nowait(cmd_q)
        except _PeerGone:
            peer_gone = True
            break
        if incoming is _NO_IMU:
            break
        if not (isinstance(incoming, tuple) and incoming and incoming[0] == "imu"):
            pending.appendleft(incoming)
            break
    return samples, seqs, peer_gone


def _send_imu_batch(
    transport: Any,
    evt_q: Any,
    samples: list[tuple[int, int, int, int, int, int]],
    seqs: list[int],
    imu_carry: list[int],
) -> list[int]:
    carry_next = imu_carry
    frames: list[tuple[int, int, int, int, int, int]] = []
    if samples:
        frames, carry_next = _imu_plan_for_worker(samples, imu_carry)
    ok_all = True
    for frame in frames:
        try:
            if not bool(transport.send_imu(*frame)):
                ok_all = False
        except Exception:
            traceback.print_exc()
            ok_all = False
    for seq in seqs:
        _ack_worker_imu(evt_q, seq, ok_all)
    return carry_next if ok_all else [0, 0, 0]


def _handle_worker_rpc(
    transport: Any, evt_q: Any, msg: Any, imu_carry: list[int]
) -> list[int]:
    _, call_id, method, args = msg
    if method not in _ALLOWED_CALLS:
        _reply_worker(evt_q, call_id, False, {"error": f"unknown op: {method!r}"})
        return imu_carry
    if method == "hold_input" and isinstance(args, tuple) and args and bool(args[0]):
        # hold後の再開にhold前の残差を混ぜない。
        imu_carry = [0, 0, 0]
    try:
        func = getattr(transport, method)
        result = func(*args) if isinstance(args, tuple) else func()
        _reply_worker(evt_q, call_id, True, result)
    except Exception:
        traceback.print_exc()
        _reply_worker(evt_q, call_id, False, None)
    return imu_carry


def _handle_worker_op(
    transport: Any,
    cmd_q: Any,
    evt_q: Any,
    pending: deque[Any],
    op: str,
    msg: Any,
    imu_carry: list[int],
) -> tuple[bool, list[int]]:
    """単一 op を実行し、(終了するか, 更新後 imu_carry) を返す。"""
    if op == "stop":
        return True, [0, 0, 0]
    if op == "close":
        _, call_id = msg[:2]
        try:
            transport.close()
        except Exception:
            traceback.print_exc()
        _reply_worker(evt_q, call_id, True, True)
        return False, [0, 0, 0]
    if op == "imu_reset":
        return False, [0, 0, 0]
    if op == "imu":
        samples, seqs, peer_gone = _drain_imu_batch(cmd_q, evt_q, msg, pending)
        next_carry = _send_imu_batch(transport, evt_q, samples, seqs, imu_carry)
        return peer_gone, next_carry
    if op == "open":
        _, call_id, port_num, port_name, baudrate = msg[:5]
        try:
            ok = bool(transport.open(port_num, port_name, baudrate))
            error = transport.last_open_error()
        except Exception as exc:
            traceback.print_exc()
            ok, error = False, str(exc)
        _reply_worker(evt_q, call_id, True, {"opened": ok, "error": error})
        return False, [0, 0, 0]
    if op == "stage":
        _, row, measure = msg
        try:
            transport.send_row(row if isinstance(row, str) else "", bool(measure))
        except Exception:
            traceback.print_exc()
    elif op == "poke":
        try:
            transport.flush_pending()
        except Exception:
            pass
    elif op == "call":
        return False, _handle_worker_rpc(transport, evt_q, msg, imu_carry)
    return False, imu_carry


def _worker_main(cmd_q: Any, evt_q: Any, cfg: dict) -> None:
    """子プロセス入口。例外では落ちず、止め指示でのみ抜ける。

    親が死ぬとcmd口がEOFになるため、そこで線を閉じて抜ける
    （TerminateProcess殺しではdaemon指定が効かないための対策）。
    """
    sys.stdout = _QueueLogWriter(evt_q)
    _precise_timer(True)
    try:
        import logging

        logging.getLogger().addHandler(logging.NullHandler())
    except Exception:
        pass
    transport = _create_worker_transport(cfg)
    if transport is None:
        return
    _wire_worker_callbacks(transport, evt_q)

    pending: deque[Any] = deque()
    imu_carry = [0, 0, 0]
    while True:
        try:
            msg = pending.popleft() if pending else cmd_q.get()
        except _PeerGone:
            break
        except Exception:
            break
        try:
            op = msg[0] if isinstance(msg, tuple) and msg else ""
        except Exception:
            continue
        try:
            should_stop, imu_carry = _handle_worker_op(
                transport, cmd_q, evt_q, pending, op, msg, imu_carry
            )
            if should_stop:
                break
        except Exception:
            traceback.print_exc()
            continue
    try:
        transport.close()
    except Exception:
        pass
    finally:
        _precise_timer(False)
