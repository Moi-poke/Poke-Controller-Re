"""BCON 通信診断・詳細ログ・有線/無線/種別切替セクション。"""

from __future__ import annotations

import logging
import time
import tkinter as tk
import tkinter.ttk as ttk
from typing import Any

from pokecon.domain.bcon_status import (
    STATUS_FLAG_WIRED,
    format_status_block,
)
from pokecon.domain.log_model import LogEntry
from pokecon.ui.bcon.helpers import BCON_MAX_LINES
from pokecon.ui.log_view import LogView
from pokecon.ui.widgets.collapsible import CollapsibleSection

_LOGGER = logging.getLogger("pokecon.ui.BconSetup")


def build_diag_group(self: Any, col_info: Any, *, embedded: bool) -> None:
    """通信診断（HELLO 再試行・PING・速度探索）と詳細ログの枠を作る。"""
    grp_diag = CollapsibleSection(
        col_info,
        "通信テスト・詳細ログ",
        expand=True,
        on_toggle=self._reflow_columns,
        bold=True,
    )
    grp_diag.pack(fill=tk.BOTH, expand=True, pady=(4, 0))
    self._grp_diag = grp_diag
    diag = grp_diag.body
    diag.columnconfigure(0, weight=1)
    diag.rowconfigure(3, weight=1)
    self._summary = ttk.Label(diag, text="未接続", wraplength=250, justify=tk.LEFT)
    self._summary.grid(row=0, column=0, sticky=tk.EW)
    self._actual_baud = ttk.Label(diag, text="実際の速度: 不明")
    self._actual_baud.grid(row=1, column=0, sticky=tk.W)
    diag_buttons = ttk.Frame(diag)
    diag_buttons.grid(row=2, column=0, sticky=tk.EW, pady=(4, 4))
    for column in range(3):
        diag_buttons.columnconfigure(column, weight=1, uniform="btn")
    self._btn_connect = ttk.Button(
        diag_buttons,
        text="HELLO をやり直す",
        command=self._on_connect,
    )
    self._btn_connect.grid(row=0, column=0, sticky=tk.EW, padx=2, pady=2)
    self._btn_ping = ttk.Button(
        diag_buttons,
        text="疎通確認（PING）",
        command=self._on_ping,
    )
    self._btn_ping.grid(row=0, column=1, sticky=tk.EW, padx=2, pady=2)
    self._btn_hunt = ttk.Button(
        diag_buttons,
        text="速度を探す",
        command=self._on_hunt,
    )
    self._btn_hunt.grid(row=0, column=2, sticky=tk.EW, padx=2, pady=2)

    log_frame = ttk.Frame(diag)
    log_frame.grid(row=3, column=0, sticky=tk.NSEW)
    log_frame.rowconfigure(0, weight=1)
    log_frame.columnconfigure(0, weight=1)
    self._log_view = LogView(
        log_frame,
        show_time=False,
        wrap=True,
        group_similar=False,
        max_lines=BCON_MAX_LINES,
    )
    self._log_view.text.configure(
        height=8 if embedded else 16,
        width=36 if embedded else 72,
    )
    self._log_view.grid(row=0, column=0, sticky=tk.NSEW)
    # 既存テスト・呼び出し元との互換のため _log に Text 本体を持たせる。
    self._log = self._log_view.text


def on_status(self: Any) -> None:
    log = self._operation_log("状態確認中")

    def work(transport: Any) -> bool:
        status = self._request_status(transport, log)
        if status is None:
            return False
        log(format_status_block(status))
        return True

    self._run(work, "状態確認中")


def on_ping(self: Any) -> None:
    log = self._operation_log("疎通確認中")

    def work(transport: Any) -> bool:
        ping = getattr(transport, "ping", None)
        if not callable(ping):
            log("この通信方式は疎通確認に対応していません。")
            return False
        rtt = ping(timeout=1.0)
        if rtt is None:
            log("Pico から応答がありません。ポート・通信速度を確認してください。")
            return False
        log(f"PONG: 疎通OK（往復 {float(rtt) * 1000:.1f}ms）")
        return True

    self._run(work, "疎通確認中")


def on_wired_show(self: Any) -> None:
    log = self._operation_log("状態確認中")

    def work(transport: Any) -> bool:
        status = self._request_status(transport, log)
        if status is None:
            return False
        mode = "有線" if int(status.get("flags", 0)) & STATUS_FLAG_WIRED else "無線"
        log(f"現在は{mode}です。{format_status_block(status)}")
        return True

    self._run(work, "接続方式確認中")


def on_wired_off(self: Any) -> None:
    self._confirmed_method(
        "set_wired_mode",
        (False,),
        "無線切替中",
        "無線に切り替えます。保存後、約0.5秒で再起動します。続けますか？",
        restarts_device=True,
    )


def on_wired_on(self: Any) -> None:
    self._confirmed_method(
        "set_wired_mode",
        (True,),
        "有線切替中",
        "有線（USB直結・Bluetooth停止）に切り替えます。保存後、約0.5秒で再起動します。続けますか？",
        restarts_device=True,
    )


def on_emulate_set(self: Any, role: int) -> None:
    names = ("Pro Controller", "Joy-Con (L)", "Joy-Con (R)")
    if role not in range(len(names)):
        return
    self._confirmed_method(
        "set_emulate_mode",
        (role,),
        "種別切替中",
        f"{names[role]}に切り替えます。保存後、約0.5秒で再起動します。続けますか？",
        restarts_device=True,
        on_success=lambda: self._notify_emulate_role(role),
    )


def notify_emulate_role(self: Any, role: int) -> None:
    """種別切替の成功を画面へ伝える（GUI スレッド専用）。"""
    if self._closed:
        return
    callback = getattr(self, "_on_emulate_role", None)
    if not callable(callback):
        return
    try:
        callback(int(role))
    except Exception:
        _LOGGER.exception("種別切替の成功後処理に失敗しました")


def append_log(self: Any, text: str) -> None:
    """ログへ追記し、末尾追従と行数上限を保つ（LogView 再利用＋stub 互換）。"""
    if self._closed:
        return
    written = False
    log_view = getattr(self, "_log_view", None)
    if log_view is not None:
        try:
            log_view.append([LogEntry(ts=time.time(), level="info", text=str(text))])
            written = True
        except Exception:
            written = False
    if not written:
        try:
            self._log.configure(state=tk.NORMAL)
            self._log.insert(tk.END, f"{text}\n")
            self._trim_log()
            self._log.see(tk.END)
            self._log.configure(state=tk.DISABLED)
        except tk.TclError:
            pass
    # 直近の結果は操作の近くにも出す（ログは追跡用。毎回スクロールしない）。
    result = getattr(self, "_result", None)
    if result is not None:
        try:
            self._apply_text(result, text)
        except Exception:
            pass


def trim_log(self: Any) -> None:
    log = getattr(self, "_log", None)
    if log is None:
        return
    try:
        total = int(log.index("end-1c").split(".")[0])
    except Exception:
        return
    if total > BCON_MAX_LINES:
        try:
            log.delete("1.0", f"end-{BCON_MAX_LINES}l")
        except Exception:
            pass

