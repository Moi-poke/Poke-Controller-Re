#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_adapter.py - PokeControllerApp を ControlReadProvider へ橋渡しする薄いアダプタ。

HTTP サーバスレッドから Tk ウィジェット・Tk 変数を一切触らないよう、
スレッドセーフなスナップショット（ConnectionSnapshot / threading.Event /
Camera.readFrame / CONTROL_LOG_RING / 読込済みクラス一覧）のみを参照する。
"""

from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Any

from pokecon.domain import CommandTags, inputs as input_specs
from pokecon.domain.control_protocol import (
    CONTROL_LOG_RING,
    DEFAULT_LOG_LIMIT,
    ControlLogRing,
    normalize_profile_key,
)
from pokecon.paths import BASE_DIR


def _serialize_command_class(
    cmd_cls: type, kind: str, base_dir: Path
) -> dict[str, Any]:
    """コマンドクラス 1 件を JSON 化可能な辞書へ変換する。"""
    name = str(getattr(cmd_cls, "NAME", cmd_cls.__name__))
    tags = list(CommandTags.extractTags(cmd_cls))
    file_rel = ""
    actual_kind = kind
    try:
        src_file = inspect.getsourcefile(cmd_cls)
        if src_file:
            p = Path(src_file).resolve()
            try:
                file_rel = p.relative_to(base_dir.resolve()).as_posix()
            except ValueError:
                file_rel = str(p)
            if kind == "python" and p.with_suffix(".blockly.json").is_file():
                actual_kind = "blockly"
    except (OSError, TypeError):
        pass

    inputs_list: list[dict[str, Any]] = []
    raw_spec = getattr(cmd_cls, "POKECON_INPUTS", None)
    if raw_spec is not None:
        try:
            normalized = input_specs.normalize_spec(raw_spec)
            for field in normalized:
                inputs_list.append(
                    {
                        "key": field.key,
                        "kind": field.kind,
                        "title": field.title,
                        "required": field.required,
                        "default": field.default,
                    }
                )
        except Exception:
            pass

    return {
        "name": name,
        "class_name": cmd_cls.__name__,
        "kind": actual_kind,
        "tags": tags,
        "inputs": inputs_list,
        "file": file_rel,
    }


class AppControlAdapter:
    """PokeControllerApp から読み取り専用スナップショットを提供するアダプタ。"""

    def __init__(
        self,
        app: Any,
        *,
        base_dir: str | Path = BASE_DIR,
        log_ring: ControlLogRing = CONTROL_LOG_RING,
    ) -> None:
        self._app = app
        self._base_dir = Path(base_dir)
        self._log_ring = log_ring

    def get_app_dir(self) -> str:
        return str(self._base_dir)

    def get_state(self) -> dict[str, Any]:
        app = self._app
        serial = getattr(app, "serial", None)
        snap = (
            serial.snapshot()
            if serial is not None and hasattr(serial, "snapshot")
            else None
        )

        connection: dict[str, Any] = {
            "phase": getattr(snap, "phase", "disconnected"),
            "opened": bool(getattr(snap, "opened", False)),
            "port": str(getattr(snap, "port_name", "")),
            "transport": str(getattr(snap, "transport_name", "")),
            "bcon_player_led": getattr(snap, "player_led", None),
        }

        cam = getattr(app, "camera", None)
        cam_opened = False
        cam_size: list[int] | None = None
        if cam is not None:
            try:
                cam_opened = bool(cam.isOpened())
            except Exception:
                cam_opened = False
            try:
                frame = cam.readFrame()
                if (
                    frame is not None
                    and hasattr(frame, "shape")
                    and len(frame.shape) >= 2
                ):
                    cam_size = [int(frame.shape[1]), int(frame.shape[0])]
            except Exception:
                pass

        controller = getattr(app, "controller", None)
        kb_active = False
        pad_active = False
        if controller is not None:
            kb_ev = getattr(controller, "kb_window_active", None)
            pad_ev = getattr(controller, "gamepad_active", None)
            kb_active = bool(kb_ev.is_set()) if kb_ev is not None else False
            pad_active = bool(pad_ev.is_set()) if pad_ev is not None else False

        return {
            "app_name": str(getattr(app, "app_name", "Poke-Controller Re:")),
            "app_version": str(getattr(app, "app_version", "")),
            "profile": normalize_profile_key(getattr(app, "profile", "")),
            "connection": connection,
            "camera": {
                "opened": cam_opened,
                "resolution": cam_size,
            },
            "execution": {
                "running_command": str(getattr(app, "_running_command", "")),
                "paused": bool(getattr(app, "_paused", False)),
            },
            "manual_input": {
                "keyboard_window_active": kb_active,
                "gamepad_active": pad_active,
            },
        }

    def list_commands(
        self, *, tag: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        panel = getattr(self._app, "command_panel", None)
        if panel is None:
            return []
        py_classes = list(getattr(panel, "py_classes", ()))
        mcu_classes = list(getattr(panel, "mcu_classes", ()))

        items: list[dict[str, Any]] = []
        for cls in py_classes:
            items.append(_serialize_command_class(cls, "python", self._base_dir))
        for cls in mcu_classes:
            items.append(_serialize_command_class(cls, "mcu", self._base_dir))

        if tag:
            t_low = tag.lower()
            items = [
                it
                for it in items
                if any(t.lower() == t_low for t in it.get("tags", []))
            ]
        if query:
            q_low = query.lower()
            items = [
                it
                for it in items
                if q_low in str(it.get("name", "")).lower()
                or q_low in str(it.get("file", "")).lower()
                or q_low in str(it.get("class_name", "")).lower()
            ]
        return items

    def get_logs(
        self, *, tab: str = "main", since: int = 0, limit: int = DEFAULT_LOG_LIMIT
    ) -> dict[str, Any]:
        return self._log_ring.read(tab=tab, since=since, limit=limit)

    def get_latest_frame(self) -> tuple[Any | None, float]:
        cam = getattr(self._app, "camera", None)
        if cam is None:
            return None, 0.0
        try:
            frame = cam.readFrame()
        except Exception:
            return None, 0.0
        if frame is None:
            return None, 0.0
        return frame, time.time()
