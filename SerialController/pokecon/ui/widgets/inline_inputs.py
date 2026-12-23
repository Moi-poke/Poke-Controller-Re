#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""inline_inputs.py - 選択中コマンドの `POKECON_INPUTS` をカード内へ簡易展開する部品。

単一選択 (`choice`, multi=False) と整数 (`int`) をカード内に並べる。
複数選択や解釈エラーなど、カード内に収まらない宣言は呼び出し側が
`input_dialog.prompt()` へフォールバックする。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pokecon.domain import inputs, option_sets


@dataclass
class InlineInputState:
    """インライン展開された入力欄の状態。"""

    specs: list[inputs.InputSpec]
    vars: dict[str, tk.Variable]
    choice_maps: dict[str, dict[str, Any]]
    supported: bool

    def collect(self, app_dir: str) -> tuple[dict[str, Any] | None, str]:
        """現在値を検証して dict に変換する。未対応なら (None, "") を返す。"""
        if not self.supported:
            return None, ""
        raw_answers: dict[str, Any] = {}
        for spec in self.specs:
            if spec.kind == "bool":
                raw_answers[spec.key] = bool(self.vars[spec.key].get())
                continue
            text = str(self.vars[spec.key].get()).strip()
            if spec.kind == "int":
                if text == "" and spec.allow_unlimited:
                    raw_answers[spec.key] = None
                elif text == "" and spec.default_set:
                    raw_answers[spec.key] = spec.default
                else:
                    raw_answers[spec.key] = text
            elif spec.kind == "float":
                if text == "" and spec.default_set:
                    raw_answers[spec.key] = spec.default
                else:
                    raw_answers[spec.key] = text
            elif spec.kind == "str":
                raw_answers[spec.key] = str(self.vars[spec.key].get())
            elif spec.kind == "choice":
                cmap = self.choice_maps.get(spec.key, {})
                if text in cmap:
                    raw_answers[spec.key] = cmap[text]
                else:
                    raw_answers[spec.key] = text
        resolved = inputs.resolve(
            self.specs,
            app_dir=app_dir,
            answers=raw_answers,
            policy="fail",
        )
        if not resolved.ok:
            msg = (
                "; ".join(resolved.errors)
                if resolved.errors
                else "入力を確認してください"
            )
            return None, msg
        return resolved.values, ""


def build_inline_inputs(
    parent: tk.Misc,
    raw_spec: Any,
    app_dir: str,
    *,
    initial_values: dict[str, Any] | None = None,
    on_open_dialog: Callable[[], Any] | None = None,
) -> InlineInputState | None:
    """宣言に応じて `parent` へ入力行を組み込む。宣言無しなら None。"""
    for child in parent.winfo_children():
        child.destroy()

    if not raw_spec:
        return None

    specs, errors = inputs.parse_spec(raw_spec, app_dir=app_dir)
    if errors or not specs:
        return InlineInputState(specs=[], vars={}, choice_maps={}, supported=False)

    # 複数選択または項目過多は従来のダイアログへ委ねる（「詳細...」ボタンを添える）
    if len(specs) > 4 or any(s.kind == "choice" and s.multi for s in specs):
        detail_row = ttk.Frame(parent, style="Card.TFrame")
        detail_row.pack(fill="x")
        ttk.Label(
            detail_row,
            text=f"実行時引数 {len(specs)} 件",
            style="CardMuted.TLabel",
        ).pack(side="left")
        if on_open_dialog is not None:
            ttk.Button(detail_row, text="詳細...", command=on_open_dialog).pack(
                side="right"
            )
        return InlineInputState(specs=specs, vars={}, choice_maps={}, supported=False)

    vars_map: dict[str, tk.Variable] = {}
    choice_maps: dict[str, dict[str, Any]] = {}
    remembered = initial_values or {}

    grid = ttk.Frame(parent, style="Card.TFrame")
    grid.pack(fill="x")
    grid.columnconfigure(1, weight=1)

    for row, spec in enumerate(specs):
        title = spec.title or spec.key
        has_mem = spec.key in remembered
        mem_val = remembered.get(spec.key)
        if spec.kind == "bool":
            bvar = tk.BooleanVar(value=bool(mem_val) if has_mem else bool(spec.default))
            vars_map[spec.key] = bvar
            ttk.Checkbutton(
                grid,
                text=title,
                variable=bvar,
                style="Card.TCheckbutton",
            ).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
            continue

        ttk.Label(grid, text=title, style="CardMuted.TLabel").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=2
        )
        var = tk.StringVar()
        vars_map[spec.key] = var
        if spec.kind == "choice":
            items = option_sets.list_items(app_dir, spec.set_name, spec.labels)
            cmap = {item.label: item.value for item in items}
            choice_maps[spec.key] = cmap
            labels = [item.label for item in items]
            cb = ttk.Combobox(
                grid, textvariable=var, values=labels, state="readonly", width=16
            )
            target_val = (
                mem_val if has_mem else (spec.default if spec.default_set else None)
            )
            default_label = ""
            if target_val is not None:
                for item in items:
                    if item.value == target_val:
                        default_label = item.label
                        break
            if not default_label and labels:
                default_label = labels[0]
            var.set(default_label)
            cb.grid(row=row, column=1, sticky="ew", pady=2)
        else:
            if has_mem and mem_val is not None:
                var.set(str(mem_val))
            elif spec.default_set and spec.default is not None:
                var.set(str(spec.default))
            elif spec.default_set and spec.default is None and spec.allow_unlimited:
                var.set("")
            elif spec.kind in ("int", "float") and spec.minimum is not None:
                var.set(str(spec.minimum))
            entry = ttk.Entry(grid, textvariable=var, width=12)
            entry.grid(row=row, column=1, sticky="ew", pady=2)

    return InlineInputState(
        specs=specs, vars=vars_map, choice_maps=choice_maps, supported=True
    )
