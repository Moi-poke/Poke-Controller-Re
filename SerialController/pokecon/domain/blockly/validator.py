#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""validator.py - Blockly v2 ワークスペースおよび生成コードの検証（Tk / I/O 非依存）。

`pokecon.domain.user_api_allowlist` を唯一の公開 API 正本として参照する。
プラグイン emitter が生成したコードも必ず `validate_generated_code()` を通す。
"""

from __future__ import annotations

import ast
import keyword
import re
import sys
from collections.abc import Mapping
from typing import Any

from pokecon.domain import inputs as inputs_domain
from pokecon.domain.blockly.catalog_core import build_core_catalog
from pokecon.domain.blockly.schema import (
    VALID_TARGET_SET,
    BlocklyDocument,
    Diagnostic,
    ExtensionBlockDef,
    parse_crop,
    parse_stick_pad,
    walk_blocks,
)
from pokecon.domain.user_api_allowlist import (
    ALLOWED_COMMANDS_SUBS,
    FORBIDDEN_INTERNAL_TOP_LEVELS,
    THIRD_PARTY,
)

_STEM_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SUB_CALL_TYPES = frozenset({"pokecon_sub_call", "pokecon_sub_call_value"})
_TARGET_FIELD_TYPES = frozenset(
    {
        "pokecon_press",
        "pokecon_press_rep",
        "pokecon_hold",
        "pokecon_hold_end",
        "pokecon_vision_press_until",
        "pokecon_vision_press_until_gone",
    }
)
_VISION_TEMPLATE_TYPES = frozenset(
    {
        "pokecon_vision_contains",
        "pokecon_vision_count",
        "pokecon_vision_position",
        "pokecon_vision_wait_appear",
        "pokecon_vision_wait_gone",
        "pokecon_vision_wait_count",
        "pokecon_vision_press_until",
        "pokecon_vision_press_until_gone",
    }
)


def validate_stem(stem: str) -> list[Diagnostic]:
    """保存名（拡張子なし）を検査する。"""
    if not isinstance(stem, str) or not stem.strip():
        return [Diagnostic("error", "empty_stem", "保存名を入力してください。")]
    if "/" in stem or "\\" in stem or "." in stem:
        return [
            Diagnostic(
                "error",
                "invalid_stem",
                "保存名に区切り文字やドットは使えません（例: MyBlock）。",
            )
        ]
    if _STEM_RE.fullmatch(stem) is None:
        return [
            Diagnostic(
                "error",
                "invalid_stem",
                "保存名は英字・数字・`_` で始めてください（例: MyBlock）。",
            )
        ]
    return []


def _parse_sub_args(raw: Any) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    return [p.strip() for p in text.split(",") if p.strip()]


def _check_subroutines_in_doc(
    blocks: list[tuple[dict[str, Any], bool]],
) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    defs: dict[str, tuple[int, str | None]] = {}
    calls: list[tuple[str, int, str | None]] = []

    for blk, is_top in blocks:
        if blk.get("disabled"):
            continue
        btype = str(blk.get("type", ""))
        bid = str(blk.get("id", "")) or None
        raw_fields = blk.get("fields")
        fields: Mapping[str, Any] = (
            raw_fields if isinstance(raw_fields, Mapping) else {}
        )
        if btype == "pokecon_sub_def" and is_top:
            name = str(fields.get("NAME", "") or "").strip()
            if not name or _STEM_RE.fullmatch(name) is None or keyword.iskeyword(name):
                diags.append(
                    Diagnostic(
                        "error",
                        "invalid_sub_name",
                        f"部品名は有効な英数字識別子にしてください: {name!r}",
                        block_id=bid,
                    )
                )
                continue
            args = _parse_sub_args(fields.get("ARGS", ""))
            for arg in args:
                if _STEM_RE.fullmatch(arg) is None or keyword.iskeyword(arg):
                    diags.append(
                        Diagnostic(
                            "error",
                            "invalid_sub_arg",
                            f"部品 '{name}' の引数名が不正です: {arg!r}",
                            block_id=bid,
                        )
                    )
            if name in defs:
                diags.append(
                    Diagnostic(
                        "error",
                        "duplicate_sub_def",
                        f"部品名 '{name}' が重複しています。",
                        block_id=bid,
                    )
                )
            else:
                defs[name] = (len(args), bid)
        elif btype in _SUB_CALL_TYPES:
            name = str(fields.get("NAME", "") or "").strip()
            raw_inputs = blk.get("inputs")
            inputs: Mapping[str, Any] = (
                raw_inputs if isinstance(raw_inputs, Mapping) else {}
            )
            argc = sum(
                1
                for slot in ("ARG0", "ARG1", "ARG2")
                if isinstance(inputs.get(slot), Mapping)
                and bool(inputs[slot].get("block") or inputs[slot].get("shadow"))
            )
            calls.append((name, argc, bid))

    for name, argc, bid in calls:
        if name not in defs:
            diags.append(
                Diagnostic(
                    "error",
                    "undefined_sub_call",
                    f"未定義の部品を呼び出しています: {name}",
                    block_id=bid,
                )
            )
        else:
            expected, _ = defs[name]
            if argc != expected:
                diags.append(
                    Diagnostic(
                        "error",
                        "sub_arg_mismatch",
                        f"部品 '{name}' の引数数が一致しません（期待 {expected} / 指定 {argc}）。",
                        block_id=bid,
                    )
                )

    return diags


def _check_controls_if_extra_state(
    blk: Mapping[str, Any], bid: str | None
) -> list[Diagnostic]:
    """controls_if の ELSE / IF<k> / DO<k> と extraState の整合を検査する。"""
    diags: list[Diagnostic] = []
    inputs_map = blk.get("inputs")
    if not isinstance(inputs_map, Mapping):
        return diags
    extra = blk.get("extraState")
    extra_map = extra if isinstance(extra, Mapping) else {}
    if "ELSE" in inputs_map and not bool(extra_map.get("hasElse", False)):
        diags.append(
            Diagnostic(
                "error",
                "controls_if_missing_extra_state",
                "controls_if の ELSE 入力には extraState.hasElse=true が必要です。",
                block_id=bid,
            )
        )
    max_elseif = 0
    for inp_name in inputs_map:
        name_str = str(inp_name)
        if name_str.startswith(("IF", "DO")) and name_str[2:].isdigit():
            idx = int(name_str[2:])
            if idx > max_elseif:
                max_elseif = idx
    if max_elseif >= 1:
        raw_cnt = extra_map.get("elseIfCount", 0)
        cnt = (
            int(raw_cnt)
            if isinstance(raw_cnt, int) and not isinstance(raw_cnt, bool)
            else 0
        )
        if cnt < max_elseif:
            diags.append(
                Diagnostic(
                    "error",
                    "controls_if_missing_extra_state",
                    f"controls_if の IF{max_elseif}/DO{max_elseif} 入力には "
                    f"extraState.elseIfCount>={max_elseif} が必要です。",
                    block_id=bid,
                )
            )
    return diags


def _check_input_play_fields(
    fields: Mapping[str, Any], bid: str | None
) -> list[Diagnostic]:
    """pokecon_input_play の PATH / SPEED フィールドを検査する。"""
    diags: list[Diagnostic] = []
    p_val = str(fields.get("PATH", "") or "").strip()
    if not p_val:
        diags.append(
            Diagnostic(
                "error",
                "missing_input_track_path",
                "再生する入力記録（.pinput）ファイルが指定されていません。",
                block_id=bid,
            )
        )
    raw_spd = fields.get("SPEED", 1.0)
    try:
        spd_val = float(raw_spd)
    except (TypeError, ValueError):
        spd_val = 0.0
    if spd_val <= 0.0:
        diags.append(
            Diagnostic(
                "error",
                "invalid_input_play_speed",
                f"再生速度は正の数値で指定してください: {raw_spd!r}",
                block_id=bid,
            )
        )
    return diags


def _check_block_fields(
    blk: Mapping[str, Any],
    *,
    defined_input_keys: set[str],
    core_catalog: Mapping[str, Any],
    extensions: Mapping[str, ExtensionBlockDef],
) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    btype = str(blk.get("type", ""))
    bid = str(blk.get("id", "")) or None
    raw_fields = blk.get("fields")
    fields: Mapping[str, Any] = raw_fields if isinstance(raw_fields, Mapping) else {}

    if btype == "pokecon_unknown_block":
        orig = str(fields.get("ORIG_TYPE", "unknown"))
        diags.append(
            Diagnostic(
                "error",
                "unknown_extension_block",
                f"未導入の拡張ブロックです: {orig}",
                block_id=bid,
            )
        )
        return diags

    if btype not in core_catalog and btype not in extensions:
        diags.append(
            Diagnostic(
                "error",
                "unknown_extension_block",
                f"未定義または未導入のブロックです: {btype}",
                block_id=bid,
            )
        )
        return diags

    if btype in _TARGET_FIELD_TYPES:
        target = str(fields.get("TARGET", "") or "")
        if target not in VALID_TARGET_SET:
            diags.append(
                Diagnostic(
                    "error",
                    "invalid_target",
                    f"ボタン・方向の指定が不正です: {target!r}",
                    block_id=bid,
                )
            )

    if btype == "pokecon_stick":
        pad = fields.get("PAD", "")
        if parse_stick_pad(pad) is None:
            diags.append(
                Diagnostic(
                    "error",
                    "invalid_stick_pad",
                    f"スティックの向き・強さが不正です: {pad!r}",
                    block_id=bid,
                )
            )

    if btype in _VISION_TEMPLATE_TYPES:
        tpl = str(fields.get("TEMPLATE", "") or "").strip()
        if not tpl:
            diags.append(
                Diagnostic(
                    "error",
                    "missing_template",
                    "画像テンプレートが選ばれていません。",
                    block_id=bid,
                )
            )
        if "THRESHOLD" in fields:
            try:
                th = float(fields["THRESHOLD"])
                if not (0.0 <= th <= 1.0):
                    raise ValueError
            except (TypeError, ValueError):
                diags.append(
                    Diagnostic(
                        "error",
                        "invalid_threshold",
                        "しきい値は 0.0〜1.0 の数値にしてください。",
                        block_id=bid,
                    )
                )
        raw_crop = str(fields.get("CROP", "") or "").strip()
        if raw_crop and parse_crop(raw_crop) is None:
            diags.append(
                Diagnostic(
                    "error",
                    "invalid_crop",
                    f"範囲の書式が不正です（例: 100,200,400,300）: {raw_crop!r}",
                    block_id=bid,
                )
            )

    if btype == "pokecon_vision_color":
        raw_crop = str(fields.get("CROP", "") or "").strip()
        if raw_crop and parse_crop(raw_crop) is None:
            diags.append(
                Diagnostic(
                    "error",
                    "invalid_crop",
                    f"範囲の書式が不正です（例: 100,200,400,300）: {raw_crop!r}",
                    block_id=bid,
                )
            )

    if btype == "pokecon_screen_ocr":
        reg_name = str(fields.get("REGION", "") or "").strip()
        raw_crop = str(fields.get("CROP", "") or "").strip()
        if raw_crop and parse_crop(raw_crop) is None:
            diags.append(
                Diagnostic(
                    "error",
                    "invalid_crop",
                    f"範囲の書式が不正です（例: 100,200,400,300）: {raw_crop!r}",
                    block_id=bid,
                )
            )
        elif not reg_name and not raw_crop:
            diags.append(
                Diagnostic(
                    "warn",
                    "missing_ocr_target",
                    "文字を読む範囲または領域が未指定です（全画面で読み取ります）。",
                    block_id=bid,
                )
            )

    if btype == "pokecon_input_get":
        key = str(fields.get("KEY", "") or "").strip()
        if not key or key not in defined_input_keys:
            diags.append(
                Diagnostic(
                    "error",
                    "undefined_input_key",
                    f"未定義の「実行前の設定」を参照しています: {key!r}",
                    block_id=bid,
                )
            )

    if btype == "controls_if":
        diags.extend(_check_controls_if_extra_state(blk, bid))

    if btype == "pokecon_input_play":
        diags.extend(_check_input_play_fields(fields, bid))

    if btype == "pokecon_call_command":
        cmd = str(fields.get("COMMAND", "") or "").strip()
        if not cmd:
            diags.append(
                Diagnostic(
                    "error",
                    "missing_command",
                    "実行するコマンドが選ばれていません。",
                    block_id=bid,
                )
            )

    return diags


def validate_document(
    doc: BlocklyDocument,
    *,
    extensions: Mapping[str, ExtensionBlockDef] | None = None,
) -> list[Diagnostic]:
    """BlocklyDocument（v2）の構造・フィールド・参照整合性を検査する。"""
    diags: list[Diagnostic] = []
    if doc.meta.stem:
        diags.extend(validate_stem(doc.meta.stem))

    ext_map = dict(extensions) if extensions else {}
    core_catalog = build_core_catalog()

    # POKECON_INPUTS 宣言の検証
    defined_input_keys: set[str] = set()
    if doc.inputs:
        specs, input_errors = inputs_domain.parse_spec(list(doc.inputs))
        for msg in input_errors:
            diags.append(Diagnostic("error", "invalid_input_spec", msg))
        defined_input_keys = {s.key for s in specs}

    blocks = walk_blocks(doc.workspace)
    program_tops = [
        b for b, is_top in blocks if is_top and b.get("type") == "pokecon_program"
    ]
    if len(program_tops) == 0:
        diags.append(
            Diagnostic(
                "error",
                "missing_program",
                "「はじまり」ブロックがありません。",
            )
        )
    elif len(program_tops) > 1:
        for extra in program_tops[1:]:
            diags.append(
                Diagnostic(
                    "error",
                    "multiple_programs",
                    "「はじまり」ブロックは 1 つだけ置いてください。",
                    block_id=str(extra.get("id", "")) or None,
                )
            )

    # 未接続トップレベル警告（はじまり・部品定義・手動無効は除く）
    for blk, is_top in blocks:
        if not is_top or blk.get("disabled"):
            continue
        btype = str(blk.get("type", ""))
        if btype not in ("pokecon_program", "pokecon_sub_def"):
            diags.append(
                Diagnostic(
                    "warn",
                    "orphan_block",
                    "「はじまり」につながっていないブロックがあります。",
                    block_id=str(blk.get("id", "")) or None,
                )
            )

    # フィールド・未定義拡張ブロック検査（プログラム／部品定義配下の有効ブロック）
    for blk, _is_top in blocks:
        if blk.get("disabled"):
            continue
        diags.extend(
            _check_block_fields(
                blk,
                defined_input_keys=defined_input_keys,
                core_catalog=core_catalog,
                extensions=ext_map,
            )
        )

    diags.extend(_check_subroutines_in_doc(blocks))
    return diags


def _check_imports_ast(tree: ast.AST) -> list[Diagnostic]:
    allowed_top = set(sys.stdlib_module_names) | THIRD_PARTY | {"Commands"}
    diags: list[Diagnostic] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in FORBIDDEN_INTERNAL_TOP_LEVELS or top not in allowed_top:
                    diags.append(
                        Diagnostic(
                            "error",
                            "forbidden_import",
                            f"許可外の import です: import {alias.name}",
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                diags.append(
                    Diagnostic(
                        "error",
                        "relative_import",
                        "相対 import は使えません（絶対 import にしてください）。",
                    )
                )
            elif node.module:
                top = node.module.split(".")[0]
                if top in FORBIDDEN_INTERNAL_TOP_LEVELS:
                    diags.append(
                        Diagnostic(
                            "error",
                            "forbidden_import",
                            f"アプリ内部モジュールの import は禁止されています: {node.module}",
                        )
                    )
                elif top == "Commands":
                    parts = node.module.split(".")
                    sub = parts[1] if len(parts) > 1 else ""
                    if sub not in ALLOWED_COMMANDS_SUBS:
                        diags.append(
                            Diagnostic(
                                "error",
                                "forbidden_commands_sub",
                                f"公開 API 面外の Commands 経路です: from {node.module}",
                            )
                        )
                elif top not in allowed_top:
                    diags.append(
                        Diagnostic(
                            "error",
                            "forbidden_import",
                            f"許可外の import です: from {node.module}",
                        )
                    )
    return diags


def _check_debug_steps_ast(
    tree: ast.AST, *, allow_debug_step: bool
) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_pokecon_step"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
        ):
            continue
        if not allow_debug_step:
            diags.append(
                Diagnostic(
                    "error",
                    "unexpected_debug_step",
                    "保存用コードに _pokecon_step は含められません。",
                )
            )
            continue
        if (
            len(node.args) != 1
            or node.keywords
            or not isinstance(node.args[0], ast.Constant)
            or not isinstance(node.args[0].value, str)
        ):
            diags.append(
                Diagnostic(
                    "error",
                    "invalid_debug_step_arg",
                    "_pokecon_step の引数は素の文字列リテラル 1 個にしてください。",
                )
            )
    return diags


def _check_subroutine_cycles_ast(cls_node: ast.ClassDef) -> list[Diagnostic]:
    methods = {
        m.name: m
        for m in cls_node.body
        if isinstance(m, ast.FunctionDef) and m.name not in ("__init__", "do")
    }
    graph: dict[str, set[str]] = {}
    for mname, mnode in methods.items():
        targets: set[str] = set()
        for node in ast.walk(mnode):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "self"
                and node.func.attr in methods
            ):
                targets.add(node.func.attr)
        graph[mname] = targets

    state: dict[str, int] = {}  # 0=未訪問, 1=訪問中, 2=完了
    diags: list[Diagnostic] = []

    def dfs(u: str) -> None:
        state[u] = 1
        for v in graph.get(u, ()):
            if state.get(v, 0) == 1:
                diags.append(
                    Diagnostic(
                        "error",
                        "subroutine_cycle",
                        f"部品の呼び出しが循環しています: {u} -> {v}",
                    )
                )
            elif state.get(v, 0) == 0:
                dfs(v)
        state[u] = 2

    for name in sorted(graph):
        if state.get(name, 0) == 0:
            dfs(name)
    return diags


def validate_generated_code(
    code: str, *, allow_debug_step: bool = False
) -> list[Diagnostic]:
    """生成された Python コードの構文・公開 API 面・`NAME`/`do`・循環を検査する。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [
            Diagnostic(
                "error",
                "syntax_error",
                f"生成コードに構文エラーがあります（行 {exc.lineno}）: {exc.msg}",
            )
        ]

    diags = _check_imports_ast(tree)
    diags.extend(_check_debug_steps_ast(tree, allow_debug_step=allow_debug_step))

    classes = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    if len(classes) != 1:
        diags.append(
            Diagnostic(
                "error",
                "invalid_class_count",
                f"コマンドクラスは 1 個にしてください（現在 {len(classes)} 個）。",
            )
        )
        return diags

    cls = classes[0]
    has_name = any(
        isinstance(stmt, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "NAME" for t in stmt.targets)
        for stmt in cls.body
    )
    if not has_name:
        diags.append(Diagnostic("error", "missing_name", "NAME が定義されていません。"))

    has_do = any(
        isinstance(stmt, ast.FunctionDef) and stmt.name == "do" for stmt in cls.body
    )
    if not has_do:
        diags.append(
            Diagnostic("error", "missing_do", "do(self) が定義されていません。")
        )

    diags.extend(_check_subroutine_cycles_ast(cls))
    return diags
