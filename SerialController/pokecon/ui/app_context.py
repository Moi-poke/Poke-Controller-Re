"""app_context.py - メインウィンドウとパネル・メニュー間の型付き契約。

Mixin 多重継承の暗黙的な属性共有・文字列ディスパッチ（getattr）を
減らすため、パネル間で参照する状態スナップショットとメニュー操作の
コールバック束（AppActions）を明示的に定義する。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CommandStateSnapshot:
    """コマンド実行状態の不変スナップショット。

    UI ウィジェットの表示文字列（startButton["text"] 等）から実行状態を
    逆算せず、CommandRunner と実行中コマンド名から一意に判定するために使う。
    """

    is_busy: bool = False
    is_paused: bool = False
    command_name: str = ""
    stop_waited: int = 0


@dataclass(frozen=True)
class AppActions:
    """Menubar からメインアプリへ渡す型付きアクション束。"""

    save_capture: Callable[[], Any]
    open_capture_dir: Callable[[], Any]
    start_command: Callable[[], Any]
    stop_command: Callable[[], Any]
    pause_command: Callable[[], Any]
    reload_command: Callable[[], Any]
    open_command_palette: Callable[[], Any]
    open_command_dir: Callable[[], Any]
    apply_layout: Callable[[str], Any]
    apply_arrangement: Callable[[str], Any]
    apply_status_item: Callable[[str], Any]
    set_pane_visible: Callable[[str, bool], Any]
    reset_pane_sashes: Callable[[], Any]
    reload_serial_port: Callable[[], Any]
    refresh_com_ports: Callable[[], Any]
    inactivate_serial: Callable[[], Any]
    open_camera: Callable[[], Any]
    reload_audio: Callable[[], Any]
    select_bcon_tab: Callable[[], Any]
    apply_input_log_settings: Callable[[], Any]
    apply_display_settings: Callable[..., Any]
    reload_commands: Callable[[], Any]
    exit_app: Callable[[], Any]

    @classmethod
    def from_app(cls, app: Any) -> AppActions:
        """既存アプリ（またはテストダブル）から遅延束縛の AppActions を組む。"""
        return cls(
            save_capture=lambda: app.saveCapture(),
            open_capture_dir=lambda: app.OpenCaptureDir(),
            start_command=lambda: app.StartCommandWithF6(),
            stop_command=lambda: app.StopCommandWithEsc(),
            pause_command=lambda: app.PauseCommandWithF7(),
            reload_command=lambda: app.ReloadCommandWithF5(),
            open_command_palette=lambda: app.openCommandPalette(),
            open_command_dir=lambda: app.OpenCommandDir(),
            apply_layout=lambda value: app.applyLayout(value),
            apply_arrangement=lambda value: app.applyArrangement(value),
            apply_status_item=lambda key: app.applyStatusItem(key),
            set_pane_visible=lambda name, visible: app.setPaneVisible(name, visible),
            reset_pane_sashes=lambda: app.resetPaneSashes(),
            reload_serial_port=lambda: app.reloadSerialPort(),
            refresh_com_ports=lambda: app.refreshComPorts(),
            inactivate_serial=lambda: app.inactivateSerial(),
            open_camera=lambda: app.openCamera(),
            reload_audio=lambda: app.reloadAudio(),
            select_bcon_tab=lambda: app.select_bcon_tab(),
            apply_input_log_settings=lambda: app._apply_input_log_settings(),
            apply_display_settings=lambda *args, **kwargs: app.applyDisplaySettings(
                *args, **kwargs
            ),
            reload_commands=lambda: app.reloadCommands(),
            exit_app=lambda: app.exit(),
        )


class PanelHostProxy:
    """コンポジション化されたパネルの共通基底。

    ``self._app``（PokeControllerApp 本体）の属性へ透過的に委譲しつつ、
    パネル自身のメソッドは独立インスタンスとして保持する。これにより、
    Window 側の多重継承を段階的に外しながら既存の画面部品・テスト互換を維持する。
    """

    def __init__(self, app: Any) -> None:
        object.__setattr__(self, "_app", app)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._app, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "_app":
            object.__setattr__(self, name, value)
        else:
            setattr(self._app, name, value)
