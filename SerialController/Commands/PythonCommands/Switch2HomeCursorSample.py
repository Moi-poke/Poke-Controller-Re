#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Switch 2 ホーム画面のカーソル位置をリアルタイム確認するサンプルコマンド.

`self.switch2.is_home()` と `self.switch2.home_cursor()` の使い方を示す最小例。
ボタン入力は一切行わず、カーソル位置が変化したときだけログ出力し、
`SHOW_OVERLAY=True` のときはプレビュー画面に検出枠とラベルを重ね表示する。
"""

from __future__ import annotations

import time

from Commands.PythonCommandBase import ImageProcPythonCommand

_ROW_COLORS: dict[str, tuple[str, str]] = {
    "user": ("lime", "green"),
    "game": ("yellow", "orange"),
    "bottom": ("cyan", "blue"),
}
_ROW_LABELS: dict[str, str] = {
    "user": "上段ユーザー",
    "game": "中段ゲーム",
    "bottom": "下段バー",
}
_OVERLAY_TAG = "switch2_home_cursor"


class Switch2HomeCursorSample(ImageProcPythonCommand):
    """Switch 2 ホーム画面カーソル位置のリアルタイム確認（読み取り専用）."""

    NAME = "Switch2 ホームカーソル確認サンプル"
    TAGS = ["Sample", "Switch2"]

    # 監視時間（秒）。0 以下なら「停止」ボタンを押すまで続ける。
    DURATION_S: float = 0.0
    # 監視間隔（秒）。
    POLL_INTERVAL_S: float = 0.05
    # プレビュー画面上に検出枠とラベルを重ね表示するか。
    SHOW_OVERLAY: bool = True

    def do(self) -> None:
        print("----------------------------------------")
        print(self.NAME)
        if self.DURATION_S > 0:
            print(f"監視時間: {self.DURATION_S:.1f} 秒（停止ボタンで途中終了可）")
        else:
            print("監視中…（停止ボタンを押すまで継続）")
        print("----------------------------------------")

        deadline = (
            time.perf_counter() + self.DURATION_S if self.DURATION_S > 0 else None
        )
        last_key: tuple[str, int, bool] | None = None
        overlay_ms = max(300, int(self.POLL_INTERVAL_S * 1000) + 250)

        try:
            while deadline is None or time.perf_counter() < deadline:
                self.checkIfAlive()
                frame = self.camera.readFrame()
                if frame is None:
                    self.wait(self.POLL_INTERVAL_S)
                    continue

                if not self.switch2.is_home(frame):
                    key = ("not_home", -1, False)
                    if key != last_key:
                        print("状態: ホーム画面ではありません")
                        last_key = key
                        if self.SHOW_OVERLAY:
                            self.deleteRectangle(_OVERLAY_TAG)
                            self.deleteText(_OVERLAY_TAG)
                    self.wait(self.POLL_INTERVAL_S)
                    continue

                cur = self.switch2.home_cursor(frame, check_home=False)
                key = (cur.row, cur.index, cur.scrolled)
                if key != last_key:
                    if cur.found:
                        row_jp = _ROW_LABELS.get(cur.row, cur.row)
                        extra = " (スクロール位置)" if cur.scrolled else ""
                        cx_txt = (
                            f" cx={cur.center_x:.3f}"
                            if cur.center_x is not None
                            else ""
                        )
                        print(
                            f"カーソル: {row_jp}[{cur.index}] {cur.name}{extra} "
                            f"(score={cur.score:.0f}, conf={cur.confidence:.2f}{cx_txt})"
                        )
                    else:
                        print("状態: ホーム画面（カーソル遷移中または未検出）")
                    last_key = key

                if self.SHOW_OVERLAY:
                    if cur.found and cur.bbox is not None:
                        x1, y1, x2, y2 = cur.bbox
                        colors = _ROW_COLORS.get(cur.row, ("cyan", "blue"))
                        self.displayRectangle(
                            (x1, y1),
                            x2 - x1,
                            y2 - y1,
                            tag=_OVERLAY_TAG,
                            ms=overlay_ms,
                            color=colors,
                        )
                        label = f"{cur.row}[{cur.index}] {cur.name}"
                        if cur.scrolled:
                            label += " (scrolled)"
                        self.displayText(
                            (x1, max(12, y1 - 24)),
                            label,
                            tag=_OVERLAY_TAG,
                            ms=overlay_ms,
                            fontsize=16,
                            color=colors[0],
                        )
                    else:
                        self.deleteRectangle(_OVERLAY_TAG)
                        self.deleteText(_OVERLAY_TAG)

                self.wait(self.POLL_INTERVAL_S)
        finally:
            if self.SHOW_OVERLAY:
                self.deleteRectangle(_OVERLAY_TAG)
                self.deleteText(_OVERLAY_TAG)
            print("監視を終了しました。")
