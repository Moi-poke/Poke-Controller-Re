"""BCON 接続状態・要約・プレイヤー LED・IMU レンジセクション。"""

from __future__ import annotations

import time
import tkinter as tk
import tkinter.ttk as ttk
from typing import Any

from pokecon.domain.bcon_status import (
    STATUS_FLAG_WIRED,
    decode_player_flags,
    decode_player_imu_range,
    decode_player_lamp,
    decode_player_save,
)
from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.domain.transport.bcon import decode_rumble
from pokecon.ui.bcon.helpers import (
    PLAYER_LAMP_OFF_COLOR,
    PLAYER_LAMP_ON_COLOR,
)
from pokecon.ui.widgets.collapsible import SectionFrame
from pokecon.ui.widgets.spacing import GAP_GROUP, GAP_ITEM, PAD_BUTTON, px


def build_main_group(self: Any, col_ops: Any) -> None:
    """主要操作（状態更新・再接続・復旧ボタン）の枠を作る。"""
    grp_main = SectionFrame(col_ops, "")
    self._grp_main = grp_main
    grp_main.pack(fill=tk.X, pady=(0, px(self.window, GAP_GROUP)))
    main_body = grp_main.body
    main_body.columnconfigure(0, weight=1, uniform="btn")
    main_body.columnconfigure(1, weight=1, uniform="btn")
    self._btn_status = ttk.Button(
        main_body,
        text="状態を更新",
        command=self._on_status,
    )
    self._btn_status.grid(
        row=0,
        column=0,
        sticky=tk.EW,
        padx=px(self.window, PAD_BUTTON),
        pady=px(self.window, GAP_ITEM),
    )
    self._btn_reconnect = ttk.Button(
        main_body,
        text="Switchへ再接続",
        command=self._on_reconnect,
    )
    self._btn_reconnect.grid(
        row=0,
        column=1,
        sticky=tk.EW,
        padx=px(self.window, PAD_BUTTON),
        pady=px(self.window, GAP_ITEM),
    )
    # 理由と復旧操作は同じ 1 行。理由が空でもボタン高さを確保し、
    # 失敗時に下の折りたたみが動かないようにする。
    self._reason_row = ttk.Frame(main_body)
    self._recovery_row = self._reason_row
    self._reason_row.grid(
        row=1,
        column=0,
        columnspan=2,
        sticky=tk.EW,
        pady=(px(self.window, GAP_ITEM), 0),
    )
    self._reason_row.columnconfigure(0, weight=1)
    self._reason_text = tk.StringVar(value="")
    self._reason_label = ttk.Label(
        self._reason_row, textvariable=self._reason_text, justify=tk.LEFT
    )
    self._reason_label.grid(row=0, column=0, sticky=tk.W)
    self._reason_actions = ttk.Frame(self._reason_row)
    self._reason_actions.grid(row=0, column=1, sticky=tk.E)
    self._reason_actions.columnconfigure(0, weight=1, uniform="btn")
    self._reason_actions.columnconfigure(1, weight=1, uniform="btn")
    self._btn_retry_quick = ttk.Button(
        self._reason_actions,
        text="HELLO をやり直す",
        command=self._on_connect,
    )
    self._btn_retry_quick.grid(
        row=0, column=0, sticky=tk.EW, padx=px(self.window, PAD_BUTTON)
    )
    self._btn_hunt_quick = ttk.Button(
        self._reason_actions,
        text="速度を探す",
        command=self._on_hunt,
    )
    self._btn_hunt_quick.grid(
        row=0, column=1, sticky=tk.EW, padx=px(self.window, PAD_BUTTON)
    )
    self._btn_open_serial = ttk.Button(
        self._reason_actions,
        text="シリアルタブを開く",
        command=self._open_serial,
    )
    self._btn_open_serial.grid(
        row=0,
        column=0,
        columnspan=2,
        sticky=tk.EW,
        padx=px(self.window, PAD_BUTTON),
    )
    for btn in (self._btn_retry_quick, self._btn_hunt_quick):
        btn.grid_remove()
    self._btn_open_serial.grid_remove()
    main_body.rowconfigure(1, minsize=px(self.window, 30))
    self._result = ttk.Label(col_ops, text="", wraplength=250, justify=tk.LEFT)
    self._result.pack(fill=tk.X, pady=(0, 4))


def build_state_group(self: Any, col_info: Any) -> None:
    """コントローラ状態（方式・プレイヤーLED・ジャイロ・振動）の枠を作る。"""
    grp_state = SectionFrame(col_info, "コントローラ状態")
    self._grp_state = grp_state
    grp_state.pack(fill=tk.X, pady=(0, 0))
    state_body = grp_state.body
    state_body.columnconfigure(1, weight=1)
    ttk.Label(state_body, text="接続方式").grid(
        row=0, column=0, sticky=tk.W, padx=2, pady=2
    )
    self._mode_label = ttk.Label(state_body, text="—", justify=tk.LEFT)
    self._mode_label.grid(row=0, column=1, sticky=tk.W, padx=2, pady=2)
    ttk.Label(state_body, text="プレイヤーLED").grid(
        row=1,
        column=0,
        sticky=tk.W,
        padx=2,
        pady=2,
    )
    # PLAYER_INFO の LED は bit0=LED1..bit3=LED4。実機は縦 4 灯で
    # LED1 が最下段・LED4 が最上段。ここは左から LED1..LED4 の横並びで出す。
    self._lamp_canvas = tk.Canvas(
        state_body,
        width=120,
        height=30,
        highlightthickness=0,
    )
    self._lamp_canvas.grid(row=2, column=1, sticky=tk.W, padx=2, pady=2)
    self._lamp_items = []
    for index in range(4):
        left = 4 + index * 30
        self._lamp_items.append(
            self._lamp_canvas.create_rectangle(
                left,
                4,
                left + 22,
                26,
                fill="",
                outline="#4D4D4D",
            )
        )
    ttk.Label(state_body, text="ジャイロ").grid(
        row=3, column=0, sticky=tk.W, padx=2, pady=2
    )
    self._imu_label = ttk.Label(state_body, text="—")
    self._imu_label.grid(row=3, column=1, sticky=tk.W, padx=2, pady=2)
    ttk.Label(state_body, text="振動").grid(
        row=4, column=0, sticky=tk.W, padx=2, pady=2
    )
    self._vib_label = ttk.Label(state_body, text="—")
    self._vib_label.grid(row=4, column=1, sticky=tk.W, padx=2, pady=2)
    ttk.Label(state_body, text="コントローラー種別").grid(
        row=5, column=0, sticky=tk.W, padx=2, pady=2
    )
    self._controller_type_label = ttk.Label(state_body, text="—")
    self._controller_type_label.grid(row=5, column=1, sticky=tk.W, padx=2, pady=2)


def render_summary(self: Any) -> None:
    snapshot = self._snapshot
    opened = bool(snapshot.opened)
    mode = "—"
    if opened:
        mode = "未確認"
        if snapshot.status is not None:
            mode = "有線" if int(snapshot.status[0]) & STATUS_FLAG_WIRED else "無線"
    self._apply_text(getattr(self, "_mode_label", None), mode)
    controller_type = "—"
    if opened and snapshot.phase == "ready":
        if snapshot.controller_role is not None:
            controller_type = {
                0: "Pro Con",
                1: "Joy-Con L",
                2: "Joy-Con R",
            }.get(snapshot.controller_role, "不明")
        elif snapshot.hello_ack is not None and snapshot.hello_ack[1:3] < (0, 16):
            controller_type = "未対応（FW 0.16 以降）"
        else:
            controller_type = "未確認"
    elif opened and snapshot.phase not in {"restarting", "bootloader", "failed"}:
        controller_type = "未確認"
    self._apply_text(getattr(self, "_controller_type_label", None), controller_type)
    imu = "—" if not opened else "未確認"
    if opened and snapshot.player_info:
        try:
            _lamp, flags = snapshot.player_info[0], snapshot.player_info[1]
            imu_ok, _vib = decode_player_flags(flags)
            imu = "あり" if imu_ok else "なし"
        except (TypeError, ValueError, IndexError):
            imu = "未確認"
    self._apply_text(getattr(self, "_imu_label", None), imu)
    if not opened:
        vibration = "—"
    elif snapshot.rumble:
        try:
            left, right = decode_rumble(snapshot.rumble)
            vibration = f"L={left} R={right}"
        except (TypeError, ValueError):
            vibration = "不明"
    else:
        vibration = "未受信"
    self._apply_text(getattr(self, "_vib_label", None), vibration)
    hello = "—" if not opened else "未確認"
    if opened and snapshot.hello_ack is not None:
        adopted, major, minor, result = snapshot.hello_ack
        hello = f"採用 {adopted} / FW {major}.{minor} / 結果 {result}"
    status = "—" if not opened else "未確認"
    if opened and snapshot.status_received_at is not None:
        age = max(0.0, time.monotonic() - snapshot.status_received_at)
        status = f"{age:.0f}秒前" + ("（更新停止）" if age > 3 else "")
    baud = (
        "—"
        if not opened
        else ("未確認" if snapshot.baud is None else f"{snapshot.baud}bps")
    )
    # 同じ文を入れ直すと ttk ラベル（wraplength 付き）が折り返しを
    # 計算し直し、そのたびに画面全体の描画が積まれる。変わったときだけ。
    self._apply_text(
        self._summary,
        f"ポート: {snapshot.port_name or '—'} / {baud}\n"
        f"HELLO: {hello}\nSTATUS: {status}",
    )
    self._apply_text(self._actual_baud, f"実際の速度: {baud}")


def update_reason(self: Any, snapshot: ConnectionSnapshot) -> None:
    """主要ボタンが押せない理由と、同じ行の復旧操作を更新する。"""
    busy = bool(snapshot.operation) or self._command_busy()
    if not snapshot.opened:
        reason = "未接続"
        show_serial = callable(getattr(self, "_show_serial", None))
        show_recovery = False
    elif self._command_busy():
        reason = "コマンド実行中"
        show_serial = False
        show_recovery = False
    elif snapshot.operation:
        reason = f"{snapshot.operation}中"
        show_serial = False
        show_recovery = False
    elif snapshot.phase == "failed":
        reason = "HELLO 未確認"
        show_serial = False
        show_recovery = True
    elif snapshot.phase != "ready":
        reason = "接続処理中"
        show_serial = False
        show_recovery = False
    else:
        reason = ""
        show_serial = False
        show_recovery = False
        busy = False
    reason_text = getattr(self, "_reason_text", None)
    if reason_text is not None:
        reason_text.set(reason)
    for name in ("_btn_retry_quick", "_btn_hunt_quick"):
        btn = getattr(self, name, None)
        if btn is None:
            continue
        if show_recovery:
            if hasattr(btn, "grid"):
                btn.grid()
            self._apply_state(btn, tk.NORMAL if not busy else tk.DISABLED)
        else:
            remover = getattr(btn, "grid_remove", None)
            if callable(remover):
                remover()
    open_btn = getattr(self, "_btn_open_serial", None)
    if open_btn is not None:
        if show_serial:
            if hasattr(open_btn, "grid"):
                open_btn.grid()
            self._apply_state(open_btn, tk.NORMAL)
        else:
            remover = getattr(open_btn, "grid_remove", None)
            if callable(remover):
                remover()
            self._apply_state(open_btn, tk.DISABLED)


def update_player_lamps(
    self: Any, lamp: Any, flags: Any = None, *, known: bool = True
) -> None:
    """PLAYER_INFO のランプと IMU/振動を画面へ反映する。

    引数は復号前の生値でよい（lamp・flags の 2 引数、または 2byte の
    payload 1 つ）。b"" や 1byte の短い payload・予約値は全消灯へ倒し、
    例外は投げない。mainloop の無いヘッドレス検査（__new__＋stub）
    からも同じ口で呼べる。作業スレッドから直接触らず、after() 還流の
    先で呼ぶこと。
    """
    if flags is None and isinstance(lamp, (bytes, bytearray, memoryview)):
        payload = bytes(lamp)
        if len(payload) >= 2:
            lamp, flags = payload[0], payload[1]
        else:
            lamp, flags = None, None
    try:
        lamps = decode_player_lamp(lamp) if known else None
    except (TypeError, ValueError):
        # 読めない値は「分からない」扱いにする。
        lamps = None
    items = getattr(self, "_lamp_items", None)
    canvas = getattr(self, "_lamp_canvas", None)
    # 同じ色を入れ直すと Canvas の再描画が積まれる。点灯が変わったときだけ。
    if items is not None and canvas is not None:
        if getattr(self, "_lamps_shown", None) != lamps:
            try:
                for item, is_on in zip(
                    items, lamps or (False, False, False, False)
                ):
                    if lamps is None:
                        canvas.itemconfigure(item, fill="", outline="#4D4D4D")
                    else:
                        color = (
                            PLAYER_LAMP_ON_COLOR if is_on else PLAYER_LAMP_OFF_COLOR
                        )
                        canvas.itemconfigure(item, fill=color)
                self._lamps_shown = lamps
            except Exception:
                # 閉じた後・stub など、描けない時は色だけ諦める。
                pass
    # 保存証拠は表示と別に覚える。BEACON では立てない。
    self._note_player_imu_range(flags)


def note_player_imu_range(self: Any, flags: Any) -> None:
    """Switch が要求した IMU レンジ(0x41)を変化時だけログへ 1 行出す。

    bit7 は「0x41 を実際に受信したか」。未受信のときの値は既定
    (±2000dps/±8G) なので、要求と取り違えないよう明示する。
    """
    try:
        value = int(flags) & 0xFF
        gyro, accel = decode_player_imu_range(value)
    except (TypeError, ValueError):
        return
    seen = bool(value & 0x80)
    # bit0=0x40(IMU 有効化)受信。0x41 未着でも、こちらが立っていれば
    # USB OUT のサブコマンド経路自体は生きていると判断できる。
    imu_on = bool(value & 0x01)
    shown = (gyro, accel, seen, imu_on)
    if shown == getattr(self, "_imu_range_shown", None):
        return
    self._imu_range_shown = shown
    if seen:
        note = ""
    elif imu_on:
        note = "（未指定のため既定値）"
    else:
        note = "（未接続）"
    try:
        self._append(f"ジャイロ感度: {gyro} / {accel}{note}")
    except Exception:
        pass


def note_player_save(self: Any, flags: Any) -> None:
    """PLAYER_INFO flags bit2 を見たら保存済みを覚える。例外は出さない。"""
    try:
        if self._capture_deadline_id is not None and decode_player_save(
            int(flags) & 0xFF
        ):
            self._capture_saved_seen = True
    except (TypeError, ValueError):
        pass

