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
    try:
        facade = sys.modules.get("pokecon.domain.transport.bcon_proc")
        transport_cls = (
            getattr(facade, "BconTransport", BconTransport)
            if facade is not None
            else BconTransport
        )
        transport = transport_cls(
            logger=None, use_len12=bool((cfg or {}).get("use_len12", False))
        )
    except Exception:
        traceback.print_exc()
        return

    def _forward_frame(frame: Any) -> None:
        # 全転送を残す。選別は親の購読側で行い、ここで削らない。
        # 他の購読者がlive/状態確認で全ftype（STATUS等）を要するため、
        # 絞ると壊れる。T1数え（ftype別rx率・qsize）はBconSetup側で賄え、
        # 配達の帰属付けは要らない旨の史料として残す。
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

    try:
        transport.set_hooks(_hook_begin, _hook_end)
    except Exception:
        pass
    try:
        transport.subscribe_rx(_forward_frame)
    except Exception:
        pass

    def _forward_tx(row: Any) -> None:
        # 送った行の写しだけを親へ運ぶ。選別（STATEのみ・同一行削り）は
        # 本家の _notify_tx が済ませているため、ここで削らない。
        try:
            evt_q.put(("tx", str(row)))
        except Exception:
            pass

    try:
        transport.add_listener(_forward_tx)
    except Exception:
        pass

    def _reply(call_id: Any, ok: bool, result: Any) -> None:
        try:
            evt_q.put(("reply", call_id, bool(ok), result))
        except Exception:
            pass

    def _ack_imu(seq: Any, ok: bool) -> None:
        """IMUフレームの処理完了を親へ返す（親のack待ち枠を空ける）。"""
        if seq is None:
            return
        try:
            evt_q.put(("imu_ack", int(seq), bool(ok)))
        except Exception:
            pass

    # 子が1件処理している間に届いたIMUを合流させるための保留。
    # 非IMUのopは順序を保つため、次の周回で処理する。
    pending: deque[Any] = deque()
    # int16に割り切れなかった角度。次のサンプルへ足して合計を保つ。
    imu_carry = [0, 0, 0]

    while True:
        try:
            msg = pending.popleft() if pending else cmd_q.get()
        except _PeerGone:
            # 親が死んだ（ソケットEOF）。線を閉じて静かに抜ける。
            break
        except Exception:
            break
        try:
            op = msg[0] if isinstance(msg, tuple) and msg else ""
        except Exception:
            continue
        try:
            if op == "stop":
                imu_carry = [0, 0, 0]
                break
            if op == "close":
                imu_carry = [0, 0, 0]
                _, call_id = msg[:2]
                try:
                    transport.close()
                except Exception:
                    traceback.print_exc()
                _reply(call_id, True, True)
                continue
            if op == "imu_reset":
                # stop/start の境目。前の持ち主が割り切れず残した角度を
                # 次のサンプルへ混ぜない（子側の繰越だけを捨てる）。
                imu_carry = [0, 0, 0]
                continue
            if op == "imu":
                # 返信待ちはしない。子のRPCが長引いた間に溜まったIMUは、
                # 1本ずつ書かず「加速度=最新・ジャイロ=和」で畳む。
                # 40本の古いフレームを線へ流さないための要。
                samples: list[tuple[int, int, int, int, int, int]] = []
                seqs: list[int] = []
                incoming: Any = msg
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
                        # 形が壊れたIMU。親の枠を塞がないようackは返す。
                        _ack_imu(seq, False)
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
                    if not (
                        isinstance(incoming, tuple)
                        and incoming
                        and incoming[0] == "imu"
                    ):
                        pending.appendleft(incoming)
                        break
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
                # 線へ出せなかった残差は持ち越さない。hold/close/再openの
                # あとに古い角度を再生しないため（出せた分だけが正）。
                imu_carry = carry_next if ok_all else [0, 0, 0]
                for seq in seqs:
                    _ack_imu(seq, ok_all)
                if peer_gone:
                    break
                continue
            if op == "open":
                imu_carry = [0, 0, 0]
                _, call_id, port_num, port_name, baudrate = msg[:5]
                try:
                    ok = bool(transport.open(port_num, port_name, baudrate))
                    error = transport.last_open_error()
                except Exception as exc:
                    traceback.print_exc()
                    ok, error = False, str(exc)
                _reply(call_id, True, {"opened": ok, "error": error})
            elif op == "stage":
                _, row, measure = msg
                try:
                    transport.send_row(
                        row if isinstance(row, str) else "",
                        bool(measure),
                    )
                except Exception:
                    traceback.print_exc()
            elif op == "poke":
                try:
                    transport.flush_pending()
                except Exception:
                    pass
            elif op == "call":
                _, call_id, method, args = msg
                if method not in _ALLOWED_CALLS:
                    _reply(call_id, False, {"error": f"unknown op: {method!r}"})
                    continue
                if (
                    method == "hold_input"
                    and isinstance(args, tuple)
                    and args
                    and bool(args[0])
                ):
                    # hold後の再開にhold前の残差を混ぜない。
                    imu_carry = [0, 0, 0]
                try:
                    func = getattr(transport, method)
                    result = func(*args) if isinstance(args, tuple) else func()
                    _reply(call_id, True, result)
                except Exception:
                    traceback.print_exc()
                    _reply(call_id, False, None)
            # 未知opは無視する（新旧の版ずれで落とさない）。
        except Exception:
            traceback.print_exc()
            continue
    try:
        transport.close()
    except Exception:
        pass
    finally:
        _precise_timer(False)


