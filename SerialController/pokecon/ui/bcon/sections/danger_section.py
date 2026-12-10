"""BCON 危険操作（BOOTSEL・ペア鍵削除）セクション。"""

from __future__ import annotations

import sys
import tkinter as tk
import tkinter.messagebox as tkmsg
import tkinter.ttk as ttk
from typing import Any

from pokecon.domain.bcon_status import STATUS_FLAG_WIRED
from pokecon.domain.transport.bcon_protocol import T_KEY_DELETE
from pokecon.ui.widgets.collapsible import CollapsibleSection
from pokecon.ui.widgets.spacing import GAP_ITEM, px


def resolve_tkmsg() -> Any:
    """テストが `pokecon.ui.BconSetup.tkmsg` を差し替えた場合に追従する。"""
    facade = sys.modules.get("pokecon.ui.BconSetup")
    if facade is not None:
        return getattr(facade, "tkmsg", tkmsg)
    return tkmsg


def build_danger_group(self: Any, col_info: Any) -> None:
    """取り消せない保守操作の折りたたみ枠を最下部に作る。"""
    # 取り消せない操作だけ集める。他のボタンはここへ置かない
    # （押し間違いを防ぐための隔離であり、処理は何も変えない）。
    # 作る順＝Tab の移動順なので、状態・色・診断の後（最下部）に作る。
    grp_danger = CollapsibleSection(
        col_info,
        "保守（取り消せない操作）",
        on_toggle=self._reflow_columns,
        bold=True,
    )
    self._grp_danger = grp_danger
    danger_body = grp_danger.body
    danger_body.columnconfigure(0, weight=1, uniform="btn")
    danger_body.columnconfigure(1, weight=1, uniform="btn")
    self._btn_bootsel = ttk.Button(
        danger_body,
        text="BOOTSEL再起動",
        command=self._on_bootsel,
    )
    self._btn_bootsel.grid(
        row=0,
        column=0,
        columnspan=2,
        sticky=tk.EW,
        padx=2,
        pady=2,
    )
    self._btn_keys = ttk.Button(
        danger_body,
        text="ペア鍵を全削除",
        command=self._on_delete_keys,
    )
    self._btn_keys.grid(row=1, column=1, sticky=tk.EW, padx=2, pady=2)
    self._keys_note = ttk.Label(
        danger_body,
        text="有線モードでは鍵を削除できません。無線で起動してください。",
        wraplength=230,
        justify=tk.LEFT,
    )
    self._keys_note.grid(row=2, column=0, columnspan=2, sticky=tk.W, padx=2)
    self._keys_note.grid_remove()
    grp_danger.pack(fill=tk.X, pady=(px(self.window, GAP_ITEM), 0))


def on_bootsel(self: Any) -> None:
    self._confirmed_method(
        "request_bootsel",
        (),
        "BOOTSEL移行中",
        "ファームウェア書込み用に再起動します。約0.5秒後にポートが外れます。続けますか？",
        bootloader=True,
    )


def on_delete_keys(self: Any) -> None:
    if not self._admit():
        return
    snapshot = self._service.connection_snapshot()
    if snapshot.status and (int(snapshot.status[0]) & STATUS_FLAG_WIRED):
        self._queue.put(
            ("log", "有線モードでは鍵を削除できません。無線で起動してください。")
        )
        return
    if (
        resolve_tkmsg().askquestion(
            "確認",
            "Pico の Classic リンク鍵と保存ホストをすべて削除します。取込は残ります。取り消せません。Switch側の登録解除も必要です。続けますか？",
            parent=self.window,
        )
        == "yes"
    ):
        self._send_config(T_KEY_DELETE, b"", "ペア鍵削除中", "ペア鍵削除")

