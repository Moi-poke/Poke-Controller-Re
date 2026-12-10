#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gl_math.py - IMU 3D プレビュー用の行列計算・可動グループ変換。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from pokecon.domain.controller_preview import CONTROL_NAMES, PreviewControls
from pokecon.domain.imu import MotionGroupSpec

_CONTROL_BITS: Final[dict[str, int]] = {
    name: 1 << index for index, name in enumerate(CONTROL_NAMES)
}


def _normalize(vector: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(sum(value * value for value in vector))
    if length <= 1e-9:
        return (0.0, 0.0, 1.0)
    return (vector[0] / length, vector[1] / length, vector[2] / length)


def _perspective(
    fov_y_deg: float, aspect: float, near: float, far: float
) -> tuple[float, ...]:
    """列優先（GLSL の mat4 と同じ並び）の透視投影行列。"""
    f = 1.0 / math.tan(math.radians(fov_y_deg) * 0.5)
    depth = near - far
    return (
        f / aspect,
        0.0,
        0.0,
        0.0,
        0.0,
        f,
        0.0,
        0.0,
        0.0,
        0.0,
        (far + near) / depth,
        -1.0,
        0.0,
        0.0,
        (2.0 * far * near) / depth,
        0.0,
    )


def _look_at(
    eye: tuple[float, float, float],
    target: tuple[float, float, float],
    up: tuple[float, float, float],
) -> tuple[float, ...]:
    """列優先のビュー行列。"""
    forward = _normalize((target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]))
    right = _normalize(
        (
            forward[1] * up[2] - forward[2] * up[1],
            forward[2] * up[0] - forward[0] * up[2],
            forward[0] * up[1] - forward[1] * up[0],
        )
    )
    up_view = (
        right[1] * forward[2] - right[2] * forward[1],
        right[2] * forward[0] - right[0] * forward[2],
        right[0] * forward[1] - right[1] * forward[0],
    )
    return (
        right[0],
        up_view[0],
        -forward[0],
        0.0,
        right[1],
        up_view[1],
        -forward[1],
        0.0,
        right[2],
        up_view[2],
        -forward[2],
        0.0,
        -(right[0] * eye[0] + right[1] * eye[1] + right[2] * eye[2]),
        -(up_view[0] * eye[0] + up_view[1] * eye[1] + up_view[2] * eye[2]),
        forward[0] * eye[0] + forward[1] * eye[1] + forward[2] * eye[2],
        1.0,
    )


def _quaternion_matrix(
    quaternion: tuple[float, float, float, float],
) -> tuple[float, ...]:
    """(w,x,y,z) を列優先の回転行列にする。"""
    w, x, y, z = (float(value) for value in quaternion)
    length = math.sqrt(w * w + x * x + y * y + z * z)
    if length <= 1e-9:
        w, x, y, z = 1.0, 0.0, 0.0, 0.0
    else:
        w /= length
        x /= length
        y /= length
        z /= length

    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return (
        1.0 - 2.0 * (yy + zz),
        2.0 * (xy + wz),
        2.0 * (xz - wy),
        0.0,
        2.0 * (xy - wz),
        1.0 - 2.0 * (xx + zz),
        2.0 * (yz + wx),
        0.0,
        2.0 * (xz + wy),
        2.0 * (yz - wx),
        1.0 - 2.0 * (xx + yy),
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
    )


def _quad_vertices() -> tuple[float, ...]:
    """画面全体を覆う三角形ストリップ（位置 xy, UV）。"""
    return (
        -1.0,
        -1.0,
        0.0,
        0.0,
        1.0,
        -1.0,
        1.0,
        0.0,
        -1.0,
        1.0,
        0.0,
        1.0,
        1.0,
        1.0,
        1.0,
        1.0,
    )


# ---------------------------------------------------------------- 可動グループ


_IDENTITY_MAT4: Final[tuple[float, ...]] = (
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    0.0,
    1.0,
)
_IDENTITY_MAT3: Final[tuple[float, ...]] = (
    1.0,
    0.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
    0.0,
    1.0,
)


def _mat3_multiply(a: Sequence[float], b: Sequence[float]) -> tuple[float, ...]:
    """行優先 3x3 の積 a*b。"""
    result = [0.0] * 9
    for row in range(3):
        for column in range(3):
            result[row * 3 + column] = sum(
                a[row * 3 + k] * b[k * 3 + column] for k in range(3)
            )
    return tuple(result)


def _mat3_axis_angle(
    axis: tuple[float, float, float], angle: float
) -> tuple[float, ...]:
    """行優先の Rodrigues 回転。"""
    x, y, z = axis
    length = math.sqrt(x * x + y * y + z * z)
    if length <= 1e-9:
        return _IDENTITY_MAT3
    x /= length
    y /= length
    z /= length
    c = math.cos(angle)
    s = math.sin(angle)
    t = 1.0 - c
    return (
        t * x * x + c,
        t * x * y - s * z,
        t * x * z + s * y,
        t * x * y + s * z,
        t * y * y + c,
        t * y * z - s * x,
        t * x * z - s * y,
        t * y * z + s * x,
        t * z * z + c,
    )


def _mat4_motion(
    pivot: tuple[float, float, float],
    rotation: Sequence[float],
    offset: tuple[float, float, float],
) -> tuple[float, ...]:
    """ピボット回転のあと、モデル座標で offset だけ平行移動する行列。"""
    # T(pivot + offset) * R * T(-pivot) を直接組み立てる。
    # 行優先の回転を列優先へ置き、平行移動は p - R*p + offset になる。
    r = rotation
    px, py, pz = pivot
    tx = px - (r[0] * px + r[1] * py + r[2] * pz) + offset[0]
    ty = py - (r[3] * px + r[4] * py + r[5] * pz) + offset[1]
    tz = pz - (r[6] * px + r[7] * py + r[8] * pz) + offset[2]
    return (
        r[0],
        r[3],
        r[6],
        0.0,
        r[1],
        r[4],
        r[7],
        0.0,
        r[2],
        r[5],
        r[8],
        0.0,
        tx,
        ty,
        tz,
        1.0,
    )


def _unit(value: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return -1.0 if number < -1.0 else 1.0 if number > 1.0 else number


def _group_transform(
    spec: MotionGroupSpec,
    controls: PreviewControls,
) -> tuple[tuple[float, ...], float]:
    """1 グループ分の変換行列と着色量を返す。中立なら恒等行列・0。"""
    if not controls.connected:
        return _IDENTITY_MAT4, 0.0

    buttons = int(controls.buttons)
    pressed = bool(
        spec.control is not None and buttons & _CONTROL_BITS.get(spec.control, 0)
    )
    rotation = _IDENTITY_MAT3
    depth = 0.0
    tint = 0.0

    if spec.dpad:
        up = bool(buttons & _CONTROL_BITS["UP"])
        down = bool(buttons & _CONTROL_BITS["DOWN"])
        left = bool(buttons & _CONTROL_BITS["LEFT"])
        right = bool(buttons & _CONTROL_BITS["RIGHT"])
        pitch = (float(down) - float(up)) * spec.tilt_limit
        yaw = (float(right) - float(left)) * spec.tilt_limit
        if pitch or yaw:
            rotation = _mat3_multiply(
                _mat3_axis_angle(spec.tilt_axes[1], yaw),
                _mat3_axis_angle(spec.tilt_axes[0], pitch),
            )
        if up or down or left or right:
            tint = 1.0
    elif spec.stick is not None:
        if spec.stick == "left":
            x_axis = _unit(controls.lx)
            y_axis = _unit(controls.ly)
        else:
            x_axis = _unit(controls.rx)
            y_axis = _unit(controls.ry)
        if x_axis or y_axis:
            yaw = x_axis * spec.tilt_limit
            # +Y（前）へ倒すには X 軸回転を負にする。
            pitch = -y_axis * spec.tilt_limit
            rotation = _mat3_multiply(
                _mat3_axis_angle(spec.tilt_axes[1], yaw),
                _mat3_axis_angle(spec.tilt_axes[0], pitch),
            )
        if pressed:
            depth = spec.press_depth
            tint = 1.0
    elif pressed:
        depth = spec.press_depth
        tint = 1.0

    if depth == 0.0 and rotation == _IDENTITY_MAT3:
        return _IDENTITY_MAT4, tint

    offset = (
        spec.press_axis[0] * depth,
        spec.press_axis[1] * depth,
        spec.press_axis[2] * depth,
    )
    return _mat4_motion(spec.pivot, rotation, offset), tint


