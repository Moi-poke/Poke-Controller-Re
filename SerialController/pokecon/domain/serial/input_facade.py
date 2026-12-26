#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""input_facade.py - 既存 SenderPostureMixin / Arbiter を束ねる薄い入力窓口（GUI非依存）。

所有権合成・調停・8ms/24ms live 送信は既存の Sender 側を唯一の正本とし、
ここには二重の姿勢状態を持たない。上流の入力源（リプレイ・スクリプト・UI・制御コマンド）に
以下 2 系統の明確な契約だけを提供する:
  1. 姿勢入力: `owner(source)` セッション（exit / 例外時に必ず dropOwner で解放）
  2. 非姿勢制御コマンド: `send_control(cmd)`（flush 後に制御行を送る）
"""

from __future__ import annotations

from typing import Any

from pokecon.domain.input_log import models as il_models

_MAX_BUTTON_BITS = 16


def _mask_to_bit_list(mask: int) -> list[int]:
    m = int(mask)
    return [1 << i for i in range(_MAX_BUTTON_BITS) if m & (1 << i)]


class OwnerSession:
    """1 所有者（source）分の姿勢申告セッション。抜けるとき必ず dropOwner する。"""

    def __init__(self, facade: InputFacade, source: str) -> None:
        self._facade = facade
        self._source = str(source)
        self._last_btn = 0
        self._last_state: tuple[int, int, int, int, int, int] | None = None

    @property
    def source(self) -> str:
        return self._source

    def __enter__(self) -> OwnerSession:
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.drop()

    def apply_frame(
        self,
        *,
        btn: int,
        hat: int = il_models.HAT_CENTER,
        lx: int = il_models.NEUTRAL,
        ly: int = il_models.NEUTRAL,
        rx: int = il_models.NEUTRAL,
        ry: int = il_models.NEUTRAL,
    ) -> bool:
        """ボタン差分・Hat・左右スティックを Sender へ申告して合成送信する。"""
        btn_i = int(btn)
        hat_i = int(hat)
        lx_i, ly_i, rx_i, ry_i = int(lx), int(ly), int(rx), int(ry)
        state = (btn_i, hat_i, lx_i, ly_i, rx_i, ry_i)
        if state == self._last_state:
            return True

        sender = self._facade.sender
        prev = self._last_btn
        press_mask = btn_i & ~prev
        release_mask = prev & ~btn_i

        accepted = True
        if release_mask:
            if not sender.releaseButtons(
                _mask_to_bit_list(release_mask), source=self._source
            ):
                accepted = False
        if press_mask:
            if not sender.pressButtons(
                _mask_to_bit_list(press_mask), source=self._source
            ):
                accepted = False
        hat_arg: int | None = None if hat_i == il_models.HAT_CENTER else hat_i
        if not sender.setHat(hat_arg, source=self._source):
            accepted = False
        sender.setStick("L", lx_i, ly_i, source=self._source)
        sender.setStick("R", rx_i, ry_i, source=self._source)

        sent = bool(sender.sendPosture(source=self._source))
        if accepted:
            self._last_btn = btn_i
            self._last_state = state
        return accepted and sent

    def drop(self) -> bool:
        """この所有者の申告のみを安全に取り下げ、残りの所有者の姿勢で再送する。"""
        self._last_btn = 0
        self._last_state = None
        return self._facade.drop_owner(self._source)


class InputFacade:
    """既存 Sender の上に載せる薄い統一入力窓口（二重状態なし）。"""

    def __init__(self, sender: Any) -> None:
        self._sender = sender

    @property
    def sender(self) -> Any:
        return self._sender

    def owner(self, source: str) -> OwnerSession:
        """所有者スコープのコンテキストマネージャを返す。"""
        return OwnerSession(self, source)

    def drop_owner(self, source: str) -> bool:
        """所有者 1 人分の申告を取り下げ、live 非対応経路なら再合成送信する。"""
        drop = getattr(self._sender, "dropOwner", None)
        if not callable(drop):
            return False
        had = bool(drop(source))
        if had:
            send_posture = getattr(self._sender, "sendPosture", None)
            if callable(send_posture):
                send_posture(source=source)
        return had

    def release_all(self, source: str | None = None) -> bool:
        """全所有者を中立へ戻す緊急停止・全解放チャネル。"""
        neutral = getattr(self._sender, "sendNeutralAll", None)
        if callable(neutral):
            return bool(neutral(source))
        return False

    def send_control(self, command: str) -> None:
        """`"end"` 等の非姿勢制御コマンドを姿勢合成と分離して送信する。"""
        flush = getattr(self._sender, "flushPending", None)
        if callable(flush):
            flush()
        write_row = getattr(self._sender, "writeRow", None)
        if callable(write_row):
            write_row(str(command))


def supports_posture_api(sender: Any) -> bool:
    """対象が Sender 系の姿勢 API を備えているか判定する。"""
    return all(
        callable(getattr(sender, name, None))
        for name in (
            "pressButtons",
            "releaseButtons",
            "setHat",
            "setStick",
            "sendPosture",
            "dropOwner",
        )
    )
