#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""serial_bcon_ops.py - SerialService の BCON ハンドシェイク・保守操作ミックスイン。

HELLO 確立、通信速度変更、通信速度自動検出、再起動・ブートローダ操作など、
BCON プロトコル固有の非同期接続操作を SerialService から分離する。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pokecon.domain.transport.base import is_bcon_transport
from pokecon.domain.transport.bcon_protocol import BAUD_TABLE
from pokecon.runtime.bcon_connect import connect_bcon, pause_bcon_inputs

_ESTABLISH_METHODS = (
    "hello",
    "hold_input",
    "stop_live_loop",
    "start_live_loop",
    "current_baud",
)


def _has_methods(target: Any, *names: str) -> bool:
    """対象 transport が必要な BCON 操作メソッド群をすべて持つか確認する。"""
    return all(callable(getattr(target, name, None)) for name in names)

if TYPE_CHECKING:
    from pokecon.domain.connection_state import ConnectionPhase, ConnectionSnapshot
    from pokecon.domain.serial.sender import Sender


class BconConnectionMixin:
    """SerialService に BCON 確立・速度変更・保守操作を提供する。"""

    if TYPE_CHECKING:
        sender: Sender | None
        _last_connect: tuple[int, str, int, bool, str] | None

        def connection_snapshot(self) -> ConnectionSnapshot: ...
        def _current(self, generation: int) -> bool: ...
        def _publish(
            self,
            generation: int,
            *,
            phase: ConnectionPhase | None = None,
            transport_name: str | None = None,
            port_name: str | None = None,
            opened: bool | None = None,
            baud: int | None | object = ...,
            hello_ack: dict[str, Any] | None | object = ...,
            status: dict[str, Any] | None | object = ...,
            status_received_at: float | None | object = ...,
            player_info: bytes | object = ...,
            controller_role: int | None | object = ...,
            rumble: bytes | object = ...,
            operation: str | None | object = ...,
            message: str | None = None,
        ) -> ConnectionSnapshot | None: ...
        def _connection_log(self, generation: int, text: str) -> None: ...
        def _begin_connection(
            self,
            phase: ConnectionPhase | None = None,
            message: str | None = None,
            *,
            transport_name: str | None = None,
            port_name: str | None = None,
        ) -> tuple[int, ConnectionSnapshot] | None: ...
        def _submit_connection(
            self, generation: int, work: Callable[[], None]
        ) -> None: ...
        def _clear_connection(
            self,
            generation: int,
            phase: ConnectionPhase,
            message: str,
            *,
            opened: bool = False,
            transport_name: str | None = None,
            port_name: str | None = None,
        ) -> None: ...
        def _prepare_connection_inputs(self, generation: int, sender: Any) -> bool: ...
        def _note_open(self, value: bool) -> None: ...

    def _publish_hello_reset(
        self, generation: int, *, message: str | None = None
    ) -> None:
        """HELLO 再確認の開始時にスナップショットの BCON 固有状態を初期化する。"""
        kwargs: dict[str, Any] = {
            "phase": "hello",
            "baud": None,
            "hello_ack": None,
            "status": None,
            "status_received_at": None,
            "player_info": b"",
            "controller_role": None,
            "rumble": b"",
        }
        if message is not None:
            kwargs["message"] = message
        self._publish(generation, **kwargs)

    def _hello_already_confirmed(self, target: Any) -> bool:
        """直前の baud_hunt / set_baud_index で HELLO が既に確定済みか判定する。"""
        established = getattr(target, "hello_established", None)
        return (
            callable(established)
            and bool(established())
            and self.connection_snapshot().hello_ack is not None
        )

    def _establish_bcon(
        self,
        generation: int,
        target: Any,
        sender: Any,
        *,
        discover: bool = False,
        reuse_hello: bool = False,
    ) -> bool:
        if not _has_methods(target, *_ESTABLISH_METHODS):
            if self.connection_snapshot().phase != "ready":
                self._clear_connection(
                    generation,
                    "failed",
                    "この通信方式はこの操作に対応していません。",
                    opened=bool(target.is_open()),
                )
            self._connection_log(
                generation, "この通信方式はこの操作に対応していません。"
            )
            return False
        if not (reuse_hello and self._hello_already_confirmed(target)):
            self._publish_hello_reset(generation, message="HELLO を確認しています。")

        def handshake() -> bool:
            if not self._current(generation):
                return False
            if reuse_hello and self._hello_already_confirmed(target):
                return True
            hunt = getattr(target, "baud_hunt", None)
            initial_rate = target.current_baud()
            if discover and initial_rate is not None and initial_rate < 1000000:
                if not callable(hunt) or hunt() is None:
                    self._connection_log(
                        generation,
                        "通信速度を検出できませんでした。データ用ポートと配線を確認してください。",
                    )
                    return False
                if self._current(generation) and self._hello_already_confirmed(target):
                    return True
            if not self._current(generation):
                return False
            if target.hello(timeout=0.2 if discover else 3.0, quiet=True):
                return True
            if (
                discover
                and self._current(generation)
                and self.connection_snapshot().hello_ack is None
                and callable(hunt)
            ):
                self._connection_log(
                    generation, "応答がないため通信速度を自動で確認します。"
                )
                if hunt() is None or not self._current(generation):
                    return False
                if self._hello_already_confirmed(target):
                    return True
                return bool(target.hello(timeout=3.0, quiet=True))
            return False

        ok = connect_bcon(
            target,
            lambda text: self._connection_log(generation, text),
            sender,
            is_current=lambda: self._current(generation),
            handshake=handshake,
        )
        if not self._current(generation):
            return False
        if not ok:
            self._clear_connection(
                generation,
                "failed",
                "HELLO を確認できませんでした。データ用ポート・配線・FWの版を確認してください。",
                opened=bool(target.is_open()),
            )
            return False
        rate_getter = getattr(target, "current_baud", None)
        rate = rate_getter() if callable(rate_getter) else None
        if not self._current(generation):
            return False
        if rate is not None and self._last_connect is not None:
            port_num, port_name, _, keyboard_enabled, setting_path = self._last_connect
            self._last_connect = (
                port_num,
                port_name,
                rate,
                keyboard_enabled,
                setting_path,
            )
        request_status = getattr(target, "request_status", None)
        if callable(request_status):
            if request_status(timeout=0.5, quiet=True) is None:
                self._connection_log(
                    generation,
                    "接続しましたが状態は未取得です。配線とFWを確認してください。",
                )
        if not self._current(generation):
            return False
        if not self._prepare_connection_inputs(generation, sender):
            return False
        snapshot = self.connection_snapshot()
        message = (
            f"BCON {snapshot.port_name} に接続しました（{snapshot.transport_name} / "
            f"{rate if rate is not None else '不明'}bps、HELLO 確認済み）。"
        )
        self._publish(
            generation,
            phase="ready",
            opened=True,
            baud=rate,
            operation=None,
            message=message,
        )
        self._connection_log(generation, message)
        return True

    def _bcon_request(self, label: str, work: Callable[[int, Any, Any], Any]) -> bool:
        accepted = self._begin_connection(message=label)
        if accepted is None:
            return False
        generation, _ = accepted
        self._publish(generation, operation=label)

        def job() -> None:
            sender = self.sender
            target = getattr(sender, "transport", None)
            if target is None or not is_bcon_transport(target):
                self._connection_log(
                    generation, "この通信方式はこの操作に対応していません。"
                )
            elif not target.is_open():
                self._clear_connection(
                    generation, "failed", "シリアルが開いていません。"
                )
            else:
                work(generation, target, sender)

        self._submit_connection(generation, job)
        return True

    def retry_bcon_hello(self) -> bool:
        return self._bcon_request("HELLO", self._establish_bcon)

    def change_bcon_baud(self, index: int) -> bool:
        def work(generation: int, target: Any, sender: Any) -> None:
            if index not in BAUD_TABLE or not _has_methods(
                target, "set_baud_index", "hold_input", "current_baud"
            ):
                self._connection_log(
                    generation, "この通信方式はこの操作に対応していません。"
                )
                return
            old = self.connection_snapshot().baud
            self._publish_hello_reset(generation)
            if not target.hold_input(True):
                raise RuntimeError("入力を停止できませんでした。")
            changed = bool(target.set_baud_index(index))
            if not self._current(generation):
                return
            current_baud = target.current_baud()
            # 失敗時も旧速度で HELLO が通るまでは復帰と見なさない。
            if not changed and (old is None or current_baud != old):
                self._clear_connection(
                    generation,
                    "failed",
                    "通信速度を確認できませんでした。",
                    opened=True,
                )
                return
            if (
                self._establish_bcon(
                    generation, target, sender, reuse_hello=changed
                )
                and not changed
            ):
                self._connection_log(
                    generation,
                    "速度変更に失敗しました。元の通信速度で HELLO を確認しました。",
                )

        return self._bcon_request("通信速度変更", work)

    def hunt_bcon_baud(self) -> bool:
        def work(generation: int, target: Any, sender: Any) -> None:
            if not _has_methods(target, "baud_hunt", "hold_input", "current_baud"):
                self._connection_log(
                    generation, "この通信方式はこの操作に対応していません。"
                )
                return
            self._publish_hello_reset(generation)
            if not target.hold_input(True):
                raise RuntimeError("入力を停止できませんでした。")
            rate = target.baud_hunt()
            if not self._current(generation):
                return
            if rate is None:
                self._clear_connection(
                    generation,
                    "failed",
                    "通信速度を検出できませんでした。",
                    opened=True,
                )
                return
            self._establish_bcon(generation, target, sender, reuse_hello=True)

        return self._bcon_request("通信速度検出", work)

    def run_bcon_operation(
        self,
        label: str,
        work: Callable[[Any], bool],
        *,
        restarts_device: bool = False,
        bootloader: bool = False,
    ) -> bool:
        def operation(generation: int, target: Any, sender: Any) -> None:
            restart = restarts_device or bootloader
            if restart:
                if not _has_methods(target, "hold_input", "stop_live_loop"):
                    self._connection_log(
                        generation, "この通信方式はこの操作に対応していません。"
                    )
                    return
                if not pause_bcon_inputs(target, sender):
                    raise RuntimeError("入力送信を停止できませんでした。")
                self._clear_connection(
                    generation,
                    "bootloader" if bootloader else "restarting",
                    "操作しています。",
                    opened=True,
                )
                self._publish(generation, operation=label)
            try:
                ok = bool(work(target))
            except Exception as exc:
                self._connection_log(
                    generation, f"{label} を完了できませんでした: {exc}"
                )
                ok = False
            if not self._current(generation):
                return
            if restart and ok:
                if not bootloader and target.is_open():
                    if self._hello_already_confirmed(target):
                        if self._establish_bcon(
                            generation, target, sender, reuse_hello=True
                        ):
                            return
                    else:
                        time.sleep(1.2)
                        if not self._current(generation):
                            return
                        if target.is_open() and self._establish_bcon(
                            generation, target, sender, discover=True
                        ):
                            return
                if not self._current(generation):
                    return
                message = (
                    "ファームウェア書込み後に『更新』→『接続』を行ってください。"
                    if bootloader
                    else "Pico が再起動します。ポートが戻ったら『更新』→『接続』で接続してください。"
                )
                self._clear_connection(
                    generation, "bootloader" if bootloader else "restarting", message
                )
                self._note_open(False)
                self._connection_log(generation, message)
            elif not ok:
                self._connection_log(generation, f"{label} に失敗しました。")
                if restart and target.is_open():
                    self._establish_bcon(generation, target, sender, discover=True)
                elif not target.is_open():
                    self._clear_connection(
                        generation, "failed", "接続が閉じられました。"
                    )

        return self._bcon_request(label, operation)
