"""Camera device enumeration and selection resolution (domain layer)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pokecon.domain.dshow_devices import list_video_input_devices as _default_dshow_list


@dataclass(frozen=True, slots=True)
class CameraSelectionResult:
    """Resolved camera index and persisted device key after enumeration."""

    camera_dic: dict[int, str]
    camera_keys: dict[int, str]
    matched_id: int
    matched_by_key: bool
    out_of_range: bool


def enumerate_camera_devices(
    os_name: str,
    *,
    device_key_fn: Callable[[str], str],
    dshow_list_fn: Callable[[], Sequence[Any]] = _default_dshow_list,
) -> list[tuple[str, str]] | None:
    """Return ``[(name, key), ...]`` for connected cameras, or ``None`` if unsupported."""
    if os_name == "Windows":
        return [
            (cam.name, device_key_fn(cam.device_path))
            for cam in dshow_list_fn()
        ]
    if os_name == "Darwin":
        cmd = (
            'system_profiler SPCameraDataType | grep "^    [^ ]" '
            '| sed "s/    //" | sed "s/://" '
        )
        res = subprocess.run(cmd, stdout=subprocess.PIPE, shell=True)
        ret = res.stdout.decode("utf-8")
        return [(line, "") for line in ret.split("\n") if line]
    return None


def resolve_camera_selection(
    devices: Sequence[tuple[str, str]],
    *,
    saved_key: str,
    current_id: int,
) -> CameraSelectionResult:
    """Build camera ID/key maps (including Disable) and match the target device."""
    camera_dic = {i: name for i, (name, _) in enumerate(devices)}
    camera_keys = {i: key for i, (_, key) in enumerate(devices)}
    disable_id = len(devices)
    camera_dic[disable_id] = "Disable"
    camera_keys[disable_id] = ""

    matched: int | None = None
    matched_by_key = False
    if saved_key:
        for cam_id, key in camera_keys.items():
            if key and key == saved_key:
                matched = cam_id
                matched_by_key = True
                break
    if matched is None:
        matched = current_id

    out_of_range = not 0 <= matched <= disable_id
    if out_of_range:
        matched = 0

    return CameraSelectionResult(
        camera_dic=camera_dic,
        camera_keys=camera_keys,
        matched_id=matched,
        matched_by_key=matched_by_key,
        out_of_range=out_of_range,
    )
