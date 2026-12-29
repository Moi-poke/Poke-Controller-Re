#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Switch 2 向け多機能・最速日付変更コマンド（OBS 仮想カメラ映像確認・OCR カレンダー対応）.

Switch 2 (OS 23.0.0) + Switch-bcon v0.19 有線 USB ProCon（COM3 1 Mbps）での
実測チューニング済みタイミングを継承し、以下に対応した v4:
  - S4 の `Button.A` 抜けによる 5.2 s → 5.6 s ばらつきを解消
    （`RIGHT_SETTLE_WAIT_S=0.080`、S4 初回タイムアウト `0.320`）。
  - `self.switch2`（内蔵数字テンプレート＋OCR フォールバック）による画面判定・日時読み取りと、
    Switch 2 の列クランプ（例: 1/31 → 月+1 で 2/28 へクランプ）を再現した
    厳密な日付計算（月末 31→1、うるう年 2/28→2/29→3/1、年末 12/31→1/1）。
  - 連続変更（例: `REPEAT_COUNT=365`）および `日付と時刻` メニュー滞在ループ
    （`RETURN_TO_HOME=False` で 2 回目以降のホーム往復を省略）。
  - 任意の日付・時刻への直接ジャンプ（`MODE="target_date"` / `set_target_date`）。
  - 「インターネットで時間をあわせる」の自動検知・切替・自動同期オフ
    （`MODE="auto_sync_on"` / `"auto_sync_off"` / `"resync_off"`）。

画面遷移経路:
  ホーム画面 → 設定 → 本体 → 日付と時刻 → 現在の日付と時刻
  → 日付変更＆確定 → ホーム画面
"""

from __future__ import annotations

import calendar
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from Commands.Keys import Button, Direction, Hat
from Commands.PythonCommandBase import ImageProcPythonCommand

SWITCH_MIN_YEAR = 2000
SWITCH_MAX_YEAR = 2060


def _shortest_cyclic_delta(cur: int, target: int, period: int) -> int:
    """周期 `period` の 1..period（または 0..period-1）で最短の符号付き差分を返す.

    半周同距離のときは正方向（+）を優先する。
    """
    fwd = (target - cur) % period
    bwd = (cur - target) % period
    return fwd if fwd <= bwd else -bwd


def plan_date_edit_deltas(
    cur_dt: datetime,
    target_dt: datetime,
    *,
    change_time: bool = False,
) -> tuple[int, int, int, int, int]:
    """Switch 2 編集画面の左→右クランプ挙動を踏まえて各列の操作量を算出する.

    戻り値: `(dy, dm, dd, dH, dM)`
    年変更・月変更の直後に Switch 2 が日付を月末へクランプすることを再現した上で、
    目標日への最短ラップ回数を計算する。
    """
    target_y = max(SWITCH_MIN_YEAR, min(SWITCH_MAX_YEAR, target_dt.year))
    dy = target_y - cur_dt.year
    # 年変更直後の日クランプ（例: 2028/02/29 → 2027/02/28）
    d1 = min(cur_dt.day, calendar.monthrange(target_y, cur_dt.month)[1])
    dm = _shortest_cyclic_delta(cur_dt.month, target_dt.month, 12)
    # 月変更直後の日クランプ（例: 2026/01/31 → 月+1 で 2026/02/28）
    max_d = calendar.monthrange(target_y, target_dt.month)[1]
    d2 = min(d1, max_d)
    dd = _shortest_cyclic_delta(d2, target_dt.day, max_d)
    if change_time:
        dH = _shortest_cyclic_delta(cur_dt.hour, target_dt.hour, 24)
        dM = _shortest_cyclic_delta(cur_dt.minute, target_dt.minute, 60)
    else:
        dH = 0
        dM = 0
    return (dy, dm, dd, dH, dM)


def build_edit_plan_from_deltas(
    dy: int,
    dm: int,
    dd: int,
    dH: int = 0,
    dM: int = 0,
    *,
    step_s: float = 0.044,
    vert_repeat_s: float = 0.100,
) -> tuple[list[Any], list[float]]:
    """`(dy, dm, dd, dH, dM)` を L/R 厳密交互の入力列と各ステップ保持時間に展開する.

    Switch 2 のスピナーは同一列で連続して上下入力する場合に短間隔入力を落とすため、
    各列の先頭 `abs(delta) - 1` 回の上下入力だけ `vert_repeat_s` を割り当て、
    列の最後の上下入力（次は RIGHT）と全 RIGHT 入力は `step_s` のまま高速に送る。
    """
    table: dict[tuple[str, str], Any] = {
        ("L", "UP"): Direction.UP,
        ("R", "UP"): Direction.R_UP,
        ("L", "DOWN"): Direction.DOWN,
        ("R", "DOWN"): Direction.R_DOWN,
        ("L", "RIGHT"): Direction.RIGHT,
        ("R", "RIGHT"): Direction.R_RIGHT,
    }
    seq: list[Any] = []
    durs: list[float] = []
    last_stick: str | None = None

    def emit(direction_name: str, dur_s: float) -> None:
        nonlocal last_stick
        stick = "R" if last_stick == "L" else "L"
        last_stick = stick
        seq.append(table[(stick, direction_name)])
        durs.append(dur_s)

    for delta in (dy, dm, dd, dH, dM):
        n = abs(delta)
        if n > 0:
            vdir = "UP" if delta > 0 else "DOWN"
            for i in range(n):
                dur_s = vert_repeat_s if i < n - 1 else step_s
                emit(vdir, dur_s)
        emit("RIGHT", step_s)
    return seq, durs


def build_edit_seq_from_deltas(
    dy: int,
    dm: int,
    dd: int,
    dH: int = 0,
    dM: int = 0,
) -> list[Any]:
    """`(dy, dm, dd, dH, dM)` を L/R スティック厳密交互の入力列へ変換する."""
    return build_edit_plan_from_deltas(dy, dm, dd, dH, dM)[0]


class FastDateChangeSwitch2(ImageProcPythonCommand):
    """Switch 2 向け多機能・最速日付変更（OCR カレンダー・自動取得切替・自動復帰）."""

    NAME = "最速日付変更 Switch2（OBS映像確認・自動復帰）"

    # 利用者調整用パラメータ
    # MODE: "step" | "sequence" | "target_date" | "auto_sync_on" | "auto_sync_off" | "resync_off"
    MODE: str = "step"
    DELTA_DAYS: int = 1
    DELTA_SEQUENCE: tuple[int, ...] = (1, -1)
    REPEAT_COUNT: int = 1
    # False かつ REPEAT_COUNT > 1 の場合、2 回目以降は「日付と時刻」画面に滞在して高速連続変更する
    RETURN_TO_HOME: bool = True
    TARGET_DATE: tuple[int, int, int] = (2027, 1, 1)
    TARGET_TIME: tuple[int, int] | None = None
    MAX_RETRIES: int = 3

    # v4 最適化タイミング（S4 の A 抜けスパイク解消のため RIGHT_SETTLE_WAIT_S を +20 ms）
    # 有線 USB ProCon（8 ms ポーリング / 60 Hz UI）の無欠損下限 24 ms を上回るよう設定
    S1_STEP_S: float = 0.042
    RIGHT_STEP_S: float = 0.120
    RIGHT_SETTLE_WAIT_S: float = 0.080
    DT_STEP_S: float = 0.044
    DT_SETTLE_WAIT_S: float = 0.055
    EDIT_STEP_S: float = 0.044
    EDIT_VERT_REPEAT_S: float = 0.120
    EDIT_SETTLE_WAIT_S: float = 0.055
    CONFIRM_HOME_WAIT_S: float = 0.020
    # 確定 A 後に画面消失を待たず即 HOME を押す固定待ち（実機スイープで 0.000〜0.120 s 全 OK + 20 ms マージン）
    CONFIRM_HOME_DIRECT_WAIT_S: float = 0.020
    A_DUR_S: float = 0.040
    HOME_DUR_S: float = 0.052
    LEFT_HOLD_MAX_S: float = 2.800
    LEFT_HOLD_MIN_S: float = 1.000
    SETTINGS_FADE_TIMEOUT_S: float = 0.700
    SETTINGS_DETECT_TIMEOUT_S: float = 1.600
    LEFT_SETTLE_WAIT_S: float = 0.000
    RIGHT_WAIT_AFTER_S: float = 0.090
    RIGHT_FOCUS_CHECK_S: float = 0.240
    S4_FIRST_TIMEOUT_S: float = 0.320
    S5_PREINPUT_DOWN: bool = True
    AUTO_SYNC_TOGGLE_WAIT_S: float = 0.600
    RESYNC_SETTLE_WAIT_S: float = 0.800
    POLL_INTERVAL_S: float = 0.008

    def __init__(self, cam: Any, gui: Any = None) -> None:
        super().__init__(cam, gui)
        self._tracked_dt: datetime | None = None

    def do(self) -> None:
        print("----------------------------------------")
        print(self.NAME)
        print(
            f"設定: MODE={self.MODE}, DELTA_DAYS={self.DELTA_DAYS:+d}, "
            f"REPEAT_COUNT={self.REPEAT_COUNT}, RETURN_TO_HOME={self.RETURN_TO_HOME}, "
            f"TARGET_DATE={self.TARGET_DATE}, TARGET_TIME={self.TARGET_TIME}, "
            f"MAX_RETRIES={self.MAX_RETRIES}"
        )
        print("----------------------------------------")

        t0 = time.perf_counter()
        if self.MODE == "step":
            ok_count = self.advance_days_repeated(
                delta_days=self.DELTA_DAYS,
                repeat_count=self.REPEAT_COUNT,
                return_to_home_each=self.RETURN_TO_HOME,
            )
            elapsed = time.perf_counter() - t0
            print(f"完了: {ok_count}/{self.REPEAT_COUNT} 回成功 (合計 {elapsed:.3f} s)")
        elif self.MODE == "sequence":
            ok_count = self.run_delta_sequence(
                self.DELTA_SEQUENCE,
                return_to_home=self.RETURN_TO_HOME,
            )
            elapsed = time.perf_counter() - t0
            print(
                f"完了: {ok_count}/{len(self.DELTA_SEQUENCE)} 回成功 (合計 {elapsed:.3f} s)"
            )
        elif self.MODE == "target_date":
            y, mo, d = self.TARGET_DATE
            hh = self.TARGET_TIME[0] if self.TARGET_TIME is not None else None
            mm = self.TARGET_TIME[1] if self.TARGET_TIME is not None else None
            ok = self.set_target_date(
                y, mo, d, hh, mm, return_to_home=self.RETURN_TO_HOME
            )
            print(
                f"目標日時設定 {'成功' if ok else '失敗'} ({time.perf_counter() - t0:.3f} s)"
            )
        elif self.MODE == "auto_sync_on":
            ok = self.set_auto_sync(True, return_to_home=self.RETURN_TO_HOME)
            print(
                f"自動取得 ON {'成功' if ok else '失敗'} ({time.perf_counter() - t0:.3f} s)"
            )
        elif self.MODE == "auto_sync_off":
            ok = self.set_auto_sync(False, return_to_home=self.RETURN_TO_HOME)
            print(
                f"自動取得 OFF {'成功' if ok else '失敗'} ({time.perf_counter() - t0:.3f} s)"
            )
        elif self.MODE == "resync_off":
            ok = self.resync_and_turn_off(return_to_home=self.RETURN_TO_HOME)
            print(
                f"再同期＋自動取得 OFF {'成功' if ok else '失敗'} "
                f"({time.perf_counter() - t0:.3f} s)"
            )
        else:
            print(f"エラー: 未対応の MODE です: {self.MODE!r}")

    def _read_frame(self) -> np.ndarray | None:
        return self.camera.readFrame()

    def _read_current_dt(self, frame: np.ndarray | None) -> datetime | None:
        """フレームから self.switch2 経由で日時を取得し、失敗時はソフトウェア追跡値を返す."""
        if frame is not None:
            dt = self.switch2.read_dt_menu_datetime(frame)
            if dt is not None:
                self._tracked_dt = dt
                return dt
        return self._tracked_dt

    def _wait_until(
        self,
        pred: Callable[[np.ndarray], bool],
        timeout_s: float,
    ) -> tuple[bool, np.ndarray | None]:
        """pred(frame) が True になるまで停止要求を確認しつつポーリングする."""
        deadline = time.perf_counter() + timeout_s
        last_frame: np.ndarray | None = None
        while time.perf_counter() < deadline:
            self.checkIfAlive()
            frame = self._read_frame()
            if frame is not None:
                last_frame = frame
                if pred(frame):
                    return True, frame
            self.wait(self.POLL_INTERVAL_S)
        return False, last_frame

    def _hold_until(
        self,
        btn: Any,
        pred: Callable[[np.ndarray], bool],
        timeout_s: float,
        *,
        min_hold_s: float = 0.0,
        stable_frames: int = 1,
    ) -> bool:
        """pred(frame) が連続 stable_frames 回 True になるまで長押しして解放する."""
        start = time.perf_counter()
        deadline = start + timeout_s
        hits = 0
        self.hold(btn, wait=0.0)
        try:
            while time.perf_counter() < deadline:
                self.checkIfAlive()
                elapsed = time.perf_counter() - start
                if elapsed >= min_hold_s:
                    frame = self._read_frame()
                    if frame is not None and pred(frame):
                        hits += 1
                        if hits >= stable_frames:
                            return True
                    else:
                        hits = 0
                self.wait(self.POLL_INTERVAL_S)
            return False
        finally:
            self.holdEnd(btn)

    def _send_seq(self, steps: list[Any], step_s: float | Sequence[float]) -> None:
        """中立フレームを挟まず、前ステップ解放と次ステップ押下を 1 フレームで同時送信する."""
        if not steps:
            return
        durs: list[float] = (
            list(step_s)
            if isinstance(step_s, Sequence)
            else [float(step_s)] * len(steps)
        )
        keys = self.keys
        if keys is None or not callable(getattr(keys, "_posture_ready", None)):
            for step, dur_s in zip(steps, durs, strict=True):
                self.press(step, duration=dur_s, wait=0.0)
            return
        if not keys._posture_ready():
            for step, dur_s in zip(steps, durs, strict=True):
                self.press(step, duration=dur_s, wait=0.0)
            return

        source = getattr(keys, "source", "script")
        prev_step: Any = None
        try:
            for step, dur_s in zip(steps, durs, strict=True):
                self._gate()
                if prev_step is not None:
                    tilts = (
                        prev_step.getTilting() if type(prev_step) is Direction else []
                    )
                    hold_hat = next(
                        (b for b in keys.holdButton if type(b) is Hat), None
                    )
                    keys._releaseFromSender(
                        [prev_step],
                        tilts,
                        type(prev_step) is Hat,
                        hold_hat,
                    )
                keys._applyToSender([step])
                keys.ser.sendPosture(source=source)
                prev_step = step
                self.wait(dur_s)
                self.checkIfAlive()
        finally:
            if prev_step is not None and self.keys is not None:
                self.keys.inputEnd([prev_step])

    def _recover_to_home(self) -> bool:
        """任意の画面からホーム画面へ安全復帰する."""
        for i in range(6):
            frame = self._read_frame()
            if frame is not None and self.switch2.is_home(frame):
                self.wait(0.15)
                return True
            btn = Button.HOME if (i % 2 == 0) else Button.B
            self.press(btn, duration=0.050, wait=0.0)
            ok, _ = self._wait_until(self.switch2.is_home, 1.40)
            if ok:
                self.wait(0.15)
                return True
        return False

    def _open_settings_from_home(self) -> tuple[bool, bool, np.ndarray | None]:
        """ホーム画面のカーソル位置を判定し「設定」を開く操作まで行う."""
        frame = self._read_frame()
        if frame is not None and self.switch2.is_settings(frame):
            return True, True, frame
        if frame is None or not self.switch2.is_home(frame):
            if not self._recover_to_home():
                return False, False, None
            frame = self._read_frame()
            if frame is None:
                return False, False, None

        cur = self.switch2.home_cursor(frame, check_home=False)
        # 遷移アニメーション中などで未検出なら短時間だけ安定待ちして再取得する
        if not cur.found:
            ok_c, fr_c = self._wait_until(
                lambda fr: self.switch2.home_cursor(fr, check_home=False).found,
                0.25,
            )
            if ok_c and fr_c is not None:
                cur = self.switch2.home_cursor(fr_c, check_home=False)

        # 上段ユーザー行にいる場合はまず中段へ降りる
        if cur.row == "user":
            self.press(Direction.DOWN, duration=0.045, wait=0.0)
            ok_g, fr_g = self._wait_until(
                lambda fr: self.switch2.home_cursor(fr, check_home=False).row
                in ("game", "bottom"),
                0.35,
            )
            if ok_g and fr_g is not None:
                cur = self.switch2.home_cursor(fr_g, check_home=False)

        # 中段ゲーム行・もっとみる・スクロール位置からは下段ピルバーへ降りて
        # 実際の着地アイコン番号を確認してから最短経路で「設定(8)」へ移動する。
        # ただし game[0] からの DOWN は常に bottom[0] へ着地することを実機確認済みなので
        # 着地待ちを省略して即時移動する（約 -95 ms）。
        if cur.row == "game" and cur.index == 0 and not cur.scrolled:
            self._send_seq([Direction.DOWN, Hat.LEFT, Direction.LEFT], self.S1_STEP_S)
            self.wait(0.025)
        else:
            if cur.row != "bottom":
                self.press(Direction.DOWN, duration=0.045, wait=0.0)
                ok_b, fr_b = self._wait_until(
                    lambda fr: self.switch2.home_cursor(fr, check_home=False).row
                    == "bottom",
                    0.40,
                )
                if ok_b and fr_b is not None:
                    cur = self.switch2.home_cursor(fr_b, check_home=False)

            if cur.row == "bottom":
                diff = (8 - cur.index) % 10
                if diff <= 5:
                    seq: list[Any] = [
                        Direction.RIGHT if i % 2 == 0 else Hat.RIGHT
                        for i in range(diff)
                    ]
                else:
                    seq = [
                        Direction.LEFT if i % 2 == 0 else Hat.LEFT
                        for i in range(10 - diff)
                    ]
                if seq:
                    self._send_seq(seq, self.S1_STEP_S)
                    self.wait(0.030)
            else:
                # 万一 bottom 検出が間に合わなかった場合のみのフォールバック
                self._send_seq([Hat.LEFT, Direction.LEFT], self.S1_STEP_S)
                self.wait(0.025)

        self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
        ok, fr_fade = self._wait_until(
            lambda x: not self.switch2.is_home(x), self.SETTINGS_FADE_TIMEOUT_S
        )
        return ok, False, fr_fade

    def _hold_down_to_left_sys(self) -> tuple[bool, str]:
        """L スティック下を先行保持したまま設定画面の表示確認と「本体」停止を行う."""
        start = time.perf_counter()
        deadline = start + self.LEFT_HOLD_MAX_S
        saw_settings = False
        box_lit_streak = 0
        self.hold(Direction.DOWN, wait=0.0)
        try:
            while time.perf_counter() < deadline:
                self.checkIfAlive()
                elapsed = time.perf_counter() - start
                frame = self._read_frame()
                if frame is not None:
                    if not saw_settings and self.switch2.is_settings(frame):
                        saw_settings = True
                        if self.switch2.is_settings_left_sys(frame):
                            return True, ""
                    if saw_settings and elapsed >= self.LEFT_HOLD_MIN_S:
                        if self.switch2.is_settings_left_sys_focused(frame):
                            return True, ""
                        if (
                            elapsed >= 1.35
                            and self.switch2.is_settings_left_sys_box_lit(frame)
                        ):
                            box_lit_streak += 1
                            if box_lit_streak >= 3:
                                return True, ""
                        else:
                            box_lit_streak = 0
                if not saw_settings and elapsed >= self.SETTINGS_DETECT_TIMEOUT_S:
                    return False, "S1_settings"
                self.wait(self.POLL_INTERVAL_S)
            return False, "S2_left_sys" if saw_settings else "S1_settings"
        finally:
            self.holdEnd(Direction.DOWN)

    def _navigate_to_dt_menu(
        self, *, preinput_down_s5: bool = False
    ) -> tuple[bool, str]:
        """S1→S2→S3→S4 を実行し、「日付と時刻」メニューを開いた状態で返す."""
        ok, already_in_settings, frame1 = self._open_settings_from_home()
        if not ok:
            return False, "S1_settings"

        if already_in_settings:
            if frame1 is None or not self.switch2.is_settings_left_sys(frame1):
                ok = self._hold_until(
                    Direction.DOWN,
                    self.switch2.is_settings_left_sys_focused,
                    self.LEFT_HOLD_MAX_S,
                    min_hold_s=self.LEFT_HOLD_MIN_S,
                    stable_frames=2,
                )
                if not ok:
                    return False, "S2_left_sys"
                self.wait(self.LEFT_SETTLE_WAIT_S)
        else:
            ok, err_stage = self._hold_down_to_left_sys()
            if not ok:
                return False, err_stage
            self.wait(self.LEFT_SETTLE_WAIT_S)

        self.press(Hat.RIGHT, duration=self.A_DUR_S, wait=self.RIGHT_WAIT_AFTER_S)
        right_steps: list[Any] = [
            Direction.DOWN if i % 2 == 0 else Hat.BTM for i in range(7)
        ]
        self._send_seq(right_steps, self.RIGHT_STEP_S)
        self.wait(self.RIGHT_SETTLE_WAIT_S)

        self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
        if preinput_down_s5 and self.S5_PREINPUT_DOWN:
            # オーバーシュートがありえない「日付と時刻」3 行目向け先行連打。
            # 長押しは OS のキーリピート待ちが入って遅くなるため（実測 0.600 s）、
            # L スティック下と十字キー下を 42 ms で交互連打して最速到達させる。
            left_settings, fr_fade = self._wait_until(
                lambda fr: not self.switch2.is_settings(fr), self.S4_FIRST_TIMEOUT_S
            )
            if (
                not left_settings
                and fr_fade is not None
                and self.switch2.is_settings(fr_fade)
            ):
                self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
                left_settings, _ = self._wait_until(
                    lambda fr: not self.switch2.is_settings(fr), 0.65
                )
            if not left_settings:
                return False, "S4_dt_menu"
            ok = self._mash_down_until_dt_row3(timeout_s=0.55)
            if not ok:
                fr_now = self._read_frame()
                if fr_now is None or not self.switch2.is_dt_menu(fr_now):
                    return False, "S4_dt_menu"
            return True, ""

        ok, fr_s4 = self._wait_until(self.switch2.is_dt_menu, self.S4_FIRST_TIMEOUT_S)
        if not ok and fr_s4 is not None and self.switch2.is_settings(fr_s4):
            self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
            ok, _ = self._wait_until(self.switch2.is_dt_menu, 0.65)
        if not ok:
            return False, "S4_dt_menu"
        return True, ""

    def _mash_down_until_dt_row3(self, timeout_s: float = 0.55) -> bool:
        """L スティック下と十字キー下を中立なしで交互連打し、「現在の日付と時刻」到達で停止する."""
        keys = self.keys
        use_posture = (
            keys is not None
            and callable(getattr(keys, "_posture_ready", None))
            and keys._posture_ready()
        )
        deadline = time.perf_counter() + timeout_s
        steps = (Direction.DOWN, Hat.BTM)
        idx = 0
        prev_step: Any = None
        source = getattr(keys, "source", "script") if keys is not None else "script"
        try:
            while time.perf_counter() < deadline:
                self.checkIfAlive()
                fr = self._read_frame()
                if (
                    fr is not None
                    and self.switch2.is_dt_menu(fr)
                    and self.switch2.is_dt_menu_row3_focused(fr)
                ):
                    return True
                step = steps[idx % 2]
                idx += 1
                if use_posture:
                    self._gate()
                    if prev_step is not None:
                        tilts = (
                            prev_step.getTilting()
                            if type(prev_step) is Direction
                            else []
                        )
                        hold_hat = next(
                            (b for b in keys.holdButton if type(b) is Hat), None
                        )
                        keys._releaseFromSender(
                            [prev_step], tilts, type(prev_step) is Hat, hold_hat
                        )
                    keys._applyToSender([step])
                    keys.ser.sendPosture(source=source)
                    prev_step = step
                    self.wait(self.DT_STEP_S)
                else:
                    self.press(step, duration=self.DT_STEP_S, wait=0.0)
            return False
        finally:
            if prev_step is not None and self.keys is not None:
                self.keys.inputEnd([prev_step])

    def _ensure_auto_sync_state(self, enabled: bool) -> bool:
        """「日付と時刻」メニューの 1 行目フォーカス状態で自動取得トグルを目標状態へ揃える."""
        frame = self._read_frame()
        if frame is None or not self.switch2.is_dt_menu(frame):
            return False
        cur_on = self.switch2.is_auto_sync_on(frame)
        if cur_on == enabled:
            return True
        self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
        ok, _ = self._wait_until(
            lambda fr: self.switch2.is_dt_menu(fr)
            and self.switch2.is_auto_sync_on(fr) == enabled,
            self.AUTO_SYNC_TOGGLE_WAIT_S,
        )
        return ok

    def _open_date_edit_from_dt_menu(
        self, *, cursor_on_row3: bool = False
    ) -> tuple[bool, str]:
        """「日付と時刻」メニューから「現在の日付と時刻」編集画面を開く."""
        if not cursor_on_row3:
            self._send_seq([Direction.DOWN, Hat.BTM, Direction.DOWN], self.DT_STEP_S)
            self.wait(self.DT_SETTLE_WAIT_S)
        self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
        ok, fr_s5 = self._wait_until(self.switch2.is_date_edit, 0.45)
        if not ok and fr_s5 is not None and self.switch2.is_dt_menu(fr_s5):
            self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
            ok, _ = self._wait_until(self.switch2.is_date_edit, 0.65)
        if not ok:
            return False, "S5_edit"
        return True, ""

    def _apply_edit_and_confirm(
        self,
        deltas: tuple[int, int, int, int, int],
        *,
        wait_dt_menu: bool = True,
    ) -> tuple[bool, str]:
        """編集画面で指定差分を L/R 交互で入力して OK 確定する.

        `wait_dt_menu=False`（直後にホーム復帰する経路）では、`is_dt_menu` の
        完全表示を待たず `not is_date_edit`（確定受理）で即座に次工程へ進む。
        """
        edit_seq, edit_durs = build_edit_plan_from_deltas(
            *deltas,
            step_s=self.EDIT_STEP_S,
            vert_repeat_s=self.EDIT_VERT_REPEAT_S,
        )
        self._send_seq(edit_seq, edit_durs)
        self.wait(self.EDIT_SETTLE_WAIT_S)
        self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
        pred = (
            self.switch2.is_dt_menu
            if wait_dt_menu
            else (lambda fr: not self.switch2.is_date_edit(fr))
        )
        ok, fr_s6 = self._wait_until(pred, 0.50)
        if not ok and fr_s6 is not None and self.switch2.is_date_edit(fr_s6):
            self.press(Direction.RIGHT, duration=self.EDIT_STEP_S, wait=0.040)
            self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
            ok, _ = self._wait_until(pred, 0.70)
        if not ok:
            return False, "S6_confirm"
        return True, ""

    def _return_home_from_dt_menu(
        self, *, skip_confirm_wait: bool = False
    ) -> tuple[bool, str]:
        """時刻保存直後の最小待ち後にホーム画面へ戻る."""
        if not skip_confirm_wait:
            self.wait(self.CONFIRM_HOME_WAIT_S)
        self.press(Button.HOME, duration=self.HOME_DUR_S, wait=0.0)
        ok, _ = self._wait_until(self.switch2.is_home, 0.95)
        if not ok:
            self.press(Button.HOME, duration=self.HOME_DUR_S, wait=0.0)
            ok, _ = self._wait_until(self.switch2.is_home, 1.20)
        if not ok:
            return False, "S7_home"
        return True, ""

    def _execute_step_from_dt_menu(
        self,
        delta_days: int,
        *,
        cursor_on_row3: bool,
        return_to_home: bool,
    ) -> tuple[bool, str]:
        """既に「日付と時刻」メニューが開いている状態から 1 回分の日付変更を行う."""
        fr_menu = self._read_frame()
        if fr_menu is None or not self.switch2.is_dt_menu(fr_menu):
            return False, "S4_dt_menu"

        # 自動取得が ON のままでは「現在の日付と時刻」がグレーアウトして開けないため解除する
        if self.switch2.is_auto_sync_on(fr_menu):
            if cursor_on_row3 or self.switch2.is_dt_menu_row3_focused(fr_menu):
                self._send_seq([Direction.UP, Hat.TOP, Direction.UP], self.DT_STEP_S)
                self.wait(self.DT_SETTLE_WAIT_S)
                cursor_on_row3 = False
            if not self._ensure_auto_sync_state(False):
                return False, "S4_auto_sync_off"
            fr_menu = self._read_frame()
        elif (
            not cursor_on_row3
            and fr_menu is not None
            and self.switch2.is_dt_menu_row3_focused(fr_menu)
        ):
            cursor_on_row3 = True

        prev_tracked = self._tracked_dt
        cur_dt = self._read_current_dt(fr_menu)
        # 長時間ループ時の稀な誤読対策: 前回追跡値から 1 日を超えて飛んでいたら 1 フレーム再確認する
        if (
            prev_tracked is not None
            and cur_dt is not None
            and abs((cur_dt.date() - prev_tracked.date()).days) > 1
        ):
            self.wait(0.020)
            re_dt = self._read_current_dt(self._read_frame())
            if re_dt is not None:
                cur_dt = re_dt
        if cur_dt is not None:
            target_dt = cur_dt + timedelta(days=delta_days)
            deltas = plan_date_edit_deltas(cur_dt, target_dt, change_time=False)
            print(
                f"  日時変更: {cur_dt:%Y/%m/%d %H:%M} → {target_dt:%Y/%m/%d} "
                f"(dy={deltas[0]:+d}, dm={deltas[1]:+d}, dd={deltas[2]:+d})"
            )
        else:
            target_dt = None
            deltas = (0, 0, delta_days, 0, 0)
            print(f"  日時変更（OCR 未取得フォールバック）: dd={delta_days:+d}")

        ok, stage = self._open_date_edit_from_dt_menu(cursor_on_row3=cursor_on_row3)
        if not ok:
            return False, stage

        if return_to_home:
            # 確定 A 後の画面消失待ち（約 224 ms）を省略し、最小固定待ち後に即 HOME を押す
            edit_seq, edit_durs = build_edit_plan_from_deltas(
                *deltas,
                step_s=self.EDIT_STEP_S,
                vert_repeat_s=self.EDIT_VERT_REPEAT_S,
            )
            self._send_seq(edit_seq, edit_durs)
            self.wait(self.EDIT_SETTLE_WAIT_S)
            self.press(Button.A, duration=self.A_DUR_S, wait=0.0)
            if self.CONFIRM_HOME_DIRECT_WAIT_S > 0:
                self.wait(self.CONFIRM_HOME_DIRECT_WAIT_S)
            if target_dt is not None:
                self._tracked_dt = target_dt
            return self._return_home_from_dt_menu(skip_confirm_wait=True)

        ok, stage = self._apply_edit_and_confirm(deltas, wait_dt_menu=True)
        if not ok:
            return False, stage

        if target_dt is not None:
            self._tracked_dt = target_dt
        return True, ""

    def _run_once_inner(
        self,
        delta_days: int,
        *,
        return_to_home: bool = True,
        stay_in_dt_menu: bool = False,
    ) -> tuple[bool, str]:
        """1 回分の日付変更を試行し、(成功フラグ, 失敗ステージ名) を返す."""
        cursor_on_row3 = False
        if stay_in_dt_menu:
            fr_now = self._read_frame()
            if fr_now is not None and self.switch2.is_dt_menu(fr_now):
                cursor_on_row3 = self.switch2.is_dt_menu_row3_focused(fr_now)
            else:
                ok, stage = self._navigate_to_dt_menu(preinput_down_s5=True)
                if not ok:
                    return False, stage
        else:
            ok, stage = self._navigate_to_dt_menu(preinput_down_s5=True)
            if not ok:
                return False, stage

        return self._execute_step_from_dt_menu(
            delta_days,
            cursor_on_row3=cursor_on_row3,
            return_to_home=return_to_home,
        )

    @staticmethod
    def _build_edit_seq(delta_days: int) -> list[Any]:
        """後方互換用: 日付列のみの増減から L/R 交互の入力列を返す."""
        return build_edit_seq_from_deltas(0, 0, delta_days, 0, 0)

    def _format_frame_diag(self) -> str:
        """失敗時の映像解像度と各画面判定フラグを 1 行文字列で返す."""
        frame = self._read_frame()
        if frame is None:
            return "frame=None"
        return (
            f"shape={frame.shape[1]}x{frame.shape[0]} "
            f"home={self.switch2.is_home(frame)} set={self.switch2.is_settings(frame)} "
            f"sys_foc={self.switch2.is_settings_left_sys_focused(frame)} "
            f"dt={self.switch2.is_dt_menu(frame)} sync={self.switch2.is_auto_sync_on(frame)} "
            f"edit={self.switch2.is_date_edit(frame)}"
        )

    def change_date_once(
        self,
        delta_days: int = 1,
        *,
        return_to_home: bool = True,
        stay_in_dt_menu: bool = False,
    ) -> bool:
        """日付を delta_days 日変更する（自動取得が ON なら自動解除・失敗時は自動復帰）."""
        for attempt in range(1, self.MAX_RETRIES + 1):
            ok, fail_stage = self._run_once_inner(
                delta_days,
                return_to_home=return_to_home,
                stay_in_dt_menu=stay_in_dt_menu and (attempt == 1),
            )
            if ok:
                return True
            print(
                f"警告: 遷移失敗 ({fail_stage}) [{self._format_frame_diag()}]。"
                f"自動復帰して再試行します ({attempt}/{self.MAX_RETRIES})"
            )
            if fail_stage == "S7_home":
                return self._recover_to_home()
            if not self._recover_to_home():
                print("エラー: ホーム画面へ復帰できませんでした。")
                return False
        return False

    def advance_days_repeated(
        self,
        delta_days: int = 1,
        repeat_count: int = 1,
        *,
        return_to_home_each: bool = True,
    ) -> int:
        """日付を repeat_count 回連続変更し、成功回数を返す."""
        if repeat_count <= 0:
            return 0
        ok_count = 0
        stay_mode = (not return_to_home_each) and (repeat_count > 1)
        for i in range(repeat_count):
            t0 = time.perf_counter()
            is_last = i == repeat_count - 1
            ret_home = True if return_to_home_each else is_last
            stay = stay_mode and (i > 0)
            ok = self.change_date_once(
                delta_days=delta_days,
                return_to_home=ret_home,
                stay_in_dt_menu=stay,
            )
            elapsed = time.perf_counter() - t0
            print(
                f"[{i + 1}/{repeat_count}] {'成功' if ok else '失敗'} ({elapsed:.3f} s)"
            )
            if not ok:
                break
            ok_count += 1
        return ok_count

    def run_delta_sequence(
        self,
        deltas: Sequence[int],
        *,
        return_to_home: bool = True,
    ) -> int:
        """異なる日数の増減列（例: (+1, -1)）を「日付と時刻」画面に滞在したまま連続実行する."""
        seq = list(deltas)
        if not seq:
            return 0
        ok_count = 0
        for i, delta in enumerate(seq):
            t0 = time.perf_counter()
            is_last = i == len(seq) - 1
            ok = self.change_date_once(
                delta_days=int(delta),
                return_to_home=(return_to_home and is_last),
                stay_in_dt_menu=(i > 0),
            )
            elapsed = time.perf_counter() - t0
            print(
                f"[{i + 1}/{len(seq)}] ({int(delta):+d}日) "
                f"{'成功' if ok else '失敗'} ({elapsed:.3f} s)"
            )
            if not ok:
                break
            ok_count += 1
        return ok_count

    def set_target_date(
        self,
        year: int,
        month: int,
        day: int,
        hour: int | None = None,
        minute: int | None = None,
        *,
        return_to_home: bool = True,
    ) -> bool:
        """任意の日付（および任意の時刻）へ直接ジャンプする."""
        change_time = (hour is not None) or (minute is not None)
        for attempt in range(1, self.MAX_RETRIES + 1):
            ok, stage = self._navigate_to_dt_menu()
            if not ok:
                print(
                    f"警告: 遷移失敗 ({stage}) [{self._format_frame_diag()}] "
                    f"({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue

            if not self._ensure_auto_sync_state(False):
                print(
                    f"警告: 自動取得 OFF に失敗 [{self._format_frame_diag()}] "
                    f"({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue

            fr_menu = self._read_frame()
            cur_dt = self._read_current_dt(fr_menu)
            if cur_dt is None:
                print(
                    "警告: OCR で現在日時を取得できませんでした。"
                    f"自動復帰して再試行します ({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue

            tgt_y = max(SWITCH_MIN_YEAR, min(SWITCH_MAX_YEAR, year))
            tgt_max_d = calendar.monthrange(tgt_y, month)[1]
            tgt_d = min(day, tgt_max_d)
            tgt_h = cur_dt.hour if hour is None else max(0, min(23, hour))
            tgt_m = cur_dt.minute if minute is None else max(0, min(59, minute))
            target_dt = datetime(tgt_y, month, tgt_d, tgt_h, tgt_m)
            deltas = plan_date_edit_deltas(cur_dt, target_dt, change_time=change_time)
            print(
                f"  目標日時: {cur_dt:%Y/%m/%d %H:%M} → {target_dt:%Y/%m/%d %H:%M} "
                f"(dy={deltas[0]:+d}, dm={deltas[1]:+d}, dd={deltas[2]:+d}, "
                f"dH={deltas[3]:+d}, dM={deltas[4]:+d})"
            )

            ok, stage = self._open_date_edit_from_dt_menu(cursor_on_row3=False)
            if not ok:
                print(
                    f"警告: 遷移失敗 ({stage}) [{self._format_frame_diag()}] "
                    f"({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue

            ok, stage = self._apply_edit_and_confirm(deltas)
            if not ok:
                print(
                    f"警告: 遷移失敗 ({stage}) [{self._format_frame_diag()}] "
                    f"({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue

            # 確定直後に OCR で目標日時と一致するか確認し、ずれていれば 1 回だけ補正する
            self.wait(0.080)
            actual_dt = self._read_current_dt(self._read_frame())
            if actual_dt is not None:
                mismatch = actual_dt.date() != target_dt.date() or (
                    change_time
                    and (actual_dt.hour, actual_dt.minute)
                    != (target_dt.hour, target_dt.minute)
                )
                if mismatch:
                    fix_deltas = plan_date_edit_deltas(
                        actual_dt, target_dt, change_time=change_time
                    )
                    print(
                        f"  OCR 確認で差分検出: {actual_dt:%Y/%m/%d %H:%M} → "
                        f"{target_dt:%Y/%m/%d %H:%M} を補正 "
                        f"(dy={fix_deltas[0]:+d}, dm={fix_deltas[1]:+d}, "
                        f"dd={fix_deltas[2]:+d}, dH={fix_deltas[3]:+d}, "
                        f"dM={fix_deltas[4]:+d})"
                    )
                    ok, stage = self._open_date_edit_from_dt_menu(cursor_on_row3=True)
                    if not ok:
                        if not self._recover_to_home():
                            return False
                        continue
                    ok, stage = self._apply_edit_and_confirm(fix_deltas)
                    if not ok:
                        if not self._recover_to_home():
                            return False
                        continue
                    self.wait(0.080)
                    actual_dt = self._read_current_dt(self._read_frame())
                if actual_dt is not None:
                    print(f"  OCR 確認結果: {actual_dt:%Y/%m/%d %H:%M}")

            self._tracked_dt = actual_dt if actual_dt is not None else target_dt
            if return_to_home:
                ok, stage = self._return_home_from_dt_menu()
                if not ok:
                    print(f"警告: ホーム復帰失敗 ({stage})")
                    return self._recover_to_home()
            return True
        return False

    def set_auto_sync(self, enabled: bool, *, return_to_home: bool = True) -> bool:
        """「インターネットで時間をあわせる」を指定状態（ON/OFF）へ切り替える."""
        for attempt in range(1, self.MAX_RETRIES + 1):
            ok, stage = self._navigate_to_dt_menu()
            if not ok:
                print(
                    f"警告: 遷移失敗 ({stage}) [{self._format_frame_diag()}] "
                    f"({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue
            if not self._ensure_auto_sync_state(enabled):
                print(
                    f"警告: 自動取得 {'ON' if enabled else 'OFF'} 切替失敗 "
                    f"[{self._format_frame_diag()}] ({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue
            self.wait(0.150)
            fr_after = self._read_frame()
            dt = self._read_current_dt(fr_after)
            if dt is not None:
                print(f"  現在日時: {dt:%Y/%m/%d %H:%M}")
            if return_to_home:
                ok, _ = self._return_home_from_dt_menu()
                if not ok:
                    return self._recover_to_home()
            return True
        return False

    def resync_and_turn_off(self, *, return_to_home: bool = True) -> bool:
        """インターネット同期で現在時刻へ戻してから自動取得を OFF にする."""
        for attempt in range(1, self.MAX_RETRIES + 1):
            ok, stage = self._navigate_to_dt_menu()
            if not ok:
                print(
                    f"警告: 遷移失敗 ({stage}) [{self._format_frame_diag()}] "
                    f"({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue
            fr_now = self._read_frame()
            already_on = fr_now is not None and self.switch2.is_auto_sync_on(fr_now)
            if not already_on:
                if not self._ensure_auto_sync_state(True):
                    print(
                        f"警告: 自動取得 ON に失敗 [{self._format_frame_diag()}] "
                        f"({attempt}/{self.MAX_RETRIES})"
                    )
                    if not self._recover_to_home():
                        return False
                    continue
                self.wait(self.RESYNC_SETTLE_WAIT_S)
            else:
                self.wait(0.250)

            if not self._ensure_auto_sync_state(False):
                print(
                    f"警告: 自動取得 OFF に失敗 [{self._format_frame_diag()}] "
                    f"({attempt}/{self.MAX_RETRIES})"
                )
                if not self._recover_to_home():
                    return False
                continue

            self.wait(0.150)
            fr_after = self._read_frame()
            dt = self._read_current_dt(fr_after)
            if dt is not None:
                print(f"  同期後日時: {dt:%Y/%m/%d %H:%M}")
            if return_to_home:
                ok, _ = self._return_home_from_dt_menu()
                if not ok:
                    return self._recover_to_home()
            return True
        return False
