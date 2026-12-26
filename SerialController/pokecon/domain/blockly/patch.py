#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""patch.py - AI 共同編集用の差分パッチ適用・逆パッチ生成（純粋ロジック）。

元 `BlocklyDocument` を破壊せずディープコピー上へ原子的に適用し、
1 件でも失敗した場合は `ok=False`（`document=None`）を返す。
成功時は逆順の復元操作列 `inverse_ops` を返す。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pokecon.domain.blockly.schema import (
    BlocklyDocument,
    BlocklyMeta,
    Diagnostic,
    ExtensionBlockDef,
)

PatchOpKind = Literal[
    "set_field",
    "set_comment",
    "set_meta",
    "set_inputs",
    "insert_after",
    "replace_block",
    "delete_block",
]

_MISSING: Any = object()


@dataclass(frozen=True, slots=True)
class PatchOp:
    """差分パッチ 1 操作。"""

    op: PatchOpKind
    block_id: str | None = None
    field: str | None = None
    value: Any = None
    block: dict[str, Any] | None = None
    inputs: list[dict[str, Any]] | None = None
    name: str | None = None
    tags: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"op": self.op}
        if self.block_id is not None:
            out["blockId"] = self.block_id
        if self.field is not None:
            out["field"] = self.field
        if self.value is not None:
            out["value"] = copy.deepcopy(self.value)
        if self.block is not None:
            out["block"] = copy.deepcopy(self.block)
        if self.inputs is not None:
            out["inputs"] = copy.deepcopy(self.inputs)
        if self.name is not None:
            out["name"] = self.name
        if self.tags is not None:
            out["tags"] = list(self.tags)
        return out


@dataclass(frozen=True, slots=True)
class PatchResult:
    """差分パッチ適用結果。"""

    ok: bool
    document: BlocklyDocument | None
    inverse_ops: list[PatchOp] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    affected_block_ids: list[str] = field(default_factory=list)


def _find_block(
    workspace: dict[str, Any], target_id: str
) -> (
    tuple[dict[str, Any], dict[str, Any] | list[Any], str | int, dict[str, Any] | None]
    | None
):
    """`(block, parent_container, key_or_index, owner_block)` を返す。見つからなければ None。"""
    blocks_node = workspace.get("blocks")
    if not isinstance(blocks_node, dict):
        return None
    top_list = blocks_node.get("blocks")
    if not isinstance(top_list, list):
        return None

    stack: list[
        tuple[
            dict[str, Any], dict[str, Any] | list[Any], str | int, dict[str, Any] | None
        ]
    ] = []
    for idx in range(len(top_list) - 1, -1, -1):
        item = top_list[idx]
        if isinstance(item, dict):
            stack.append((item, top_list, idx, None))

    while stack:
        blk, parent, key, owner = stack.pop()
        if str(blk.get("id", "")) == target_id:
            return (blk, parent, key, owner)
        nxt = blk.get("next")
        if isinstance(nxt, dict) and isinstance(nxt.get("block"), dict):
            stack.append((nxt["block"], nxt, "block", blk))
        inputs = blk.get("inputs")
        if isinstance(inputs, dict):
            for slot in inputs.values():
                if not isinstance(slot, dict):
                    continue
                if isinstance(slot.get("block"), dict):
                    stack.append((slot["block"], slot, "block", None))
                if isinstance(slot.get("shadow"), dict):
                    stack.append((slot["shadow"], slot, "shadow", None))
    return None


def _apply_one(
    meta: BlocklyMeta,
    inputs: tuple[dict[str, Any], ...],
    workspace: dict[str, Any],
    op: PatchOp,
) -> tuple[
    BlocklyMeta,
    tuple[dict[str, Any], ...],
    PatchOp | None,
    Diagnostic | None,
]:
    if op.op == "set_meta":
        old_name = meta.name
        old_tags = list(meta.tags)
        new_name = meta.name if op.name is None else str(op.name)
        new_tags = (
            meta.tags
            if op.tags is None
            else tuple(str(t).strip() for t in op.tags if str(t).strip())
        )
        new_meta = BlocklyMeta(
            stem=meta.stem,
            name=new_name,
            tags=new_tags,
            scope=meta.scope,
            py_sha256=meta.py_sha256,
            updated_by="ai",
        )
        return (
            new_meta,
            inputs,
            PatchOp(op="set_meta", name=old_name, tags=old_tags),
            None,
        )

    if op.op == "set_inputs":
        if op.inputs is None or not isinstance(op.inputs, list):
            return (
                meta,
                inputs,
                None,
                Diagnostic(
                    "error", "invalid_patch", "set_inputs には inputs 配列が必要です。"
                ),
            )
        old_inputs = copy.deepcopy(list(inputs))
        new_inputs = tuple(copy.deepcopy(op.inputs))
        return (
            meta,
            new_inputs,
            PatchOp(op="set_inputs", inputs=old_inputs),
            None,
        )

    if not op.block_id:
        return (
            meta,
            inputs,
            None,
            Diagnostic(
                "error", "missing_block_id", f"{op.op} には block_id が必要です。"
            ),
        )

    found = _find_block(workspace, op.block_id)
    if found is None:
        return (
            meta,
            inputs,
            None,
            Diagnostic(
                "error",
                "block_not_found",
                f"指定されたブロックが見つかりません: {op.block_id}",
                block_id=op.block_id,
            ),
        )
    blk, parent, key, owner = found

    if op.op == "set_field":
        if not op.field:
            return (
                meta,
                inputs,
                None,
                Diagnostic(
                    "error",
                    "missing_field",
                    "set_field には field 名が必要です。",
                    block_id=op.block_id,
                ),
            )
        fields = blk.setdefault("fields", {})
        if not isinstance(fields, dict):
            return (
                meta,
                inputs,
                None,
                Diagnostic(
                    "error",
                    "invalid_fields",
                    "ブロックの fields 構造が不正です。",
                    block_id=op.block_id,
                ),
            )
        old_val = copy.deepcopy(fields.get(op.field, _MISSING))
        fields[op.field] = copy.deepcopy(op.value)
        inv = PatchOp(
            op="set_field",
            block_id=op.block_id,
            field=op.field,
            value=None if old_val is _MISSING else old_val,
        )
        return meta, inputs, inv, None

    if op.op == "set_comment":
        old_comment = copy.deepcopy(blk.get("comment"))
        if op.value is None or str(op.value) == "":
            blk.pop("comment", None)
        else:
            blk["comment"] = str(op.value)
        inv = PatchOp(
            op="set_comment",
            block_id=op.block_id,
            value=old_comment,
        )
        return meta, inputs, inv, None

    if op.op == "insert_after":
        if not isinstance(op.block, dict) or not op.block.get("id"):
            return (
                meta,
                inputs,
                None,
                Diagnostic(
                    "error",
                    "invalid_insert_block",
                    "insert_after には id 付き block が必要です。",
                    block_id=op.block_id,
                ),
            )
        new_id = str(op.block["id"])
        if _find_block(workspace, new_id) is not None:
            return (
                meta,
                inputs,
                None,
                Diagnostic(
                    "error",
                    "duplicate_block_id",
                    f"ブロック ID が重複しています: {new_id}",
                    block_id=new_id,
                ),
            )
        new_blk = copy.deepcopy(op.block)
        old_next = blk.get("next")
        if isinstance(old_next, dict) and isinstance(old_next.get("block"), dict):
            tail = new_blk
            while isinstance(tail.get("next"), dict) and isinstance(
                tail["next"].get("block"), dict
            ):
                tail = tail["next"]["block"]
            tail["next"] = copy.deepcopy(old_next)
        blk["next"] = {"block": new_blk}
        inv = PatchOp(op="delete_block", block_id=new_id)
        return meta, inputs, inv, None

    if op.op == "replace_block":
        if not isinstance(op.block, dict) or not op.block.get("id"):
            return (
                meta,
                inputs,
                None,
                Diagnostic(
                    "error",
                    "invalid_replace_block",
                    "replace_block には id 付き block が必要です。",
                    block_id=op.block_id,
                ),
            )
        old_blk = copy.deepcopy(blk)
        new_blk = copy.deepcopy(op.block)
        new_id = str(new_blk["id"])
        if isinstance(parent, list) and isinstance(key, int):
            parent[key] = new_blk
        elif isinstance(parent, dict) and isinstance(key, str):
            parent[key] = new_blk
        inv = PatchOp(op="replace_block", block_id=new_id, block=old_blk)
        return meta, inputs, inv, None

    if op.op == "delete_block":
        old_next = blk.get("next")
        old_snapshot = copy.deepcopy(blk)
        # 逆操作用に next は外して単体復元させるため保持しない
        if isinstance(parent, list) and isinstance(key, int):
            del parent[key]
            return (
                meta,
                inputs,
                PatchOp(
                    op="replace_block",
                    block_id=op.block_id,
                    block=old_snapshot,
                ),
                None,
            )
        if isinstance(parent, dict) and isinstance(key, str):
            old_snapshot_no_tail = copy.deepcopy(blk)
            old_snapshot_no_tail.pop("next", None)
            if isinstance(old_next, dict) and isinstance(old_next.get("block"), dict):
                parent[key] = old_next["block"]
            else:
                parent.pop(key, None)
                if owner is not None and owner.get("next") is parent and not parent:
                    owner.pop("next", None)
            return (
                meta,
                inputs,
                PatchOp(
                    op="replace_block",
                    block_id=(
                        str(old_next["block"].get("id", ""))
                        if isinstance(old_next, dict)
                        and isinstance(old_next.get("block"), dict)
                        else op.block_id
                    ),
                    block=old_snapshot,
                ),
                None,
            )

    return (
        meta,
        inputs,
        None,
        Diagnostic("error", "unsupported_patch_op", f"未対応のパッチ操作です: {op.op}"),
    )


def apply_patch(
    doc: BlocklyDocument,
    ops: Sequence[PatchOp],
    *,
    extensions: Mapping[str, ExtensionBlockDef] | None = None,
) -> PatchResult:
    """差分パッチを原子的に適用し、成功時は逆パッチ列を返す。"""
    del extensions  # 将来の型制約検証フック用（インターフェース固定）
    meta = BlocklyMeta(
        stem=doc.meta.stem,
        name=doc.meta.name,
        tags=doc.meta.tags,
        scope=doc.meta.scope,
        requires=doc.meta.requires,
        py_sha256=doc.meta.py_sha256,
        updated_by="ai",
    )
    inputs = copy.deepcopy(doc.inputs)
    workspace = copy.deepcopy(doc.workspace)
    inverse_ops: list[PatchOp] = []
    affected: list[str] = []
    diags: list[Diagnostic] = []

    for op in ops:
        meta, inputs, inv, err = _apply_one(meta, inputs, workspace, op)
        if err is not None:
            diags.append(err)
            return PatchResult(
                ok=False, document=None, inverse_ops=[], diagnostics=diags
            )
        if inv is not None:
            inverse_ops.append(inv)
        if op.block_id and op.block_id not in affected:
            affected.append(op.block_id)

    inverse_ops.reverse()
    new_doc = BlocklyDocument(
        meta=meta,
        inputs=inputs,
        workspace=workspace,
        format=doc.format,
    )
    return PatchResult(
        ok=True,
        document=new_doc,
        inverse_ops=inverse_ops,
        diagnostics=diags,
        affected_block_ids=affected,
    )
