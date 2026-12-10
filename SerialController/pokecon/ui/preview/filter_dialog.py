"""Preview display filter settings dialog."""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any


def open_filter_dialog(
    root: Any,
    params: dict[str, Any],
    *,
    filt_enabled: Any,
    on_apply: Callable[[], None],
    on_save: Callable[[], None],
) -> tk.Toplevel:
    """表示フィルタ設定ダイアログを開く。閉じても設定は保持される。

    調整中はプレビューへ即時反映するが、iniへの保存はしない。
    保存はこの窓を閉じたときとアプリ終了時だけにする（操作のたびに
    書くと高頻度すぎるため）。
    """
    dlg = tk.Toplevel(root)
    dlg.title("表示フィルタ設定")
    corr_specs = (
        ("gamma", "ガンマ", 0.1, 3.0, 0.01),
        ("contrast", "コントラスト", -2.0, 2.0, 0.01),
        ("brightness", "輝度", -100, 100, 1),
        ("saturation", "彩度", 0.0, 3.0, 0.01),
        ("hue_shift", "色相シフト", -90, 90, 1),
    )
    hsv_specs = (
        ("lower_H", "下限 H", 0, 179, 1, params["lower"][0]),
        ("lower_S", "下限 S", 0, 255, 1, params["lower"][1]),
        ("lower_V", "下限 V", 0, 255, 1, params["lower"][2]),
        ("upper_H", "上限 H", 0, 179, 1, params["upper"][0]),
        ("upper_S", "上限 S", 0, 255, 1, params["upper"][1]),
        ("upper_V", "上限 V", 0, 255, 1, params["upper"][2]),
    )
    scales: dict[str, tk.Scale] = {}

    def _add_section(title: str, row: int) -> int:
        ttk.Label(dlg, text=title, font=("", 10, "bold")).grid(
            column=0, row=row, columnspan=2, padx=5, pady=(8, 0), sticky="w"
        )
        return row + 1

    def _add_scale(
        key: str,
        label: str,
        lo: float,
        hi: float,
        step: float,
        init: float,
        row: int,
    ) -> int:
        ttk.Label(dlg, text=label).grid(column=0, row=row, padx=5, sticky="ew")
        sc = tk.Scale(
            dlg,
            from_=lo,
            to=hi,
            resolution=step,
            orient=tk.HORIZONTAL,
            length=200,
        )
        sc.set(init)
        sc.grid(column=1, row=row, padx=5, sticky="ew")
        scales[key] = sc
        return row + 1

    row = _add_section("色補正（抽出より先にかかる）", 0)
    for key, label, lo, hi, step in corr_specs:
        row = _add_scale(key, label, lo, hi, step, float(params[key]), row)
    row = _add_section("色抽出", row)
    for key, label, lo, hi, step, init in hsv_specs:
        row = _add_scale(key, label, lo, hi, step, init, row)

    mode_var = tk.StringVar(value=str(params["mode"]))

    def _on_change(*_args: Any) -> None:
        params["gamma"] = round(float(scales["gamma"].get()), 2)
        params["contrast"] = round(float(scales["contrast"].get()), 2)
        params["brightness"] = int(scales["brightness"].get())
        params["saturation"] = round(float(scales["saturation"].get()), 2)
        params["hue_shift"] = int(scales["hue_shift"].get())
        params["lower"] = [
            int(scales["lower_H"].get()),
            int(scales["lower_S"].get()),
            int(scales["lower_V"].get()),
        ]
        params["upper"] = [
            int(scales["upper_H"].get()),
            int(scales["upper_S"].get()),
            int(scales["upper_V"].get()),
        ]
        params["mode"] = mode_var.get()
        if bool(filt_enabled.get()):
            on_apply()

    for sc in scales.values():
        sc.config(command=lambda _v: _on_change())

    ttk.Radiobutton(
        dlg,
        text="対象外をグレー化",
        variable=mode_var,
        value="gray_out",
        command=_on_change,
    ).grid(column=0, columnspan=2, row=row, sticky="w")
    row += 1
    ttk.Radiobutton(
        dlg,
        text="マスク表示",
        variable=mode_var,
        value="mask",
        command=_on_change,
    ).grid(column=0, columnspan=2, row=row, sticky="w")
    row += 1

    def _reset_defaults() -> None:
        """全11項目＋モードを既定に戻す（ON/OFFは変えない）。"""
        from pokecon.domain import preview_filter as _pf

        for key, value in _pf.DEFAULT_CORRECTION.items():
            scales[key].set(value)
        scales["lower_H"].set(0)
        scales["lower_S"].set(0)
        scales["lower_V"].set(0)
        scales["upper_H"].set(179)
        scales["upper_S"].set(255)
        scales["upper_V"].set(255)
        mode_var.set("gray_out")
        _on_change()

    ttk.Button(dlg, text="既定に戻す", command=_reset_defaults).grid(
        column=0, columnspan=2, row=row, pady=8
    )

    def _on_close() -> None:
        """窓を閉じるときだけ保存する。保存の失敗で閉じるのを止めない。"""
        try:
            on_save()
        finally:
            dlg.destroy()

    dlg.protocol("WM_DELETE_WINDOW", _on_close)
    return dlg
