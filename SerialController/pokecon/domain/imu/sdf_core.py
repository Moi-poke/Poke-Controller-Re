"""符号付き距離関数（SDF）の汎用演算と Surface Nets メッシュ化。"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
from pokecon.domain.imu.models import Vec3

# ---------------------------------------------------------------- SDF 部品


def _np_smoothstep(edge0: float, edge1: float, value: np.ndarray) -> np.ndarray:
    t = np.clip((value - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _smin(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    """多項式スムーズ min（k は丸みの幅）。"""
    h = np.maximum(k - np.abs(a - b), 0.0) / k
    return np.minimum(a, b) - h * h * k * 0.25


def _smax(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    return -_smin(-a, -b, k)


def _sd_round_cone(
    px: np.ndarray,
    py: np.ndarray,
    pz: np.ndarray,
    a: Vec3,
    b: Vec3,
    r1: float,
    r2: float,
) -> np.ndarray:
    """端点 a（半径 r1）と b（半径 r2）を結ぶラウンドコーンの SDF。"""
    bax, bay, baz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    l2 = bax * bax + bay * bay + baz * baz
    rr = r1 - r2
    a2 = l2 - rr * rr
    il2 = 1.0 / l2
    pax = px - a[0]
    pay = py - a[1]
    paz = pz - a[2]
    yv = pax * bax + pay * bay + paz * baz
    zv = yv - l2
    wx = pax * l2 - bax * yv
    wy = pay * l2 - bay * yv
    wz = paz * l2 - baz * yv
    x2 = wx * wx + wy * wy + wz * wz
    y2 = yv * yv * l2
    z2 = zv * zv * l2
    k = math.copysign(1.0, rr) * rr * rr * x2
    d_end = np.sqrt(x2 + z2) * il2 - r2
    d_start = np.sqrt(x2 + y2) * il2 - r1
    d_side = (np.sqrt(np.maximum(x2 * a2 * il2, 0.0)) + yv * rr) * il2 - r1
    return np.where(
        np.sign(zv) * a2 * z2 > k,
        d_end,
        np.where(np.sign(yv) * a2 * y2 < k, d_start, d_side),
    )


# ---------------------------------------------------------------- Surface Nets


def _surface_nets(
    sdf: Callable[[np.ndarray, np.ndarray, np.ndarray], np.ndarray],
    gradient: Callable[[np.ndarray], np.ndarray],
    low: Vec3,
    high: Vec3,
    step: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """SDF の 0 等値面を Surface Nets で三角形化する。

    戻り値は (頂点位置 Vx3, 頂点法線 Vx3, 三角形の頂点番号 Tx3)。
    巻き方向は外向き（SDF の勾配方向）にそろえる。
    """
    xs = np.arange(low[0], high[0] + step * 0.5, step)
    ys = np.arange(low[1], high[1] + step * 0.5, step)
    zs = np.arange(low[2], high[2] + step * 0.5, step)
    grid_x, grid_y, grid_z = np.meshgrid(xs, ys, zs, indexing="ij")
    field = sdf(grid_x, grid_y, grid_z)
    inside = field < 0.0
    cells = (len(xs) - 1, len(ys) - 1, len(zs) - 1)
    sums = np.zeros(cells + (3,), dtype=np.float64)
    counts = np.zeros(cells, dtype=np.int32)
    quad_cells: list[np.ndarray] = []
    axes_values = (xs, ys, zs)

    for axis in range(3):
        lower = [slice(None)] * 3
        upper = [slice(None)] * 3
        lower[axis] = slice(0, -1)
        upper[axis] = slice(1, None)
        f0 = field[tuple(lower)]
        f1 = field[tuple(upper)]
        crossing = inside[tuple(lower)] != inside[tuple(upper)]
        edge = np.nonzero(crossing)
        if len(edge[0]) == 0:
            continue
        a = f0[edge]
        b = f1[edge]
        t = a / (a - b)
        point = np.stack(
            [axes_values[0][edge[0]], axes_values[1][edge[1]], axes_values[2][edge[2]]],
            axis=1,
        )
        point[:, axis] += t * step
        other1, other2 = (k for k in range(3) if k != axis)
        around: list[list[np.ndarray]] = []
        for d1, d2 in ((-1, -1), (0, -1), (0, 0), (-1, 0)):
            index = [edge[0].copy(), edge[1].copy(), edge[2].copy()]
            index[other1] += d1
            index[other2] += d2
            around.append(index)
        all_valid = np.ones(len(a), dtype=bool)
        for index in around:
            valid = np.ones(len(a), dtype=bool)
            for k in range(3):
                valid &= (index[k] >= 0) & (index[k] < cells[k])
            all_valid &= valid
            target = (index[0][valid], index[1][valid], index[2][valid])
            np.add.at(sums, target, point[valid])
            np.add.at(counts, target, 1)
        flat = [
            np.ravel_multi_index(
                (index[0][all_valid], index[1][all_valid], index[2][all_valid]), cells
            )
            for index in around
        ]
        quad_cells.append(np.stack(flat, axis=1))

    active = counts > 0
    vertex_id = -np.ones(cells, dtype=np.int64)
    vertex_id[active] = np.arange(int(active.sum()))
    vertices = sums[active] / counts[active][:, None]
    quads = vertex_id.reshape(-1)[np.concatenate(quad_cells, axis=0)]

    # 頂点を等値面へ寄せる（ニュートン法、1 ステップは格子間隔まで）。
    for _ in range(3):
        value = sdf(vertices[:, 0], vertices[:, 1], vertices[:, 2])
        grad = gradient(vertices)
        g2 = np.maximum((grad * grad).sum(axis=1), 1.0e-12)
        move = -(value / g2)[:, None] * grad
        length = np.linalg.norm(move, axis=1, keepdims=True)
        move *= np.minimum(1.0, step / np.maximum(length, 1.0e-12))
        vertices = vertices + move
    normals = gradient(vertices)
    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1.0e-12)

    # 四角形を短い対角線で 2 分割する。
    p = vertices[quads]
    split_ac = np.linalg.norm(p[:, 0] - p[:, 2], axis=1) <= np.linalg.norm(
        p[:, 1] - p[:, 3], axis=1
    )
    first = np.where(split_ac[:, None], quads[:, [0, 1, 2]], quads[:, [0, 1, 3]])
    second = np.where(split_ac[:, None], quads[:, [0, 2, 3]], quads[:, [1, 2, 3]])
    triangles = np.concatenate([first, second], axis=0)

    # 外向きにそろえ、潰れた三角形を落とす。
    tp = vertices[triangles]
    face = np.cross(tp[:, 1] - tp[:, 0], tp[:, 2] - tp[:, 0])
    area = np.linalg.norm(face, axis=1)
    facing = (face * normals[triangles].sum(axis=1)).sum(axis=1)
    flip = facing < 0.0
    triangles[flip] = triangles[flip][:, [0, 2, 1]]
    triangles = triangles[area > 1.0e-6 * step * step]
    return vertices, normals, triangles

