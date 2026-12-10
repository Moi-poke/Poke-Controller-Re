"""IMU 3D メッシュビルダーと座標変換・フィット処理。"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace

import numpy as np
from pokecon.domain.imu.models import (
    _EPS,
    _FLOATS_PER_VERTEX,
    _NO_UV,
    Color,
    MotionGroup,
    MotionGroupSpec,
    Vec2,
    Vec3,
    _clamp01,
    _cross3,
    _dot3,
    _length3,
    _normalize3,
    _sub3,
)


class _MeshBuilder:
    """頂点を積んで最後に float32 Nx13 へ変換する。"""

    __slots__ = ("_values", "_blocks", "_group", "_specs")

    def __init__(self) -> None:
        self._values: list[float] = []
        self._blocks: list[np.ndarray] = []
        self._group = int(MotionGroup.BODY)
        self._specs: dict[int, MotionGroupSpec] = {}

    @contextmanager
    def motion(self, spec: MotionGroupSpec) -> Iterator[None]:
        """このブロックで積む頂点を可動グループへ割り当てる。"""
        previous = self._group
        key = int(spec.group)
        existing = self._specs.get(key)
        if existing is not None and existing != spec:
            raise RuntimeError(f"可動グループ {key} の定義が重複しています")
        self._specs[key] = spec
        self._group = key
        try:
            yield
        finally:
            self._group = previous

    def specs(self) -> tuple[MotionGroupSpec, ...]:
        return tuple(self._specs[key] for key in sorted(self._specs))

    def add(
        self,
        position: Vec3,
        normal: Vec3,
        color: Color,
        roughness: float,
        uv: Vec2,
    ) -> None:
        nx, ny, nz = _normalize3(normal)
        self._values.extend(
            (
                float(position[0]),
                float(position[1]),
                float(position[2]),
                nx,
                ny,
                nz,
                _clamp01(color[0]),
                _clamp01(color[1]),
                _clamp01(color[2]),
                _clamp01(roughness),
                float(uv[0]),
                float(uv[1]),
                float(self._group),
            )
        )

    def triangle(
        self,
        p0: Vec3,
        p1: Vec3,
        p2: Vec3,
        n0: Vec3,
        n1: Vec3,
        n2: Vec3,
        c0: Color,
        c1: Color,
        c2: Color,
        r0: float,
        r1: float,
        r2: float,
        uv0: Vec2,
        uv1: Vec2,
        uv2: Vec2,
    ) -> None:
        if _length3(_cross3(_sub3(p1, p0), _sub3(p2, p0))) < 1.0e-11:
            return
        self.add(p0, n0, c0, r0, uv0)
        self.add(p1, n1, c1, r1, uv1)
        self.add(p2, n2, c2, r2, uv2)

    def oriented_triangle(
        self,
        p0: Vec3,
        p1: Vec3,
        p2: Vec3,
        n0: Vec3,
        n1: Vec3,
        n2: Vec3,
        c0: Color,
        c1: Color,
        c2: Color,
        r0: float,
        r1: float,
        r2: float,
    ) -> None:
        """頂点法線の平均に合わせて巻き方向をそろえて積む（スイープ用）。"""
        face = _cross3(_sub3(p1, p0), _sub3(p2, p0))
        average = (n0[0] + n1[0] + n2[0], n0[1] + n1[1] + n2[1], n0[2] + n1[2] + n2[2])
        if _dot3(face, average) < 0.0:
            self.triangle(
                p0, p2, p1, n0, n2, n1, c0, c2, c1, r0, r2, r1, _NO_UV, _NO_UV, _NO_UV
            )
        else:
            self.triangle(
                p0, p1, p2, n0, n1, n2, c0, c1, c2, r0, r1, r2, _NO_UV, _NO_UV, _NO_UV
            )

    def add_triangles(
        self,
        positions: np.ndarray,
        normals: np.ndarray,
        colors: np.ndarray,
        roughness: np.ndarray,
    ) -> None:
        """三角形をまとめて積む（各配列は頂点順に (3T, 3) / (3T,)）。

        UV は ``(-1, -1)``、motion_group は現在のグループ。
        """
        count = positions.shape[0]
        if count == 0:
            return
        if count % 3:
            raise RuntimeError("三角形の頂点数が 3 の倍数ではありません")
        lengths = np.linalg.norm(normals, axis=1, keepdims=True)
        unit = np.where(
            lengths > _EPS, normals / np.maximum(lengths, _EPS), (0.0, 0.0, 1.0)
        )
        block = np.empty((count, _FLOATS_PER_VERTEX), dtype=np.float32)
        block[:, 0:3] = positions
        block[:, 3:6] = unit
        block[:, 6:9] = np.clip(colors, 0.0, 1.0)
        block[:, 9] = np.clip(roughness, 0.0, 1.0)
        block[:, 10:12] = -1.0
        block[:, 12] = float(self._group)
        self._blocks.append(block)

    def build(self) -> np.ndarray:
        if len(self._values) % _FLOATS_PER_VERTEX:
            raise RuntimeError("メッシュ頂点の float 数が 13 の倍数ではありません")
        parts = list(self._blocks)
        if self._values:
            parts.append(
                np.asarray(self._values, dtype=np.float32).reshape(
                    (-1, _FLOATS_PER_VERTEX)
                )
            )
        if not parts:
            return np.zeros((0, _FLOATS_PER_VERTEX), dtype=np.float32)
        array = np.concatenate(parts, axis=0)
        if not np.all(np.isfinite(array)):
            raise RuntimeError("メッシュに非有限の値が含まれています")
        return np.ascontiguousarray(array, dtype=np.float32)


class _Transform:
    """局所座標の点と法線をワールドへ移す（平行移動＋回転）。"""

    __slots__ = ("_matrix", "_offset")

    def __init__(
        self,
        matrix: tuple[Vec3, Vec3, Vec3] = (
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
        ),
        offset: Vec3 = (0.0, 0.0, 0.0),
    ) -> None:
        self._matrix = matrix
        self._offset = offset

    def point(self, p: Vec3) -> Vec3:
        m = self._matrix
        return (
            m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + self._offset[0],
            m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + self._offset[1],
            m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + self._offset[2],
        )

    def normal(self, n: Vec3) -> Vec3:
        m = self._matrix
        return _normalize3(
            (
                m[0][0] * n[0] + m[0][1] * n[1] + m[0][2] * n[2],
                m[1][0] * n[0] + m[1][1] * n[1] + m[1][2] * n[2],
                m[2][0] * n[0] + m[2][1] * n[1] + m[2][2] * n[2],
            )
        )


def _translate(x: float, y: float, z: float) -> _Transform:
    return _Transform(offset=(x, y, z))


def _tilt_x(angle: float, offset: Vec3) -> _Transform:
    """X 軸まわりに angle だけ傾けてから offset へ移す。"""
    c = math.cos(angle)
    s = math.sin(angle)
    return _Transform(
        matrix=((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c)),
        offset=offset,
    )


def _frame_z_to(normal: Vec3, offset: Vec3) -> _Transform:
    """局所 +Z を normal へ向ける最小回転（Rodrigues）＋平行移動。"""
    nx, ny, nz = _normalize3(normal)
    if nz < -0.999999:
        return _Transform(
            matrix=((1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, -1.0)),
            offset=offset,
        )
    # k = z × n = (-ny, nx, 0)。R = I + K + K^2 / (1 + nz)
    kx, ky = -ny, nx
    f = 1.0 / (1.0 + nz)
    matrix = (
        (1.0 - f * ky * ky, f * kx * ky, ky),
        (f * kx * ky, 1.0 - f * kx * kx, -kx),
        (-ky, kx, 1.0 - f * (kx * kx + ky * ky)),
    )
    return _Transform(matrix=matrix, offset=offset)


# ====================================================================== 仕上げ


def _fit_mesh(array: np.ndarray) -> tuple[np.ndarray, float, float, float]:
    """x/y を原点へ寄せ、半径を 1.34 以下にする。移動量と倍率も返す。"""
    if array.size == 0:
        return array, 0.0, 0.0, 1.0
    positions = array[:, 0:3]
    min_xy = positions[:, 0:2].min(axis=0)
    max_xy = positions[:, 0:2].max(axis=0)
    shift_x = -(float(min_xy[0]) + float(max_xy[0])) * 0.5
    shift_y = -(float(min_xy[1]) + float(max_xy[1])) * 0.5
    if abs(shift_x) > _EPS or abs(shift_y) > _EPS:
        positions[:, 0] += shift_x
        positions[:, 1] += shift_y
    radius = float(np.sqrt((positions * positions).sum(axis=1)).max())
    scale = 1.0
    limit = 1.34
    if radius > limit:
        scale = limit / radius
        positions *= scale
    return np.ascontiguousarray(array, dtype=np.float32), shift_x, shift_y, scale


def _fit_specs(
    specs: Sequence[MotionGroupSpec],
    shift_x: float,
    shift_y: float,
    scale: float,
) -> tuple[MotionGroupSpec, ...]:
    """``_fit_mesh`` と同じ移動・倍率をピボットと押し込み量へ当てる。"""
    fitted: list[MotionGroupSpec] = []
    for spec in specs:
        pivot = (
            (spec.pivot[0] + shift_x) * scale,
            (spec.pivot[1] + shift_y) * scale,
            spec.pivot[2] * scale,
        )
        fitted.append(replace(spec, pivot=pivot, press_depth=spec.press_depth * scale))
    return tuple(fitted)
