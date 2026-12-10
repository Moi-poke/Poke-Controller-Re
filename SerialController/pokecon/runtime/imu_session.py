#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""imu_session.py - IMU 送出セッションの統計・レート集計（スレッド安全・Tkなし）。

送出スレッド（watched）と GUI スレッド（_refresh_stats）の間で
ロック無しに共有されていたピーク・振幅統計を単一のロック付きトラッカーへ
集約する。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from pokecon.domain.imu_constants import ACC_G_PER_LSB, GYRO_DPS_PER_LSB


@dataclass(frozen=True, slots=True)
class ImuStatsSnapshot:
    """1 集計区間における IMU ピーク値と加速度振幅。"""

    peak_g: float
    peak_a: float
    acc_spans: tuple[float, float, float]


class ImuStatsTracker:
    """送出スレッドからの記録と GUI スレッドからの集計をロックで保護する。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._peak_g = 0.0
        self._peak_a = 0.0
        self._acc_min: list[int | None] = [None, None, None]
        self._acc_max: list[int | None] = [None, None, None]

    def record(
        self,
        ax: int,
        ay: int,
        az: int,
        gx: int,
        gy: int,
        gz: int,
    ) -> None:
        """加工後サンプル 1 件を統計へ反映する（送出スレッドから呼ぶ）。"""
        peak_g = max(abs(gx), abs(gy), abs(gz)) * GYRO_DPS_PER_LSB
        peak_a = max(abs(ax), abs(ay), abs(az)) * ACC_G_PER_LSB
        with self._lock:
            if peak_g > self._peak_g:
                self._peak_g = peak_g
            if peak_a > self._peak_a:
                self._peak_a = peak_a
            for i, v in enumerate((ax, ay, az)):
                lo = self._acc_min[i]
                hi = self._acc_max[i]
                self._acc_min[i] = v if lo is None or v < lo else lo
                self._acc_max[i] = v if hi is None or v > hi else hi

    def consume(self) -> ImuStatsSnapshot:
        """蓄積した統計を原子的に読み出して次区間向けにリセットする。"""
        with self._lock:
            peak_g = self._peak_g
            peak_a = self._peak_a
            self._peak_g = 0.0
            self._peak_a = 0.0
            spans: list[float] = []
            for i in range(3):
                lo = self._acc_min[i]
                hi = self._acc_max[i]
                spans.append(
                    0.0 if lo is None or hi is None else (hi - lo) * ACC_G_PER_LSB
                )
            self._acc_min = [None, None, None]
            self._acc_max = [None, None, None]
        return ImuStatsSnapshot(
            peak_g=peak_g,
            peak_a=peak_a,
            acc_spans=(spans[0], spans[1], spans[2]),
        )

    def reset(self) -> None:
        """全カウンタを初期状態へ戻す。"""
        with self._lock:
            self._peak_g = 0.0
            self._peak_a = 0.0
            self._acc_min = [None, None, None]
            self._acc_max = [None, None, None]
