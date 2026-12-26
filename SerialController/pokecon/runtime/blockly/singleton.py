#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""singleton.py - `:51793` BlocklyServer と ControlServer で共有するシングルトン。

ブラウザ側の Working Copy・SSE `LiveHub`・試し実行 `TrialManager`・操作記録
`RecordManager` を単一インスタンスに統一し、AI/CLI/MCP からのパッチや実行制御が
開いているブラウザへ即時反映されるようにする。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from pokecon.runtime.blockly.record import RecordManager
from pokecon.runtime.blockly.service import BlocklyService
from pokecon.runtime.blockly.trial import TrialManager


@dataclass
class BlocklyStack:
    """同一 `app_dir` で共有される Blockly サービス一式。"""

    app_dir: Path
    service: BlocklyService
    trial_manager: TrialManager
    record_manager: RecordManager


_LOCK = threading.RLock()
_STACKS: dict[Path, BlocklyStack] = {}


def get_shared_blockly_stack(app_dir: str | Path) -> BlocklyStack:
    """指定 `app_dir` の共有 `BlocklyStack` を返す（未作成なら生成）。"""
    key = Path(app_dir).resolve()
    with _LOCK:
        existing = _STACKS.get(key)
        if existing is not None:
            return existing
        svc = BlocklyService(key)
        trial = TrialManager(svc, live_hub=svc.live_hub)
        record = RecordManager(live_hub=svc.live_hub)
        stack = BlocklyStack(
            app_dir=key,
            service=svc,
            trial_manager=trial,
            record_manager=record,
        )
        _STACKS[key] = stack
        return stack


def reset_shared_blockly_stack(app_dir: str | Path | None = None) -> None:
    """共有シングルトンを破棄する（テスト隔離用）。"""
    with _LOCK:
        if app_dir is None:
            _STACKS.clear()
        else:
            _STACKS.pop(Path(app_dir).resolve(), None)
