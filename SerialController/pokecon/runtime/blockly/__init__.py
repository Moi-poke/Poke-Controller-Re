#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Blockly v2 ランタイムサービス層（GUI 非依存）。"""

from __future__ import annotations

from pokecon.runtime.blockly.extensions import (
    ExtensionLoadReport,
    ExtensionRegistry,
)
from pokecon.runtime.blockly.live_hub import LiveHub
from pokecon.runtime.blockly.record import RecordManager, events_to_v2_blocks
from pokecon.runtime.blockly.service import (
    BlocklyService,
    ExternalEditConflictError,
)
from pokecon.runtime.blockly.session import (
    AiPatchEntry,
    EditSession,
    RevisionConflictError,
    SessionKey,
    SessionStore,
)
from pokecon.runtime.blockly.singleton import (
    BlocklyStack,
    get_shared_blockly_stack,
    reset_shared_blockly_stack,
)
from pokecon.runtime.blockly.trial import (
    TrialManager,
    TrialRunnerBridge,
    TrialSession,
)

__all__ = [
    "AiPatchEntry",
    "BlocklyService",
    "BlocklyStack",
    "EditSession",
    "ExtensionLoadReport",
    "ExtensionRegistry",
    "ExternalEditConflictError",
    "LiveHub",
    "RecordManager",
    "RevisionConflictError",
    "SessionKey",
    "SessionStore",
    "TrialManager",
    "TrialRunnerBridge",
    "TrialSession",
    "events_to_v2_blocks",
    "get_shared_blockly_stack",
    "reset_shared_blockly_stack",
]
