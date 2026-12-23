"""BCON コントローラ色設定セクション。"""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
from typing import Any

from pokecon.domain.bcon_status import (
    COLOR_DEFAULTS,
    COLOR_SLOT_NAMES,
    request_color,
)
from pokecon.domain.procon_color import build_color_payload, parse_color_hex
from pokecon.domain.transport.bcon_protocol import T_COLOR_SET
from pokecon.ui.bcon.helpers import update_color_preview
from pokecon.ui.widgets.collapsible import CollapsibleSection


def build_color_group(self: Any, col_info: Any) -> None:
    """本体色の 4 スロット入力とプレビュー矩形の折りたたみ枠を作る。"""
    grp_color = CollapsibleSection(
        col_info,
        "本体色",
        on_toggle=self._reflow_columns,
        bold=True,
    )
    grp_color.pack(fill=tk.X, pady=(4, 0))
    self._grp_color = grp_color
    color_body = grp_color.body
    color_body.columnconfigure(1, weight=1)
    self._colors = []
    color_entries: list[Any] = []
    # 4 欄を 2x2 に並べる（横 1 列は狭い列で最も幅を取る）。
    slots = ttk.Frame(color_body)
    slots.grid(row=0, column=0, columnspan=2, sticky=tk.EW, padx=2, pady=2)
    per_row = 2
    for index, (slot, default) in enumerate(zip(COLOR_SLOT_NAMES, COLOR_DEFAULTS)):
        r, c = divmod(index, per_row)
        ttk.Label(slots, text=slot).grid(
            row=r,
            column=c * 2,
            padx=(6 if c == 0 else 2, 0),
            sticky=tk.W,
        )
        var = tk.StringVar(value=default)
        entry = ttk.Entry(slots, width=8, textvariable=var)
        entry.grid(row=r, column=c * 2 + 1, padx=2, pady=1)
        self._colors.append(var)
        color_entries.append(entry)
    self._color_canvas = tk.Canvas(
        color_body,
        width=96,
        height=20,
        highlightthickness=0,
    )
    from pokecon.ui.shell.widgets import register_role

    register_role(self._color_canvas, "card_bg")
    self._color_canvas.grid(row=1, column=0, sticky=tk.W, padx=2, pady=2)
    self._color_items = []
    for index in range(4):
        left = 2 + index * 24
        self._color_items.append(
            self._color_canvas.create_rectangle(
                left, 2, left + 20, 18, fill="#000000", outline="#4D4D4D"
            )
        )
    for entry, var in zip(color_entries, self._colors):
        entry.bind("<KeyRelease>", lambda _e: self._refresh_color_preview())
        var.trace_add("write", lambda *_a: self._refresh_color_preview())
    self._btn_color = ttk.Button(
        color_body,
        text="色を送る",
        command=self._on_color,
    )
    self._btn_color.grid(row=1, column=1, sticky=tk.EW, padx=2, pady=2)
    self._color_entries = color_entries
    self._refresh_color_preview()


def load_initial_color(self: Any) -> None:
    if not self._colors or self._command_busy():
        return
    draft = tuple(var.get() for var in self._colors)
    if draft != COLOR_DEFAULTS:
        self._color_loaded = True
        return
    generation = self._service.connection_snapshot().generation

    def work(transport: Any) -> bool:
        payload = request_color(transport)
        self._post_result("color_prefill", (generation, draft, payload))
        return payload is not None

    self._color_loaded = self._service.run_bcon_operation("本体色読取中", work)


def refresh_color_preview(self: Any) -> None:
    """色 4 欄の見た目を小矩形へ映す。打鍵のたびの表示だけ（送らない）。"""
    try:
        update_color_preview(
            getattr(self, "_colors", []),
            getattr(self, "_color_canvas", None),
            getattr(self, "_color_items", []),
        )
    except Exception:
        pass


def on_color(self: Any) -> None:
    if not self._admit():
        return
    slots = [parse_color_hex(var.get()) for var in self._colors]
    try:
        payload = build_color_payload(slots)
    except ValueError:
        self._queue.put(("log", "色はRRGGBBの6桁で4つ入れてください。"))
        return
    self._send_config(T_COLOR_SET, payload, "色変更中", "色変更")
