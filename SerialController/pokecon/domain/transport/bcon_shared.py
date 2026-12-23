"""BCON 送出系（in-proc / 別プロセス）の共通純粋補助。"""

from __future__ import annotations

import math
import threading
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any

#: live loop の既定周期（120Hz）。Pico の timeout-neutral 200ms に対し十分短い。
LIVE_INTERVAL_S = 1.0 / 120.0

#: IMU loop の既定周期（200Hz・spec §5.13）。
IMU_INTERVAL_S = 1.0 / 200.0

ZERO_STATUS: dict[str, int] = {
    "flags": 0,
    "last_seq": 0,
    "err_crc": 0,
    "err_drop": 0,
    "errcode": 0,
}

ZERO_LIVE_STATS: dict[str, Any] = {
    "sent": 0,
    "merged": 0,
    "dropped": 0,
    "seq_gap": 0,
    "err_crc": 0,
    "err_drop": 0,
    "rtt_ms": None,
}


def precise_timer(on: bool) -> None:
    """Windows の待ち粒度を 1ms へ上げる（失敗時は既定粒度のまま続行）。"""
    from pokecon.domain.win32_timer import (
        acquire_high_res_timer,
        release_high_res_timer,
    )

    if on:
        acquire_high_res_timer()
    else:
        release_high_res_timer()


def zero_status() -> dict[str, int]:
    return dict(ZERO_STATUS)


def decode_status_payload(payload: bytes) -> dict[str, int] | None:
    """T_STATUS の 7B payload を整数 5 鍵の辞書へデコードする。"""
    if len(payload) != 7:
        return None
    return {
        "flags": int(payload[0]) & 0xFF,
        "last_seq": int(payload[1]) & 0xFF,
        "err_crc": int.from_bytes(payload[2:4], "little") & 0xFFFF,
        "err_drop": int.from_bytes(payload[4:6], "little") & 0xFFFF,
        "errcode": int(payload[6]) & 0xFF,
    }


def normalize_status(raw: Any) -> dict[str, int]:
    """RPC 等から得た STATUS 辞書を整数 5 鍵へ正規化する。"""
    if not isinstance(raw, dict):
        return zero_status()
    merged = zero_status()
    for key in merged:
        if key in raw:
            try:
                merged[key] = int(raw[key])
            except (TypeError, ValueError):
                pass
    return merged


def zero_live_stats() -> dict[str, Any]:
    return dict(ZERO_LIVE_STATS)


def normalize_live_stats(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return zero_live_stats()
    merged = zero_live_stats()
    for key in merged:
        if key in raw:
            merged[key] = raw[key]
    return merged


def clamp_i16(value: int) -> int:
    return max(-32768, min(32767, int(value)))


def clamp_imu_tuple(vals: Sequence[int]) -> tuple[int, int, int, int, int, int]:
    return (
        clamp_i16(vals[0]),
        clamp_i16(vals[1]),
        clamp_i16(vals[2]),
        clamp_i16(vals[3]),
        clamp_i16(vals[4]),
        clamp_i16(vals[5]),
    )


def parse_clamped_timeout(
    raw: Any,
    *,
    nan_value: float,
    min_s: float,
    max_s: float,
    fallback: float | None = None,
) -> float | None:
    """待ち時間引数を浮動小数へ読み、NaN/Inf/上下限を正規化する。"""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return fallback
    if math.isnan(value):
        return nan_value
    if math.isinf(value):
        return max_s
    return max(min_s, min(value, max_s))


def imu_combine(
    samples: (
        list[tuple[int, int, int, int, int, int]]
        | deque[tuple[int, int, int, int, int, int]]
    ),
) -> tuple[int, int, int, int, int, int]:
    """複数サンプルを 1 つへ畳む。加速度は最新、ジャイロは角速度合計。"""
    last = samples[-1]
    return (
        int(last[0]),
        int(last[1]),
        int(last[2]),
        sum(int(s[3]) for s in samples),
        sum(int(s[4]) for s in samples),
        sum(int(s[5]) for s in samples),
    )


def imu_split_even(total: int, parts: int) -> list[int]:
    base, rem = divmod(int(total), parts)
    return [base + (1 if i < rem else 0) for i in range(parts)]


def imu_plan_frames(
    samples: list[tuple[int, int, int, int, int, int]],
    carry: list[int],
    *,
    chunks_max: int = 3,
) -> tuple[list[tuple[int, int, int, int, int, int]], list[int]]:
    """合算済みサンプルを int16 の IMU フレーム列へ割り、残差を返す。"""
    merged = imu_combine(samples)
    ax, ay, az = merged[0], merged[1], merged[2]
    totals = [
        int(carry[0]) + int(merged[3]),
        int(carry[1]) + int(merged[4]),
        int(carry[2]) + int(merged[5]),
    ]
    parts = 1
    for total in totals:
        need = (total + 32766) // 32767 if total >= 0 else (-total + 32767) // 32768
        if need > parts:
            parts = need
    parts = max(1, min(parts, int(chunks_max)))
    columns: list[list[int]] = []
    residual: list[int] = []
    for total in totals:
        split = [clamp_i16(v) for v in imu_split_even(total, parts)]
        residual.append(total - sum(split))
        columns.append(split)
    frames = [
        (ax, ay, az, columns[0][i], columns[1][i], columns[2][i]) for i in range(parts)
    ]
    return frames, residual


def add_unique_listener(
    lock: threading.Lock | threading.RLock,
    listeners: list[Any],
    func: Any,
    ng_ids: set[int] | None = None,
) -> bool:
    if not callable(func):
        return False
    with lock:
        if func not in listeners:
            listeners.append(func)
        if ng_ids is not None:
            ng_ids.discard(id(func))
    return True


def remove_registered_listener(
    lock: threading.Lock | threading.RLock,
    listeners: list[Any],
    func: Any,
    ng_ids: set[int] | None = None,
) -> None:
    with lock:
        if func in listeners:
            listeners.remove(func)
        if ng_ids is not None:
            ng_ids.discard(id(func))


def notify_imu_listeners(
    lock: threading.Lock | threading.RLock,
    listeners: list[Callable[[tuple[int, int, int, int, int, int]], None]],
    sample: tuple[int, int, int, int, int, int],
) -> None:
    with lock:
        funcs = list(listeners)
    for func in funcs:
        try:
            func(sample)
        except Exception:
            pass


def notify_tx_listeners(
    lock: threading.Lock | threading.RLock,
    listeners: list[Any],
    ng_ids: set[int],
    row: Any,
    get_last_note: Callable[[], str | None],
    set_last_note: Callable[[str], None],
    warn: Callable[[str], None],
) -> None:
    """送信行を聞き手へ配る（直前と同一行の連続再送は抑止する）。"""
    text = row if isinstance(row, str) else ""
    if not text:
        return
    with lock:
        if text == get_last_note():
            return
        funcs = list(listeners)
        if not funcs:
            return
        set_last_note(text)
    for func in funcs:
        try:
            func(row)
        except Exception as exc:
            key = id(func)
            with lock:
                if key in ng_ids:
                    continue
                ng_ids.add(key)
            warn(f"送信行の受け取りで例外が出ました（以後は黙ります）: {exc!r}")
