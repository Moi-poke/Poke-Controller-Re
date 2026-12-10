#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pad_types.py - XInput / SDL / Nintendo HID で共有するパッド状態型とボタン定義。

入力バックエンドごとに重複定義されていた PadState・BUTTON_NAMES・
BUTTON_BITS・pressed_names をここへ一本化する。xinput.py からも
後方互換のため再公開する。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# wButtons のビット（XINPUT.H と同じ値）。
BTN_DPAD_UP = 0x0001
BTN_DPAD_DOWN = 0x0002
BTN_DPAD_LEFT = 0x0004
BTN_DPAD_RIGHT = 0x0008
BTN_START = 0x0010
BTN_BACK = 0x0020
BTN_LEFT_THUMB = 0x0040
BTN_RIGHT_THUMB = 0x0080
BTN_LEFT_SHOULDER = 0x0100
BTN_RIGHT_SHOULDER = 0x0200
BTN_A = 0x1000
BTN_B = 0x2000
BTN_X = 0x4000
BTN_Y = 0x8000

# XInput 側の既定の遊び（XINPUT.H と同じ値）。
DEADZONE_LEFT = 7849
DEADZONE_RIGHT = 8689
DEADZONE_TRIGGER = 30

# 触れるパッドの数（XUSER_MAX_COUNT = 4）。
MAX_PADS = 4


@dataclass
class PadState:
    """1 回の読み取り結果。connected が False なら他は無意味。"""

    connected: bool = False
    buttons: int = 0
    left_trigger: int = 0
    right_trigger: int = 0
    thumb_lx: int = 0
    thumb_ly: int = 0
    thumb_rx: int = 0
    thumb_ry: int = 0
    packet: int = 0
    pressed: frozenset[str] = field(default_factory=frozenset)
    # 読み取り直後の生軸値（SDL の -1.0〜1.0 等）。切り分け表示用。
    # 送信・割当には使わない。
    raw_axes: tuple[float, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """検証・表示用の辞書。pressed は並び替えて安定させる。"""
        return {
            "connected": self.connected,
            "buttons": self.buttons,
            "left_trigger": self.left_trigger,
            "right_trigger": self.right_trigger,
            "thumb_lx": self.thumb_lx,
            "thumb_ly": self.thumb_ly,
            "thumb_rx": self.thumb_rx,
            "thumb_ry": self.thumb_ry,
            "packet": self.packet,
            "pressed": sorted(self.pressed),
        }


# ビットから名前への対応。呼び出し側が Switch 側のボタンへ割り当てる
# ための材料であり、割当自体はここでは決めない。
BUTTON_NAMES: dict[int, str] = {
    BTN_DPAD_UP: "DPAD_UP",
    BTN_DPAD_DOWN: "DPAD_DOWN",
    BTN_DPAD_LEFT: "DPAD_LEFT",
    BTN_DPAD_RIGHT: "DPAD_RIGHT",
    BTN_START: "START",
    BTN_BACK: "BACK",
    BTN_LEFT_THUMB: "LEFT_THUMB",
    BTN_RIGHT_THUMB: "RIGHT_THUMB",
    BTN_LEFT_SHOULDER: "LEFT_SHOULDER",
    BTN_RIGHT_SHOULDER: "RIGHT_SHOULDER",
    BTN_A: "A",
    BTN_B: "B",
    BTN_X: "X",
    BTN_Y: "Y",
}

# 名前からビットへの逆引き対応（SDL / HID で buttons ビット列を組み立てる用）。
BUTTON_BITS: dict[str, int] = {name: bit for bit, name in BUTTON_NAMES.items()}


def pressed_names(buttons: int) -> frozenset[str]:
    """ビット列から押下中の名前集合を作る（読むだけの純関数）。"""
    return frozenset(name for bit, name in BUTTON_NAMES.items() if int(buttons) & bit)
