#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""catalog_core.py - Blockly v2 の固定 6 カテゴリ・標準 20 種・PokeCon コアブロック定義 SSOT。

UI（フロントエンド ES Modules）・バリデータ・AI カタログ API (`/v1/blockly/schema`) が
すべてこのファイルを参照する。Node.js は不要。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pokecon.domain.blockly.schema import (
    FORMAT_VERSION,
    STICK_LABELS,
    TARGET_LABELS,
    VALID_STICKS,
    VALID_TARGETS,
    BlockDef,
    CategoryDef,
    ExtensionBlockDef,
    FieldOption,
    FieldSpec,
    InputSlotSpec,
)

# WCAG AA (4.5:1) 以上を満たすカテゴリ／ブロック配色
CLR_OPERATE = "#2563EB"
CLR_OBSERVE = "#0F766E"
CLR_FLOW = "#15803D"
CLR_LOGIC = "#14532D"
CLR_DATA = "#B45309"
CLR_PARTS = "#4338CA"
CLR_EXT = "#7C3AED"
CLR_PROGRAM = "#1D4ED8"
CLR_COMMENT = "#64748B"

_TARGET_OPTIONS = tuple(
    FieldOption(value=t, label=TARGET_LABELS.get(t, t)) for t in VALID_TARGETS
)
_STICK_OPTIONS = tuple(
    FieldOption(value=s, label=STICK_LABELS.get(s, s)) for s in VALID_STICKS
)
_POLICY_OPTIONS = (
    FieldOption("default", "既定値を使う"),
    FieldOption("fail", "不足なら停止"),
    FieldOption("dialog", "実行時に確認"),
)
_PRINT_KIND_OPTIONS = (
    FieldOption("print", "通常ログ"),
    FieldOption("print2", "強調ログ"),
)
_DISCORD_KIND_OPTIONS = (
    FieldOption("text", "文字"),
    FieldOption("image", "画像"),
)
_MOTION_END_OPTIONS = (
    FieldOption("CONT", "倒したまま"),
    FieldOption("RELEASE", "最後に離す"),
)

# v2.2 固定 6 カテゴリ情報設計（IA）
CORE_CATEGORIES: tuple[CategoryDef, ...] = (
    CategoryDef(
        id="cat_operate",
        name="操作する",
        colour=CLR_OPERATE,
        icon="gamepad",
        sections=(
            (
                "ボタン",
                (
                    "pokecon_press",
                    "pokecon_press_rep",
                    "pokecon_hold",
                    "pokecon_hold_end",
                ),
            ),
            (
                "スティック・時間",
                (
                    "pokecon_stick",
                    "pokecon_stick_release",
                    "pokecon_motion",
                    "pokecon_motion2",
                    "pokecon_wait",
                    "pokecon_gyro_play",
                ),
            ),
        ),
    ),
    CategoryDef(
        id="cat_observe",
        name="見る・待つ",
        colour=CLR_OBSERVE,
        icon="observe_wait",
        buttons=(("実画面から条件を作る", "OPEN_VISION_MODAL"),),
        sections=(
            (
                "待つ（これだけで動く）",
                (
                    "pokecon_vision_wait_appear",
                    "pokecon_vision_wait_gone",
                    "pokecon_vision_wait_count",
                    "pokecon_vision_press_until",
                    "pokecon_vision_press_until_gone",
                    "pokecon_screen_scene_wait",
                    "pokecon_vision_wait_stable",
                    "pokecon_audio_wait_tone",
                ),
            ),
            (
                "調べる（もし〜に入れる）",
                (
                    "pokecon_vision_contains",
                    "pokecon_vision_count",
                    "pokecon_vision_position",
                    "pokecon_screen_ocr",
                    "pokecon_screen_scene_is",
                    "pokecon_vision_color",
                    "pokecon_screen_recognize",
                    "pokecon_audio_tone_contains",
                ),
            ),
            (
                "異常への備え",
                ("pokecon_screen_watch",),
            ),
        ),
    ),
    CategoryDef(
        id="cat_flow",
        name="流れ",
        colour=CLR_FLOW,
        icon="workflowloop",
        sections=(
            (
                "くりかえす",
                (
                    "controls_repeat_ext",
                    "controls_repeat",
                    "controls_whileUntil",
                    "controls_for",
                ),
            ),
            (
                "分ける・止める",
                (
                    "controls_if",
                    "controls_flow_statements",
                    "pokecon_finish",
                    "pokecon_elapsed",
                ),
            ),
        ),
    ),
    CategoryDef(
        id="cat_data",
        name="設定・データ",
        colour=CLR_DATA,
        icon="settings",
        buttons=(
            ("＋ 実行前の設定を追加", "ADD_RUNTIME_INPUT"),
            ("＋ 変数を作る", "ADD_VARIABLE"),
        ),
        sections=(
            ("実行前の設定", ("pokecon_input_get",)),
            (
                "変数・計算・文字",
                (
                    "variables_set",
                    "variables_get",
                    "math_change",
                    "math_number",
                    "math_arithmetic",
                    "math_modulo",
                    "math_random_int",
                    "math_random_float",
                    "logic_boolean",
                    "logic_compare",
                    "logic_operation",
                    "logic_negate",
                    "text",
                    "text_join",
                ),
            ),
        ),
    ),
    CategoryDef(
        id="cat_parts",
        name="部品・通知",
        colour=CLR_PARTS,
        icon="puzzlepiece",
        sections=(
            (
                "まとめる",
                (
                    "pokecon_call_command",
                    "pokecon_sub_def",
                    "pokecon_sub_call",
                    "pokecon_sub_call_value",
                ),
            ),
            (
                "知らせる・メモ",
                (
                    "pokecon_print",
                    "pokecon_screenshot",
                    "pokecon_discord",
                    "pokecon_comment",
                ),
            ),
        ),
    ),
    CategoryDef(
        id="cat_ext",
        name="拡張",
        colour=CLR_EXT,
        icon="pluginmodule",
        sections=(),
    ),
)


def _vision_common_fields(*, include_template: bool = True) -> tuple[FieldSpec, ...]:
    fields: list[FieldSpec] = []
    if include_template:
        fields.append(
            FieldSpec(
                "TEMPLATE", "template_picker", label="画像", default="", required=True
            )
        )
    fields.extend(
        (
            FieldSpec(
                "THRESHOLD",
                "number",
                label="しきい値",
                default=0.7,
                minimum=0.0,
                maximum=1.0,
            ),
            FieldSpec("CROP", "crop_picker", label="範囲", default=""),
            FieldSpec(
                "USE_GRAY", "checkbox", label="白黒比較", default=False, advanced=True
            ),
        )
    )
    return tuple(fields)


def _build_standard_blocks() -> list[BlockDef]:
    """許可する Blockly 標準ブロック 20 種。"""
    return [
        BlockDef(
            type="controls_repeat",
            category="cat_flow",
            kind="statement",
            label="回数くりかえし",
            colour=CLR_FLOW,
            is_standard=True,
            fields=(FieldSpec("TIMES", "number", label="回数", default=10, minimum=0),),
            inputs=(InputSlotSpec("DO", "statement", label="中身"),),
        ),
        BlockDef(
            type="controls_repeat_ext",
            category="cat_flow",
            kind="statement",
            label="くりかえす",
            colour=CLR_FLOW,
            is_standard=True,
            inputs=(
                InputSlotSpec("TIMES", "value", check="Number", label="回数"),
                InputSlotSpec("DO", "statement", label="中身"),
            ),
        ),
        BlockDef(
            type="controls_whileUntil",
            category="cat_flow",
            kind="statement",
            label="条件くりかえし",
            colour=CLR_FLOW,
            is_standard=True,
            fields=(
                FieldSpec(
                    "MODE",
                    "dropdown",
                    label="方式",
                    default="WHILE",
                    options=(
                        FieldOption("WHILE", "〜の間"),
                        FieldOption("UNTIL", "〜になるまで"),
                    ),
                ),
            ),
            inputs=(
                InputSlotSpec("BOOL", "value", check="Boolean", label="条件"),
                InputSlotSpec("DO", "statement", label="中身"),
            ),
        ),
        BlockDef(
            type="controls_for",
            category="cat_flow",
            kind="statement",
            label="数え上げくりかえし",
            colour=CLR_FLOW,
            is_standard=True,
            fields=(FieldSpec("VAR", "variable", label="変数", required=True),),
            inputs=(
                InputSlotSpec("FROM", "value", check="Number", label="開始"),
                InputSlotSpec("TO", "value", check="Number", label="終了"),
                InputSlotSpec("BY", "value", check="Number", label="増分"),
                InputSlotSpec("DO", "statement", label="中身"),
            ),
        ),
        BlockDef(
            type="controls_if",
            category="cat_flow",
            kind="statement",
            label="もし〜なら",
            colour=CLR_LOGIC,
            is_standard=True,
            inputs=(
                InputSlotSpec("IF0", "value", check="Boolean", label="条件"),
                InputSlotSpec("DO0", "statement", label="実行"),
            ),
        ),
        BlockDef(
            type="controls_flow_statements",
            category="cat_flow",
            kind="statement",
            label="くりかえし制御",
            colour=CLR_LOGIC,
            is_standard=True,
            is_terminal=True,
            fields=(
                FieldSpec(
                    "FLOW",
                    "dropdown",
                    label="動作",
                    default="BREAK",
                    options=(
                        FieldOption("BREAK", "抜ける"),
                        FieldOption("CONTINUE", "次へ進む"),
                    ),
                ),
            ),
        ),
        BlockDef(
            type="logic_boolean",
            category="cat_data",
            kind="value",
            label="真偽",
            output="Boolean",
            colour=CLR_LOGIC,
            is_standard=True,
            fields=(
                FieldSpec(
                    "BOOL",
                    "dropdown",
                    label="値",
                    default="TRUE",
                    options=(
                        FieldOption("TRUE", "はい"),
                        FieldOption("FALSE", "いいえ"),
                    ),
                ),
            ),
        ),
        BlockDef(
            type="logic_compare",
            category="cat_data",
            kind="value",
            label="比較",
            output="Boolean",
            colour=CLR_LOGIC,
            is_standard=True,
            fields=(
                FieldSpec(
                    "OP",
                    "dropdown",
                    label="記号",
                    default="EQ",
                    options=(
                        FieldOption("EQ", "="),
                        FieldOption("NEQ", "≠"),
                        FieldOption("LT", "<"),
                        FieldOption("LTE", "≤"),
                        FieldOption("GT", ">"),
                        FieldOption("GTE", "≥"),
                    ),
                ),
            ),
            inputs=(InputSlotSpec("A", "value"), InputSlotSpec("B", "value")),
        ),
        BlockDef(
            type="logic_negate",
            category="cat_data",
            kind="value",
            label="〜ではない",
            output="Boolean",
            colour=CLR_LOGIC,
            is_standard=True,
            inputs=(InputSlotSpec("BOOL", "value", check="Boolean"),),
        ),
        BlockDef(
            type="logic_operation",
            category="cat_data",
            kind="value",
            label="かつ／または",
            output="Boolean",
            colour=CLR_LOGIC,
            is_standard=True,
            fields=(
                FieldSpec(
                    "OP",
                    "dropdown",
                    label="接続",
                    default="AND",
                    options=(FieldOption("AND", "かつ"), FieldOption("OR", "または")),
                ),
            ),
            inputs=(
                InputSlotSpec("A", "value", check="Boolean"),
                InputSlotSpec("B", "value", check="Boolean"),
            ),
        ),
        BlockDef(
            type="math_arithmetic",
            category="cat_data",
            kind="value",
            label="計算",
            output="Number",
            colour=CLR_DATA,
            is_standard=True,
            fields=(
                FieldSpec(
                    "OP",
                    "dropdown",
                    label="演算",
                    default="ADD",
                    options=(
                        FieldOption("ADD", "+"),
                        FieldOption("MINUS", "-"),
                        FieldOption("MULTIPLY", "×"),
                        FieldOption("DIVIDE", "÷"),
                        FieldOption("POWER", "^"),
                    ),
                ),
            ),
            inputs=(
                InputSlotSpec("A", "value", check="Number"),
                InputSlotSpec("B", "value", check="Number"),
            ),
        ),
        BlockDef(
            type="math_change",
            category="cat_data",
            kind="statement",
            label="変数を増やす",
            colour=CLR_DATA,
            is_standard=True,
            fields=(FieldSpec("VAR", "variable", label="変数", required=True),),
            inputs=(InputSlotSpec("DELTA", "value", check="Number", label="増加量"),),
        ),
        BlockDef(
            type="math_modulo",
            category="cat_data",
            kind="value",
            label="あまり",
            output="Number",
            colour=CLR_DATA,
            is_standard=True,
            inputs=(
                InputSlotSpec("DIVIDEND", "value", check="Number"),
                InputSlotSpec("DIVISOR", "value", check="Number"),
            ),
        ),
        BlockDef(
            type="math_number",
            category="cat_data",
            kind="value",
            label="数値",
            output="Number",
            colour=CLR_DATA,
            is_standard=True,
            fields=(FieldSpec("NUM", "number", label="数", default=0),),
        ),
        BlockDef(
            type="math_random_float",
            category="cat_data",
            kind="value",
            label="小数乱数 (0〜1)",
            output="Number",
            colour=CLR_DATA,
            is_standard=True,
        ),
        BlockDef(
            type="math_random_int",
            category="cat_data",
            kind="value",
            label="整数乱数",
            output="Number",
            colour=CLR_DATA,
            is_standard=True,
            inputs=(
                InputSlotSpec("FROM", "value", check="Number"),
                InputSlotSpec("TO", "value", check="Number"),
            ),
        ),
        BlockDef(
            type="text",
            category="cat_data",
            kind="value",
            label="文字",
            output="String",
            colour=CLR_DATA,
            is_standard=True,
            fields=(FieldSpec("TEXT", "text", label="文字", default=""),),
        ),
        BlockDef(
            type="text_join",
            category="cat_data",
            kind="value",
            label="文字をつなぐ",
            output="String",
            colour=CLR_DATA,
            is_standard=True,
            inputs=(InputSlotSpec("ADD0", "value"), InputSlotSpec("ADD1", "value")),
        ),
        BlockDef(
            type="variables_get",
            category="cat_data",
            kind="value",
            label="変数の値",
            colour=CLR_DATA,
            is_standard=True,
            fields=(FieldSpec("VAR", "variable", label="変数", required=True),),
        ),
        BlockDef(
            type="variables_set",
            category="cat_data",
            kind="statement",
            label="変数に入れる",
            colour=CLR_DATA,
            is_standard=True,
            fields=(FieldSpec("VAR", "variable", label="変数", required=True),),
            inputs=(InputSlotSpec("VALUE", "value", label="値"),),
        ),
    ]


def _build_pokecon_blocks() -> list[BlockDef]:
    """PokeCon v2 コアブロック群。"""
    return [
        # --- ルート・サブルーチン ---
        BlockDef(
            type="pokecon_program",
            category="cat_parts",
            kind="hat",
            label="はじまり",
            message="はじまり %1",
            colour=CLR_PROGRAM,
            icon="checkpoint",
            tooltip="コマンドの開始地点（1 ファイルに 1 個）",
            fields=(
                FieldSpec(
                    "NAME",
                    "text",
                    label="表示名",
                    default="新しいコマンド",
                    required=True,
                ),
            ),
            inputs=(InputSlotSpec("DO", "statement", label="手順"),),
        ),
        BlockDef(
            type="pokecon_sub_def",
            category="cat_parts",
            kind="hat",
            label="部品を作る",
            message="部品 %1 を作る（引数 %2）",
            colour=CLR_PARTS,
            icon="puzzlepiece",
            fields=(
                FieldSpec(
                    "NAME", "text", label="部品名", default="my_sub", required=True
                ),
                FieldSpec("ARGS", "text", label="引数", default=""),
            ),
            inputs=(
                InputSlotSpec("DO", "statement", label="手順"),
                InputSlotSpec("RETURN", "value", label="戻り値"),
            ),
        ),
        BlockDef(
            type="pokecon_sub_call",
            category="cat_parts",
            kind="statement",
            label="部品を呼ぶ",
            message="部品 %1 を呼ぶ",
            colour=CLR_PARTS,
            icon="puzzlepiece",
            fields=(
                FieldSpec(
                    "NAME", "text", label="部品名", default="my_sub", required=True
                ),
            ),
            inputs=(
                InputSlotSpec("ARG0", "value"),
                InputSlotSpec("ARG1", "value"),
                InputSlotSpec("ARG2", "value"),
            ),
        ),
        BlockDef(
            type="pokecon_sub_call_value",
            category="cat_parts",
            kind="value",
            label="部品の結果",
            message="部品 %1 の結果",
            colour=CLR_PARTS,
            icon="puzzlepiece",
            fields=(
                FieldSpec(
                    "NAME", "text", label="部品名", default="my_sub", required=True
                ),
            ),
            inputs=(
                InputSlotSpec("ARG0", "value"),
                InputSlotSpec("ARG1", "value"),
                InputSlotSpec("ARG2", "value"),
            ),
        ),
        # --- 操作する ---
        BlockDef(
            type="pokecon_press",
            category="cat_operate",
            kind="statement",
            label="押して待つ",
            message="%1 を %2 秒押して %3 秒待つ",
            colour=CLR_OPERATE,
            icon="gamepad",
            fields=(
                FieldSpec(
                    "TARGET",
                    "button",
                    label="ボタン",
                    default="Button.A",
                    required=True,
                    options=_TARGET_OPTIONS,
                ),
                FieldSpec(
                    "DURATION", "number", label="押す秒", default=0.1, minimum=0.0
                ),
                FieldSpec("WAIT", "number", label="待つ秒", default=0.1, minimum=0.0),
            ),
        ),
        BlockDef(
            type="pokecon_press_rep",
            category="cat_operate",
            kind="statement",
            label="くりかえし押す",
            message="%1 を %2 回押す（%3 秒・間隔 %4 秒・後 %5 秒）",
            colour=CLR_OPERATE,
            icon="gamepad",
            fields=(
                FieldSpec(
                    "TARGET",
                    "button",
                    label="ボタン",
                    default="Button.A",
                    required=True,
                    options=_TARGET_OPTIONS,
                ),
                FieldSpec("COUNT", "number", label="回数", default=3, minimum=1),
                FieldSpec(
                    "DURATION", "number", label="押す秒", default=0.1, minimum=0.0
                ),
                FieldSpec(
                    "INTERVAL", "number", label="間隔秒", default=0.1, minimum=0.0
                ),
                FieldSpec("WAIT", "number", label="後の待ち", default=0.1, minimum=0.0),
            ),
        ),
        BlockDef(
            type="pokecon_hold",
            category="cat_operate",
            kind="statement",
            label="押しっぱなしにする",
            message="%1 を押しっぱなし（%2 秒待つ）",
            colour=CLR_OPERATE,
            icon="gamepad",
            fields=(
                FieldSpec(
                    "TARGET",
                    "button",
                    label="ボタン",
                    default="Button.A",
                    required=True,
                    options=_TARGET_OPTIONS,
                ),
                FieldSpec("WAIT", "number", label="待つ秒", default=0.1, minimum=0.0),
            ),
        ),
        BlockDef(
            type="pokecon_hold_end",
            category="cat_operate",
            kind="statement",
            label="押しっぱなしを離す",
            message="%1 を離す",
            colour=CLR_OPERATE,
            icon="gamepad",
            fields=(
                FieldSpec(
                    "TARGET",
                    "button",
                    label="ボタン",
                    default="Button.A",
                    required=True,
                    options=_TARGET_OPTIONS,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_stick",
            category="cat_operate",
            kind="statement",
            label="スティックを倒す",
            message="%1 を %2 へ %3 秒倒す（後 %4 秒）",
            colour=CLR_OPERATE,
            icon="joystick",
            fields=(
                FieldSpec(
                    "STICK",
                    "dropdown",
                    label="スティック",
                    default="LEFT",
                    options=_STICK_OPTIONS,
                ),
                FieldSpec(
                    "PAD",
                    "stick_pad",
                    label="向き・強さ",
                    default="90,100",
                    required=True,
                ),
                FieldSpec(
                    "DURATION", "number", label="倒す秒", default=0.5, minimum=0.0
                ),
                FieldSpec("WAIT", "number", label="後の待ち", default=0.1, minimum=0.0),
            ),
        ),
        BlockDef(
            type="pokecon_stick_release",
            category="cat_operate",
            kind="statement",
            label="スティックを戻す",
            message="%1 を戻す",
            colour=CLR_OPERATE,
            icon="joystick",
            fields=(
                FieldSpec(
                    "STICK",
                    "dropdown",
                    label="スティック",
                    default="LEFT",
                    options=_STICK_OPTIONS,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_motion",
            category="cat_operate",
            kind="statement",
            label="スティック軌跡",
            message="%1 軌跡 %2 → %3（%4 ms・%5）",
            colour=CLR_OPERATE,
            icon="joystick",
            fields=(
                FieldSpec(
                    "STICK",
                    "dropdown",
                    label="スティック",
                    default="LEFT",
                    options=_STICK_OPTIONS[:2],
                ),
                FieldSpec("FROM", "text", label="始点", default="0,90", required=True),
                FieldSpec("TO", "text", label="終点", default="127,90", required=True),
                FieldSpec("T_MS", "number", label="時間(ms)", default=100, minimum=1),
                FieldSpec(
                    "END",
                    "dropdown",
                    label="終端",
                    default="CONT",
                    options=_MOTION_END_OPTIONS,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_motion2",
            category="cat_operate",
            kind="statement",
            label="両スティック軌跡",
            message="両軌跡 L%1→%2 R%3→%4（%5 ms・%6）",
            colour=CLR_OPERATE,
            icon="joystick",
            fields=(
                FieldSpec(
                    "FROM_L", "text", label="左始点", default="0,90", required=True
                ),
                FieldSpec(
                    "TO_L", "text", label="左終点", default="127,90", required=True
                ),
                FieldSpec(
                    "FROM_R", "text", label="右始点", default="0,0", required=True
                ),
                FieldSpec(
                    "TO_R", "text", label="右終点", default="127,0", required=True
                ),
                FieldSpec("T_MS", "number", label="時間(ms)", default=100, minimum=1),
                FieldSpec(
                    "END",
                    "dropdown",
                    label="終端",
                    default="CONT",
                    options=_MOTION_END_OPTIONS,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_wait",
            category="cat_operate",
            kind="statement",
            label="待つ",
            message="%1 秒待つ",
            colour=CLR_OPERATE,
            fields=(FieldSpec("SEC", "number", label="秒", default=0.5, minimum=0.0),),
        ),
        BlockDef(
            type="pokecon_gyro_play",
            category="cat_operate",
            kind="statement",
            label="ジャイロを再生",
            message="ジャイロ %1 を再生",
            colour=CLR_OPERATE,
            icon="joystick",
            fields=(
                FieldSpec("PATH", "text", label="ファイル", default="", required=True),
            ),
        ),
        BlockDef(
            type="pokecon_input_play",
            category="cat_operate",
            kind="statement",
            label="操作を再生",
            message="操作記録 %1 を %2 倍速で再生",
            colour=CLR_OPERATE,
            icon="gamepad",
            tooltip="記録した生入力トラック（.pinput）を忠実に再生します。",
            fields=(
                FieldSpec("PATH", "text", label="ファイル", default="", required=True),
                FieldSpec(
                    "SPEED",
                    "number",
                    label="速度",
                    default=1.0,
                    minimum=0.1,
                    maximum=4.0,
                ),
            ),
        ),
        # --- 見る・待つ ---
        BlockDef(
            type="pokecon_vision_contains",
            category="cat_observe",
            kind="value",
            label="画像がある",
            message="%1 が画面にある（一致 %2・範囲 %3）",
            output="Boolean",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=_vision_common_fields(),
        ),
        BlockDef(
            type="pokecon_vision_count",
            category="cat_observe",
            kind="value",
            label="画像の個数",
            message="%1 の個数（一致 %2・範囲 %3）",
            output="Number",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=_vision_common_fields(),
        ),
        BlockDef(
            type="pokecon_vision_position",
            category="cat_observe",
            kind="value",
            label="画像の位置",
            message="%1 の位置（一致 %2・範囲 %3）",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=_vision_common_fields(),
        ),
        BlockDef(
            type="pokecon_vision_wait_appear",
            category="cat_observe",
            kind="statement",
            label="画像が出るまで待つ",
            message="%1 が出るまで待つ（最大 %4 秒・一致 %2・範囲 %3）",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=(
                *_vision_common_fields(),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=10.0, minimum=0.0
                ),
            ),
        ),
        BlockDef(
            type="pokecon_vision_wait_gone",
            category="cat_observe",
            kind="statement",
            label="画像が消えるまで待つ",
            message="%1 が消えるまで待つ（最大 %4 秒・一致 %2・範囲 %3）",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=(
                *_vision_common_fields(),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=10.0, minimum=0.0
                ),
            ),
        ),
        BlockDef(
            type="pokecon_vision_wait_count",
            category="cat_observe",
            kind="statement",
            label="画像の個数になるまで待つ",
            message="%1 が %4 個になるまで待つ\n最大 %5 秒・一致 %2・範囲 %3",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=(
                *_vision_common_fields(),
                FieldSpec("COUNT", "number", label="個数", default=2, minimum=1),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=10.0, minimum=0.0
                ),
            ),
        ),
        BlockDef(
            type="pokecon_vision_press_until",
            category="cat_observe",
            kind="statement",
            label="画像が出るまで連打",
            message="%1 が出るまで %2 連打\n最大 %3 秒・一致 %4・範囲 %5",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=(
                FieldSpec(
                    "TEMPLATE",
                    "template_picker",
                    label="画像",
                    default="",
                    required=True,
                ),
                FieldSpec(
                    "TARGET",
                    "button",
                    label="ボタン",
                    default="Button.A",
                    required=True,
                    options=_TARGET_OPTIONS,
                ),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=10.0, minimum=0.0
                ),
                FieldSpec(
                    "THRESHOLD",
                    "number",
                    label="しきい値",
                    default=0.7,
                    minimum=0.0,
                    maximum=1.0,
                ),
                FieldSpec("CROP", "crop_picker", label="範囲", default=""),
                FieldSpec(
                    "USE_GRAY",
                    "checkbox",
                    label="白黒比較",
                    default=False,
                    advanced=True,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_vision_press_until_gone",
            category="cat_observe",
            kind="statement",
            label="画像が消えるまで連打",
            message="%1 が消えるまで %2 連打\n最大 %3 秒・一致 %4・範囲 %5",
            colour=CLR_OBSERVE,
            icon="crop",
            fields=(
                FieldSpec(
                    "TEMPLATE",
                    "template_picker",
                    label="画像",
                    default="",
                    required=True,
                ),
                FieldSpec(
                    "TARGET",
                    "button",
                    label="ボタン",
                    default="Button.A",
                    required=True,
                    options=_TARGET_OPTIONS,
                ),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=10.0, minimum=0.0
                ),
                FieldSpec(
                    "THRESHOLD",
                    "number",
                    label="しきい値",
                    default=0.7,
                    minimum=0.0,
                    maximum=1.0,
                ),
                FieldSpec("CROP", "crop_picker", label="範囲", default=""),
                FieldSpec(
                    "USE_GRAY",
                    "checkbox",
                    label="白黒比較",
                    default=False,
                    advanced=True,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_vision_color",
            category="cat_observe",
            kind="value",
            label="指定した色がある",
            message="色がある H%1〜%4 S%2〜%5 V%3〜%6（割合 %7・範囲 %8）",
            output="Boolean",
            colour=CLR_OBSERVE,
            icon="colorwheel",
            fields=(
                FieldSpec(
                    "H1", "number", label="H最小", default=0, minimum=0, maximum=179
                ),
                FieldSpec(
                    "S1", "number", label="S最小", default=0, minimum=0, maximum=255
                ),
                FieldSpec(
                    "V1", "number", label="V最小", default=0, minimum=0, maximum=255
                ),
                FieldSpec(
                    "H2", "number", label="H最大", default=179, minimum=0, maximum=179
                ),
                FieldSpec(
                    "S2", "number", label="S最大", default=255, minimum=0, maximum=255
                ),
                FieldSpec(
                    "V2", "number", label="V最大", default=255, minimum=0, maximum=255
                ),
                FieldSpec(
                    "RATIO",
                    "number",
                    label="割合",
                    default=0.6,
                    minimum=0.0,
                    maximum=1.0,
                ),
                FieldSpec("CROP", "crop_picker", label="範囲", default=""),
            ),
        ),
        BlockDef(
            type="pokecon_vision_wait_stable",
            category="cat_observe",
            kind="statement",
            label="画面が落ち着くまで待つ",
            message="画面が %1 秒落ち着くまで待つ（最大 %2 秒）",
            colour=CLR_OBSERVE,
            icon="monitor",
            fields=(
                FieldSpec("QUIET", "number", label="静止秒", default=0.5, minimum=0.0),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=10.0, minimum=0.0
                ),
            ),
        ),
        BlockDef(
            type="pokecon_screen_ocr",
            category="cat_observe",
            kind="value",
            label="文字を読む",
            message="%1 の文字を読む（含む %2）",
            colour=CLR_OBSERVE,
            icon="boldtext",
            fields=(
                FieldSpec(
                    "REGION",
                    "region_picker",
                    label="場所",
                    default="",
                    required=False,
                ),
                FieldSpec("EXPECT", "text", label="含む文字", default=""),
                FieldSpec(
                    "CROP", "crop_picker", label="範囲", default="", advanced=True
                ),
            ),
        ),
        BlockDef(
            type="pokecon_screen_scene_is",
            category="cat_observe",
            kind="value",
            label="今の画面か",
            message="今の画面が %1",
            output="Boolean",
            colour=CLR_OBSERVE,
            icon="monitor",
            fields=(
                FieldSpec(
                    "SCENE", "scene_picker", label="画面", default="", required=True
                ),
            ),
        ),
        BlockDef(
            type="pokecon_screen_scene_wait",
            category="cat_observe",
            kind="statement",
            label="画面になるまで待つ",
            message="画面が %1 になるまで待つ（最大 %2 秒）",
            colour=CLR_OBSERVE,
            icon="monitor",
            fields=(
                FieldSpec(
                    "SCENE", "scene_picker", label="画面", default="", required=True
                ),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=20.0, minimum=0.0
                ),
            ),
        ),
        BlockDef(
            type="pokecon_screen_recognize",
            category="cat_observe",
            kind="value",
            label="認識器で判定",
            message="認識器 %1 で %2 を判定",
            output="Boolean",
            colour=CLR_OBSERVE,
            icon="pluginmodule",
            fields=(
                FieldSpec(
                    "RECOGNIZER", "text", label="認識器名", default="", required=True
                ),
                FieldSpec("REGION", "region_picker", label="場所", default=""),
            ),
        ),
        BlockDef(
            type="pokecon_screen_watch",
            category="cat_observe",
            kind="statement",
            label="自動復帰をチェック",
            message="自動復帰 %1 をチェック",
            colour=CLR_OBSERVE,
            icon="shieldcheck",
            fields=(
                FieldSpec("RULE", "text", label="ルール", default="", required=True),
            ),
        ),
        BlockDef(
            type="pokecon_audio_tone_contains",
            category="cat_observe",
            kind="value",
            label="指定の音域が鳴っている",
            message="音 %1〜%2 Hz が鳴っている（音量 %3）",
            output="Boolean",
            colour=CLR_OBSERVE,
            icon="speaker",
            fields=(
                FieldSpec("LO", "number", label="下限Hz", default=3000, minimum=0),
                FieldSpec("HI", "number", label="上限Hz", default=3200, minimum=0),
                FieldSpec(
                    "THRESH", "number", label="音量基準", default=1000000, minimum=0
                ),
                FieldSpec(
                    "LO2",
                    "number",
                    label="下限2Hz",
                    default=0,
                    minimum=0,
                    advanced=True,
                ),
                FieldSpec(
                    "HI2",
                    "number",
                    label="上限2Hz",
                    default=0,
                    minimum=0,
                    advanced=True,
                ),
                FieldSpec(
                    "THRESH2",
                    "number",
                    label="音量2基準",
                    default=0,
                    minimum=0,
                    advanced=True,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_audio_wait_tone",
            category="cat_observe",
            kind="statement",
            label="指定の音域が鳴るまで待つ",
            message="音 %1〜%2 Hz が鳴るまで待つ（最大 %4 秒・音量 %3）",
            colour=CLR_OBSERVE,
            icon="speaker",
            fields=(
                FieldSpec("LO", "number", label="下限Hz", default=3000, minimum=0),
                FieldSpec("HI", "number", label="上限Hz", default=3200, minimum=0),
                FieldSpec(
                    "THRESH", "number", label="音量基準", default=1000000, minimum=0
                ),
                FieldSpec(
                    "TIMEOUT", "number", label="上限秒", default=10.0, minimum=0.0
                ),
                FieldSpec(
                    "LO2",
                    "number",
                    label="下限2Hz",
                    default=0,
                    minimum=0,
                    advanced=True,
                ),
                FieldSpec(
                    "HI2",
                    "number",
                    label="上限2Hz",
                    default=0,
                    minimum=0,
                    advanced=True,
                ),
                FieldSpec(
                    "THRESH2",
                    "number",
                    label="音量2基準",
                    default=0,
                    minimum=0,
                    advanced=True,
                ),
            ),
        ),
        # --- 流れ ---
        BlockDef(
            type="pokecon_finish",
            category="cat_flow",
            kind="statement",
            label="ここで終了する",
            colour=CLR_FLOW,
            is_terminal=True,
        ),
        BlockDef(
            type="pokecon_elapsed",
            category="cat_flow",
            kind="value",
            label="開始からの経過秒",
            output="Number",
            colour=CLR_FLOW,
        ),
        # --- 設定・データ ---
        BlockDef(
            type="pokecon_input_get",
            category="cat_data",
            kind="value",
            label="実行前の設定",
            colour=CLR_DATA,
            icon="settings",
            fields=(
                FieldSpec("KEY", "text", label="設定名", default="", required=True),
            ),
        ),
        # --- 部品・通知 ---
        BlockDef(
            type="pokecon_call_command",
            category="cat_parts",
            kind="statement",
            label="別のコマンドを実行",
            message="コマンド %1 を実行",
            colour=CLR_PARTS,
            icon="puzzlepiece",
            fields=(
                FieldSpec(
                    "COMMAND",
                    "command_picker",
                    label="コマンド",
                    default="",
                    required=True,
                ),
                FieldSpec(
                    "POLICY",
                    "dropdown",
                    label="引数方針",
                    default="default",
                    options=_POLICY_OPTIONS,
                    advanced=True,
                ),
            ),
        ),
        BlockDef(
            type="pokecon_print",
            category="cat_parts",
            kind="statement",
            label="ログに出す",
            colour=CLR_PARTS,
            fields=(
                FieldSpec(
                    "KIND",
                    "dropdown",
                    label="種類",
                    default="print",
                    options=_PRINT_KIND_OPTIONS,
                    advanced=True,
                ),
            ),
            inputs=(InputSlotSpec("TEXT", "value", label=""),),
        ),
        BlockDef(
            type="pokecon_comment",
            category="cat_parts",
            kind="statement",
            label="メモ",
            message="メモ %1",
            colour=CLR_COMMENT,
            fields=(FieldSpec("TEXT", "text", label="メモ", default="メモを書く"),),
        ),
        BlockDef(
            type="pokecon_screenshot",
            category="cat_parts",
            kind="statement",
            label="画面を保存",
            colour=CLR_PARTS,
            icon="camera",
        ),
        BlockDef(
            type="pokecon_discord",
            category="cat_parts",
            kind="statement",
            label="Discord に送る",
            message="Discord に %1 で送る",
            colour=CLR_PARTS,
            fields=(
                FieldSpec(
                    "KIND",
                    "dropdown",
                    label="種類",
                    default="text",
                    options=_DISCORD_KIND_OPTIONS,
                ),
            ),
            inputs=(InputSlotSpec("CONTENT", "value", label=""),),
        ),
        # --- 未導入拡張ブロック保護プレースホルダ ---
        BlockDef(
            type="pokecon_unknown_block",
            category="cat_ext",
            kind="statement",
            label="未導入の拡張ブロック",
            message="未導入ブロック %1",
            colour=CLR_COMMENT,
            icon="warning",
            fields=(FieldSpec("ORIG_TYPE", "text", label="元の種類", default=""),),
        ),
    ]


def build_core_catalog() -> dict[str, BlockDef]:
    """標準 20 種 + PokeCon コアブロック定義を type -> BlockDef で返す。"""
    catalog: dict[str, BlockDef] = {}
    for block in _build_standard_blocks() + _build_pokecon_blocks():
        catalog[block.type] = block
    return catalog


def export_catalog_json(
    extensions: Sequence[ExtensionBlockDef] = (),
) -> dict[str, Any]:
    """フロントエンドおよび `/v1/blockly/schema` 向けカタログ JSON を返す。"""
    core = build_core_catalog()
    ext_groups: dict[str, list[str]] = {}
    for ext in extensions:
        ext_groups.setdefault(ext.category_label, []).append(ext.id)

    categories_out: list[dict[str, Any]] = []
    for cat in CORE_CATEGORIES:
        d = cat.to_dict()
        if cat.id == "cat_ext" and ext_groups:
            d["sections"] = [
                {"label": label, "blocks": types} for label, types in ext_groups.items()
            ]
        categories_out.append(d)

    return {
        "format": FORMAT_VERSION,
        "categories": categories_out,
        "blocks": [b.to_dict() for b in core.values()],
        "extensions": [e.to_dict() for e in extensions],
        "labels": {
            "targets": dict(TARGET_LABELS),
            "sticks": dict(STICK_LABELS),
        },
    }
