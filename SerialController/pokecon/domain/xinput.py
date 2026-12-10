#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xinput.py - XInput 対応コントローラの読み取り（Windows 専用・Tkなし）。

PC に接続したコントローラ（Xbox 系など、XInput に対応したもの）の
現在の押下状態を読み取る。読むだけであり、送信や設定の知識は持たない。
読み取った状態を Switch 側の姿勢へどう申告するかは呼び出し側が決める。

なぜ ctypes 直読みか:
  ・Windows 標準の xinput1_4.dll を直接叩くため、新しい依存は要らない
    （pyproject に足すものは無い）。
  ・読取に失敗したら False を返して黙って閉じた扱いにする。
    例外で落とすと、抜き差しのたびにアプリが止まる。

mac/Linux では常に「繋がっていない」ものとして扱う（XInput 自体が
Windows の API のため）。OS 判定で落とすだけであり、import 自体は
どの OS でもできる。

XInput のボタン定義（wButtons のビット）は XINPUT.H の値と同じ。
  DPAD_UP/DOWN/LEFT/RIGHT = 0x0001/0x0002/0x0004/0x0008
  START/BACK = 0x0010/0x0020
  LEFT_THUMB/RIGHT_THUMB（押し込み） = 0x0040/0x0080
  LEFT_SHOULDER/RIGHT_SHOULDER = 0x0100/0x0200
  A/B/X/Y = 0x1000/0x2000/0x4000/0x8000

スティックの生値は -32768〜32767（SHORT）。0〜255 の座標への換算は
呼び出し側の仕事であり、ここでは生値と押下集合だけを返す。
デッドゾーンは XInput 側の既定（左 7849・右 8689・トリガ 30）を
呼び出し側で使うために定数として出す。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Any

from pokecon.domain.pad_types import (
    BTN_A as BTN_A,
    BTN_B as BTN_B,
    BTN_BACK as BTN_BACK,
    BTN_DPAD_DOWN as BTN_DPAD_DOWN,
    BTN_DPAD_LEFT as BTN_DPAD_LEFT,
    BTN_DPAD_RIGHT as BTN_DPAD_RIGHT,
    BTN_DPAD_UP as BTN_DPAD_UP,
    BTN_LEFT_SHOULDER as BTN_LEFT_SHOULDER,
    BTN_LEFT_THUMB as BTN_LEFT_THUMB,
    BTN_RIGHT_SHOULDER as BTN_RIGHT_SHOULDER,
    BTN_RIGHT_THUMB as BTN_RIGHT_THUMB,
    BTN_START as BTN_START,
    BTN_X as BTN_X,
    BTN_Y as BTN_Y,
    BUTTON_BITS as BUTTON_BITS,
    BUTTON_NAMES as BUTTON_NAMES,
    DEADZONE_LEFT as DEADZONE_LEFT,
    DEADZONE_RIGHT as DEADZONE_RIGHT,
    DEADZONE_TRIGGER as DEADZONE_TRIGGER,
    MAX_PADS as MAX_PADS,
    PadState as PadState,
    pressed_names as pressed_names,
)

# 接続切れ（ERROR_DEVICE_NOT_CONNECTED = 1167）。
_NOT_CONNECTED = 1167


class _Gamepad(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", wintypes.SHORT),
        ("sThumbLY", wintypes.SHORT),
        ("sThumbRX", wintypes.SHORT),
        ("sThumbRY", wintypes.SHORT),
    ]


class _State(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", _Gamepad)]


def _load_library() -> Any | None:
    """使える XInput の DLL を1つ掴む。無ければ None。

    Windows 以外では探さない（XInput 自体が Windows の API のため）。
    複数ある場合は新しい順に試す（1_4 → 1_3 → 9_1_0）。
    """
    if os.name != "nt":
        return None
    for name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            return ctypes.WinDLL(name)
        except OSError:
            continue
    return None


class XInputReader:
    """XInput パッドの読み取り口。状態を持たず、何度でも読める。

    DLL の掴み直しは初回だけ行う。掴めなかったら以後も読まずに
    未接続を返す（毎回探すと抜き差しのたびに遅くなる）。
    """

    def __init__(self) -> None:
        self._lib: Any | None = None
        self._tried = False

    def _get_state_fn(self) -> Any | None:
        """XInputGetState 関数。掴めなければ None。"""
        if self._tried:
            lib = self._lib
        else:
            self._tried = True
            lib = _load_library()
            self._lib = lib
        if lib is None:
            return None
        fn = getattr(lib, "XInputGetState", None)
        if fn is None:
            return None
        try:
            fn.argtypes = [wintypes.DWORD, ctypes.POINTER(_State)]
            fn.restype = wintypes.DWORD
        except (AttributeError, TypeError):
            return None
        return fn

    @property
    def available(self) -> bool:
        """この環境で XInput が読めるか（DLL が掴めるか）。"""
        return self._get_state_fn() is not None

    def read(self, index: int = 0) -> PadState:
        """指定番号のパッドを読む。繋がっていなければ未接続を返す。

        範囲外の番号も未接続として扱う（例外にしない）。
        読取中の例外も未接続へ畳む。抜き差しの瞬間などに DLL 側が
        投げても、呼び出し側のポーリングが止まらないため。
        """
        if not 0 <= int(index) < MAX_PADS:
            return PadState()
        fn = self._get_state_fn()
        if fn is None:
            return PadState()
        try:
            state = _State()
            rc = fn(int(index), ctypes.byref(state))
        except Exception:
            return PadState()
        if rc != 0:
            return PadState()
        gamepad = state.Gamepad
        return PadState(
            connected=True,
            buttons=int(gamepad.wButtons),
            left_trigger=int(gamepad.bLeftTrigger),
            right_trigger=int(gamepad.bRightTrigger),
            thumb_lx=int(gamepad.sThumbLX),
            thumb_ly=int(gamepad.sThumbLY),
            thumb_rx=int(gamepad.sThumbRX),
            thumb_ry=int(gamepad.sThumbRY),
            packet=int(state.dwPacketNumber),
            pressed=pressed_names(int(gamepad.wButtons)),
        )

    def scan(self) -> list[int]:
        """繋がっているパッド番号の一覧。1つも無ければ空リスト。"""
        return [i for i in range(MAX_PADS) if self.read(i).connected]
