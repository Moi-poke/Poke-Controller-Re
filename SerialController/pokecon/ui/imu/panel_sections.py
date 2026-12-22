#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""panel_sections.py - ImuPanel の各 UI セクション構築ヘルパ。

ImuPanel.__init__ の肥大化を抑えるため、記録設定・手動入力・マウス入力の
ウィジェット構築を純粋なセクション関数へ分離する。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any

from pokecon.runtime.imu_service import ROLL_LABELS
from pokecon.ui.widgets.collapsible import CollapsibleSection, SectionFrame
from pokecon.ui.widgets.spacing import GAP_GROUP, px


def build_record_section(panel: Any, body: Any) -> None:
    """送出値記録のチェックボックスと保存先入力欄を構築する。"""
    panel._record_frame = ttk.Frame(body)
    panel._record_frame.columnconfigure(0, weight=1)
    panel._record_var = tk.BooleanVar(value=False)
    panel._record_cb = ttk.Checkbutton(
        panel._record_frame,
        text="送出値を記録する",
        variable=panel._record_var,
        command=panel._on_record_toggled,
    )
    panel._record_cb.grid(row=0, column=0, sticky=tk.W, padx=2)
    panel._record_path_frame = ttk.Frame(panel._record_frame)
    panel._record_path_frame.columnconfigure(1, weight=1)
    ttk.Label(panel._record_path_frame, text="ファイル").grid(
        row=0, column=0, sticky=tk.W, padx=2, pady=2
    )
    panel._record_path_var = tk.StringVar(value="records/motion.pgyro")
    panel._record_entry = ttk.Entry(
        panel._record_path_frame, width=18, textvariable=panel._record_path_var
    )
    panel._record_entry.grid(row=0, column=1, sticky=tk.EW, padx=2, pady=2)
    panel._record_browse = ttk.Button(
        panel._record_path_frame, text="参照…", command=panel._on_pick_record
    )
    panel._record_browse.grid(row=0, column=2, sticky=tk.E, padx=2, pady=2)
    panel._record_path_frame.grid(row=1, column=0, sticky=tk.EW, pady=(2, 0))
    panel._record_path_frame.grid_remove()
    panel._record_frame.grid(row=5, column=0, columnspan=3, sticky=tk.EW, pady=(8, 0))


def build_manual_section(panel: Any, body: Any, frame: Any) -> None:
    """6 軸生値の手動入力セクションを構築する。"""
    panel._manual_values = [0, 0, 4096, 0, 0, 0]
    panel._manual_vars = []
    panel._manual_frame = SectionFrame(body, "手動入力（生値 LSB）")
    manual_body = panel._manual_frame.body
    for i, (name, dflt) in enumerate(
        zip(("AX", "AY", "AZ", "GX", "GY", "GZ"), panel._manual_values)
    ):
        r, c = divmod(i, 3)
        ttk.Label(manual_body, text=name).grid(
            row=r, column=c * 2, sticky=tk.W, padx=(8 if c else 0, 4), pady=4
        )
        var = tk.StringVar(value=str(dflt))
        spin = ttk.Spinbox(
            manual_body,
            from_=-32768,
            to=32767,
            width=6,
            textvariable=var,
        )
        spin.grid(row=r, column=c * 2 + 1, sticky=tk.W, padx=(0, 4), pady=4)
        normalize = panel._make_manual_normalizer(i, var)
        spin.bind("<FocusOut>", normalize, add="+")
        spin.bind("<Return>", normalize, add="+")
        var.trace_add("write", panel._make_manual_trace(i, var))
        panel._manual_vars.append(var)
    panel._manual_frame.grid(
        row=6,
        column=0,
        columnspan=3,
        sticky=tk.EW,
        pady=(px(frame, GAP_GROUP), 0),
    )
    panel._manual_frame.grid_remove()


def build_mouse_section(panel: Any, body: Any, frame: Any) -> None:
    """マウスジャイロ入力の設定・感度計算・詳細調整セクションを構築する。"""
    panel._mouse_frame = ttk.Frame(body)
    panel._mouse_frame.columnconfigure(0, weight=1)
    top_row = ttk.Frame(panel._mouse_frame)
    top_row.grid(row=0, column=0, sticky=tk.EW)
    ttk.Label(top_row, text="感度").pack(side=tk.LEFT, padx=2, pady=2)
    panel._mouse_sens_var = tk.StringVar(value="0.05")
    panel._mouse_sens_spin = ttk.Spinbox(
        top_row,
        from_=0.0001,
        to=10.0,
        increment=0.005,
        width=9,
        format="%.4f",
        textvariable=panel._mouse_sens_var,
    )
    panel._mouse_sens_spin.pack(side=tk.LEFT, padx=(0, 2), pady=2)
    ttk.Label(top_row, text="上下比").pack(side=tk.LEFT, padx=(12, 2), pady=2)
    panel._mouse_ratio_var = tk.StringVar(value="1.0")
    panel._mouse_ratio_spin = ttk.Spinbox(
        top_row,
        from_=0.05,
        to=10.0,
        increment=0.05,
        width=6,
        format="%.2f",
        textvariable=panel._mouse_ratio_var,
    )
    panel._mouse_ratio_spin.pack(side=tk.LEFT, padx=(0, 2), pady=2)
    invert_row = ttk.Frame(panel._mouse_frame)
    invert_row.grid(row=1, column=0, sticky=tk.W, pady=2)
    panel._mouse_invert_x_var = tk.BooleanVar(value=False)
    panel._mouse_invert_x_cb = ttk.Checkbutton(
        invert_row,
        text="左右反転",
        variable=panel._mouse_invert_x_var,
        command=panel._on_mouse_setting_changed,
    )
    panel._mouse_invert_x_cb.pack(side=tk.LEFT, padx=2)
    panel._mouse_invert_y_var = tk.BooleanVar(value=False)
    panel._mouse_invert_y_cb = ttk.Checkbutton(
        invert_row,
        text="上下反転",
        variable=panel._mouse_invert_y_var,
        command=panel._on_mouse_setting_changed,
    )
    panel._mouse_invert_y_cb.pack(side=tk.LEFT, padx=2)
    hotkey_row = ttk.Frame(panel._mouse_frame)
    hotkey_row.grid(row=3, column=0, sticky=tk.EW)
    hotkey_row.columnconfigure(1, weight=1)
    ttk.Label(hotkey_row, text="解除キー").grid(
        row=0, column=0, sticky=tk.W, padx=2, pady=2
    )
    panel._mouse_hotkey_var = tk.StringVar(value="ctrl+alt+m")
    panel._mouse_hotkey_entry = ttk.Entry(
        hotkey_row, width=16, textvariable=panel._mouse_hotkey_var
    )
    panel._mouse_hotkey_entry.grid(row=0, column=1, sticky=tk.EW, padx=2, pady=2)
    for spin in (panel._mouse_sens_spin, panel._mouse_ratio_spin):
        spin.bind("<FocusOut>", panel._on_mouse_setting_changed, add="+")
        spin.bind("<Return>", panel._on_mouse_setting_changed, add="+")
    panel._mouse_hotkey_entry.bind(
        "<FocusOut>", panel._on_mouse_setting_changed, add="+"
    )
    panel._mouse_hotkey_entry.bind("<Return>", panel._on_mouse_setting_changed, add="+")
    panel._mouse_cal_section = CollapsibleSection(
        panel._mouse_frame, "感度を距離から計算"
    )
    panel._mouse_cal_section.grid(
        row=4, column=0, sticky=tk.EW, pady=(px(frame, GAP_GROUP), 0)
    )
    cal_row = ttk.Frame(panel._mouse_cal_section.body)
    cal_row.pack(fill=tk.X)
    ttk.Label(cal_row, text="DPI").pack(side=tk.LEFT, padx=2)
    panel._mouse_dpi_var = tk.StringVar(value="800")
    panel._mouse_dpi_spin = ttk.Spinbox(
        cal_row,
        from_=100,
        to=32000,
        increment=100,
        width=7,
        textvariable=panel._mouse_dpi_var,
    )
    panel._mouse_dpi_spin.pack(side=tk.LEFT, padx=(0, 2))
    ttk.Label(cal_row, text="360°距離").pack(side=tk.LEFT, padx=(10, 2))
    panel._mouse_target_var = tk.StringVar(value="20")
    panel._mouse_target_spin = ttk.Spinbox(
        cal_row,
        from_=1,
        to=100,
        increment=1,
        width=5,
        format="%.0f",
        textvariable=panel._mouse_target_var,
    )
    panel._mouse_target_spin.pack(side=tk.LEFT, padx=(0, 2))
    panel._mouse_calc_button = ttk.Button(
        panel._mouse_cal_section.body, text="計算", command=panel._on_mouse_calculate
    )
    panel._mouse_calc_button.pack(side=tk.LEFT, padx=2, pady=2)
    panel._mouse_cal_label_var = tk.StringVar(value="")
    ttk.Label(
        panel._mouse_cal_section.body, textvariable=panel._mouse_cal_label_var
    ).pack(side=tk.LEFT, padx=(8, 0))
    for spin in (panel._mouse_dpi_spin, panel._mouse_target_spin):
        spin.bind("<FocusOut>", panel._on_mouse_setting_changed, add="+")
        spin.bind("<Return>", panel._on_mouse_setting_changed, add="+")
    roll_row = ttk.Frame(panel._mouse_frame)
    roll_row.grid(row=2, column=0, sticky=tk.EW, pady=(2, 0))
    ttk.Label(roll_row, text="ロール").pack(side=tk.LEFT, padx=2)
    panel._mouse_roll_var = tk.StringVar(value="なし")
    panel._mouse_roll_combo = ttk.Combobox(
        roll_row,
        width=9,
        state="readonly",
        textvariable=panel._mouse_roll_var,
        values=[label for _name, label in ROLL_LABELS],
    )
    panel._mouse_roll_combo.pack(side=tk.LEFT, padx=(0, 2))
    panel._mouse_roll_combo.bind(
        "<<ComboboxSelected>>", panel._on_mouse_roll_changed, add=""
    )
    panel._mouse_reset_button = ttk.Button(
        roll_row, text="姿勢リセット", command=panel._on_mouse_reset
    )
    panel._mouse_reset_button.pack(side=tk.LEFT, padx=(12, 2))
    panel._mouse_advanced = CollapsibleSection(panel._mouse_frame, "詳細調整")
    panel._mouse_advanced.grid(row=5, column=0, sticky=tk.EW)
    advanced = panel._mouse_advanced.body
    ttk.Label(advanced, text="平滑化").pack(side=tk.LEFT, padx=2, pady=2)
    panel._mouse_smooth_var = tk.StringVar(value="1.0")
    panel._mouse_smooth_spin = ttk.Spinbox(
        advanced,
        from_=0.05,
        to=1.0,
        increment=0.05,
        width=6,
        format="%.2f",
        textvariable=panel._mouse_smooth_var,
    )
    panel._mouse_smooth_spin.pack(side=tk.LEFT, padx=(0, 12), pady=2)
    panel._mouse_smooth_spin.bind(
        "<FocusOut>", panel._on_mouse_setting_changed, add="+"
    )
    panel._mouse_smooth_spin.bind("<Return>", panel._on_mouse_setting_changed, add="+")
    panel._mouse_gravity_var = tk.BooleanVar(value=True)
    panel._mouse_gravity_cb = ttk.Checkbutton(
        advanced,
        text="重力追従",
        variable=panel._mouse_gravity_var,
        command=panel._on_mouse_setting_changed,
    )
    panel._mouse_gravity_cb.pack(side=tk.LEFT, padx=2, pady=2)
    panel._mouse_frame.grid(row=2, column=0, columnspan=3, sticky=tk.EW, pady=(4, 0))
    panel._mouse_frame.grid_remove()
