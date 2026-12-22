#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mesh_cache.py - IMU 3D コントローラーメッシュのメモリ＋.npz ディスクキャッシュ。

Pro コントローラーの SDF / Surface Nets は約 22 万格子点を評価するため、
spawn 子プロセスごとに再計算すると起動時間（約 1 秒前後）を圧迫する。
ソースコードのハッシュとキャッシュ版数をキーにした `.npz` キャッシュを
一時ディレクトリへ原子的に保存し、2 回目以降は数ミリ秒で復元する。
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from pokecon.domain.imu.models import (
    ControllerModel,
    MotionGroup,
    MotionGroupSpec,
)

_CACHE_VERSION = 1
_CACHE_DIR_NAME = "pokecon_imu_mesh_cache"

_SOURCE_FILES = (
    "models.py",
    "builder.py",
    "primitives.py",
    "parts.py",
    "joycon.py",
    "sdf_core.py",
    "pro_controller.py",
)


@functools.lru_cache(maxsize=1)
def _source_fingerprint() -> str:
    """domain/imu 配下のジオメトリ生成ソースから短いハッシュを算出する。"""
    pkg_dir = Path(__file__).resolve().parent
    h = hashlib.sha256()
    h.update(f"v{_CACHE_VERSION}:".encode())
    for name in _SOURCE_FILES:
        path = pkg_dir / name
        if path.is_file():
            h.update(name.encode())
            h.update(b"\0")
            h.update(path.read_bytes())
    return h.hexdigest()[:16]


def _cache_dir() -> Path:
    custom = os.environ.get("POKECON_IMU_CACHE_DIR", "").strip()
    if custom:
        return Path(custom)
    return Path(tempfile.gettempdir()) / _CACHE_DIR_NAME


def _cache_path(model_id: int) -> Path:
    canonical_id = model_id if model_id in (2, 3) else 1
    return (
        _cache_dir()
        / f"model_{canonical_id}_v{_CACHE_VERSION}_{_source_fingerprint()}.npz"
    )


def _spec_to_dict(spec: MotionGroupSpec) -> dict[str, Any]:
    return {
        "group": int(spec.group),
        "pivot": list(spec.pivot),
        "control": spec.control,
        "stick": spec.stick,
        "dpad": bool(spec.dpad),
        "press_axis": list(spec.press_axis),
        "press_depth": float(spec.press_depth),
        "tilt_axes": [list(spec.tilt_axes[0]), list(spec.tilt_axes[1])],
        "tilt_limit": float(spec.tilt_limit),
    }


def _dict_to_spec(data: dict[str, Any]) -> MotionGroupSpec:
    p = data["pivot"]
    pa = data["press_axis"]
    ta0, ta1 = data["tilt_axes"]
    return MotionGroupSpec(
        group=MotionGroup(int(data["group"])),
        pivot=(float(p[0]), float(p[1]), float(p[2])),
        control=data["control"],
        stick=data["stick"],
        dpad=bool(data["dpad"]),
        press_axis=(float(pa[0]), float(pa[1]), float(pa[2])),
        press_depth=float(data["press_depth"]),
        tilt_axes=(
            (float(ta0[0]), float(ta0[1]), float(ta0[2])),
            (float(ta1[0]), float(ta1[1]), float(ta1[2])),
        ),
        tilt_limit=float(data["tilt_limit"]),
    )


def _load_disk_cache(path: Path) -> ControllerModel | None:
    if not path.is_file():
        return None
    try:
        with np.load(path, allow_pickle=False) as archive:
            vertices = np.array(archive["vertices"], dtype=np.float32, copy=True)
            groups_json = str(archive["groups_json"].item())
        raw_groups = json.loads(groups_json)
        groups = tuple(_dict_to_spec(item) for item in raw_groups)
        if vertices.ndim != 2 or vertices.shape[1] != 13:
            return None
        return ControllerModel(vertices=vertices, groups=groups)
    except Exception:
        return None


def _save_disk_cache(path: Path, model: ControllerModel) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        groups_json = json.dumps(
            [_spec_to_dict(spec) for spec in model.groups],
            separators=(",", ":"),
        )
        fd, tmp_name = tempfile.mkstemp(
            prefix=".imu_mesh_", suffix=".npz", dir=str(path.parent)
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with open(tmp_path, "wb") as f:
                np.savez(
                    f,
                    vertices=np.asarray(model.vertices, dtype=np.float32),
                    groups_json=np.array(groups_json),
                )
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except Exception:
        pass


def load_or_build_model(
    model_id: int,
    builder: Callable[[int], ControllerModel],
) -> ControllerModel:
    """ディスクキャッシュから読み込み、無ければ構築して保存する。"""
    path = _cache_path(model_id)
    cached = _load_disk_cache(path)
    if cached is not None:
        return cached
    model = builder(model_id)
    _save_disk_cache(path, model)
    return model
