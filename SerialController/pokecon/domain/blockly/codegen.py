#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""codegen.py - Blockly v2 (`format: 2`) から Python コマンドを生成する純粋生成器。

Node.js を使わず Python 側を唯一の SSOT とする。
- 自動 import 解決（使用ブロックから `Button` / `Direction` / `Hat` / `Stick` /
  `time` / `random` / 基底クラスを決定論的に出力）
- ネストループ変数の非衝突採番（`_loop_1`, `_loop_2`, ...）
- `debug=True` 時のみ各文ブロック直前へ `self._pokecon_step("<id>")` を挿入
- 最終コードの 1-indexed 行番号 → ブロック ID の `code_map` を返却
"""

from __future__ import annotations

import keyword
import pprint
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pokecon.domain.blockly.catalog_core import build_core_catalog
from pokecon.domain.blockly.schema import (
    BlocklyDocument,
    Diagnostic,
    ExtensionBlockDef,
    parse_crop,
    parse_stick_pad,
)

_IDENT_RE = re.compile(r"[^A-Za-z0-9_]")
_VALID_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_LOGIC_OPS = {
    "EQ": "==",
    "NEQ": "!=",
    "LT": "<",
    "LTE": "<=",
    "GT": ">",
    "GTE": ">=",
}
_MATH_OPS = {
    "ADD": "+",
    "MINUS": "-",
    "MULTIPLY": "*",
    "DIVIDE": "/",
    "POWER": "**",
}
_BOOL_OPS = {"AND": "and", "OR": "or"}


@dataclass(frozen=True, slots=True)
class GenerateResult:
    """コード生成結果。"""

    code: str
    code_map: dict[int, str]
    diagnostics: list[Diagnostic]
    base_class: str


@dataclass
class _EmittedLine:
    text: str
    block_id: str | None = None


@dataclass
class _GenContext:
    doc: BlocklyDocument
    extensions: Mapping[str, ExtensionBlockDef]
    debug: bool
    core_catalog: dict[str, Any]
    keys_imports: set[str] = field(default_factory=set)
    stdlib_imports: set[str] = field(default_factory=set)
    uses_audio: bool = False
    uses_elapsed: bool = False
    loop_depth: int = 0
    var_map: dict[str, str] = field(default_factory=dict)
    used_var_names: set[str] = field(default_factory=set)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    _id_counter: int = 0

    def next_loop_var(self) -> str:
        self.loop_depth += 1
        return f"_loop_{self.loop_depth}"

    def resolve_var(self, raw_var: Any) -> str:
        """Blockly 変数（dict または str）を安全な Python 識別子へ写像する。"""
        if isinstance(raw_var, Mapping):
            key = str(raw_var.get("id", "") or raw_var.get("name", "") or "")
            display = str(raw_var.get("name", "") or key)
        else:
            key = str(raw_var or "")
            display = key
        # workspace.variables の id -> name 逆引き
        ws_vars = self.doc.workspace.get("variables")
        if isinstance(ws_vars, list):
            for entry in ws_vars:
                if isinstance(entry, Mapping) and str(entry.get("id", "")) == key:
                    display = str(entry.get("name", "") or display)
                    break
        if key in self.var_map:
            return self.var_map[key]
        candidate = _IDENT_RE.sub("_", display.strip())
        if not candidate or candidate[0].isdigit():
            self._id_counter += 1
            candidate = f"var_{self._id_counter}"
        if keyword.iskeyword(candidate) or candidate.startswith("_loop_"):
            candidate = f"v_{candidate}"
        base = candidate
        suffix = 2
        while candidate in self.used_var_names:
            candidate = f"{base}_{suffix}"
            suffix += 1
        self.var_map[key] = candidate
        self.used_var_names.add(candidate)
        return candidate

    def record_target_import(self, target: str) -> None:
        head = target.split(".", 1)[0]
        if head in ("Button", "Hat", "Direction", "Stick"):
            self.keys_imports.add(head)


def _py_str(value: Any) -> str:
    return repr(str("" if value is None else value))


def _num_literal(value: Any, default: float = 0.0) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return repr(default)
    if num.is_integer():
        return str(int(num))
    return repr(num)


def _field(block: Mapping[str, Any], name: str, default: Any = None) -> Any:
    fields = block.get("fields")
    if isinstance(fields, Mapping) and name in fields:
        return fields[name]
    return default


def _input_block(block: Mapping[str, Any], name: str) -> dict[str, Any] | None:
    inputs = block.get("inputs")
    if not isinstance(inputs, Mapping):
        return None
    slot = inputs.get(name)
    if not isinstance(slot, Mapping):
        return None
    child = slot.get("block")
    if isinstance(child, dict):
        return child
    shadow = slot.get("shadow")
    if isinstance(shadow, dict):
        return shadow
    return None


def _input_value_code(
    ctx: _GenContext,
    block: Mapping[str, Any],
    name: str,
    default: str = "None",
) -> str:
    child = _input_block(block, name)
    if child is None:
        return default
    return _emit_value(ctx, child)


def _parse_sub_args(raw: str) -> list[str]:
    if not raw.strip():
        return []
    out: list[str] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            out.append(cleaned)
    return out


def _format_crop_kwarg(raw_crop: Any) -> str:
    if not raw_crop or not str(raw_crop).strip():
        return ""
    parsed = parse_crop(str(raw_crop))
    if parsed is None:
        return ""
    return f", crop={parsed!r}"


def _format_vision_kwargs(
    block: Mapping[str, Any], *, include_timeout: bool = False
) -> str:
    parts: list[str] = []
    if include_timeout:
        parts.append(f"timeout={_num_literal(_field(block, 'TIMEOUT', 10.0), 10.0)}")
    parts.append(f"threshold={_num_literal(_field(block, 'THRESHOLD', 0.7), 0.7)}")
    use_gray = bool(_field(block, "USE_GRAY", False))
    parts.append(f"use_gray={use_gray!r}")
    crop_kw = _format_crop_kwarg(_field(block, "CROP", ""))
    if crop_kw:
        parts.append(crop_kw.lstrip(", "))
    return ", ".join(parts)


def _emit_extension_expr(
    ctx: _GenContext,
    ext: ExtensionBlockDef,
    block: Mapping[str, Any],
) -> str:
    if ext.emitter is not None:
        return str(ext.emitter(block, ctx)).strip()
    emit = ext.emit or {}
    emit_type = str(emit.get("type", "")).strip()
    if emit_type == "call_command":
        cmd = str(emit.get("command", "")).strip()
        policy = str(emit.get("input_policy", "default")).strip() or "default"
        raw_inputs = emit.get("inputs")
        kwargs: list[str] = [_py_str(cmd)]
        if isinstance(raw_inputs, Mapping) and raw_inputs:
            pairs: list[str] = []
            for k, v in raw_inputs.items():
                if isinstance(v, str) and v.startswith("$"):
                    fname = v[1:]
                    pairs.append(
                        f"{_py_str(k)}: {pprint.pformat(_field(block, fname))}"
                    )
                else:
                    pairs.append(f"{_py_str(k)}: {pprint.pformat(v)}")
            kwargs.append("inputs={" + ", ".join(pairs) + "}")
        if policy != "default":
            kwargs.append(f"input_policy={_py_str(policy)}")
        return f"self.call_command({', '.join(kwargs)})"
    if emit_type == "recognize":
        rec_name = str(emit.get("recognizer", "")).strip()
        region = str(
            _field(block, "REGION", "") or emit.get("region", "") or ""
        ).strip()
        args = [_py_str(rec_name)]
        if region:
            args.append(f"region={_py_str(region)}")
        return f'bool(self.screen.recognize({", ".join(args)}).get("matched", False))'
    if emit_type == "lib":
        func_expr = str(emit.get("function", "")).strip()
        if not func_expr:
            return "None"
        raw_args = emit.get("args", [])
        call_args: list[str] = []
        if isinstance(raw_args, list):
            for v in raw_args:
                if isinstance(v, str) and v.startswith("$"):
                    call_args.append(pprint.pformat(_field(block, v[1:])))
                else:
                    call_args.append(pprint.pformat(v))
        return f"{func_expr}({', '.join(call_args)})"
    ctx.diagnostics.append(
        Diagnostic(
            "error",
            "invalid_extension_emit",
            f"拡張ブロック '{ext.id}' の emit 種別が不正です: {emit_type!r}",
            block_id=str(block.get("id", "")) or None,
        )
    )
    return "None"


def _emit_value(ctx: _GenContext, block: Mapping[str, Any]) -> str:  # noqa: C901
    btype = str(block.get("type", ""))
    bid = str(block.get("id", "")) or None

    if btype == "pokecon_unknown_block":
        orig = str(_field(block, "ORIG_TYPE", "unknown"))
        ctx.diagnostics.append(
            Diagnostic(
                "error",
                "unknown_extension_block",
                f"未導入の拡張ブロックです: {orig}",
                block_id=bid,
            )
        )
        return "None"

    if btype == "math_number":
        return _num_literal(_field(block, "NUM", 0), 0)
    if btype == "text":
        return _py_str(_field(block, "TEXT", ""))
    if btype == "text_join":
        items: list[str] = []
        inputs = block.get("inputs")
        if isinstance(inputs, Mapping):
            keys = sorted(k for k in inputs if k.startswith("ADD"))
            for k in keys:
                items.append(f"str({_input_value_code(ctx, block, k, _py_str(''))})")
        if not items:
            return '""'
        return "(" + " + ".join(items) + ")"
    if btype == "logic_boolean":
        return (
            "True" if str(_field(block, "BOOL", "TRUE")).upper() == "TRUE" else "False"
        )
    if btype == "logic_negate":
        inner = _input_value_code(ctx, block, "BOOL", "False")
        return f"(not ({inner}))"
    if btype == "logic_compare":
        op = _LOGIC_OPS.get(str(_field(block, "OP", "EQ")), "==")
        left = _input_value_code(ctx, block, "A", "0")
        right = _input_value_code(ctx, block, "B", "0")
        return f"(({left}) {op} ({right}))"
    if btype == "logic_operation":
        op = _BOOL_OPS.get(str(_field(block, "OP", "AND")), "and")
        left = _input_value_code(ctx, block, "A", "False")
        right = _input_value_code(ctx, block, "B", "False")
        return f"(({left}) {op} ({right}))"
    if btype == "math_arithmetic":
        op = _MATH_OPS.get(str(_field(block, "OP", "ADD")), "+")
        left = _input_value_code(ctx, block, "A", "0")
        right = _input_value_code(ctx, block, "B", "0")
        return f"(({left}) {op} ({right}))"
    if btype == "math_modulo":
        left = _input_value_code(ctx, block, "DIVIDEND", "0")
        right = _input_value_code(ctx, block, "DIVISOR", "1")
        return f"(({left}) % ({right}))"
    if btype == "math_random_float":
        ctx.stdlib_imports.add("random")
        return "random.random()"
    if btype == "math_random_int":
        ctx.stdlib_imports.add("random")
        lo = _input_value_code(ctx, block, "FROM", "0")
        hi = _input_value_code(ctx, block, "TO", "10")
        return f"random.randint(int({lo}), int({hi}))"
    if btype == "variables_get":
        return ctx.resolve_var(_field(block, "VAR", ""))
    if btype == "pokecon_elapsed":
        ctx.stdlib_imports.add("time")
        ctx.uses_elapsed = True
        return "(time.time() - self._blockly_t0)"
    if btype == "pokecon_input_get":
        return f"self.input_value({_py_str(_field(block, 'KEY', ''))})"
    if btype == "pokecon_sub_call_value":
        name = str(_field(block, "NAME", "")).strip()
        args = _collect_sub_call_args(ctx, block)
        return f"self.{name}({', '.join(args)})"
    if btype == "pokecon_vision_contains":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        return f"self.isContainTemplate({tpl}, {_format_vision_kwargs(block)})"
    if btype == "pokecon_vision_count":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        return f"self.countTemplate({tpl}, {_format_vision_kwargs(block)})"
    if btype == "pokecon_vision_position":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        return f"self.getTemplatePosition({tpl}, {_format_vision_kwargs(block)})"
    if btype == "pokecon_vision_color":
        h1 = _num_literal(_field(block, "H1", 0), 0)
        s1 = _num_literal(_field(block, "S1", 0), 0)
        v1 = _num_literal(_field(block, "V1", 0), 0)
        h2 = _num_literal(_field(block, "H2", 179), 179)
        s2 = _num_literal(_field(block, "S2", 255), 255)
        v2 = _num_literal(_field(block, "V2", 255), 255)
        ratio = _num_literal(_field(block, "RATIO", 0.6), 0.6)
        crop_kw = _format_crop_kwarg(_field(block, "CROP", ""))
        return (
            f"(self.getColorRatio(({h1}, {s1}, {v1}), ({h2}, {s2}, {v2}){crop_kw})"
            f" >= {ratio})"
        )
    if btype == "pokecon_screen_ocr":
        region_str = str(_field(block, "REGION", "") or "").strip()
        raw_crop = str(_field(block, "CROP", "") or "").strip()
        expect = str(_field(block, "EXPECT", "") or "")
        if region_str:
            ocr_call = f"self.screen.ocr({_py_str(region_str)})"
        elif raw_crop and (parsed_crop := parse_crop(raw_crop)) is not None:
            ocr_call = f"self.screen.ocr({parsed_crop!r})"
        else:
            ocr_call = "self.screen.ocr()"
        if expect:
            return f"({_py_str(expect)} in {ocr_call})"
        return ocr_call
    if btype == "pokecon_screen_scene_is":
        scene = _py_str(_field(block, "SCENE", ""))
        return f'(self.screen.describe().get("scene") == {scene})'
    if btype == "pokecon_screen_recognize":
        rec = _py_str(_field(block, "RECOGNIZER", ""))
        region = str(_field(block, "REGION", "") or "").strip()
        if region:
            return f'bool(self.screen.recognize({rec}, region={_py_str(region)}).get("matched", False))'
        return f'bool(self.screen.recognize({rec}).get("matched", False))'
    if btype == "pokecon_audio_tone_contains":
        ctx.uses_audio = True
        lo = _num_literal(_field(block, "LO", 3000), 3000)
        hi = _num_literal(_field(block, "HI", 3200), 3200)
        thresh = _num_literal(_field(block, "THRESH", 1000000), 1000000)
        lo2 = _num_literal(_field(block, "LO2", 0), 0)
        hi2 = _num_literal(_field(block, "HI2", 0), 0)
        thresh2 = _num_literal(_field(block, "THRESH2", 0), 0)
        return (
            f"self.isTonePresent({lo}, {hi}, {thresh}, "
            f"lo2={lo2}, hi2={hi2}, thresh2={thresh2})"
        )

    ext = ctx.extensions.get(btype)
    if ext is not None:
        return _emit_extension_expr(ctx, ext, block)

    ctx.diagnostics.append(
        Diagnostic(
            "error",
            "unknown_extension_block",
            f"未定義または未導入のブロックです: {btype}",
            block_id=bid,
        )
    )
    return "None"


def _collect_sub_call_args(ctx: _GenContext, block: Mapping[str, Any]) -> list[str]:
    args: list[str] = []
    for slot in ("ARG0", "ARG1", "ARG2"):
        child = _input_block(block, slot)
        if child is not None:
            args.append(_emit_value(ctx, child))
    return args


def _emit_stick_stmt(ctx: _GenContext, block: Mapping[str, Any]) -> str:
    stick = str(_field(block, "STICK", "LEFT") or "LEFT").upper()
    pad_raw = str(_field(block, "PAD", "90,100") or "90,100")
    parsed = parse_stick_pad(pad_raw)
    angle, mag = parsed if parsed is not None else (90, 100)
    duration = _num_literal(_field(block, "DURATION", 0.5), 0.5)
    wait = _num_literal(_field(block, "WAIT", 0.1), 0.1)

    if mag == 0:
        if stick == "BOTH":
            return "self.stick_release_both()"
        ctx.keys_imports.add("Stick")
        side = "RIGHT" if stick == "RIGHT" else "LEFT"
        return f"self.stick_release(Stick.{side})"

    ctx.keys_imports.add("Direction")
    ctx.keys_imports.add("Stick")
    ratio = round(mag / 100.0, 4)
    if stick == "BOTH":
        return (
            f"self.press([Direction(Stick.LEFT, {angle}, {ratio}), "
            f"Direction(Stick.RIGHT, {angle}, {ratio})], "
            f"duration={duration}, wait={wait})"
        )
    side = "RIGHT" if stick == "RIGHT" else "LEFT"
    return (
        f"self.press(Direction(Stick.{side}, {angle}, {ratio}), "
        f"duration={duration}, wait={wait})"
    )


def _emit_stmt_chain(
    ctx: _GenContext,
    start_block: Mapping[str, Any] | None,
    indent: str,
) -> list[_EmittedLine]:
    lines: list[_EmittedLine] = []
    cur = start_block
    while isinstance(cur, Mapping):
        if not cur.get("disabled"):
            lines.extend(_emit_single_stmt(ctx, cur, indent))
        nxt = cur.get("next")
        cur = nxt.get("block") if isinstance(nxt, Mapping) else None
    return lines


def _has_executable_stmt(lines: list[_EmittedLine]) -> bool:
    """コメント・空行以外の実行文が 1 行以上含まれるか判定する。"""
    for line in lines:
        stripped = line.text.strip()
        if stripped and not stripped.startswith("#"):
            return True
    return False


def _suite_lines(
    body: list[_EmittedLine], indent: str, bid: str | None
) -> list[_EmittedLine]:
    """Python のスイート本体を返す。コメントのみ・空なら pass を補う。"""
    if _has_executable_stmt(body):
        return body
    return [*body, _EmittedLine(f"{indent}pass", bid)]


def _emit_if_block(
    ctx: _GenContext, block: Mapping[str, Any], indent: str, bid: str | None
) -> list[_EmittedLine]:
    lines: list[_EmittedLine] = []
    extra = block.get("extraState")
    else_if_count = 0
    has_else = False
    if isinstance(extra, Mapping):
        else_if_count = int(extra.get("elseIfCount", 0) or 0)
        has_else = bool(extra.get("hasElse", False))

    for i in range(else_if_count + 1):
        kw = "if" if i == 0 else "elif"
        cond = _input_value_code(ctx, block, f"IF{i}", "False")
        lines.append(_EmittedLine(f"{indent}{kw} {cond}:", bid))
        body = _emit_stmt_chain(ctx, _input_block(block, f"DO{i}"), indent + "    ")
        lines.extend(_suite_lines(body, indent + "    ", bid))

    else_block = _input_block(block, "ELSE")
    if has_else or else_block is not None:
        lines.append(_EmittedLine(f"{indent}else:", bid))
        body = _emit_stmt_chain(ctx, else_block, indent + "    ")
        lines.extend(_suite_lines(body, indent + "    ", bid))
    return lines


def _emit_single_stmt(  # noqa: C901
    ctx: _GenContext, block: Mapping[str, Any], indent: str
) -> list[_EmittedLine]:
    btype = str(block.get("type", ""))
    bid = str(block.get("id", "")) or None
    out: list[_EmittedLine] = []

    if ctx.debug and bid is not None and btype != "pokecon_comment":
        out.append(_EmittedLine(f"{indent}self._pokecon_step({_py_str(bid)})", bid))

    if btype == "pokecon_unknown_block":
        orig = str(_field(block, "ORIG_TYPE", "unknown"))
        ctx.diagnostics.append(
            Diagnostic(
                "error",
                "unknown_extension_block",
                f"未導入の拡張ブロックです: {orig}",
                block_id=bid,
            )
        )
        out.append(_EmittedLine(f"{indent}pass  # 未導入の拡張ブロック: {orig}", bid))
        return out

    if btype == "pokecon_comment":
        txt = str(_field(block, "TEXT", "") or "").replace("\r", " ").replace("\n", " ")
        out.append(_EmittedLine(f"{indent}# {txt}", bid))
        return out
    if btype == "pokecon_press":
        target = str(_field(block, "TARGET", "Button.A"))
        ctx.record_target_import(target)
        dur = _num_literal(_field(block, "DURATION", 0.1), 0.1)
        wait = _num_literal(_field(block, "WAIT", 0.1), 0.1)
        out.append(
            _EmittedLine(
                f"{indent}self.press({target}, duration={dur}, wait={wait})", bid
            )
        )
        return out
    if btype == "pokecon_press_rep":
        target = str(_field(block, "TARGET", "Button.A"))
        ctx.record_target_import(target)
        cnt = _num_literal(_field(block, "COUNT", 3), 3)
        dur = _num_literal(_field(block, "DURATION", 0.1), 0.1)
        interval = _num_literal(_field(block, "INTERVAL", 0.1), 0.1)
        wait = _num_literal(_field(block, "WAIT", 0.1), 0.1)
        out.append(
            _EmittedLine(
                f"{indent}self.pressRep({target}, int({cnt}), duration={dur}, "
                f"interval={interval}, wait={wait})",
                bid,
            )
        )
        return out
    if btype == "pokecon_hold":
        target = str(_field(block, "TARGET", "Button.A"))
        ctx.record_target_import(target)
        wait = _num_literal(_field(block, "WAIT", 0.1), 0.1)
        out.append(_EmittedLine(f"{indent}self.hold({target}, wait={wait})", bid))
        return out
    if btype == "pokecon_hold_end":
        target = str(_field(block, "TARGET", "Button.A"))
        ctx.record_target_import(target)
        out.append(_EmittedLine(f"{indent}self.holdEnd({target})", bid))
        return out
    if btype == "pokecon_stick":
        out.append(_EmittedLine(f"{indent}{_emit_stick_stmt(ctx, block)}", bid))
        return out
    if btype == "pokecon_stick_release":
        stick = str(_field(block, "STICK", "LEFT") or "LEFT").upper()
        if stick == "BOTH":
            out.append(_EmittedLine(f"{indent}self.stick_release_both()", bid))
        else:
            ctx.keys_imports.add("Stick")
            side = "RIGHT" if stick == "RIGHT" else "LEFT"
            out.append(_EmittedLine(f"{indent}self.stick_release(Stick.{side})", bid))
        return out
    if btype == "pokecon_motion":
        ctx.keys_imports.add("Stick")
        side = (
            "RIGHT"
            if str(_field(block, "STICK", "LEFT")).upper() == "RIGHT"
            else "LEFT"
        )
        f_pt = _py_str(_field(block, "FROM", "0,90"))
        t_pt = _py_str(_field(block, "TO", "127,90"))
        t_ms = _num_literal(_field(block, "T_MS", 100), 100)
        end = _py_str(_field(block, "END", "CONT"))
        out.append(
            _EmittedLine(
                f"{indent}self.stick_move(Stick.{side}, {f_pt}, {t_pt}, int({t_ms}), end={end})",
                bid,
            )
        )
        return out
    if btype == "pokecon_motion2":
        fl = _py_str(_field(block, "FROM_L", "0,90"))
        tl = _py_str(_field(block, "TO_L", "127,90"))
        fr = _py_str(_field(block, "FROM_R", "0,0"))
        tr = _py_str(_field(block, "TO_R", "127,0"))
        t_ms = _num_literal(_field(block, "T_MS", 100), 100)
        end = _py_str(_field(block, "END", "CONT"))
        out.append(
            _EmittedLine(
                f"{indent}self.stick_move2({fl}, {tl}, {fr}, {tr}, int({t_ms}), end={end})",
                bid,
            )
        )
        return out
    if btype == "pokecon_wait":
        sec = _num_literal(_field(block, "SEC", 0.5), 0.5)
        out.append(_EmittedLine(f"{indent}self.wait({sec})", bid))
        return out
    if btype == "pokecon_gyro_play":
        out.append(
            _EmittedLine(
                f"{indent}self.gyro_play({_py_str(_field(block, 'PATH', ''))})", bid
            )
        )
        return out
    if btype == "pokecon_input_play":
        raw_path = _py_str(_field(block, "PATH", ""))
        raw_speed = _num_literal(_field(block, "SPEED", 1.0), 1.0)
        if abs(float(raw_speed) - 1.0) > 1e-6:
            call = f"self.input_play({raw_path}, speed={raw_speed})"
        else:
            call = f"self.input_play({raw_path})"
        out.append(_EmittedLine(f"{indent}{call}", bid))
        return out
    if btype == "pokecon_finish":
        out.append(_EmittedLine(f"{indent}self.finish()", bid))
        return out
    if btype == "pokecon_vision_wait_appear":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        out.append(
            _EmittedLine(
                f"{indent}self.waitTemplate({tpl}, {_format_vision_kwargs(block, include_timeout=True)})",
                bid,
            )
        )
        return out
    if btype == "pokecon_vision_wait_gone":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        out.append(
            _EmittedLine(
                f"{indent}self.waitTemplateGone({tpl}, {_format_vision_kwargs(block, include_timeout=True)})",
                bid,
            )
        )
        return out
    if btype == "pokecon_vision_wait_count":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        cnt = _num_literal(_field(block, "COUNT", 2), 2)
        out.append(
            _EmittedLine(
                f"{indent}self.wait_count({tpl}, int({cnt}), {_format_vision_kwargs(block, include_timeout=True)})",
                bid,
            )
        )
        return out
    if btype == "pokecon_vision_press_until":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        target = str(_field(block, "TARGET", "Button.A"))
        ctx.record_target_import(target)
        out.append(
            _EmittedLine(
                f"{indent}self.press_until({tpl}, {target}, {_format_vision_kwargs(block, include_timeout=True)})",
                bid,
            )
        )
        return out
    if btype == "pokecon_vision_press_until_gone":
        tpl = _py_str(_field(block, "TEMPLATE", ""))
        target = str(_field(block, "TARGET", "Button.A"))
        ctx.record_target_import(target)
        out.append(
            _EmittedLine(
                f"{indent}self.press_until_gone({tpl}, {target}, {_format_vision_kwargs(block, include_timeout=True)})",
                bid,
            )
        )
        return out
    if btype == "pokecon_vision_wait_stable":
        quiet = _num_literal(_field(block, "QUIET", 0.5), 0.5)
        timeout = _num_literal(_field(block, "TIMEOUT", 10.0), 10.0)
        out.append(
            _EmittedLine(
                f"{indent}self.waitStable(quiet={quiet}, timeout={timeout})", bid
            )
        )
        return out
    if btype == "pokecon_screen_scene_wait":
        scene = _py_str(_field(block, "SCENE", ""))
        timeout = _num_literal(_field(block, "TIMEOUT", 20.0), 20.0)
        out.append(
            _EmittedLine(
                f"{indent}self.screen.wait_until(scene={scene}, timeout={timeout})", bid
            )
        )
        return out
    if btype == "pokecon_screen_watch":
        rule = _py_str(_field(block, "RULE", ""))
        out.append(_EmittedLine(f"{indent}self.screen.check_watch({rule})", bid))
        return out
    if btype == "pokecon_audio_wait_tone":
        ctx.uses_audio = True
        lo = _num_literal(_field(block, "LO", 3000), 3000)
        hi = _num_literal(_field(block, "HI", 3200), 3200)
        thresh = _num_literal(_field(block, "THRESH", 1000000), 1000000)
        timeout = _num_literal(_field(block, "TIMEOUT", 10.0), 10.0)
        lo2 = _num_literal(_field(block, "LO2", 0), 0)
        hi2 = _num_literal(_field(block, "HI2", 0), 0)
        thresh2 = _num_literal(_field(block, "THRESH2", 0), 0)
        out.append(
            _EmittedLine(
                f"{indent}self.waitTone({lo}, {hi}, {thresh}, timeout={timeout}, "
                f"lo2={lo2}, hi2={hi2}, thresh2={thresh2})",
                bid,
            )
        )
        return out
    if btype == "pokecon_call_command":
        cmd = _py_str(_field(block, "COMMAND", ""))
        policy = str(_field(block, "POLICY", "default") or "default")
        if policy != "default":
            out.append(
                _EmittedLine(
                    f"{indent}self.call_command({cmd}, input_policy={_py_str(policy)})",
                    bid,
                )
            )
        else:
            out.append(_EmittedLine(f"{indent}self.call_command({cmd})", bid))
        return out
    if btype == "pokecon_print":
        expr = _input_value_code(ctx, block, "TEXT", '""')
        kind = str(_field(block, "KIND", "print"))
        fn = "self.print2" if kind == "print2" else "print"
        out.append(_EmittedLine(f"{indent}{fn}({expr})", bid))
        return out
    if btype == "pokecon_screenshot":
        out.append(_EmittedLine(f"{indent}self.camera.saveCapture()", bid))
        return out
    if btype == "pokecon_discord":
        expr = _input_value_code(ctx, block, "CONTENT", '""')
        method = (
            "discord_image"
            if str(_field(block, "KIND", "text")) == "image"
            else "discord_text"
        )
        out.append(_EmittedLine(f"{indent}self.{method}(content={expr})", bid))
        return out
    if btype == "pokecon_sub_call":
        name = str(_field(block, "NAME", "")).strip()
        args = _collect_sub_call_args(ctx, block)
        out.append(_EmittedLine(f"{indent}self.{name}({', '.join(args)})", bid))
        return out
    if btype == "controls_repeat":
        times = _num_literal(_field(block, "TIMES", 1), 1)
        lv = ctx.next_loop_var()
        out.append(_EmittedLine(f"{indent}for {lv} in range(int({times})):", bid))
        body = _emit_stmt_chain(ctx, _input_block(block, "DO"), indent + "    ")
        out.extend(_suite_lines(body, indent + "    ", bid))
        return out
    if btype == "controls_repeat_ext":
        times_expr = _input_value_code(ctx, block, "TIMES", "1")
        lv = ctx.next_loop_var()
        out.append(_EmittedLine(f"{indent}for {lv} in range(int({times_expr})):", bid))
        body = _emit_stmt_chain(ctx, _input_block(block, "DO"), indent + "    ")
        out.extend(_suite_lines(body, indent + "    ", bid))
        return out
    if btype == "controls_whileUntil":
        mode = str(_field(block, "MODE", "WHILE")).upper()
        cond = _input_value_code(ctx, block, "BOOL", "False")
        expr = f"not ({cond})" if mode == "UNTIL" else cond
        out.append(_EmittedLine(f"{indent}while {expr}:", bid))
        body = _emit_stmt_chain(ctx, _input_block(block, "DO"), indent + "    ")
        out.extend(_suite_lines(body, indent + "    ", bid))
        return out
    if btype == "controls_for":
        var = ctx.resolve_var(_field(block, "VAR", "i"))
        start = _input_value_code(ctx, block, "FROM", "0")
        end = _input_value_code(ctx, block, "TO", "10")
        step = _input_value_code(ctx, block, "BY", "1")
        out.append(
            _EmittedLine(
                f"{indent}for {var} in range(int({start}), int({end}) + 1, int({step})):",
                bid,
            )
        )
        body = _emit_stmt_chain(ctx, _input_block(block, "DO"), indent + "    ")
        out.extend(_suite_lines(body, indent + "    ", bid))
        return out
    if btype == "controls_if":
        out.extend(_emit_if_block(ctx, block, indent, bid))
        return out
    if btype == "controls_flow_statements":
        kw = (
            "continue"
            if str(_field(block, "FLOW", "BREAK")).upper() == "CONTINUE"
            else "break"
        )
        out.append(_EmittedLine(f"{indent}{kw}", bid))
        return out
    if btype == "variables_set":
        var = ctx.resolve_var(_field(block, "VAR", ""))
        val = _input_value_code(ctx, block, "VALUE", "None")
        out.append(_EmittedLine(f"{indent}{var} = {val}", bid))
        return out
    if btype == "math_change":
        var = ctx.resolve_var(_field(block, "VAR", ""))
        delta = _input_value_code(ctx, block, "DELTA", "1")
        out.append(
            _EmittedLine(
                f"{indent}{var} = ({var} if isinstance({var}, (int, float)) else 0) + ({delta})",
                bid,
            )
        )
        return out

    ext = ctx.extensions.get(btype)
    if ext is not None:
        expr = _emit_extension_expr(ctx, ext, block)
        out.append(_EmittedLine(f"{indent}{expr}", bid))
        return out

    ctx.diagnostics.append(
        Diagnostic(
            "error",
            "unknown_extension_block",
            f"未定義または未導入のブロックです: {btype}",
            block_id=bid,
        )
    )
    out.append(_EmittedLine(f"{indent}# 未定義ブロック: {btype}", bid))
    return out


def _class_name_for(stem: str) -> str:
    if _VALID_IDENT_RE.fullmatch(stem):
        return stem
    return "BlocklyCommand"


def generate_python(
    doc: BlocklyDocument,
    *,
    extensions: Mapping[str, ExtensionBlockDef] | None = None,
    debug: bool = False,
) -> GenerateResult:
    """BlocklyDocument（v2）から決定論的に Python コマンドコードを生成する。"""
    ext_map = dict(extensions) if extensions else {}
    ctx = _GenContext(
        doc=doc,
        extensions=ext_map,
        debug=debug,
        core_catalog=build_core_catalog(),
    )

    blocks_node = doc.workspace.get("blocks")
    top_blocks: list[dict[str, Any]] = []
    if isinstance(blocks_node, Mapping) and isinstance(blocks_node.get("blocks"), list):
        top_blocks = [b for b in blocks_node["blocks"] if isinstance(b, dict)]

    program_blocks = [
        b
        for b in top_blocks
        if b.get("type") == "pokecon_program" and not b.get("disabled")
    ]
    sub_blocks = [
        b
        for b in top_blocks
        if b.get("type") == "pokecon_sub_def" and not b.get("disabled")
    ]

    do_lines: list[_EmittedLine] = []
    prog_id: str | None = None
    prog_name = doc.meta.name or doc.meta.stem or "新しいコマンド"
    if program_blocks:
        prog = program_blocks[0]
        prog_id = str(prog.get("id", "")) or None
        raw_name = str(_field(prog, "NAME", "") or "").strip()
        if raw_name:
            prog_name = raw_name
        do_lines = _emit_stmt_chain(ctx, _input_block(prog, "DO"), "        ")

    sub_methods: list[list[_EmittedLine]] = []
    for sub in sub_blocks:
        sbid = str(sub.get("id", "")) or None
        sname = str(_field(sub, "NAME", "my_sub") or "my_sub").strip()
        sargs = _parse_sub_args(str(_field(sub, "ARGS", "") or ""))
        sig_args = ", ".join(["self", *sargs])
        mlines: list[_EmittedLine] = [
            _EmittedLine(f"    def {sname}({sig_args}):", sbid)
        ]
        body = _emit_stmt_chain(ctx, _input_block(sub, "DO"), "        ")
        ret_block = _input_block(sub, "RETURN")
        if ret_block is not None:
            if body:
                mlines.extend(body)
            ret_expr = _emit_value(ctx, ret_block)
            mlines.append(_EmittedLine(f"        return {ret_expr}", sbid))
        else:
            mlines.extend(_suite_lines(body, "        ", sbid))
        sub_methods.append(mlines)

    # 自動 import 組み立て
    base_class = (
        "ImageProcAudioPythonCommand" if ctx.uses_audio else "ImageProcPythonCommand"
    )
    all_lines: list[_EmittedLine] = []
    for mod in sorted(ctx.stdlib_imports):
        all_lines.append(_EmittedLine(f"import {mod}"))
    if ctx.keys_imports:
        syms = ", ".join(sorted(ctx.keys_imports))
        all_lines.append(_EmittedLine(f"from Commands.Keys import {syms}"))
    all_lines.append(
        _EmittedLine(f"from Commands.PythonCommandBase import {base_class}")
    )
    all_lines.append(_EmittedLine(""))

    cls_name = _class_name_for(doc.meta.stem or "BlocklyCommand")
    all_lines.append(_EmittedLine(f"class {cls_name}({base_class}):", prog_id))
    all_lines.append(_EmittedLine(f"    NAME = {_py_str(prog_name)}", prog_id))
    all_lines.append(
        _EmittedLine(f"    TAGS = {pprint.pformat(list(doc.meta.tags))}", prog_id)
    )
    if doc.meta.requires:
        all_lines.append(
            _EmittedLine(
                f"    _pokecon_pack_requires = {pprint.pformat(tuple(doc.meta.requires))}",
                prog_id,
            )
        )

    if doc.inputs:
        formatted_inputs = pprint.pformat(list(doc.inputs), width=88, sort_dicts=False)
        for line in f"POKECON_INPUTS = {formatted_inputs}".splitlines():
            all_lines.append(_EmittedLine(f"    {line}", prog_id))

    all_lines.append(_EmittedLine(""))
    all_lines.append(_EmittedLine("    def __init__(self, cam, gui=None):", prog_id))
    all_lines.append(_EmittedLine("        super().__init__(cam, gui)", prog_id))
    all_lines.append(_EmittedLine(""))
    all_lines.append(_EmittedLine("    def do(self) -> None:", prog_id))
    if ctx.uses_elapsed:
        all_lines.append(
            _EmittedLine("        self._blockly_t0 = time.time()", prog_id)
        )
    for vname in sorted(ctx.used_var_names):
        all_lines.append(_EmittedLine(f"        {vname} = None", prog_id))
    if ctx.uses_elapsed or ctx.used_var_names or _has_executable_stmt(do_lines):
        all_lines.extend(do_lines)
    else:
        all_lines.extend(_suite_lines(do_lines, "        ", prog_id))

    for mlines in sub_methods:
        all_lines.append(_EmittedLine(""))
        all_lines.extend(mlines)

    code_lines: list[str] = []
    code_map: dict[int, str] = {}
    for idx, emitted in enumerate(all_lines, start=1):
        code_lines.append(emitted.text)
        if emitted.block_id is not None:
            code_map[idx] = emitted.block_id

    code = "\n".join(code_lines) + "\n"
    return GenerateResult(
        code=code,
        code_map=code_map,
        diagnostics=ctx.diagnostics,
        base_class=base_class,
    )
