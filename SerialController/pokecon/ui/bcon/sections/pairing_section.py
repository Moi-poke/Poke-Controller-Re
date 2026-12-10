"""BCON Switch ペアリング・取込・ビーコン・再接続セクション。"""

from __future__ import annotations

import queue
import time
import tkinter as tk
import tkinter.ttk as ttk
from typing import Any

from pokecon.domain.bcon_status import (
    CAPTURE_DEADLINE_MARGIN_S,
    CAPTURE_MAX_S,
    CAPTURE_MIN_S,
    SAVE_SUCCESS_TEXT,
    SAVE_TIMEOUT_TEXT,
    STATUS_FLAG_WIRED,
    decode_player_save,
    parse_capture_seconds,
)
from pokecon.domain.procon_color import send_config_frame
from pokecon.domain.transport.bcon_protocol import (
    T_BEACON_START,
    T_CAPTURE_START,
)
from pokecon.ui.widgets.collapsible import CollapsibleSection


def build_pair_group(self: Any, col_ops: Any) -> None:
    """接続モード・種別・無線ペアリングの折りたたみ枠を作る。"""
    grp_pair = CollapsibleSection(
        col_ops,
        "接続モード・ペアリング",
        on_toggle=self._reflow_columns,
        bold=True,
    )
    grp_pair.pack(fill=tk.X, pady=(0, 0))
    self._grp_pair = grp_pair
    pair_body = grp_pair.body
    pair_body.columnconfigure(0, weight=1)

    # 操作の前に影響を示す（再起動でポートが外れる）。自動再接続はしない。
    ttk.Label(
        pair_body,
        text="接続方式・種別を変えると Pico が再起動し、COM ポートが外れます。"
        "再起動後はシリアルタブで接続し直してください。",
        wraplength=250,
        justify=tk.LEFT,
    ).grid(row=0, column=0, sticky=tk.W, pady=(2, 4))

    mode_row = ttk.Frame(pair_body)
    mode_row.grid(row=1, column=0, sticky=tk.EW)
    for column in (1, 2, 3):
        mode_row.columnconfigure(column, weight=1, uniform="btn")
    ttk.Label(mode_row, text="接続方式").grid(
        row=0, column=0, sticky=tk.W, padx=2, pady=2
    )
    self._btn_w1 = ttk.Button(
        mode_row, text="有線にする", command=self._on_wired_on
    )
    self._btn_w1.grid(row=0, column=1, sticky=tk.EW, padx=2, pady=2)
    self._btn_w0 = ttk.Button(
        mode_row, text="無線にする", command=self._on_wired_off
    )
    self._btn_w0.grid(row=0, column=2, sticky=tk.EW, padx=2, pady=2)
    self._btn_winfo = ttk.Button(
        mode_row, text="現在の方式", command=self._on_wired_show
    )
    self._btn_winfo.grid(row=0, column=3, sticky=tk.EW, padx=2, pady=2)

    type_row = ttk.Frame(pair_body)
    type_row.grid(row=2, column=0, sticky=tk.EW)
    for column in (1, 2, 3):
        type_row.columnconfigure(column, weight=1, uniform="btn")
    ttk.Label(type_row, text="種別").grid(
        row=0, column=0, sticky=tk.W, padx=2, pady=2
    )
    self._btn_e0 = ttk.Button(
        type_row, text="Pro Con", command=lambda: self._on_emulate_set(0)
    )
    self._btn_e0.grid(row=0, column=1, sticky=tk.EW, padx=2, pady=2)
    self._btn_e1 = ttk.Button(
        type_row, text="Joy-Con L", command=lambda: self._on_emulate_set(1)
    )
    self._btn_e1.grid(row=0, column=2, sticky=tk.EW, padx=2, pady=2)
    self._btn_e2 = ttk.Button(
        type_row, text="Joy-Con R", command=lambda: self._on_emulate_set(2)
    )
    self._btn_e2.grid(row=0, column=3, sticky=tk.EW, padx=2, pady=2)

    if self._show_serial is not None:
        self._btn_serial = ttk.Button(
            pair_body,
            text="シリアルタブを開く（一覧更新）",
            command=self._show_serial,
        )
        self._btn_serial.grid(row=3, column=0, sticky=tk.EW, pady=(0, 4))

    ttk.Separator(pair_body).grid(row=4, column=0, sticky=tk.EW, pady=8)
    ttk.Label(
        pair_body,
        text="無線ペアリング（無線モードのみ）",
        wraplength=250,
        justify=tk.LEFT,
    ).grid(row=5, column=0, sticky=tk.W)
    ttk.Label(
        pair_body,
        text="前提：無線モードで、Pico と Switch が未接続。"
        "取込時間内に Joy-Con の HOME を長押しします。PC と Pico の接続は維持されます。",
        wraplength=250,
        justify=tk.LEFT,
    ).grid(row=6, column=0, sticky=tk.W, pady=(2, 4))

    cap_row = ttk.Frame(pair_body)
    cap_row.grid(row=7, column=0, sticky=tk.EW)
    cap_row.columnconfigure(1, weight=1)
    ttk.Label(cap_row, text="取込時間").grid(row=0, column=0, sticky=tk.W, padx=2)
    self._seconds = tk.IntVar(value=15)
    self._seconds_input = ttk.Spinbox(
        cap_row,
        from_=1,
        to=60,
        width=4,
        textvariable=self._seconds,
    )
    self._seconds_input.grid(row=0, column=1, sticky=tk.W, padx=2, pady=2)
    ttk.Label(cap_row, text="秒").grid(row=0, column=2, sticky=tk.W, padx=2)
    self._btn_cap = ttk.Button(
        cap_row,
        text="取込開始",
        command=self._on_capture,
    )
    self._btn_cap.grid(row=0, column=3, sticky=tk.EW, padx=(8, 2), pady=2)

    self._btn_beacon = ttk.Button(
        pair_body,
        text="保存した入力を再生",
        command=self._on_beacon,
    )
    self._btn_beacon.grid(row=8, column=0, sticky=tk.EW, pady=(4, 2))
    ttk.Label(
        pair_body,
        text="取込は完了まで待ち、保存を確認してから『Switchへ再接続』を押します。",
        wraplength=250,
        justify=tk.LEFT,
    ).grid(row=9, column=0, sticky=tk.W, pady=(0, 2))


def on_connect(self: Any) -> None:
    if self._admit(recovery=True):
        self._service.retry_bcon_hello()
        self._set_busy()


def on_hunt(self: Any) -> None:
    if self._admit(recovery=True):
        self._service.hunt_bcon_baud()
        self._set_busy()


def on_capture(self: Any) -> None:
    if not self._admit():
        return
    try:
        seconds = parse_capture_seconds(self._seconds.get())
    except (tk.TclError, ValueError, TypeError):
        seconds = None
    if seconds is None:
        self._queue.put(("log", "取込時間は1～60秒で指定してください。"))
        return
    snapshot = self._service.connection_snapshot()
    if snapshot.status is None or snapshot.status[0] & (STATUS_FLAG_WIRED | 0x40):
        self._queue.put(
            (
                "log",
                "無線モードで Pico と Switch が未接続の状態を確認してください。",
            )
        )
        return
    self._capture_saved_seen = False
    generation = snapshot.generation
    revision = self._visibility_revision
    log = self._operation_log()

    def work(transport: Any) -> bool:
        pre = self._request_status(transport, log)
        if pre is None or int(pre["flags"]) & (STATUS_FLAG_WIRED | 0x40):
            log("無線モードで Pico と Switch が未接続の状態を確認してください。")
            self._post_result("capture_cancel", (generation, revision))
            return False
        sent_at = time.monotonic()
        if not send_config_frame(transport, T_CAPTURE_START, bytes([seconds])):
            log("送信に失敗しました。")
            self._post_result("capture_cancel", (generation, revision))
            return False
        if not self._config_result(transport, "取込", pre, log=log):
            self._post_result("capture_cancel", (generation, revision))
            return False
        self._post_result("capture_arm", (generation, revision, seconds, sent_at))
        return True

    if self._run(work, "取込開始中"):
        self._arm_capture_deadline(seconds)


def on_beacon(self: Any) -> None:
    if not self._admit():
        return
    snapshot = self._service.connection_snapshot()
    if len(snapshot.player_info) < 2 or not decode_player_save(
        snapshot.player_info[1]
    ):
        self._queue.put(("log", "保存した入力をまだ確認できていません。"))
        return
    self._send_config(T_BEACON_START, b"", "再生開始中", "BEACON")


def on_reconnect(self: Any) -> None:
    self._confirmed_method(
        "request_reconnect",
        (),
        "Switch再接続要求中",
        "Switch がコントローラを受け付ける状態で再接続を試します。続けますか？",
    )


def arm_capture_deadline(self: Any, seconds: int) -> None:
    """取込期限を張る。要求秒数＋余白の壁時計で 1 発だけ鳴らす。"""
    try:
        wanted = int(seconds)
    except (TypeError, ValueError):
        return
    if wanted < CAPTURE_MIN_S or wanted > CAPTURE_MAX_S:
        return
    self._cancel_capture_deadline()
    self._capture_saved_seen = False
    try:
        delay_ms = (wanted + CAPTURE_DEADLINE_MARGIN_S) * 1000
        self._capture_deadline_id = self.window.after(
            delay_ms, self._on_capture_deadline
        )
    except Exception:
        self._capture_deadline_id = None


def cancel_capture_deadline(self: Any) -> None:
    """取込期限の予約を消す。二重・予約なしでも落とさない。"""
    pending = getattr(self, "_capture_deadline_id", None)
    self._capture_deadline_id = None
    if pending is None:
        return
    try:
        cancel = getattr(self.window, "after_cancel", None)
        if callable(cancel):
            cancel(pending)
    except Exception:
        pass


def on_capture_deadline(self: Any) -> None:
    """取込期限時に PLAYER_INFO の保存証拠を報告し、期限だけ解除する。"""
    self._capture_deadline_id = None
    if getattr(self, "_closed", False):
        # 閉じ競合でも購読だけは外す（持ち込まない）。
        self._teardown_capture()
        return
    try:
        seen = bool(getattr(self, "_capture_saved_seen", False))
    except Exception:
        seen = False
    # 先に外して残りカスを捨て、完了文だけ残す。
    self._teardown_capture()
    try:
        if seen:
            self._queue.put(("log", SAVE_SUCCESS_TEXT))
        else:
            self._queue.put(("log", SAVE_TIMEOUT_TEXT))
    except Exception:
        pass


def drain_stale_capture_entries(self: Any) -> int:
    """取込の残りカスだけ捨てる。log/done は残す。二重安全。

    player_info/rumble/capture_arm は取込期限後の古い届けであり、
    次の取込へ持ち込まない。log/done は画面の履歴のため残す。
    捨てた件数を返す（T1 数えの qsize 証跡の補助）。
    """
    try:
        q = getattr(self, "_queue", None)
        if q is None:
            return 0
    except Exception:
        return 0
    stale = 0
    keep: list[Any] = []
    try:
        while True:
            item = q.get_nowait()
            try:
                kind, _ = item
            except (TypeError, ValueError):
                stale += 1
                continue
            if kind in ("player_info", "rumble", "capture_arm"):
                stale += 1
                continue
            keep.append(item)
    except queue.Empty:
        pass
    except Exception:
        pass
    for item in keep:
        try:
            q.put(item)
        except Exception:
            pass
    return stale


def teardown_capture(self: Any) -> None:
    self._cancel_capture_deadline()
    self._drain_stale_capture_entries()

