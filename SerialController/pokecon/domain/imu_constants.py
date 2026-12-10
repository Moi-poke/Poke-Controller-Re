#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""imu_constants.py - Switch IMU（加速度・ジャイロ）の物理換算定数。

SDL センサー換算（sdl_sensor）、姿勢積分（imu_orientation）、
マウスジャイロ（mouse_gyro）、送出サービス（imu_service）で
散在していた物理定数をここへ一本化する。
"""

from __future__ import annotations

import math
from typing import Final

# 標準重力加速度 [m/s^2]
STANDARD_GRAVITY: Final[float] = 9.80665

# 角度換算
RAD_TO_DEG: Final[float] = 180.0 / math.pi
DEG_TO_RAD: Final[float] = math.pi / 180.0

# Switch ProCon / Joy-Con の正準レンジ（±8G, ±2000dps）
ACC_G_PER_LSB: Final[float] = 0.000244
ACCEL_LSB_PER_G: Final[float] = 4096.0
ACCEL_REST_Z: Final[int] = 4096
GYRO_DPS_PER_LSB: Final[float] = 0.06103

# rad/s → Switch ジャイロ raw（1 rad/s = 57.2958 dps / 0.06103 dps/LSB）
GYRO_RAD_TO_RAW: Final[float] = RAD_TO_DEG / GYRO_DPS_PER_LSB
