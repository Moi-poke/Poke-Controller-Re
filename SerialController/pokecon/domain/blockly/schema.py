#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""schema.py - Blockly v2 (`format: 2`) の純粋データモデル・パース・正規化（Tk / I/O 非依存）。

旧 v1（`format` 欠如または `format != 2`）は後方互換を持たせず安全に拒否する。
内部値（例: `Button.A` / `Stick.LEFT`）と UI 表示ラベル（例: `Aボタン` / `左スティック`）を
このモジュールで分離して定義する。
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

FORMAT_VERSION = 2
MAX_WORKSPACE_DEPTH = 128

V1_REJECT_MESSAGE = "旧形式（v1）のファイルです。Blockly v2 では開けません。"
DEEP_WORKSPACE_ERROR = "ワークスペースの入れ子が深すぎます（処理上限を超えています）。"

ALLOWED_FIELD_TYPES: frozenset[str] = frozenset(
    {
        "text",
        "number",
        "checkbox",
        "dropdown",
        "variable",
        "button",
        "stick_pad",
        "template_picker",
        "crop_picker",
        "color_hsv",
        "region_picker",
        "scene_picker",
        "command_picker",
    }
)

VALID_BUTTONS: tuple[str, ...] = (
    "Button.A",
    "Button.B",
    "Button.X",
    "Button.Y",
    "Button.L",
    "Button.R",
    "Button.ZL",
    "Button.ZR",
    "Button.MINUS",
    "Button.PLUS",
    "Button.HOME",
    "Button.CAPTURE",
    "Button.LCLICK",
    "Button.RCLICK",
)

VALID_HATS: tuple[str, ...] = (
    "Hat.TOP",
    "Hat.TOP_RIGHT",
    "Hat.RIGHT",
    "Hat.BTM_RIGHT",
    "Hat.BTM",
    "Hat.BTM_LEFT",
    "Hat.LEFT",
    "Hat.TOP_LEFT",
)

VALID_DIRECTIONS: tuple[str, ...] = (
    "Direction.UP",
    "Direction.UP_RIGHT",
    "Direction.RIGHT",
    "Direction.DOWN_RIGHT",
    "Direction.DOWN",
    "Direction.DOWN_LEFT",
    "Direction.LEFT",
    "Direction.UP_LEFT",
    "Direction.R_UP",
    "Direction.R_UP_RIGHT",
    "Direction.R_RIGHT",
    "Direction.R_DOWN_RIGHT",
    "Direction.R_DOWN",
    "Direction.R_DOWN_LEFT",
    "Direction.R_LEFT",
    "Direction.R_UP_LEFT",
)

VALID_TARGETS: tuple[str, ...] = VALID_BUTTONS + VALID_HATS + VALID_DIRECTIONS
VALID_TARGET_SET: frozenset[str] = frozenset(VALID_TARGETS)
VALID_STICKS: tuple[str, ...] = ("LEFT", "RIGHT", "BOTH")

TARGET_LABELS: dict[str, str] = {
    "Button.A": "Aボタン",
    "Button.B": "Bボタン",
    "Button.X": "Xボタン",
    "Button.Y": "Yボタン",
    "Button.L": "Lボタン",
    "Button.R": "Rボタン",
    "Button.ZL": "ZLボタン",
    "Button.ZR": "ZRボタン",
    "Button.MINUS": "－ボタン",
    "Button.PLUS": "＋ボタン",
    "Button.HOME": "HOMEボタン",
    "Button.CAPTURE": "キャプチャボタン",
    "Button.LCLICK": "左スティック押し込み",
    "Button.RCLICK": "右スティック押し込み",
    "Hat.TOP": "十字キー上",
    "Hat.TOP_RIGHT": "十字キー右上",
    "Hat.RIGHT": "十字キー右",
    "Hat.BTM_RIGHT": "十字キー右下",
    "Hat.BTM": "十字キー下",
    "Hat.BTM_LEFT": "十字キー左下",
    "Hat.LEFT": "十字キー左",
    "Hat.TOP_LEFT": "十字キー左上",
    "Direction.UP": "左スティック上",
    "Direction.UP_RIGHT": "左スティック右上",
    "Direction.RIGHT": "左スティック右",
    "Direction.DOWN_RIGHT": "左スティック右下",
    "Direction.DOWN": "左スティック下",
    "Direction.DOWN_LEFT": "左スティック左下",
    "Direction.LEFT": "左スティック左",
    "Direction.UP_LEFT": "左スティック左上",
    "Direction.R_UP": "右スティック上",
    "Direction.R_UP_RIGHT": "右スティック右上",
    "Direction.R_RIGHT": "右スティック右",
    "Direction.R_DOWN_RIGHT": "右スティック右下",
    "Direction.R_DOWN": "右スティック下",
    "Direction.R_DOWN_LEFT": "右スティック左下",
    "Direction.R_LEFT": "右スティック左",
    "Direction.R_UP_LEFT": "右スティック左上",
}

STICK_LABELS: dict[str, str] = {
    "LEFT": "左スティック",
    "RIGHT": "右スティック",
    "BOTH": "両スティック",
}

_CROP_RE = re.compile(r"^\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$")
_PAD_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
_STEM_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """構造検査・コード生成・パッチ検証の統一診断エントリ。"""

    level: Literal["error", "warn"]
    code: str
    message: str
    block_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "level": self.level,
            "code": self.code,
            "message": self.message,
        }
        if self.block_id is not None:
            out["blockId"] = self.block_id
        return out


@dataclass(frozen=True, slots=True)
class FieldOption:
    """ドロップダウンの内部値と日本語表示ラベルの組。"""

    value: str
    label: str

    def to_dict(self) -> dict[str, str]:
        return {"value": self.value, "label": self.label}


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """ブロック 1 フィールドの定義。"""

    name: str
    field_type: str
    label: str = ""
    default: Any = None
    required: bool = False
    options: tuple[FieldOption, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    advanced: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "type": self.field_type,
            "label": self.label or self.name,
            "required": self.required,
        }
        if self.default is not None:
            out["default"] = self.default
        if self.options:
            out["options"] = [opt.to_dict() for opt in self.options]
        if self.minimum is not None:
            out["min"] = self.minimum
        if self.maximum is not None:
            out["max"] = self.maximum
        if self.advanced:
            out["advanced"] = True
        return out


@dataclass(frozen=True, slots=True)
class InputSlotSpec:
    """ブロックの接続入力スロット定義（statement / value）。"""

    name: str
    kind: Literal["statement", "value"]
    check: str | None = None
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "kind": self.kind}
        if self.check is not None:
            out["check"] = self.check
        if self.label:
            out["label"] = self.label
        return out


@dataclass(frozen=True, slots=True)
class CategoryDef:
    """左ツールボックスの固定カテゴリ定義（v2.2 6 カテゴリ IA）。"""

    id: str
    name: str
    colour: str
    icon: str
    sections: tuple[tuple[str, tuple[str, ...]], ...] = ()
    buttons: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "colour": self.colour,
            "icon": self.icon,
            "buttons": [{"label": lbl, "callbackKey": cb} for lbl, cb in self.buttons],
            "sections": [
                {"label": sec_lbl, "blocks": list(types)}
                for sec_lbl, types in self.sections
            ],
        }


@dataclass(frozen=True, slots=True)
class BlockDef:
    """コア／標準ブロック 1 種のスキーマ定義。"""

    type: str
    category: str
    kind: Literal["hat", "statement", "value"]
    label: str
    colour: str
    icon: str = ""
    tooltip: str = ""
    output: str | None = None
    fields: tuple[FieldSpec, ...] = ()
    inputs: tuple[InputSlotSpec, ...] = ()
    is_standard: bool = False
    is_terminal: bool = False
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.type,
            "category": self.category,
            "kind": self.kind,
            "label": self.label,
            "colour": self.colour,
            "fields": [f.to_dict() for f in self.fields],
            "inputs": [inp.to_dict() for inp in self.inputs],
        }
        if self.message:
            out["message"] = self.message
        if self.icon:
            out["icon"] = self.icon
        if self.tooltip:
            out["tooltip"] = self.tooltip
        if self.output is not None:
            out["output"] = self.output
        if self.is_standard:
            out["standard"] = True
        if self.is_terminal:
            out["terminal"] = True
        return out


EmitterFn = Callable[[Mapping[str, Any], Any], str]


@dataclass(frozen=True, slots=True)
class ExtensionBlockDef:
    """2 層拡張ブロック定義（Packs YAML の宣言的 emit またはプラグイン emitter）。"""

    id: str
    category_label: str
    label: str
    kind: Literal["statement", "value"]
    colour: str = "#7C3AED"
    icon: str = "pluginmodule"
    tooltip: str = ""
    output: str | None = None
    fields: tuple[FieldSpec, ...] = ()
    inputs: tuple[InputSlotSpec, ...] = ()
    emit: Mapping[str, Any] | None = None
    emitter: EmitterFn | None = None
    source: Literal["pack", "plugin"] = "pack"
    source_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.id,
            "category": "cat_ext",
            "categoryLabel": self.category_label,
            "kind": self.kind,
            "label": self.label,
            "colour": self.colour,
            "icon": self.icon,
            "source": self.source,
            "sourceName": self.source_name,
            "fields": [f.to_dict() for f in self.fields],
            "inputs": [inp.to_dict() for inp in self.inputs],
        }
        if self.tooltip:
            out["tooltip"] = self.tooltip
        if self.output is not None:
            out["output"] = self.output
        return out


@dataclass(frozen=True, slots=True)
class ScopeSpec:
    """保存先スコープ（単独コマンドまたは Packs 内コマンド）。"""

    kind: Literal["standalone", "pack"] = "standalone"
    pack: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "pack": self.pack}


@dataclass(frozen=True, slots=True)
class BlocklyMeta:
    """v2 `.blockly.json` のメタ情報。"""

    stem: str
    name: str
    tags: tuple[str, ...] = ("blockly",)
    scope: ScopeSpec = field(default_factory=ScopeSpec)
    requires: tuple[str, ...] = ()
    py_sha256: str = ""
    updated_by: Literal["human", "ai"] = "human"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "stem": self.stem,
            "name": self.name,
            "tags": list(self.tags),
            "scope": self.scope.to_dict(),
            "updatedBy": self.updated_by,
        }
        if self.requires:
            out["requires"] = list(self.requires)
        if self.py_sha256:
            out["pySha256"] = self.py_sha256
        return out


@dataclass(frozen=True, slots=True)
class BlocklyDocument:
    """Blockly v2 (`format: 2`) ドキュメント全体。"""

    meta: BlocklyMeta
    inputs: tuple[dict[str, Any], ...]
    workspace: dict[str, Any]
    format: int = FORMAT_VERSION


def parse_stick_pad(raw: Any) -> tuple[int, int] | None:
    """`"angle,mag"` 形式を `(angle_deg, mag_pct)` へ正規化する。不正なら None。"""
    if not isinstance(raw, str):
        return None
    m = _PAD_RE.match(raw)
    if m is None:
        return None
    try:
        angle = round(float(m.group(1))) % 360
        mag = round(float(m.group(2)))
    except ValueError:
        return None
    if not (0 <= mag <= 100):
        return None
    return (angle, mag)


def parse_crop(raw: Any) -> tuple[int, int, int, int] | None:
    """`"x1,y1,x2,y2"` 形式を 4 要素タプルへ解析する。不正なら None。"""
    if not isinstance(raw, str):
        return None
    m = _CROP_RE.match(raw)
    if m is None:
        return None
    x1, y1, x2, y2 = (int(m.group(i)) for i in range(1, 5))
    if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def check_depth(obj: Any, *, max_depth: int = MAX_WORKSPACE_DEPTH) -> bool:
    """JSON 構造の入れ子深さが上限以内か非再帰で判定する。"""
    stack: list[tuple[Any, int]] = [(obj, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            return False
        if isinstance(cur, Mapping):
            for v in cur.values():
                if isinstance(v, (Mapping, list)):
                    stack.append((v, depth + 1))
        elif isinstance(cur, list):
            for item in cur:
                if isinstance(item, (Mapping, list)):
                    stack.append((item, depth + 1))
    return True


def is_valid_identifier_stem(stem: str) -> bool:
    """保存名・識別子の基本形式を判定する。"""
    return isinstance(stem, str) and _STEM_RE.fullmatch(stem) is not None


def _parse_scope(raw: Any) -> tuple[ScopeSpec | None, list[Diagnostic]]:
    if raw is None:
        return ScopeSpec(), []
    if not isinstance(raw, Mapping):
        return None, [
            Diagnostic(
                "error",
                "invalid_scope",
                "meta.scope はオブジェクト形式で指定してください。",
            )
        ]
    kind = str(raw.get("kind", "standalone")).strip()
    pack = str(raw.get("pack", "") or "").strip()
    if kind not in ("standalone", "pack"):
        return None, [
            Diagnostic(
                "error",
                "invalid_scope",
                f"meta.scope.kind は standalone / pack のいずれかです: {kind!r}",
            )
        ]
    if kind == "pack" and not pack:
        return None, [
            Diagnostic(
                "error",
                "invalid_scope",
                "pack スコープでは meta.scope.pack の指定が必須です。",
            )
        ]
    return ScopeSpec(kind="pack" if kind == "pack" else "standalone", pack=pack), []


def parse_document(raw: Any) -> tuple[BlocklyDocument | None, list[Diagnostic]]:
    """生 dict を BlocklyDocument（`format: 2`）へ厳格にパースする。"""
    if not isinstance(raw, Mapping):
        return None, [
            Diagnostic(
                "error",
                "invalid_document",
                "ワークスペースファイルは JSON オブジェクトである必要があります。",
            )
        ]

    if not check_depth(raw):
        return None, [Diagnostic("error", "workspace_too_deep", DEEP_WORKSPACE_ERROR)]

    fmt = raw.get("format")
    if fmt != FORMAT_VERSION:
        return None, [Diagnostic("error", "unsupported_format", V1_REJECT_MESSAGE)]

    diags: list[Diagnostic] = []
    meta_raw = raw.get("meta")
    if not isinstance(meta_raw, Mapping):
        return None, [
            Diagnostic(
                "error",
                "missing_meta",
                "meta セクションがありません（format: 2）。",
            )
        ]

    stem = str(meta_raw.get("stem", "") or "").strip()
    name = str(meta_raw.get("name", "") or "").strip()
    tags_raw = meta_raw.get("tags", ["blockly"])
    if not isinstance(tags_raw, list) or not all(isinstance(t, str) for t in tags_raw):
        diags.append(
            Diagnostic(
                "error",
                "invalid_tags",
                "meta.tags は文字列配列で指定してください。",
            )
        )
        tags: tuple[str, ...] = ("blockly",)
    else:
        tags = tuple(t.strip() for t in tags_raw if t.strip())

    requires_raw = meta_raw.get("requires", [])
    if not isinstance(requires_raw, list) or not all(
        isinstance(r, str) for r in requires_raw
    ):
        diags.append(
            Diagnostic(
                "error",
                "invalid_requires",
                "meta.requires は文字列配列で指定してください。",
            )
        )
        requires: tuple[str, ...] = ()
    else:
        requires = tuple(r.strip() for r in requires_raw if r.strip())

    scope, scope_diags = _parse_scope(meta_raw.get("scope"))
    diags.extend(scope_diags)

    updated_by_raw = str(meta_raw.get("updatedBy", "human") or "human").strip()
    updated_by: Literal["human", "ai"] = "ai" if updated_by_raw == "ai" else "human"
    py_sha256 = str(meta_raw.get("pySha256", "") or "").strip()

    inputs_raw = raw.get("inputs", [])
    if not isinstance(inputs_raw, list):
        diags.append(
            Diagnostic(
                "error",
                "invalid_inputs",
                "inputs は配列で指定してください。",
            )
        )
        inputs: tuple[dict[str, Any], ...] = ()
    else:
        inputs = tuple(copy.deepcopy(item) for item in inputs_raw)

    ws_raw = raw.get("workspace")
    if not isinstance(ws_raw, Mapping):
        diags.append(
            Diagnostic(
                "error",
                "missing_workspace",
                "workspace セクションがありません。",
            )
        )
        workspace: dict[str, Any] = {"blocks": {"languageVersion": 0, "blocks": []}}
    else:
        workspace = copy.deepcopy(dict(ws_raw))

    if any(d.level == "error" for d in diags) or scope is None:
        return None, diags

    meta = BlocklyMeta(
        stem=stem,
        name=name,
        tags=tags,
        scope=scope,
        requires=requires,
        py_sha256=py_sha256,
        updated_by=updated_by,
    )
    return (
        BlocklyDocument(
            meta=meta,
            inputs=inputs,
            workspace=workspace,
            format=FORMAT_VERSION,
        ),
        diags,
    )


def document_to_dict(doc: BlocklyDocument) -> dict[str, Any]:
    """BlocklyDocument を JSON 保存可能な辞書へ変換する。"""
    return {
        "format": FORMAT_VERSION,
        "meta": doc.meta.to_dict(),
        "inputs": copy.deepcopy(list(doc.inputs)),
        "workspace": copy.deepcopy(doc.workspace),
    }


def walk_blocks(workspace: Mapping[str, Any]) -> list[tuple[dict[str, Any], bool]]:
    """workspace 内の全ブロックを `(block_dict, is_top_level)` の順で返す。

    `shadow` ブロックも走査対象に含める（値検証・入力チェックのため）。
    """
    out: list[tuple[dict[str, Any], bool]] = []
    blocks_node = workspace.get("blocks")
    if not isinstance(blocks_node, Mapping):
        return out
    top_list = blocks_node.get("blocks")
    if not isinstance(top_list, list):
        return out

    stack: list[tuple[dict[str, Any], bool]] = []
    for top in reversed(top_list):
        if isinstance(top, dict):
            stack.append((top, True))

    while stack:
        blk, is_top = stack.pop()
        out.append((blk, is_top))
        nxt = blk.get("next")
        if isinstance(nxt, Mapping):
            nb = nxt.get("block")
            if isinstance(nb, dict):
                stack.append((nb, False))
        inputs = blk.get("inputs")
        if isinstance(inputs, Mapping):
            for inp_val in reversed(list(inputs.values())):
                if not isinstance(inp_val, Mapping):
                    continue
                child = inp_val.get("block")
                if isinstance(child, dict):
                    stack.append((child, False))
                shadow = inp_val.get("shadow")
                if isinstance(shadow, dict):
                    stack.append((shadow, False))
    return out
