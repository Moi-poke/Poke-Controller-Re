"""app_controller.py - Tk 非依存のアプリ状態・サービス所有者。

Window.py からサービス所有・タイトル生成などの非 GUI 責務を切り出し、
テストや将来の UI シェル差し替えを容易にする。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from pokecon.domain import CommandHistory, CommandStats
from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.domain.ui_inbox import UiInbox
from pokecon.runtime.audio_service import AudioService
from pokecon.runtime.serial_service import SerialService

_CONNECTION_PHASE_LABELS: dict[str, str] = {
    "disconnected": "未接続",
    "opening": "ポート接続中",
    "hello": "HELLO 確認中",
    "ready": "接続済み",
    "failed": "HELLO 失敗",
    "closing": "切断中",
    "restarting": "再起動待ち",
    "bootloader": "BOOTSEL モード",
}


def build_window_title(
    app_name: str,
    app_version: str,
    *,
    profile: str,
    snapshot: ConnectionSnapshot,
    selected_port: str,
    running_command: str,
    paused: bool,
    stop_waited_ms: int,
    command_max: int = 20,
) -> str:
    """現在の接続・実行状態からメインウィンドウのタイトルを組み立てる。"""
    parts: list[str] = []
    if profile:
        parts.append(f"[{profile}]")

    device = snapshot.port_name if snapshot.opened else selected_port
    if snapshot.phase == "failed":
        state = "HELLO 失敗" if snapshot.opened else "接続失敗"
    else:
        state = _CONNECTION_PHASE_LABELS[snapshot.phase]
    parts.append(f"{device}({state})" if device else state)

    if running_command:
        name = running_command
        if len(name) > command_max:
            name = name[: command_max - 1] + "…"
        mark = "⏸" if paused else "▶"
        parts.append(f"{mark}{name}")

    if stop_waited_ms:
        parts.append(f"⏳停止待ち {stop_waited_ms // 1000}秒")

    head = " ".join(parts)
    return f"{head} - {app_name} {app_version}"


class AppController:
    """メインアプリの非 Tk サービス・実行状態・受け渡し箱を所有するコントローラ。"""

    def __init__(
        self,
        *,
        app_name: str,
        app_version: str,
        profile: str,
        transport_override: str,
        base_dir: str,
        notify_user: Callable[[str], Any],
        input_log_emit: Callable[..., Any],
    ) -> None:
        self.app_name = app_name
        self.app_version = app_version
        self.profile = profile
        self.transport_override = transport_override

        self.inbox = UiInbox()
        self.audio_service = AudioService(notify_user=notify_user)
        # 窓フォーカス有無（キーボード操作の門）。pynput は OS 全体の打鍵を拾うため
        # GUI スレッド側が Event へ写し、述語だけサービスへ渡す。
        self.kb_window_active = threading.Event()
        self.gamepad_active = threading.Event()
        self.serial = SerialService(
            notify_user=notify_user,
            base_dir=base_dir,
            input_log_emit=input_log_emit,
            keyboard_active=self.kb_window_active.is_set,
            gamepad_active=self.gamepad_active.is_set,
        )
        self.serial.transport_override = self.transport_override
        self.command_stats: dict[str, dict[str, Any]] = CommandStats.load(self.profile)
        self.command_history: list[CommandHistory.HistoryEntry] = CommandHistory.load(
            self.profile
        )

    def build_title(
        self,
        *,
        selected_port: str,
        running_command: str,
        paused: bool,
        stop_waited_ms: int,
        command_max: int = 20,
    ) -> str:
        """現在の接続状態スナップショットを用いてウィンドウタイトルを生成する。"""
        return build_window_title(
            self.app_name,
            self.app_version,
            profile=self.profile,
            snapshot=self.serial.connection_snapshot(),
            selected_port=selected_port,
            running_command=running_command,
            paused=paused,
            stop_waited_ms=stop_waited_ms,
            command_max=command_max,
        )
