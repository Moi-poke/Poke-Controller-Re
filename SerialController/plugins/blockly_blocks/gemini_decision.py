#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gemini_decision.py - Blockly v2 標準同梱 Gemini AI 判定プラグイン。

生成コードは `control_server` 等の上位層を import せず、
`ImageProcPythonCommand` が標準で備える `self.decideYesNo` / `self.decideChoice`
を直接呼び出す（AST 公開面ホワイトリストにそのまま適合する）。
API キー未設定時でも `拡張` カテゴリへ常に表示し、tooltip で設定案内を行う。
"""

from __future__ import annotations

import pprint
from collections.abc import Callable, Mapping
from typing import Any

from pokecon.domain.blockly.schema import (
    ExtensionBlockDef,
    FieldSpec,
    parse_crop,
)

_API_KEY_HINT = (
    "Gemini API キー未設定時は、実行前に環境変数または設定画面で設定してください。"
)


def _crop_kwarg(raw_crop: Any) -> str:
    if not raw_crop or not str(raw_crop).strip():
        return ""
    parsed = parse_crop(str(raw_crop))
    if parsed is None:
        return ""
    return f", crop={parsed!r}"


def _emit_yes_no(block: Mapping[str, Any], _ctx: Any) -> str:
    fields = block.get("fields")
    fmap = fields if isinstance(fields, Mapping) else {}
    prompt = str(fmap.get("PROMPT", "") or "")
    try:
        threshold = float(fmap.get("THRESHOLD", 0.8))
    except (TypeError, ValueError):
        threshold = 0.8
    threshold = max(0.0, min(1.0, threshold))
    crop_kw = _crop_kwarg(fmap.get("CROP", ""))
    return (
        f"self.decideYesNo({pprint.pformat(prompt)}, threshold={threshold!r}{crop_kw})"
    )


def _emit_choice(block: Mapping[str, Any], _ctx: Any) -> str:
    fields = block.get("fields")
    fmap = fields if isinstance(fields, Mapping) else {}
    prompt = str(fmap.get("PROMPT", "") or "")
    raw_choices = str(fmap.get("CHOICES", "はい,いいえ") or "はい,いいえ")
    choices = [c.strip() for c in raw_choices.split(",") if c.strip()]
    if not choices:
        choices = ["はい", "いいえ"]
    try:
        min_conf = float(fmap.get("MIN_CONFIDENCE", 0.6))
    except (TypeError, ValueError):
        min_conf = 0.6
    min_conf = max(0.0, min(1.0, min_conf))
    crop_kw = _crop_kwarg(fmap.get("CROP", ""))
    return (
        f"self.decideChoice({pprint.pformat(prompt)}, "
        f"{pprint.pformat(choices)}, min_confidence={min_conf!r}{crop_kw})"
    )


def register(register_block: Callable[[ExtensionBlockDef], None]) -> None:
    """Gemini AI 判定の 2 ブロックを Blockly v2 へ登録する。"""
    register_block(
        ExtensionBlockDef(
            id="gemini_decide_yes_no",
            category_label="Gemini AI 判定",
            label="AIに聞く %1",
            kind="value",
            colour="#7C3AED",
            icon="aisparkle",
            output="Boolean",
            tooltip=f"現在の画面を Gemini で Yes/No 判定します。{_API_KEY_HINT}",
            fields=(
                FieldSpec(
                    name="PROMPT",
                    field_type="text",
                    label="質問内容",
                    default="バトル画面ですか？",
                    required=True,
                ),
                FieldSpec(
                    name="THRESHOLD",
                    field_type="number",
                    label="確信度しきい値",
                    default=0.8,
                    minimum=0.0,
                    maximum=1.0,
                    advanced=True,
                ),
                FieldSpec(
                    name="CROP",
                    field_type="crop_picker",
                    label="調べる範囲",
                    default="",
                    advanced=True,
                ),
            ),
            emitter=_emit_yes_no,
            source="plugin",
            source_name="gemini_decision",
        )
    )
    register_block(
        ExtensionBlockDef(
            id="gemini_decide_choice",
            category_label="Gemini AI 判定",
            label="AIに選ばせる %1 候補 %2",
            kind="value",
            colour="#7C3AED",
            icon="aisparkle",
            output="String",
            tooltip=f"現在の画面を候補から分類します。{_API_KEY_HINT}",
            fields=(
                FieldSpec(
                    name="PROMPT",
                    field_type="text",
                    label="質問内容",
                    default="今の画面はどれですか？",
                    required=True,
                ),
                FieldSpec(
                    name="CHOICES",
                    field_type="text",
                    label="候補（カンマ区切り）",
                    default="はい,いいえ",
                    required=True,
                ),
                FieldSpec(
                    name="MIN_CONFIDENCE",
                    field_type="number",
                    label="最低確信度",
                    default=0.6,
                    minimum=0.0,
                    maximum=1.0,
                    advanced=True,
                ),
                FieldSpec(
                    name="CROP",
                    field_type="crop_picker",
                    label="調べる範囲",
                    default="",
                    advanced=True,
                ),
            ),
            emitter=_emit_choice,
            source="plugin",
            source_name="gemini_decision",
        )
    )
