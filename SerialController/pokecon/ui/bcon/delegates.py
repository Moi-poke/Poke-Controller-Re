"""BCON 設定 UI コントローラから 6 機能セクションへの委譲メソッド Mixin。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.ui.bcon.sections import (
    color_section,
    danger_section,
    diag_section,
    keyboard_section,
    pairing_section,
    status_section,
)


class BconSectionDelegatesMixin:
    """6 つの機能セクションモジュールへの薄い委譲口をまとめる Mixin。"""

    def _build_main_group(self, col_ops: Any) -> None:
        status_section.build_main_group(self, col_ops)

    def _build_state_group(self, col_info: Any) -> None:
        status_section.build_state_group(self, col_info)

    def _render_summary(self) -> None:
        status_section.render_summary(self)

    def _update_reason(self, snapshot: ConnectionSnapshot) -> None:
        status_section.update_reason(self, snapshot)

    def _update_player_lamps(self, payload: Any, *, known: bool = True) -> None:
        status_section.update_player_lamps(self, payload, known=known)

    def _note_player_imu_range(self, flags: Any) -> None:
        status_section.note_player_imu_range(self, flags)

    def _note_player_save(self, flags: Any) -> None:
        status_section.note_player_save(self, flags)

    def _build_pair_group(self, col_ops: Any) -> None:
        pairing_section.build_pair_group(self, col_ops)

    def _on_connect(self) -> None:
        pairing_section.on_connect(self)

    def _on_hunt(self) -> None:
        pairing_section.on_hunt(self)

    def _on_capture(self) -> None:
        pairing_section.on_capture(self)

    def _on_beacon(self) -> None:
        pairing_section.on_beacon(self)

    def _on_reconnect(self) -> None:
        pairing_section.on_reconnect(self)

    def _arm_capture_deadline(self, seconds: int) -> None:
        pairing_section.arm_capture_deadline(self, seconds)

    def _cancel_capture_deadline(self) -> None:
        pairing_section.cancel_capture_deadline(self)

    def _on_capture_deadline(self) -> None:
        pairing_section.on_capture_deadline(self)

    def _drain_stale_capture_entries(self) -> int:
        return int(pairing_section.drain_stale_capture_entries(self))

    def _teardown_capture(self) -> None:
        pairing_section.teardown_capture(self)

    def _build_color_group(self, col_info: Any) -> None:
        color_section.build_color_group(self, col_info)

    def _load_initial_color(self) -> None:
        color_section.load_initial_color(self)

    def _refresh_color_preview(self) -> None:
        color_section.refresh_color_preview(self)

    def _on_color(self) -> None:
        color_section.on_color(self)

    def _build_keyboard_group(self, col_info: Any) -> None:
        keyboard_section.build_keyboard_group(self, col_info)

    def _keyboard_sender(
        self, transport: Any, log: Callable[[str], None]
    ) -> Callable[[bytes], bool] | None:
        return keyboard_section.keyboard_sender(self, transport, log)

    def _on_keyboard_send(self) -> None:
        keyboard_section.on_keyboard_send(self)

    def _release_keyboard(
        self, transport: Any, interval_s: float | None = None
    ) -> bool:
        if interval_s is None:
            return bool(keyboard_section.release_keyboard(self, transport))
        return bool(keyboard_section.release_keyboard(self, transport, interval_s))

    def _keyboard_interval_s(self) -> float | None:
        return keyboard_section.keyboard_interval_s(self)

    def _on_keyboard_release(self) -> None:
        keyboard_section.on_keyboard_release(self)

    def _build_diag_group(self, col_info: Any, *, embedded: bool) -> None:
        diag_section.build_diag_group(self, col_info, embedded=embedded)

    def _on_status(self) -> None:
        diag_section.on_status(self)

    def _on_ping(self) -> None:
        diag_section.on_ping(self)

    def _on_wired_show(self) -> None:
        diag_section.on_wired_show(self)

    def _on_wired_off(self) -> None:
        diag_section.on_wired_off(self)

    def _on_wired_on(self) -> None:
        diag_section.on_wired_on(self)

    def _on_emulate_set(self, role: int) -> None:
        diag_section.on_emulate_set(self, role)

    def _notify_emulate_role(self, role: int) -> None:
        diag_section.notify_emulate_role(self, role)

    def _append(self, text: str) -> None:
        diag_section.append_log(self, text)

    def _trim_log(self) -> None:
        diag_section.trim_log(self)

    def _build_danger_group(self, col_info: Any) -> None:
        danger_section.build_danger_group(self, col_info)

    def _on_bootsel(self) -> None:
        danger_section.on_bootsel(self)

    def _on_delete_keys(self) -> None:
        danger_section.on_delete_keys(self)
