#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Blockly v2 純粋ドメイン層（`format: 2` / Python SSOT / Node.js 不要）。"""

from __future__ import annotations

from pokecon.domain.blockly.catalog_core import (
    CORE_CATEGORIES,
    build_core_catalog,
    export_catalog_json,
)
from pokecon.domain.blockly.codegen import GenerateResult, generate_python
from pokecon.domain.blockly.patch import PatchOp, PatchResult, apply_patch
from pokecon.domain.blockly.schema import (
    ALLOWED_FIELD_TYPES,
    FORMAT_VERSION,
    MAX_WORKSPACE_DEPTH,
    STICK_LABELS,
    TARGET_LABELS,
    V1_REJECT_MESSAGE,
    VALID_BUTTONS,
    VALID_DIRECTIONS,
    VALID_HATS,
    VALID_STICKS,
    VALID_TARGETS,
    BlockDef,
    BlocklyDocument,
    BlocklyMeta,
    CategoryDef,
    Diagnostic,
    ExtensionBlockDef,
    FieldOption,
    FieldSpec,
    InputSlotSpec,
    ScopeSpec,
    check_depth,
    document_to_dict,
    parse_crop,
    parse_document,
    parse_stick_pad,
    walk_blocks,
)
from pokecon.domain.blockly.validator import (
    validate_document,
    validate_generated_code,
    validate_stem,
)

__all__ = [
    "ALLOWED_FIELD_TYPES",
    "CORE_CATEGORIES",
    "FORMAT_VERSION",
    "MAX_WORKSPACE_DEPTH",
    "STICK_LABELS",
    "TARGET_LABELS",
    "V1_REJECT_MESSAGE",
    "VALID_BUTTONS",
    "VALID_DIRECTIONS",
    "VALID_HATS",
    "VALID_STICKS",
    "VALID_TARGETS",
    "BlockDef",
    "BlocklyDocument",
    "BlocklyMeta",
    "CategoryDef",
    "Diagnostic",
    "ExtensionBlockDef",
    "FieldOption",
    "FieldSpec",
    "GenerateResult",
    "InputSlotSpec",
    "PatchOp",
    "PatchResult",
    "ScopeSpec",
    "apply_patch",
    "build_core_catalog",
    "check_depth",
    "document_to_dict",
    "export_catalog_json",
    "generate_python",
    "parse_crop",
    "parse_document",
    "parse_stick_pad",
    "validate_document",
    "validate_generated_code",
    "validate_stem",
    "walk_blocks",
]
