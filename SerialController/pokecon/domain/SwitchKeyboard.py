#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SwitchKeyboard.py - Switch USB HID キーボード入力のクリーンルーム実装（GUI 非依存）.

ext 互換の ``Commands.SwitchKeyboard``（``KEY``）および ``PythonCommand`` 用
``KeyboardMixin``（``KeyBoard_Init`` / ``TypeString`` / ``TypeStringln`` /
``TypeKey`` / ``PressKey`` / ``ReleaseKey``）を提供する。

送信経路は既存の有線 BCON キーボード契約（``transport.send_keyboard(bytes(8))``）
を優先利用する。キーボード非対応の通信方式では例外で落とさず警告を出して
``False`` を返す。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import IntEnum
from typing import Any

from loguru import logger
from pokecon.domain.serial import bcon_keyboard


class KEY(IntEnum):
    """USB HID Keyboard Usage ID 定数（ext 互換 ``Commands.SwitchKeyboard.KEY``）."""

    # アルファベット（0x04..0x1D）
    A = 0x04
    B = 0x05
    C = 0x06
    D = 0x07
    E = 0x08
    F = 0x09
    G = 0x0A
    H = 0x0B
    I = 0x0C  # noqa: E741
    J = 0x0D
    K = 0x0E
    L = 0x0F
    M = 0x10
    N = 0x11
    O = 0x12  # noqa: E741
    P = 0x13
    Q = 0x14
    R = 0x15
    S = 0x16
    T = 0x17
    U = 0x18
    V = 0x19
    W = 0x1A
    X = 0x1B
    Y = 0x1C
    Z = 0x1D

    # 数字行（0x1E..0x27）
    KEY_1 = 0x1E
    KEY_2 = 0x1F
    KEY_3 = 0x20
    KEY_4 = 0x21
    KEY_5 = 0x22
    KEY_6 = 0x23
    KEY_7 = 0x24
    KEY_8 = 0x25
    KEY_9 = 0x26
    KEY_0 = 0x27
    NUM_1 = 0x1E
    NUM_2 = 0x1F
    NUM_3 = 0x20
    NUM_4 = 0x21
    NUM_5 = 0x22
    NUM_6 = 0x23
    NUM_7 = 0x24
    NUM_8 = 0x25
    NUM_9 = 0x26
    NUM_0 = 0x27

    # 制御・記号キー
    ENTER = 0x28
    RETURN = 0x28
    ESC = 0x29
    ESCAPE = 0x29
    BACKSPACE = 0x2A
    TAB = 0x2B
    SPACE = 0x2C
    MINUS = 0x2D
    EQUAL = 0x2E
    LEFT_BRACE = 0x2F
    RIGHT_BRACE = 0x30
    BACKSLASH = 0x31
    NON_US_HASH = 0x32
    SEMICOLON = 0x33
    APOSTROPHE = 0x34
    GRAVE = 0x35
    COMMA = 0x36
    DOT = 0x37
    PERIOD = 0x37
    SLASH = 0x38
    CAPS_LOCK = 0x39

    # ファンクションキー（0x3A..0x45）
    F1 = 0x3A
    F2 = 0x3B
    F3 = 0x3C
    F4 = 0x3D
    F5 = 0x3E
    F6 = 0x3F
    F7 = 0x40
    F8 = 0x41
    F9 = 0x42
    F10 = 0x43
    F11 = 0x44
    F12 = 0x45

    # ナビゲーション・編集キー（0x46..0x52）
    PRINT_SCREEN = 0x46
    SCROLL_LOCK = 0x47
    PAUSE = 0x48
    INSERT = 0x49
    HOME = 0x4A
    PAGE_UP = 0x4B
    DELETE = 0x4C
    END = 0x4D
    PAGE_DOWN = 0x4E
    RIGHT = 0x4F
    LEFT = 0x50
    DOWN = 0x51
    UP = 0x52

    # JIS 補助キー
    JP_RO = 0x87
    KANA = 0x88
    JP_YEN = 0x89
    HENKAN = 0x8A
    MUHENKAN = 0x8B
    EISU = 0x91

    # 修飾キー（0xE0..0xE7）
    LEFT_CTRL = 0xE0
    LEFT_SHIFT = 0xE1
    LEFT_ALT = 0xE2
    LEFT_GUI = 0xE3
    RIGHT_CTRL = 0xE4
    RIGHT_SHIFT = 0xE5
    RIGHT_ALT = 0xE6
    RIGHT_GUI = 0xE7


#: 修飾キー Usage ID → Boot Keyboard Report バイト 0 のビットマスク
MODIFIER_BITS: dict[int, int] = {
    int(KEY.LEFT_CTRL): 0x01,
    int(KEY.LEFT_SHIFT): 0x02,
    int(KEY.LEFT_ALT): 0x04,
    int(KEY.LEFT_GUI): 0x08,
    int(KEY.RIGHT_CTRL): 0x10,
    int(KEY.RIGHT_SHIFT): 0x20,
    int(KEY.RIGHT_ALT): 0x40,
    int(KEY.RIGHT_GUI): 0x80,
}

#: 6-key rollover 上限
_MAX_SIMULTANEOUS_KEYS = 6


def resolve_key_spec(key: KEY | str | int) -> tuple[int, int]:
    """キー指定を ``(modifier_mask, usage_id)`` へ解決する.

    - ``KEY`` / ``int``: 修飾キー範囲（0xE0..0xE7）なら ``(bit, 0)``、それ以外は ``(0, usage)``。
    - 1 文字の ``str``: US 配列 ASCII マップ（``bcon_keyboard``）へ変換。
    - 複数文字の ``str``: ``KEY`` 定数名（大文字小文字不問）で解決。
    """
    if isinstance(key, KEY):
        code = int(key)
        if code in MODIFIER_BITS:
            return (MODIFIER_BITS[code], 0)
        return (0, code)

    if isinstance(key, int) and not isinstance(key, bool):
        if key in MODIFIER_BITS:
            return (MODIFIER_BITS[key], 0)
        if 0x00 <= key <= 0xFF:
            return (0, key)
        raise ValueError(f"キーコードが 0x00〜0xFF の範囲外です: {key!r}")

    if isinstance(key, str):
        if len(key) == 1:
            reports = bcon_keyboard.prepare_text(key)
            body = reports[0]
            return (int(body[0]), int(body[2]))
        member = KEY.__members__.get(key.strip().upper())
        if member is not None:
            return resolve_key_spec(member)
        raise ValueError(f"未対応のキー名です: {key!r}")

    raise ValueError(f"キー指定は KEY / 文字列 / 整数で渡してください: {key!r}")


def build_boot_report(modifiers: int, keys: Sequence[int]) -> bytes:
    """修飾ビットと押下中 usage 一覧から 8 バイトの Boot Keyboard レポートを組む."""
    active = [int(k) & 0xFF for k in keys if int(k) != 0][:_MAX_SIMULTANEOUS_KEYS]
    padded = active + [0] * (_MAX_SIMULTANEOUS_KEYS - len(active))
    return bytes((int(modifiers) & 0xFF, 0, *padded))


class KeyboardMixin:
    """``PythonCommand`` へ重ねる Switch USB HID キーボード入力 Mixin（ext 互換）."""

    keys: Any
    _gate: Callable[[], None]
    _gateRelease: Callable[[], None]
    wait: Callable[[float], None]
    checkIfAlive: Callable[[], bool]

    def _ensure_kb_state(self) -> None:
        if not hasattr(self, "_kb_pressed_mods"):
            self._kb_pressed_mods: int = 0
        if not hasattr(self, "_kb_pressed_keys"):
            self._kb_pressed_keys: list[int] = []
        if not hasattr(self, "_kb_interval_s"):
            self._kb_interval_s: float = bcon_keyboard.KEY_INTERVAL_S

    def _keyboard_transport_sender(self) -> Callable[[bytes], bool] | None:
        """現在の接続から 8B キーボードレポート送信関数を取り出す。非対応なら None。"""
        keys = getattr(self, "keys", None)
        ser = getattr(keys, "ser", None) if keys is not None else None
        if ser is None:
            return None
        for candidate in (ser, getattr(ser, "transport", None)):
            send_fn = getattr(candidate, "send_keyboard", None)
            if callable(send_fn):

                def _send(body: bytes, _fn: Callable[[bytes], Any] = send_fn) -> bool:
                    return bool(_fn(body))

                return _send
        return None

    def _send_kb_report(self, report: bytes) -> bool:
        sender = self._keyboard_transport_sender()
        if sender is None:
            logger.warning(
                "現在の通信方式は Switch キーボード入力に対応していません"
                "（有線 BCON 接続が必要です）。"
            )
            return False
        try:
            return bool(sender(report))
        except Exception as exc:
            logger.error(f"キーボードレポート送信に失敗しました: {exc}")
            return False

    def KeyBoard_Init(self, interval: float | None = None) -> bool:
        """キーボード入力状態を初期化し、全キー解放レポートを送る（ext 互換）."""
        self._ensure_kb_state()
        if interval is not None:
            val = float(interval)
            if val < 0.0:
                raise ValueError(f"interval は 0 以上で指定してください: {interval!r}")
            self._kb_interval_s = val
        self._kb_pressed_mods = 0
        self._kb_pressed_keys.clear()
        return self._send_kb_report(bcon_keyboard.NEUTRAL)

    def PressKey(self, key: KEY | str | int) -> bool:
        """指定キーを押しっぱなし状態に追加して送信する（ext 互換）."""
        self._ensure_kb_state()
        self._gate()
        mod, usage = resolve_key_spec(key)
        self._kb_pressed_mods |= mod
        if usage and usage not in self._kb_pressed_keys:
            if len(self._kb_pressed_keys) >= _MAX_SIMULTANEOUS_KEYS:
                self._kb_pressed_keys.pop(0)
            self._kb_pressed_keys.append(usage)
        ok = self._send_kb_report(
            build_boot_report(self._kb_pressed_mods, self._kb_pressed_keys)
        )
        self.checkIfAlive()
        return ok

    def ReleaseKey(self, key: KEY | str | int | None = None) -> bool:
        """指定キー（None で全キー）を解放して送信する（ext 互換）."""
        self._ensure_kb_state()
        self._gateRelease()
        if key is None:
            self._kb_pressed_mods = 0
            self._kb_pressed_keys.clear()
        else:
            mod, usage = resolve_key_spec(key)
            self._kb_pressed_mods &= ~mod
            if usage and usage in self._kb_pressed_keys:
                self._kb_pressed_keys.remove(usage)
        ok = self._send_kb_report(
            build_boot_report(self._kb_pressed_mods, self._kb_pressed_keys)
        )
        self.checkIfAlive()
        return ok

    def TypeKey(
        self,
        key: KEY | str | int,
        show_value: bool = False,
        duration: float | None = None,
        wait: float | None = None,
    ) -> bool:
        """指定キーを 1 回打鍵する（ext 互換）."""
        self._ensure_kb_state()
        hold_s = self._kb_interval_s if duration is None else float(duration)
        after_s = self._kb_interval_s if wait is None else float(wait)
        if show_value:
            print(f"TypeKey: {key}")
        pressed = self.PressKey(key)
        try:
            self.wait(hold_s)
        finally:
            released = self._safe_release_single(key)
        self.wait(after_s)
        self.checkIfAlive()
        return pressed and released

    def _safe_release_single(self, key: KEY | str | int) -> bool:
        """TypeKey の finally で確実にキーを離す（Stop 中でも例外を上書きしない）."""
        try:
            mod, usage = resolve_key_spec(key)
            self._kb_pressed_mods &= ~mod
            if usage and usage in self._kb_pressed_keys:
                self._kb_pressed_keys.remove(usage)
            return self._send_kb_report(
                build_boot_report(self._kb_pressed_mods, self._kb_pressed_keys)
            )
        except Exception:
            return False

    def TypeString(self, text: str, interval: float | None = None) -> bool:
        """US 配列 ASCII 文字列を 1 文字ずつ送信する（ext 互換）."""
        self._ensure_kb_state()
        step_s = self._kb_interval_s if interval is None else float(interval)
        if step_s < 0.0:
            raise ValueError(f"interval は 0 以上で指定してください: {interval!r}")
        # 全文を先に検証し、未対応文字があれば 1 文字も送らず拒否する
        reports = bcon_keyboard.prepare_text(str(text))
        if not reports:
            return True
        sender = self._keyboard_transport_sender()
        if sender is None:
            logger.warning(
                "現在の通信方式は Switch キーボード入力に対応していません"
                "（有線 BCON 接続が必要です）。"
            )
            return False

        all_ok = True
        try:
            for body in reports:
                self._gate()
                if not sender(body):
                    all_ok = False
                    break
                self.wait(step_s)
                if not sender(bcon_keyboard.NEUTRAL):
                    all_ok = False
                    break
                self.wait(step_s)
                self.checkIfAlive()
        finally:
            self._kb_pressed_mods = 0
            self._kb_pressed_keys.clear()
            try:
                sender(bcon_keyboard.NEUTRAL)
            except Exception:
                pass
        return all_ok

    def TypeStringln(self, text: str = "", interval: float | None = None) -> bool:
        """文字列を送信したあと Enter を打鍵する（ext 互換）."""
        ok = self.TypeString(text, interval=interval)
        if not ok:
            return False
        step_s = self._kb_interval_s if interval is None else float(interval)
        return self.TypeKey(KEY.ENTER, duration=step_s, wait=step_s)

    def _release_keyboard_on_cleanup(self) -> None:
        """コマンド終了・停止時に押しっぱなしのキーがあれば必ず解放する。"""
        mods = getattr(self, "_kb_pressed_mods", 0)
        pressed = getattr(self, "_kb_pressed_keys", None)
        if not mods and not pressed:
            return
        self._kb_pressed_mods = 0
        if isinstance(pressed, list):
            pressed.clear()
        sender = self._keyboard_transport_sender()
        if sender is not None:
            try:
                sender(bcon_keyboard.NEUTRAL)
            except Exception:
                logger.debug("終了時のキーボード解放送信に失敗しました")
