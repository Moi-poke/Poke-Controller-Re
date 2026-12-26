#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Window.py - Poke-Controller Re: のメインウィンドウ.

PokeControllerApp : アプリ本体の組立。画面の部品ごとの手順は
ui/ の Mixin（camera / serial / command / log の各パネル）が持ち、
実行と接続の手順は services/ が持つ。ここに残すのは起動の組み立て・
設定の出し入れ・終了処理だけ。
"""

from __future__ import annotations

import argparse
import os
import platform
import sys
import tkinter as tk
import tkinter.messagebox as tkmsg
import tkinter.ttk as ttk
from tkinter import Tk
from typing import Any

import cv2
from loguru import logger
from pokecon import __version__ as _POKECON_VERSION, paths
from pokecon.app import Settings
from pokecon.app.app_controller import AppController, build_window_title
from pokecon.domain import CommandHistory, CommandStats, PokeConLogger
from pokecon.domain.display_mode import DEFAULT_LAYOUT
from pokecon.domain.pane_arrangement import (
    DEFAULT_ARRANGEMENT,
    format_sash_ratios,
    parse_sash_ratios,
)
from pokecon.domain.ui_inbox import UiInbox
from pokecon.runtime.command_runner import CommandRunner
from pokecon.ui import LogPane, WindowGeometry
from pokecon.ui.Menubar import PokeController_Menubar
from pokecon.ui.app_context import AppActions
from pokecon.ui.audio_panel import AudioPanel
from pokecon.ui.bcon_panel import BconPanel
from pokecon.ui.camera_panel import CameraPanel
from pokecon.ui.command_panel import CommandPanel
from pokecon.ui.controller_panel import ControllerPanel
from pokecon.ui.history_panel import HistoryPanel
from pokecon.ui.layout_panel import LayoutPanel
from pokecon.ui.live_resize import ResizeFreeze
from pokecon.ui.log_panel import LogPanel
from pokecon.ui.panel_protocol import ClosablePanel, SettingsAwarePanel
from pokecon.ui.preview_clock import StopResult
from pokecon.ui.serial_panel import SerialPanel
from pokecon.ui.shell import (
    FONT_UI_SM,
    PROFILE_COLORS as SHELL_PROFILE_COLORS,
    HeaderBar,
    RightDockShell,
    ScrollableFrame,
    StatusBar,
    apply_btn_variant,
    mk_btn,
    mk_card,
    register_role,
    retheme_tree,
)
from pokecon.ui.shell.clean_cards import (
    LogCard,
    PreviewCard,
    populate_tools_menu_from_menubar,
)
from pokecon.ui.theme import DEFAULT_THEME, ThemeManager, normalize_theme

NAME = "Poke-Controller Re:"
VERSION = f"v{_POKECON_VERSION}"  # based on 1.0-beta3(custom by @dragonite303)


# タイトルに出すコマンド名の上限。長い名前でウィンドウ名が埋まるのを防ぐ
TITLE_COMMAND_MAX = 20


# メインウィンドウの最小サイズ。中身が収まらない分はスクロールバーで届くので、
# 全部が見える大きさは求めない。標準は操作欄が読める程度、コンパクト系は
# 複数台を並べられる小ささまで許す。
MIN_WINDOW_WIDTH = 640
MIN_WINDOW_HEIGHT = 480
MIN_COMPACT_WIDTH = 320
MIN_COMPACT_HEIGHT = 200


# すべてのパスをこの1点から解決する。起動する場所（カレント
# ディレクトリ）が変わっても同じ場所を指すようにするため。
# 相対パスのままだと、別ディレクトリから絶対パスで起動した場合や
# パッケージ化した場合に、あるはずのフォルダを見つけられない。
BASE_DIR = paths.BASE_DIR


def _enable_system_dpi_awareness() -> None:
    """Tk を作る前に Windows の DPI 対応を固定する。

    Tk は起動時の画面 DPI から scaling を決める。GDI surface のように
    ウィンドウ作成後に SetProcessDPIAware を呼ぶと、Tk は 96dpi のまま
    なのに OS は 120dpi として扱い、UI が小さくなる。プロセス開始前に
    一度だけ setting しておく（システム DPI 対応。per-monitor ではない）。
    """
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()
    except Exception as exc:  # pragma: no cover - OS 差
        logger.debug(f"DPI awareness を設定できませんでした: {exc}")


class _RightDockNotebookAdapter:
    """旧 ttk.Notebook API を RightDockShell へ橋渡しする薄いアダプタ。"""

    def __init__(self, dock: RightDockShell, tab_map: dict[str, str]) -> None:
        self._dock = dock
        self._tab_map = tab_map

    def select(self, tab: Any = None) -> str:
        if tab is None:
            return str(self._dock.pages.get(self._dock.active_tab, ""))
        key = self._tab_map.get(str(tab))
        if key is not None:
            self._dock.select(key)
        return str(self._dock.pages.get(self._dock.active_tab, ""))

    def tabs(self) -> tuple[str, ...]:
        return tuple(str(p) for p in self._dock.pages.values())

    def tab(self, _tab: Any, option: str | None = None, **_kw: Any) -> Any:
        if option == "state":
            return "normal"
        return ""

    def insert(self, _pos: Any, _tab: Any, **_kw: Any) -> None:
        return

    def forget(self, _tab: Any) -> None:
        return

    def hide(self, _tab: Any) -> None:
        return


class PokeControllerApp:
    """メインウィンドウ（組立専用・コンポジション構成）。

    画面の部品ごとの手順は ui/ の各 Panel インスタンス（camera / audio /
    serial / bcon / command / history / log / layout）が持つ。ここに残すのは
    起動の組み立て・パネル委譲・設定の出し入れ・終了処理だけ。
    """

    runner: CommandRunner
    _closing: bool
    layout_mode: tk.StringVar
    header_bar: HeaderBar
    status_bar: StatusBar
    preview_card: PreviewCard
    log_card: LogCard
    right_dock: RightDockShell
    profile_stripe: tk.Frame
    h_pane: ttk.PanedWindow
    left_pane: ttk.PanedWindow
    frame_1: tk.Frame
    tabs_scroll: Any
    setting_nb: Any
    tab_command: tk.Frame
    tab_controller: tk.Frame
    tab_serial: tk.Frame
    tab_device: tk.Frame
    setting_tab_height: Any
    _compact_active: bool
    _saved_std_geometry: str
    _control_scroll: ScrollableFrame
    _connect_scroll: ScrollableFrame
    _device_scroll: ScrollableFrame
    _theme_light_btn: tk.Button
    _theme_dark_btn: tk.Button
    _run_list_btn: tk.Button
    _run_history_btn: tk.Button

    def _init_panels(self) -> None:
        """各 UI パネルをコンポジションとして組み立てる。"""
        self.camera_panel = CameraPanel(
            root_provider=lambda: self.__dict__.get("root"),
            frame_provider=lambda: self.__dict__.get("frame_1"),
            preview_area_provider=lambda: self.__dict__.get("preview_area"),
            settings_provider=lambda: self.__dict__.get("settings"),
            serial_provider=lambda: self.serial,
            inbox_provider=lambda: self.__dict__.get("inbox"),
            setting_nb_provider=lambda: self.__dict__.get("setting_nb"),
            tab_audio_provider=lambda: self.__dict__.get("tab_audio"),
            tabs_scroll_provider=lambda: self.__dict__.get("tabs_scroll"),
            layout_mode_getter=lambda: str(self.layout_mode.get()),
            os_name=self.__dict__.get("os_name") or platform.system(),
            is_closing=lambda: self._closing,
            status_camera_setter=lambda text: (
                self.layout_panel.status_camera.set(text)
                if getattr(self.layout_panel, "status_camera", None) is not None
                else None
            ),
            on_setting_changed=self._on_setting_changed,
            on_apply_profile_color=lambda color: self.layout_panel.applyProfileColor(
                color
            ),
            on_apply_layout=lambda: self.layout_panel.apply_layout(),
            on_apply_content_minsize=self._apply_content_minsize,
            on_select_device_tab=lambda: self.select_tab("device"),
        )
        self.audio_panel = AudioPanel(
            audio_service_provider=lambda: self.audio_service,
            settings_provider=lambda: self.settings,
            root_provider=lambda: self.root,
            camera_name_getter=lambda: str(
                self.camera_panel.camera_name_fromDLL.get()
                if self.camera_panel.camera_name_fromDLL is not None
                else ""
            ),
            on_setting_changed=self._on_setting_changed,
            is_closing=lambda: self._closing,
        )
        self.controller_panel: ControllerPanel
        self.serial_panel: SerialPanel
        self.bcon_panel: BconPanel
        self.history_panel: HistoryPanel
        self.layout_panel: LayoutPanel
        self.serial_panel = SerialPanel(
            root_provider=lambda: self.__dict__.get("root"),
            settings_provider=lambda: self.__dict__.get("settings"),
            serial_provider=lambda: self.serial,
            runner_provider=lambda: self.runner,
            inbox_provider=lambda: self.__dict__.get("inbox"),
            transport_name_var=self.__dict__.get("transport_name"),
            arbitration_mode_var=self.__dict__.get("arbitration_mode"),
            arbitration_cb_provider=lambda: self.controller_panel.arbitration_cb,
            arbitration_hint_provider=lambda: self.controller_panel.arbitration_hint,
            os_name=self.__dict__.get("os_name") or platform.system(),
            is_closing=lambda: self._closing,
            keyboard_enabled_getter=lambda: bool(
                self.controller_panel.is_use_keyboard is not None
                and self.controller_panel.is_use_keyboard.get()
            ),
            gamepad_enabled_getter=lambda: bool(
                self.controller_panel.is_use_gamepad is not None
                and self.controller_panel.is_use_gamepad.get()
            ),
            on_setting_changed=self._on_setting_changed,
            on_update_title=self._update_title,
            on_refresh_bcon_tab=lambda: self.bcon_panel._refresh_bcon_tab(),
            on_select_bcon_tab=lambda: self.bcon_panel.select_bcon_tab(),
            on_refresh_bcon_controls=lambda: self.bcon_panel._refresh_bcon_controls(),
            on_set_manual_controls_pending=lambda pending: (
                self.controller_panel.set_manual_controls_pending(pending)
            ),
            on_update_controller_status=lambda: (
                self.controller_panel._update_controller_status()
            ),
            on_bind_keyboard_focus=lambda: (self.controller_panel._bindKeyboardFocus()),
            on_unbind_keyboard_focus=lambda: (
                self.controller_panel._unbindKeyboardFocus()
            ),
            on_activate_gamepad=lambda: self.controller_panel.activateGamepad(),
            on_clear_gamepad=lambda: self.controller_panel.clear_gamepad(),
            on_disable_manual_inputs=lambda: (
                self.controller_panel.disable_manual_inputs()
            ),
            on_open_serial_monitor=lambda: (
                self.__dict__["menu"].OpenSerialMonitor()
                if self.__dict__.get("menu") is not None
                and callable(getattr(self.__dict__["menu"], "OpenSerialMonitor", None))
                else None
            ),
        )
        self.controller_panel = ControllerPanel(
            root_provider=lambda: self.__dict__.get("root"),
            settings_provider=lambda: self.__dict__.get("settings"),
            serial_provider=lambda: self.serial,
            preview_provider=lambda: self.camera_panel.preview,
            camera_lf_provider=lambda: self.camera_panel.camera_lf,
            runner_provider=lambda: self.runner,
            tabs_scroll_provider=lambda: self.__dict__.get("tabs_scroll"),
            inbox_provider=lambda: self.__dict__.get("inbox"),
            status_input_provider=lambda: getattr(
                self.layout_panel, "status_input", None
            ),
            kb_window_active=self.__dict__.get("_kb_window_active"),
            gamepad_active=self.__dict__.get("_gamepad_active"),
            is_closing=lambda: self._closing,
            on_setting_changed=self._on_setting_changed,
            on_apply_arbitration=lambda: self.serial_panel.applyArbitration(),
            on_open_key_config=lambda: (
                self.__dict__["menu"].OpenKeyConfig()
                if self.__dict__.get("menu") is not None
                and callable(getattr(self.__dict__["menu"], "OpenKeyConfig", None))
                else None
            ),
        )
        self.command_panel = CommandPanel(
            root_provider=lambda: self.__dict__.get("root"),
            serial_provider=lambda: self.serial,
            runner_provider=lambda: self.runner,
            settings_provider=lambda: self.__dict__.get("settings"),
            camera_provider=lambda: self.camera_panel.camera,
            preview_provider=lambda: self.camera_panel.preview,
            audio_service_provider=lambda: self.audio_service,
            inbox_provider=lambda: self.__dict__.get("inbox"),
            command_stats_provider=lambda: self.command_stats,
            open_folder_img_provider=lambda: self.camera_panel.open_folder_img,
            tabs_scroll_provider=lambda: self.__dict__.get("tabs_scroll"),
            com_port_provider=lambda: self.serial_panel.com_port,
            com_port_name_provider=lambda: self.serial_panel.com_port_name,
            current_baud_rate=lambda: int(self.serial_panel._currentBaudRate()),
            os_name=self.__dict__.get("os_name") or platform.system(),
            on_setting_changed=self._on_setting_changed,
            on_update_title=self._update_title,
            on_refresh_history=lambda: self.history_panel.refresh_history_view(),
            on_update_history_buttons=lambda: (
                self.history_panel.update_history_buttons()
            ),
            on_refresh_connection_controls=lambda: (
                self.serial_panel._refresh_connection_controls()
            ),
            on_running_state_changed=self._on_running_state_changed,
            command_history_provider=lambda: self.command_history,
        )
        self.bcon_panel = BconPanel(
            serial_provider=lambda: self.serial,
            runner_busy=lambda: bool(self.runner.is_busy()),
            keyboard_enabled=lambda: bool(
                self.controller_panel.is_use_keyboard is not None
                and self.controller_panel.is_use_keyboard.get()
            ),
            transport_name_getter=lambda: str(self.transport_name.get()),
            inbox_provider=lambda: getattr(self, "inbox", None),
            on_emulate_role=self.controller_panel._set_controller_layout_choice,
            on_refresh_com_ports=self.serial_panel.refreshComPorts,
            viewport_provider=lambda: getattr(self, "tabs_scroll", None),
        )
        self.history_panel = HistoryPanel(
            runner_provider=lambda: self.runner,
            history_provider=lambda: self.command_history,
            py_map_provider=lambda: self.command_panel.py_map,
            mcu_map_provider=lambda: self.command_panel.mcu_map,
            on_start_play=self.command_panel.startPlay,
            on_stop_play=self.command_panel.stopPlay,
            on_select_command=self.command_panel.selectCommandByName,
            root_provider=lambda: self.root,
            notebook_provider=lambda: getattr(self, "setting_nb", None),
            command_tab_provider=lambda: getattr(self, "tab_command", None),
        )
        self.log_panel = LogPanel(
            root_provider=lambda: self.__dict__.get("root"),
            serial_provider=lambda: self.serial,
            settings_provider=lambda: self.__dict__.get("settings"),
            camera_provider=lambda: self.camera_panel.camera,
            preview_provider=lambda: self.camera_panel.preview,
            runner_provider=lambda: self.runner,
            on_setting_changed=self._on_setting_changed,
            on_pin_visibility=lambda opened: self.layout_panel.on_log_pin_visibility(
                opened
            ),
            on_video_stats=lambda fps: self.layout_panel.publishVideoStats(fps),
            is_closing=lambda: self._closing,
        )
        self.layout_panel = LayoutPanel(
            root_provider=lambda: self.__dict__.get("root"),
            frame_provider=lambda: self.__dict__.get("frame_1"),
            camera_lf_provider=lambda: self.camera_panel.camera_lf,
            preview_area_provider=lambda: self.__dict__.get("preview_area"),
            preview_provider=lambda: self.camera_panel.preview,
            tabs_scroll_provider=lambda: self.__dict__.get("tabs_scroll"),
            log_area_provider=lambda: self.log_panel.log_area,
            pane_arranger_provider=lambda: self.__dict__.get("_pane_arranger"),
            serial_provider=lambda: self.serial,
            runner_provider=lambda: self.runner,
            settings_provider=lambda: self.__dict__.get("settings"),
            profile_getter=lambda: self.profile,
            running_command_getter=lambda: self._running_command,
            paused_getter=lambda: self._paused,
            show_mode_getter=lambda: str(
                self.camera_panel.show_mode.get()
                if self.camera_panel.show_mode is not None
                else ""
            ),
            show_size_getter=lambda: str(
                self.camera_panel.show_size.get()
                if self.camera_panel.show_size is not None
                else ""
            ),
            transport_name_getter=lambda: str(self.transport_name.get()),
            selected_command_getter=self._current_selected_command_name,
            start_button_provider=lambda: self.command_panel.startButton,
            pause_button_provider=lambda: self.command_panel.pauseButton,
            on_stop_play=self.command_panel.stopPlay,
            on_open_command_palette=self.command_panel.openCommandPalette,
            on_apply_preview_layout=self.camera_panel._apply_preview_layout,
            on_apply_content_minsize=self._apply_content_minsize,
            on_set_log_pin_tab_mode=self.log_panel.setLogPinTabMode,
            on_setting_changed=self._on_setting_changed,
            header_provider=lambda: None,
            theme_manager_provider=lambda: self.__dict__.get("theme_manager"),
        )
        self._panels: tuple[Any, ...] = (
            self.camera_panel,
            self.audio_panel,
            self.serial_panel,
            self.controller_panel,
            self.bcon_panel,
            self.command_panel,
            self.history_panel,
            self.log_panel,
            self.layout_panel,
        )
        self._settings_panels: tuple[SettingsAwarePanel, ...] = (
            self.camera_panel,
            self.controller_panel,
            self.serial_panel,
            self.audio_panel,
            self.log_panel,
        )
        self._closable_panels: tuple[ClosablePanel, ...] = (
            self.log_panel,
            self.command_panel,
            self.audio_panel,
            self.history_panel,
            self.serial_panel,
        )

    def _build_app_actions(self) -> AppActions:
        """Menubar へ渡す型付きアクション束を組む。"""
        return AppActions(
            save_capture=self.camera_panel.saveCapture,
            open_capture_dir=self.camera_panel.OpenCaptureDir,
            start_command=self.command_panel.StartCommandWithF6,
            stop_command=self.command_panel.StopCommandWithEsc,
            pause_command=self.command_panel.PauseCommandWithF7,
            reload_command=self.command_panel.ReloadCommandWithF5,
            open_command_palette=self.command_panel.openCommandPalette,
            open_command_dir=self.command_panel.OpenCommandDir,
            apply_layout=self.layout_panel.applyLayout,
            apply_arrangement=self.layout_panel.applyArrangement,
            apply_status_item=self.layout_panel.applyStatusItem,
            set_pane_visible=self.layout_panel.setPaneVisible,
            reset_pane_sashes=self.layout_panel.resetPaneSashes,
            reload_serial_port=self.serial_panel.reloadSerialPort,
            refresh_com_ports=self.serial_panel.refreshComPorts,
            inactivate_serial=self.serial_panel.inactivateSerial,
            open_camera=self.camera_panel.openCamera,
            reload_audio=self.audio_panel.reloadAudio,
            select_bcon_tab=self.bcon_panel.select_bcon_tab,
            apply_input_log_settings=self.serial_panel._apply_input_log_settings,
            apply_display_settings=self._apply_display_settings,
            reload_commands=self.command_panel.reloadCommands,
            exit_app=self.exit,
        )

    def __init__(
        self,
        master: Tk | None = None,
        profile: str = "",
        transport: str = "",
        control_api: bool = False,
        control_api_write: bool = False,
        control_api_direct_input: bool = False,
    ) -> None:
        """profile を渡すと設定・共有メモリを分けて並列起動できる。

        transport は通信方式のプリセット名。
          起動引数（--transport）から渡す。空なら settings.ini の
          [Transport] name を使う。引数のほうが強い（その場かぎりで
          試したいときに、設定を書き換えずに済ませるため）。
        """
        if master is None:
            _enable_system_dpi_awareness()
            master = Tk()
        self.root = master
        # 起動引数で指定された通信方式。設定より優先する
        self._transport_override = str(transport).strip()
        # どの台のウィンドウか一目で分かるようタイトルに出す。
        # 'default' は未指定（settings.ini）と同一視し、settings.default.ini の誤生成を防ぐ。
        cleaned_profile = Settings.GuiSettings.sanitize_profile(profile)
        self.profile = "" if cleaned_profile.lower() == "default" else cleaned_profile
        legacy_default_ini = os.path.join(BASE_DIR, "settings.default.ini")
        if os.path.isfile(legacy_default_ini):
            logger.warning(
                "旧形式の settings.default.ini が残っています。"
                "現在は settings.ini に統一されているため、必要な設定を移行のうえ削除してください。"
            )
        # 報告窓のために版情報を持たせる。ui 側から Window 本体を
        # import せずに済ませるため（循環防止）。
        self.app_name = NAME
        self.app_version = VERSION
        self._running_command = ""  # タイトルに出す実行中コマンド名
        self._paused = False  # 一時停止中か（タイトル表示に使う）
        self.root.title(f"{NAME} {VERSION}")  # UI 構築後に詳細版へ更新する

        self._init_panels()
        self._init_state()
        self.theme_manager = ThemeManager(self.root, DEFAULT_THEME)
        self.theme_manager.apply(DEFAULT_THEME)
        self.theme_manager.subscribe(
            lambda _p, _m: self.layout_panel.apply_theme_colors()
        )
        # 裏スレッドからの受け渡し箱。ワーカーは積むだけにし、取り出しは
        # GUI スレッドが行う。_build_ui が起動するパッド列挙などの
        # ワーカーも使うため、UI 構築より先に作る。
        self.inbox = UiInbox()
        self._inbox_after_id: str | None = None
        self._build_ui()

        # 標準出力をログエリアにリダイレクト
        sys.stdout = LogPane.QueueStdoutRedirector(self.log_panel.logArea)
        # logger の ERROR 以上もログ欄へ（ファイルにしか出ず、画面では
        # 「止まった」としか分からなかった失敗を見せる）。print と同じ
        # 失敗を二重に出す箇所は logger.bind(gui=False) で外す。
        logger.add(
            LogPane.logger_sink,
            level="ERROR",
            format="{message}",
            filter=lambda record: record["extra"].get("gui", True),
        )
        self.log_panel.start_pump()
        self.loadSettings()
        self._apply_settings_to_widgets()
        self.camera_panel._setup_camera_name()

        self.camera_panel._start_camera()
        self.audio_panel.start()
        self.serial_panel._subscribe_connection_state()
        self.serial_panel._start_serial()
        self.camera_panel._build_preview()
        self._update_title()

        self.command_panel.loadCommands()
        self.command_panel.bind_keys()

        self.mainwindow = self.frame_1
        self.root.protocol("WM_DELETE_WINDOW", self.exit)
        # _build_preview が済んでいるため、ここでは必ずある。
        if self.camera_panel.preview is None:
            raise RuntimeError("preview is not built")

        self.actions = self._build_app_actions()
        self.menu = PokeController_Menubar(self, actions=self.actions)
        # ネイティブ Win32 メニューバーは載せず、ツール ▾ メニューへ統合する
        populate_tools_menu_from_menubar(
            self.header_bar.tools_menu,
            self.menu,
            theme_var=self.theme_var,
            on_set_theme=self.set_theme,
            on_open_filter=self.camera_panel.openFilterDialog,
        )
        self.root.bind("<Control-Shift-M>", lambda _e: self.toggle_compact_mode())
        self.root.bind("<Control-Shift-m>", lambda _e: self.toggle_compact_mode())
        self.root.bind("<Configure>", self._on_shell_configure, add="+")
        # プレビュー初期モードを実設定へ同期（既定は fit = 自動 (16:9)）
        self._sync_preview_size_var()
        self.layout_panel._apply_layout()
        self._apply_content_minsize()
        self.root.geometry("1280x760")
        self.root.after(60, self._apply_initial_sashes)
        self._resize_freeze = ResizeFreeze(self.root, self.frame_1)
        self.camera_panel.preview.startCapture()
        self._start_inbox_pump()
        self._control_server: Any = None
        self._control_adapter: Any = None
        if control_api or control_api_write or control_api_direct_input:
            self._start_control_api(
                enable_write=bool(control_api_write or control_api_direct_input),
                allow_direct_input=bool(control_api_direct_input),
            )

    def _start_control_api(
        self,
        *,
        enable_write: bool = False,
        allow_direct_input: bool = False,
    ) -> None:
        """オプトイン Local Control API を起動する（累積階層: direct_input ⊃ write ⊃ readonly）。"""
        try:
            from pokecon.app.control_adapter import AppControlAdapter
            from pokecon.runtime.blockly import get_shared_blockly_stack
            from pokecon.runtime.control_server import ControlServer

            adapter = AppControlAdapter(self, base_dir=BASE_DIR)
            stack = get_shared_blockly_stack(BASE_DIR)
            adapter.set_blockly_stack(stack)
            stack.trial_manager.set_bridge(adapter.make_blockly_trial_bridge())
            server = ControlServer(
                adapter,
                base_dir=BASE_DIR,
                profile=self.profile,
                write_provider=adapter
                if (enable_write or allow_direct_input)
                else None,
                allow_direct_input=bool(allow_direct_input),
                blockly_stack=stack,
            )
            server.start()
            self._control_adapter = adapter
            self._control_server = server
        except Exception as exc:
            logger.warning(f"Local Control API の起動に失敗しました: {exc}")

    def _start_inbox_pump(self) -> None:
        """裏からの受け渡しを取り出し始める（GUI スレッド）。"""
        self._pump_inbox()

    def _pump_inbox(self) -> None:
        """溜まった受け渡しを実行し、次の周期を予約する。

        _closing が立ったら再予約しない（終了処理の邪魔をしない）。
        """
        self._inbox_after_id = None
        if self._closing:
            return
        try:
            self.inbox.drain()
        finally:
            if not self._closing:
                self._inbox_after_id = self.root.after(16, self._pump_inbox)

    # ------------------------------------------------------------------
    # 状態
    # ------------------------------------------------------------------

    def _init_state(self) -> None:
        # Baud Rate は画面から変えられないようにしている（意図的な制限）。
        self.baud_rate_state = "disabled"
        self.os_name = platform.system()

        self.controller = AppController(
            app_name=NAME,
            app_version=VERSION,
            profile=self.profile,
            transport_override=self._transport_override,
            base_dir=BASE_DIR,
            notify_user=print,
            input_log_emit=LogPane.emitInputLog,
        )
        self.audio_service = self.controller.audio_service
        # 窓のフォーカス有無（キーボード操作の門）。pynput は OS 全体の
        # 打鍵を拾うため、Listener 側では窓内外を区別できない。別スレッド
        # から Tk を触れないので、GUI 側が Event へ写し、述語だけ渡す。
        # ControllerPanel は _init_state より先に作られるため、ここで実体を共有する。
        self._kb_window_active = self.controller.kb_window_active
        self._gamepad_active = self.controller.gamepad_active
        self.controller_panel._kb_window_active = self._kb_window_active
        self.controller_panel._gamepad_active = self._gamepad_active
        self.serial = self.controller.serial
        self.serial.prefetch_code_version()
        # いま使っている通信方式の名前（画面表示と保存に使う）
        self.transport_name = tk.StringVar()
        self.serial_panel.transport_name = self.transport_name
        # 入力の優先付けの設定（画面表示と保存に使う）。
        #   実体は送信側が持つ。ここは画面の選択値だけを持つ。
        self.arbitration_mode = tk.StringVar()
        self.serial_panel.arbitration_mode = self.arbitration_mode
        # 使用履歴（実行回数 / 最終実行日時）。書き出しは終了時に1回だけ
        self.command_stats: dict[str, dict] = self.controller.command_stats
        # 実行履歴（1 回の実行 = 1 行）。履歴タブに新しい順で出す。
        self.command_history: list[CommandHistory.HistoryEntry] = (
            self.controller.command_history
        )
        # 実行の状態機械。タイマーは root.after で GUI スレッドへ回し、
        # 見た目の反映は合図（command_panel._apply_runner_state）で受ける。
        self.runner = CommandRunner(
            stats=self.command_stats,
            schedule=self.root.after,
            cancel=self.root.after_cancel,
            notify_user=print,
            on_state_changed=lambda: self.command_panel._apply_runner_state(),
            on_list_refresh=lambda: self.command_panel._refresh_after_run(),
        )
        # 走行記録の受け先。SerialService が担い、runner が開始・終了で呼ぶ。
        # 記録の失敗で実行は壊さない（runner・service 側で握る）。
        self.runner.set_diag(self.serial, self.profile)

        # 記録中の通常コマンドの開始拒否。判定は編集側の記録を見る。
        # ui への直参照は作らず、遅延読みで循環を避ける（runner は ui を
        # 知らない。Window が両者をつなぐ）。
        def _recording_now() -> bool:
            try:
                from pokecon.ui.blockly import launcher as blockly_launcher

                return bool(blockly_launcher.is_blockly_recording())
            except Exception:
                return False

        self.runner.set_record_guard(_recording_now)
        # 履歴の受け先。開始・終了で 1 行ずつ積む。渡さなければ残さない。
        self.runner.set_history(
            self.command_history, lambda cmd: self.command_panel._commandKind(cmd)
        )
        self._closing = False
        self._exit_requested = False
        self._exit_phase = "idle"
        self._exit_retry_after_id: str | None = None
        self._exit_preview_retries = 0
        self._exit_surface_abandoned = False
        # ウィンドウのレイアウト（standard / compact / preview）と
        # プロファイルの色。どちらも起動時は既定値で置き、設定を流し込む
        # 段階（_apply_settings_to_widgets）で設定値へ書き換える。
        # _build_preview が _apply_preview_layout を呼ぶため、
        # どちらの変数もそれより前に存在している必要がある。
        self.layout_mode = tk.StringVar(value=DEFAULT_LAYOUT)
        self.profile_color = tk.StringVar(value="")
        self.theme_var = tk.StringVar(value=DEFAULT_THEME)
        # 欄の並べ方と、設定タブ・ログの表示/非表示（折りたたみ）。
        self.arrangement = tk.StringVar(value=DEFAULT_ARRANGEMENT)
        self.show_tabs_pane = tk.BooleanVar(value=True)
        self.show_log_pane = tk.BooleanVar(value=True)
        self.layout_panel.init_vars(
            layout_mode=self.layout_mode,
            profile_color=self.profile_color,
            arrangement=self.arrangement,
            show_tabs_pane=self.show_tabs_pane,
            show_log_pane=self.show_log_pane,
        )
        self._sash_after_id: Any = None
        self._sash_restore_attempts = 0

    def _on_running_state_changed(self, command_name: str, paused: bool) -> None:
        self._running_command = command_name
        self._paused = paused

    def _current_selected_command_name(self) -> str:
        return self.command_panel.selected_command_name()

    @property
    def camera(self) -> Any:
        return self.camera_panel.camera

    @property
    def preview(self) -> Any:
        return self.camera_panel.preview

    @property
    def show_mode(self) -> Any:
        return self.camera_panel.show_mode

    @property
    def show_size(self) -> Any:
        return self.camera_panel.show_size

    @property
    def fps(self) -> Any:
        return self.camera_panel.fps

    @property
    def renderer(self) -> Any:
        return self.camera_panel.renderer

    @property
    def transport_cb(self) -> Any:
        return self.serial_panel.transport_cb

    @property
    def ser(self) -> Any:
        """送り先。実体は serial サービスが持つ。

        Menubar や ControllerGUI が読む覗き窓。書き換えは
        サービスの手順（接続・切断・切替）を通すこと。
        """
        return self.serial.sender

    @property
    def keyboard(self) -> Any:
        """キーボード操作の実体。実体は serial サービスが持つ。

        Menubar が読む覗き窓。寿命管理はサービスが行う。
        """
        return self.serial.keyboard

    # ------------------------------------------------------------------
    # UI 構築
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        pal = self.theme_manager.palette
        self._compact_active = False
        self._saved_std_geometry = "1280x760"
        prof_name = self.profile if self.profile else "既定"
        prof_color = self.profile_color.get() or pal["accent"]

        # 上端 3px プロファイル色帯（両モード共通）
        self.profile_stripe = tk.Frame(self.root, bg=prof_color, height=3)
        self.profile_stripe.pack(fill="x", side="top")

        # 単一 40px コマンドヘッダ（ネイティブ Win32 メニューバーなし）
        self.header_bar = HeaderBar(
            self.root,
            pal,
            profile_name=prof_name,
            profile_color=prof_color,
            on_open_palette=self.command_panel.openCommandPalette,
            on_start_stop=self._header_start_stop,
            on_pause=self.command_panel.PauseCommandWithF7,
            on_open_blockly=lambda: (
                self.menu.OpenBlocklyEditor()
                if getattr(self, "menu", None) is not None
                else None
            ),
            on_toggle_compact=self.toggle_compact_mode,
            on_select_device_tab=lambda: self.select_tab("device"),
        )
        self.header_bar.pack(side="top", fill="x")

        # 下部 26px ステータスバー
        self.status_bar = StatusBar(self.root, pal)
        self.status_bar.pack(side="bottom", fill="x")

        # メインワークスペース（薄いスレート背景＋カード群）
        self.frame_1 = tk.Frame(
            self.root, bg=pal["bg_root"], bd=0, highlightthickness=0
        )
        self.frame_1.pack(expand=True, fill="both", side="top", padx=6, pady=6)

        self.h_pane = ttk.PanedWindow(
            self.frame_1, orient="horizontal", style="App.TPanedwindow"
        )
        self.h_pane.pack(fill="both", expand=True)

        self.left_pane = ttk.PanedWindow(
            self.h_pane, orient="vertical", style="App.TPanedwindow"
        )

        # 左上: 映像プレビューカード（標準バー＋コンパクト上下バー内蔵）
        self.preview_card = PreviewCard(
            self.left_pane,
            pal,
            profile_name=prof_name,
            profile_color=prof_color,
            on_toggle_render=self._toggle_preview_render,
            on_size_selected=self._on_preview_size_selected,
            on_open_filter=self.camera_panel.openFilterDialog,
            on_disable_filter=self.camera_panel._disable_preview_filter,
            on_save_capture=self.camera_panel.saveCapture,
            on_open_capture_dir=self.camera_panel.OpenCaptureDir,
            on_exit_compact=self.toggle_compact_mode,
            on_compact_start_stop=self._header_start_stop,
            on_compact_pause=self.command_panel.PauseCommandWithF7,
            on_compact_toggle_mute=self._toggle_audio_monitor_mute,
        )
        self.preview_area = self.preview_card.body
        self.camera_panel.build_frame(self.preview_area)
        self.camera_panel.enable_clean_chrome(
            on_filter_changed=self.preview_card.set_filter_on,
            on_preview_changed=self.preview_card.set_render_on,
        )

        # 左下: ログカード（上部タブ＋件数バッジ＋検索バー）
        self._log_search_proxy = tk.StringVar(value="")
        self._log_card_host = tk.Frame(
            self.left_pane,
            bg=pal["bg_card"],
            highlightthickness=1,
            highlightbackground=pal["border"],
        )
        log_tmp = self.log_panel.build(self._log_card_host)
        self.log_card = LogCard(
            self._log_card_host,
            pal,
            group_var=self.log_panel.log_group_similar,
            wrap_var=self.log_panel.log_wrap,
            input_log_var=self.log_panel.show_input_log,
            search_var=self._log_search_proxy,
            on_switch_tab=self.log_panel.switch_clean_tab,
            on_jump_severity=self.log_panel._on_problem_button,
            on_search_step=self._clean_log_search_step,
            on_toggle_group=self.log_panel._apply_log_view_settings,
            on_toggle_wrap=self.log_panel._apply_log_view_settings,
            on_toggle_input_log=self.log_panel._on_input_log_toggled,
            on_copy=lambda: self.log_panel._copy_text(
                self.log_panel._log_target.text.get("1.0", "end-1c")
            ),
            on_save=lambda: self.log_panel._log_status(
                "ログは log/ ディレクトリへ自動記録されています"
            ),
            on_clear=self._clean_log_clear,
        )
        self.log_card.configure(highlightthickness=0)
        self.log_card.body.destroy()
        self.log_card.pack(side="top", fill="x")
        self.log_panel.enable_clean_chrome(self.log_card)
        log_tmp.pack(side="top", fill="both", expand=True)
        self._log_area_widget = log_tmp
        self.left_pane.add(self.preview_card, weight=3)
        self.left_pane.add(self._log_card_host, weight=1)
        self._log_search_proxy.trace_add("write", self._on_clean_log_search_changed)

        # 右ドック: カスタム 4 タブ（実行 / 操作 / 接続 / 機器）
        self._build_setting_tabs()
        self._build_run_tab_contents()
        self._build_control_tab_contents()
        self._build_connect_tab_contents()
        self._build_device_tab_contents()

        self.h_pane.add(self.left_pane, weight=3)
        self.h_pane.add(self.right_dock, weight=0)

        self._pane_arranger: Any = None
        self.layout_panel.build()
        self.layout_panel.enable_clean_shell(
            on_status=self._on_clean_status,
            on_layout=self._on_clean_layout,
            on_profile_color=self._on_clean_profile_color,
        )

        # テーマ購読（全コンポーネントを in-place 更新・HWND 再生成ゼロ）
        self.theme_manager.subscribe(self._apply_clean_theme)
        self.theme_manager.subscribe(self.camera_panel.apply_theme)
        self.theme_manager.subscribe(self.log_panel.apply_theme)
        self.theme_manager.subscribe(self.audio_panel.apply_theme)
        if getattr(self.controller_panel, "controller_dock", None) is not None:
            self.theme_manager.subscribe(
                self.controller_panel.controller_dock.apply_theme
            )
            self.controller_panel.controller_dock.apply_theme(
                pal, self.theme_manager.mode
            )
        self.camera_panel.apply_theme(pal, self.theme_manager.mode)
        self.log_panel.apply_theme(pal, self.theme_manager.mode)
        self.audio_panel.apply_theme(pal, self.theme_manager.mode)
        self._control_scroll.apply_theme(pal)
        self._connect_scroll.apply_theme(pal)
        self._device_scroll.apply_theme(pal)
        self.root.configure(bg=pal["bg_root"])
        self.root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)

    def _sync_log_area_bounds(self) -> None:
        """log_area は _log_card_host 内に pack 済みのため同期不要。"""
        return

    def _on_clean_log_search_changed(self, *_args: Any) -> None:
        val = self._log_search_proxy.get()
        if val == "ログ検索...":
            val = ""
        if self.log_panel.log_search_var is not None:
            self.log_panel.log_search_var.set(val)

    def _clean_log_search_step(self, backwards: bool) -> None:
        self._on_clean_log_search_changed()
        self.log_panel._log_find_step(backwards)

    def _clean_log_clear(self) -> None:
        target = self.log_panel._log_target
        if target is self.log_panel.inputView:
            self.log_panel._clear_view(target)
        elif target is self.log_panel.pinTabView:
            self.log_panel._clear_pins()
        else:
            self.log_panel.clearLog()

    def _sync_preview_size_var(self) -> None:
        """camera_panel の表示モード・サイズをプレビュー上バーの表示へ揃える。"""
        preview_card = getattr(self, "preview_card", None)
        if preview_card is None:
            return
        show_mode = getattr(self.camera_panel, "show_mode", None)
        show_size = getattr(self.camera_panel, "show_size", None)
        cur_mode = str(show_mode.get() if show_mode is not None else "fit") or "fit"
        if cur_mode == "fixed":
            cur_sz = str(show_size.get() if show_size is not None else "640x360")
            preview_card.size_var.set((cur_sz or "640x360").replace("x", "×"))
        else:
            preview_card.size_var.set("自動 (16:9)")

    def _apply_display_settings(
        self,
        mode: str,
        size: str,
        color: str | None = None,
        fps: str | None = None,
        renderer: str | None = None,
    ) -> None:
        """表示設定ダイアログの適用後にプレビュー上バーの表示も同期する。"""
        self.camera_panel.applyDisplaySettings(
            mode, size, color=color, fps=fps, renderer=renderer
        )
        self._sync_preview_size_var()

    def _toggle_preview_render(self) -> None:
        view = self.camera_panel.is_show_realtime_view
        if view is not None:
            view.set(not bool(view.get()))
            self.camera_panel._on_preview_toggled()
            self.preview_card.set_render_on(bool(view.get()))

    def _on_preview_size_selected(self, label: str) -> None:
        if label.startswith("自動"):
            cur_size = (
                self.camera_panel.show_size.get()
                if self.camera_panel.show_size is not None
                else "640x360"
            )
            self.camera_panel.applyDisplaySettings(mode="fit", size=cur_size)
            return
        size = label.replace("×", "x")
        self.camera_panel.applyDisplaySettings(mode="fixed", size=size)
        # 固定サイズが現在のプレビュー枠に収まらない場合、ウィンドウも広げる（画面上限内）。
        try:
            pw_s, ph_s = size.split("x", 1)
            pw, ph = int(pw_s), int(ph_s)
            right_w = max(340, int(self.right_dock.winfo_width() or 430))
            log_h = max(180, int(self._log_card_host.winfo_height() or 220))
            scr_w = int(self.root.winfo_screenwidth()) - 40
            scr_h = int(self.root.winfo_screenheight()) - 80
            target_w = min(scr_w, max(MIN_WINDOW_WIDTH, pw + right_w + 36))
            target_h = min(scr_h, max(MIN_WINDOW_HEIGHT, ph + log_h + 120))
            if not self._compact_active:
                self.root.geometry(f"{target_w}x{target_h}")
                self.root.after(40, self._apply_initial_sashes)
        except (ValueError, tk.TclError):
            pass

    def _toggle_audio_monitor_mute(self) -> None:
        var = getattr(self.audio_panel, "audio_monitor", None)
        if var is not None:
            new_val = not bool(var.get())
            var.set(new_val)
            self.audio_panel._onMonitorToggled()
            self.preview_card.set_muted(not new_val)

    def _on_clean_status(
        self,
        *,
        bar_view: Any,
        connection: Any,
        cmd_state: Any,
        device_text: str,
        selected_command: str,
    ) -> None:
        pal = self.theme_manager.palette
        if cmd_state.is_paused:
            state_key = "paused"
            pill_txt = "⏸ 一時停止"
        elif cmd_state.is_busy:
            state_key = "running"
            pill_txt = f"● 実行中: {cmd_state.command_name[:12]}"
        else:
            state_key = "idle"
            pill_txt = "■ 待機中"
        self.header_bar.set_run_state(state_key, pill_txt)
        self.preview_card.set_run_state(
            state_key, pill_txt, selected_command or "（未選択）"
        )
        self.status_bar.sb_run.configure(
            text=pill_txt,
            fg=pal["success"]
            if state_key == "running"
            else (pal["warn"] if state_key == "paused" else pal["text_secondary"]),
        )
        self.status_bar.set_selected_command(selected_command)
        conn_fg = (
            pal["success"]
            if getattr(connection, "opened", False)
            else (
                pal["danger"]
                if getattr(connection, "phase", "") == "failed"
                else pal["text_muted"]
            )
        )
        self.status_bar.sb_conn.configure(
            text=f"🔌 {device_text.replace('送信先: ', '')}", fg=conn_fg
        )
        # BCON 接続時のみプレイヤー LED（1P〜8P）をステータスバーへ出す。
        lamps: tuple[bool, bool, bool, bool] | None = None
        player_num: int | None = None
        if getattr(connection, "opened", False) and self.serial.uses_bcon(
            self.transport_name.get()
        ):
            from pokecon.domain.bcon_status import (
                decode_player_lamp,
                decode_player_number,
                is_bcon_link_active,
            )

            st = getattr(connection, "status", None)
            flags = st[0] if st else None
            pi = getattr(connection, "player_info", b"")
            if pi and is_bcon_link_active(flags):
                lamps = decode_player_lamp(pi[0])
                player_num = decode_player_number(pi[0])
            else:
                lamps = (False, False, False, False)
        self.status_bar.set_bcon_lamps(lamps, player_num)
        kb_on = bool(
            getattr(self.controller_panel, "is_use_keyboard", None) is not None
            and self.controller_panel.is_use_keyboard.get()
        )
        pad_on = bool(
            getattr(self.controller_panel, "is_use_gamepad", None) is not None
            and self.controller_panel.is_use_gamepad.get()
        )
        self.status_bar.sb_input.configure(
            text=f"⌨ キー{'ON' if kb_on else 'OFF'} / パッド{'ON' if pad_on else 'OFF'}"
        )
        cam_txt = ""
        if getattr(self.layout_panel, "status_camera", None) is not None:
            cam_txt = str(self.layout_panel.status_camera.get() or "")
        fps_txt = ""
        if getattr(self.layout_panel, "status_fps", None) is not None:
            fps_txt = str(self.layout_panel.status_fps.get() or "")
        cam_display = " ".join(p for p in (cam_txt, fps_txt) if p) or "カメラ待機中"
        self.status_bar.sb_cam.configure(text=f"📷 {cam_display}")
        mon_on = bool(
            getattr(self.audio_panel, "audio_monitor", None) is not None
            and self.audio_panel.audio_monitor.get()
        )
        self.status_bar.sb_audio.configure(
            text=f"🔊 モニター {'ON' if mon_on else 'OFF'}"
        )
        self.preview_card.set_muted(not mon_on)

    def _on_clean_layout(self, layout_val: str) -> None:
        want_compact = layout_val == "compact"
        if want_compact == self._compact_active:
            return
        self._compact_active = want_compact
        if want_compact:
            self._saved_std_geometry = self.root.geometry()
            self.header_bar.pack_forget()
            self.status_bar.pack_forget()
            try:
                self.h_pane.forget(self.right_dock)
            except tk.TclError:
                pass
            try:
                self.left_pane.forget(self._log_card_host)
            except tk.TclError:
                pass
            self.frame_1.pack_configure(padx=0, pady=0)
            self.preview_card.set_compact(True)
            self.root.geometry("420x300")
        else:
            self.preview_card.set_compact(False)
            self.frame_1.pack_configure(padx=6, pady=6)
            self.header_bar.pack(side="top", fill="x", before=self.frame_1)
            self.status_bar.pack(side="bottom", fill="x", before=self.frame_1)
            try:
                self.left_pane.add(self._log_card_host, weight=1)
            except tk.TclError:
                pass
            try:
                self.h_pane.add(self.right_dock, weight=0)
            except tk.TclError:
                pass
            if self._saved_std_geometry:
                self.root.geometry(self._saved_std_geometry)
            self.root.after(60, self._apply_initial_sashes)
            self.root.after(180, self._apply_initial_sashes)

    def _on_clean_profile_color(self, color: str) -> None:
        pal = self.theme_manager.palette
        use_color = color or pal["accent"]
        self.profile_stripe.configure(bg=use_color)
        prof_name = self.profile if self.profile else "既定"
        self.header_bar.set_profile(prof_name, use_color)
        self.preview_card.set_profile(prof_name, use_color)

    def _apply_initial_sashes(self) -> None:
        if self._compact_active:
            return
        w = self.h_pane.winfo_width()
        h = self.left_pane.winfo_height()
        if w > 400:
            target_r = 340 if w < 1020 else (430 if w < 1460 else 455)
            right_w = min(target_r, max(280, w - 380))
            try:
                self.right_dock.configure(width=right_w)
                self.h_pane.sashpos(0, max(360, w - right_w))
            except tk.TclError:
                pass
        if h > 300:
            log_h = 185 if h < 600 else (200 if h < 760 else 225)
            try:
                self.left_pane.sashpos(0, max(240, h - log_h))
            except tk.TclError:
                pass

    def _on_shell_configure(self, event: Any) -> None:
        if event.widget is not self.root or self._compact_active:
            return
        self.header_bar.set_narrow(event.width < 1060)
        if abs(event.width - getattr(self, "_last_shell_w", 0)) >= 120:
            self._last_shell_w = event.width
            old_id = getattr(self, "_sash_after_id", None)
            if old_id is not None:
                try:
                    self.root.after_cancel(old_id)
                except tk.TclError:
                    pass
            self._sash_after_id = self.root.after(40, self._apply_initial_sashes)

    def _apply_clean_theme(self, pal: dict[str, str], mode: str) -> None:
        self.root.configure(bg=pal["bg_root"])
        self.frame_1.configure(bg=pal["bg_root"])
        self.header_bar.apply_theme(pal)
        self.status_bar.apply_theme(pal)
        self.preview_card.apply_theme(pal)
        self._log_card_host.configure(
            bg=pal["bg_card"], highlightbackground=pal["border"]
        )
        self.log_card.apply_theme(pal)
        self.right_dock.apply_theme(pal)
        self._control_scroll.apply_theme(pal)
        self._connect_scroll.apply_theme(pal)
        self._device_scroll.apply_theme(pal)
        retheme_tree(self.tab_command, pal)
        apply_btn_variant(
            self._theme_light_btn, pal, "chip_on" if mode == "light" else "chip"
        )
        apply_btn_variant(
            self._theme_dark_btn, pal, "chip_on" if mode == "dark" else "chip"
        )
        self.set_run_subview(getattr(self, "_run_subview", "list"))
        self._sync_log_area_bounds()

    def _build_run_tab_contents(self) -> None:
        """実行タブ内に『スクリプト一覧 / 実行履歴』切替を組む（ScrollHost なし）。"""
        pal = self.theme_manager.palette
        bar = tk.Frame(self.tab_command, bg=pal["bg_panel"])
        register_role(bar, "panel_bg")
        bar.pack(side="top", fill="x", padx=8, pady=(8, 4))
        self._run_subview = "list"

        self._run_list_btn = mk_btn(
            bar,
            "📜 スクリプト一覧",
            lambda: self.set_run_subview("list"),
            pal,
            variant="chip_on",
            padx=7,
            pady=2,
            font=FONT_UI_SM,
        )
        self._run_list_btn.pack(side="left", padx=(0, 4))
        self._run_history_btn = mk_btn(
            bar,
            "🕘 実行履歴",
            lambda: self.set_run_subview("history"),
            pal,
            variant="chip",
            padx=7,
            pady=2,
            font=FONT_UI_SM,
        )
        self._run_history_btn.pack(side="left")

        mk_btn(
            bar,
            "📂",
            self.command_panel.OpenCommandDir,
            pal,
            variant="default",
            padx=6,
            pady=2,
            font=FONT_UI_SM,
        ).pack(side="right")
        mk_btn(
            bar,
            "↻ F5",
            self.command_panel.reloadCommands,
            pal,
            variant="default",
            padx=6,
            pady=2,
            font=FONT_UI_SM,
        ).pack(side="right", padx=(0, 4))

        self.run_list_host = tk.Frame(self.tab_command, bg=pal["bg_panel"])
        register_role(self.run_list_host, "panel_bg")
        self.run_history_host = tk.Frame(self.tab_command, bg=pal["bg_panel"])
        register_role(self.run_history_host, "panel_bg")
        self.tab_history = self.run_history_host
        self.run_list_host.pack(side="top", fill="both", expand=True)

        self.command_panel.build(self.run_list_host, viewport=self.right_dock)
        self.history_panel.build(self.run_history_host, viewport=self.right_dock)
        self.theme_manager.subscribe(self.command_panel.apply_theme)
        self.theme_manager.subscribe(self.history_panel.apply_theme)
        self.command_panel.apply_theme(pal, self.theme_manager.mode)
        self.history_panel.apply_theme(pal, self.theme_manager.mode)

    def set_run_subview(self, view: str) -> None:
        """実行タブ内の表示（list / history）を切り替える。"""
        pal = self.theme_manager.palette
        target = "history" if view == "history" else "list"
        self._run_subview = target
        if target == "history":
            self.run_list_host.pack_forget()
            self.run_history_host.pack(side="top", fill="both", expand=True)
            apply_btn_variant(self._run_list_btn, pal, "chip")
            apply_btn_variant(self._run_history_btn, pal, "chip_on")
            self.history_panel.refresh_history_view()
        else:
            self.run_history_host.pack_forget()
            self.run_list_host.pack(side="top", fill="both", expand=True)
            apply_btn_variant(self._run_list_btn, pal, "chip_on")
            apply_btn_variant(self._run_history_btn, pal, "chip")

    def _build_control_tab_contents(self) -> None:
        """操作タブ: ScrollableFrame ＋ 白カードで手動入力・仮想コントローラ・ジャイロを収納。"""
        pal = self.theme_manager.palette
        self._control_scroll = ScrollableFrame(self.tab_controller, pal)
        self._control_scroll.pack(fill="both", expand=True)
        body = self._control_scroll.body
        sp = tk.Frame(body, bg=pal["bg_panel"], height=8)
        register_role(sp, "panel_bg")
        sp.pack(fill="x")
        _outer, card_body = mk_card(
            body, "手動入力 & 仮想コントローラ", pal, right_text="Pro / Joy-Con"
        )
        self.controller_panel.build(card_body, viewport=self._control_scroll)

    def _build_connect_tab_contents(self) -> None:
        """接続タブ: ScrollableFrame ＋ 白カード 2 枚（シリアル / Switch-bcon）。"""
        pal = self.theme_manager.palette
        self._connect_scroll = ScrollableFrame(self.tab_serial, pal)
        self._connect_scroll.pack(fill="both", expand=True)
        body = self._connect_scroll.body
        sp = tk.Frame(body, bg=pal["bg_panel"], height=8)
        register_role(sp, "panel_bg")
        sp.pack(fill="x")
        _s_outer, s_body = mk_card(body, "シリアル通信・Switch-bcon 接続", pal)
        self.serial_panel.build(s_body)
        self.bcon_embedded_host = self.serial_panel.bcon_host
        self.bcon_panel.build(
            self.setting_nb, self.tab_serial, embedded_parent=self.bcon_embedded_host
        )

    def _build_device_tab_contents(self) -> None:
        """機器タブ: ScrollableFrame ＋ 白カード 3 枚（カメラ / 音声 / 外観テーマ）。"""
        pal = self.theme_manager.palette
        self._device_scroll = ScrollableFrame(self.tab_device, pal)
        self._device_scroll.pack(fill="both", expand=True)
        body = self._device_scroll.body
        sp = tk.Frame(body, bg=pal["bg_panel"], height=8)
        register_role(sp, "panel_bg")
        sp.pack(fill="x")

        _c_outer, cam_body = mk_card(body, "カメラ・映像キャプチャ", pal)
        self.camera_panel.build_tab(
            self.setting_nb,
            self.tab_device,
            viewport=self._device_scroll,
            parent=cam_body,
        )

        _a_outer, aud_body = mk_card(body, "音声キャプチャ・モニター", pal)
        self.tab_audio = ttk.Frame(aud_body, style="Card.TFrame")
        self.tab_audio.pack(side="top", fill="x")
        self.audio_panel.build(
            self.tab_audio, viewport=self._device_scroll, min_height=0
        )

        _p_outer, prof_body = mk_card(
            body, "プロファイル・外観テーマ", pal, right_text="複数台運用"
        )

        th_row = tk.Frame(prof_body, bg=pal["bg_card"])
        register_role(th_row, "card_bg")
        th_row.pack(fill="x", pady=(0, 6))
        th_lbl = tk.Label(
            th_row,
            text="テーマ",
            bg=pal["bg_card"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
        )
        register_role(th_lbl, "card_secondary")
        th_lbl.pack(side="left", padx=(0, 8))
        self._theme_light_btn = mk_btn(
            th_row,
            "☀ ライト",
            lambda: self.set_theme("light"),
            pal,
            variant="chip_on" if self.theme_manager.mode == "light" else "chip",
            padx=8,
            pady=1,
            font=FONT_UI_SM,
        )
        self._theme_light_btn.pack(side="left", padx=(0, 4))
        self._theme_dark_btn = mk_btn(
            th_row,
            "🌙 ダーク",
            lambda: self.set_theme("dark"),
            pal,
            variant="chip_on" if self.theme_manager.mode == "dark" else "chip",
            padx=8,
            pady=1,
            font=FONT_UI_SM,
        )
        self._theme_dark_btn.pack(side="left")

        prof_row = tk.Frame(prof_body, bg=pal["bg_card"])
        register_role(prof_row, "card_bg")
        prof_row.pack(fill="x", pady=(0, 6))
        pn_lbl = tk.Label(
            prof_row,
            text="機体名",
            bg=pal["bg_card"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
        )
        register_role(pn_lbl, "card_secondary")
        pn_lbl.pack(side="left", padx=(0, 8))
        prof_name = self.profile if self.profile else "既定 (settings.ini)"
        pv_lbl = tk.Label(
            prof_row,
            text=prof_name,
            bg=pal["bg_card"],
            fg=pal["text_primary"],
            font=FONT_UI_SM,
        )
        register_role(pv_lbl, "card_title")
        pv_lbl.pack(side="left")

        sw_row = tk.Frame(prof_body, bg=pal["bg_card"])
        register_role(sw_row, "card_bg")
        sw_row.pack(fill="x", pady=(0, 2))
        sw_lbl = tk.Label(
            sw_row,
            text="識別色",
            bg=pal["bg_card"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
        )
        register_role(sw_lbl, "card_secondary")
        sw_lbl.pack(side="left", padx=(0, 8))
        for _cname, hex_color in SHELL_PROFILE_COLORS:
            sw = tk.Button(
                sw_row,
                text="",
                width=2,
                bg=hex_color,
                activebackground=hex_color,
                relief="flat",
                bd=0,
                highlightthickness=1,
                highlightbackground=pal["border_strong"],
                cursor="hand2",
                command=self._make_profile_color_cmd(hex_color),
            )
            sw.pack(side="left", padx=2)

    def _make_profile_color_cmd(self, color: str) -> Any:
        return lambda: self.layout_panel.applyProfileColor(color)

    def _header_start_stop(self) -> None:
        if self.runner.is_busy():
            self.command_panel.StopCommandWithEsc()
        else:
            self.command_panel.StartCommandWithF6()

    def set_theme(self, mode: str) -> None:
        """外観テーマ（light / dark）を適用し保存する。"""
        normalized = normalize_theme(mode)
        self.theme_var.set(normalized)
        self.theme_manager.apply(normalized)
        self._on_setting_changed()

    def toggle_theme(self) -> None:
        """light <-> dark を切り替える。"""
        next_mode = "dark" if self.theme_manager.mode == "light" else "light"
        self.set_theme(next_mode)

    def toggle_compact_mode(self) -> None:
        """標準 <-> コンパクトレイアウトを切り替える（Ctrl+Shift+M）。"""
        cur = str(self.layout_mode.get())
        next_layout = "standard" if cur == "compact" else "compact"
        self.layout_panel.applyLayout(next_layout)

    def select_tab(self, key: str) -> None:
        """右ドックの 4 タブをキーで選択する（run/control/connect/device）。"""
        self.right_dock.select(key)

    def _apply_content_minsize(self) -> None:
        """レイアウトに合わせて最小サイズを決める。"""
        if self.layout_panel._layout_plan().enforce_min_window:
            self.root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        else:
            self.root.minsize(MIN_COMPACT_WIDTH, MIN_COMPACT_HEIGHT)

    def _build_setting_tabs(self) -> None:
        """カスタム 4 タブ右ドック（実行 / 操作 / 接続 / 機器）を作る。"""
        pal = self.theme_manager.palette
        self.right_dock = RightDockShell(
            self.h_pane,
            pal,
            on_tab_changed=lambda _k: self._unfocus_setting_tab(),
        )
        self.tab_command = self.right_dock.pages["run"]
        self.tab_controller = self.right_dock.pages["control"]
        self.tab_serial = self.right_dock.pages["connect"]
        self.tab_device = self.right_dock.pages["device"]
        tab_map = {
            str(self.tab_command): "run",
            str(self.tab_controller): "control",
            str(self.tab_serial): "connect",
            str(self.tab_device): "device",
        }
        self.setting_nb = _RightDockNotebookAdapter(self.right_dock, tab_map)
        self.tabs_scroll = self.right_dock
        self.setting_tab_height = None

    def _unfocus_setting_tab(self, event: Any = None) -> None:
        """タブ切替でコンボ等へフォーカスが入るのを戻す。

        コンボにフォーカスがあると矢印キーが選択変更に奪われ、
        キーボード操作と相性が悪い。タブ枠自体へ移す。
        """
        try:
            tab = self.setting_nb.nametowidget(self.setting_nb.select())
        except Exception:
            tab = None
        target = tab if tab is not None else self.frame_1
        try:
            target.focus_set()
        except Exception:
            pass

    def loadSettings(self) -> None:
        self.settings = Settings.GuiSettings(self.profile)
        self.settings.load()

    def _apply_settings_to_widgets(self) -> None:
        """設定ファイルの値を各 tk 変数へ流し込む。"""
        self.camera_panel.apply_settings(self.settings)
        self.controller_panel.apply_settings(self.settings)
        # ウィンドウレイアウトとプロファイルの色。設定値が正（不正値は
        # Settings の補完で既定へ戻っている前提）。
        self.layout_mode.set(self.settings.layout.get())
        self.profile_color.set(self.settings.profile_color.get())
        saved_theme = normalize_theme(self.settings.theme.get())
        self.theme_var.set(saved_theme)
        self.theme_manager.apply(saved_theme)
        self.arrangement.set(self.settings.arrangement.get())
        self.show_tabs_pane.set(bool(self.settings.show_tabs.get()))
        self.show_log_pane.set(bool(self.settings.show_log.get()))
        # 仕切り位置は最初の _apply_layout より前に渡す（その場で戻すため）。
        if self._pane_arranger is not None:
            self._pane_arranger.sash_ratios = parse_sash_ratios(
                str(self.settings.pane_sashes.get())
            )
        # 入力ログの表示。settings.ini の [Input Log] enabled と対にする
        self.log_panel.show_input_log.set(self.settings.input_log_enabled.get())
        # ログ欄の表示（時刻・折り返し・まとめ・集約）。[Log View] と対にする
        self.log_panel.apply_settings(self.settings)
        self.serial_panel.apply_settings(self.settings)

        # 前回のウィンドウ位置とサイズを戻す
        self._restore_geometry()
        self.audio_panel.apply_settings(self.settings)

        # ここまでは「設定を GUI へ流し込む」段階なので保存してはいけない。
        # 以降の変更（＝利用者の操作）だけを保存対象にする。
        self._settings_ready = True

    # ------------------------------------------------------------------
    # シリアル / キーボード
    # ------------------------------------------------------------------

    def _update_title(self) -> None:
        """ウィンドウ名を今の状態に合わせて組み立て直す。"""
        port_var = self.__dict__.get("com_port_name")
        if port_var is None and self.__dict__.get("serial_panel") is not None:
            port_var = self.serial_panel.com_port_name
        selected = port_var.get() if port_var is not None else ""
        title = build_window_title(
            NAME,
            VERSION,
            profile=self.profile,
            snapshot=self.serial.connection_snapshot(),
            selected_port=selected,
            running_command=self._running_command,
            paused=self._paused,
            stop_waited_ms=self.runner.stop_waited,
            command_max=TITLE_COMMAND_MAX,
        )
        if title != getattr(self, "_last_window_title", None):
            self._last_window_title = title
            self.root.title(title)
        # 状態が変わる経路は全部この関数を通る（実行開始・一時停止・停止待ち・
        # 接続・切断）。だから 1 行の配信もここに置けば、配信経路が 1 つで済む。
        layout = self.__dict__.get("layout_panel")
        if layout is not None:
            layout.publish_status()

    # ------------------------------------------------------------------
    # コマンド
    # ------------------------------------------------------------------

    def run(self) -> None:
        logger.debug("Start {}", NAME)
        self.mainwindow.mainloop()

    def exit(self) -> None:
        """終了処理。入口が複数あるので、二重に走らせない。

        × ボタン（WM_DELETE_WINDOW）とメニューの「終了」の2経路があり、
        確認ダイアログを出しているあいだにもう一方から入れる。2回目は
        破棄済みのウィジェットを触るため TclError（bad window path name）
        になる。_closing は「終了処理を始めたか」の印なので、判定は
        ダイアログより前に置く。後ろに置くと、確認を待っている間に
        入って来た2回目を防げない。
        """
        if self._closing:
            logger.debug("exit() は既に実行中のため無視しました")
            return
        if not tkmsg.askyesno("確認", f"{NAME} を終了しますか？"):
            return

        self._closing = True
        self._exit_requested = True
        self._exit_phase = "stopping_preview"
        self._exit_preview_retries = 0
        self._exit_surface_abandoned = False
        self.runner.notify_closing()
        self._cancel_exit_afters()
        self._continue_exit()

    def _cancel_exit_afters(self) -> None:
        # after の ID は登録したウィジェットに紐づくため、同じ所有者へ
        # after_cancel する。停止の見張りとランプ巡回もここで片付ける。
        self.runner.cancel_watch()
        self.serial_panel.close()
        for widget, after_id in (
            (self.root, self._sash_after_id),
            (self.root, getattr(self, "_inbox_after_id", None)),
        ):
            if after_id is None:
                continue
            try:
                widget.after_cancel(after_id)
            except (tk.TclError, ValueError):
                pass
        self._sash_after_id = None
        self._inbox_after_id = None
        for panel in self._closable_panels:
            panel.close()
        freeze = getattr(self, "_resize_freeze", None)
        if freeze is not None:
            freeze.cleanup()

    #: プレビュー停止の再試行上限（50ms × 40 = 2 秒）。超えたら映像面の
    #: 解放を諦めて先へ進む。まだ使われている可能性のある GDI 資源を解放
    #: すると落ちるためで、プロセスが終われば OS が回収する。
    EXIT_PREVIEW_RETRY_MAX = 40

    def _exit_step(self, label: str, fn: Any) -> None:
        """終了処理の 1 段。失敗しても記録して先へ進む。

        例外で階段が止まると root.destroy() へ届かない。_closing は立った
        ままなので 2 回目の終了も無視され、窓を閉じられなくなる。1 段の
        失敗で残り（シリアル切断・設定保存）を巻き添えにしない。
        """
        try:
            fn()
        except Exception as exc:
            logger.exception(f"終了処理（{label}）で例外。続行します: {exc}")

    def _continue_exit(self) -> None:
        if not self._exit_requested:
            return
        if self._exit_phase == "stopping_preview":
            self._exit_retry_after_id = None
            if self._stop_preview_for_exit() is not StopResult.STOPPED:
                if self._exit_preview_retries < self.EXIT_PREVIEW_RETRY_MAX:
                    self._exit_preview_retries += 1
                    self._schedule_preview_stop_retry()
                    return
                # 上限に達した。終了の階段（位相）は増やさず、映像面の解放だけを
                # 省く（面を使っているスレッドが残っている可能性があるため）。
                logger.error(
                    "プレビューが止まらないため、映像面の解放を省いて終了します"
                )
                self._exit_surface_abandoned = True
            self._exit_phase = "preview_stopped"

        if self._exit_phase != "preview_stopped":
            return

        def _close_serial() -> None:
            if self.serial.shutdown():
                print("Serial disconnected")

        try:
            # 映像面はこの点上から合成されない。stopCapture() が STOPPED を
            # 返した今が最後の _dispatch_one_tick が走らない瞬間なので、
            # ここで子窓を壊す（lpvBits は frame 配列を指すので先に落とす）。
            self._exit_phase = "surface_released"
            if not self._exit_surface_abandoned and self.preview is not None:
                # release は順序そのものが契約（合成が止まった後に落とす）なので
                # 直接呼ぶ。失敗しても階段は止めない。
                try:
                    self.preview.surface.release()
                except Exception as exc:
                    logger.exception(
                        f"終了処理（映像面の解放）で例外。続行します: {exc}"
                    )
            self._exit_phase = "stopping_services"
            if self.menu is not None:
                self._exit_step("子窓", self.menu.closeAll)
            ctrl_adapter = getattr(self, "_control_adapter", None)
            if ctrl_adapter is not None:
                self._exit_step("制御 API タイマー", ctrl_adapter.cancel_timers)
                self._control_adapter = None
            ctrl_srv = getattr(self, "_control_server", None)
            if ctrl_srv is not None:
                self._exit_step("制御 API", ctrl_srv.stop)
                self._control_server = None
            # Bcon タブの購読・期限予約・poll を root 破棄の前に止める
            self._exit_step("bcon タブ", self.bcon_panel._close_bcon_tab)
            self._exit_step("コマンド停止", lambda: self.runner.shutdown(self.ser))
            self._exit_step("キーボード", self.serial.stop_keyboard)
            self._exit_step("コントローラ", self.controller_panel.close)
            self._exit_step("シリアル", _close_serial)
            # 設定と統計は落ちると復元できないので、後片付けより先に残す。
            # 保存元は Tk 変数（com_port など）で、serial の生状態は読まない
            # （Window._save_settings:770-836）。順序は E2E が固定している。
            self._exit_step("設定と統計の保存", self._save_exit_settings_and_stats)
            # 受け渡し箱を閉じる。以後の post は on_drop を直ちに実行し、
            # 溜まっていた分の後始末（開き途中のカメラを閉じる）もここで走る。
            # 起動を通していない宿主（検証用の偽物）には無いので、有無を見る。
            inbox = getattr(self, "inbox", None)
            if inbox is not None:
                self._exit_step("受け渡し箱", inbox.close)
            if self.camera is not None:
                self._exit_step("カメラ", self.camera.destroy)
            self._exit_step("音声", self._stop_audio)
            self._exit_step("OpenCV の窓", cv2.destroyAllWindows)
        finally:
            sys.stdout = sys.__stdout__
            logger.debug("Stop {}", NAME)
            self._exit_phase = "root_destroyed"
            try:
                self.root.destroy()
            except Exception:
                logger.exception("root.destroy で例外")

    def _schedule_preview_stop_retry(self) -> None:
        # 停止未確定のあいだは 50ms 後に判断し直す。再入の目印なので、
        # 終了順の階段（_continue_exit の _exit_phase 代入）には混ぜない。
        self._exit_phase = "stopping_preview"
        self._exit_retry_after_id = self.root.after(50, self._continue_exit)

    def _stop_preview_for_exit(self) -> StopResult:
        preview = self.preview
        if preview is None:
            return StopResult.STOPPED
        for unbind in (preview.UnbindLeftClick, preview.UnbindRightClick):
            try:
                unbind()
            except Exception as exc:
                logger.warning(f"マウス操作の解除で例外: {exc}")
        try:
            return preview.stopCapture()
        except Exception as exc:
            logger.warning(f"映像の停止で例外: {exc}")
            return StopResult.PENDING

    def _save_exit_settings_and_stats(self) -> None:
        try:
            WindowGeometry.rememberSash(self.log_panel.log_pane, self.settings)
        except Exception as exc:
            logger.warning(f"仕切り位置の保存に失敗しました: {exc}")
        self._remember_geometry()
        try:
            self._save_settings()
        except Exception as exc:
            logger.warning(f"終了時の設定保存に失敗しました: {exc}")
        if self.runner.stats_dirty:
            CommandStats.save(self.command_stats, self.profile)
        # 履歴も終わりに1回だけ書く。終了の検証用の偽物には履歴が無い
        # ことがあるため、 getattr で見て無ければ書かない（落とさない）。
        if getattr(self.runner, "history_dirty", False):
            CommandHistory.save(getattr(self, "command_history", []), self.profile)

    def _stop_audio(self) -> None:
        try:
            self.audio_panel.close()
        except Exception as exc:
            logger.warning(f"音声メーターの停止で例外: {exc}")
        try:
            self.audio_service.shutdown()
        except Exception as exc:
            logger.warning(f"音声の停止で例外: {exc}")

    def _save_settings(self) -> None:
        """GUI の現在値をすべて設定ファイルへ書き出す。

        「一部の項目だけ set して save()」を作らないこと。save() は
        self.setting を丸ごと組み直すため、set し忘れた項目は起動時に
        読んだ古い値で書き戻される。保存の入口は必ずここに集約する。
        """
        self.camera_panel.collect_settings(self.settings)
        self.controller_panel.collect_settings(self.settings)
        self.settings.layout.set(self.layout_mode.get())
        self.settings.profile_color.set(self.profile_color.get())
        self.settings.theme.set(self.theme_manager.mode)
        self.settings.arrangement.set(self.arrangement.get())
        self.settings.show_tabs.set(bool(self.show_tabs_pane.get()))
        self.settings.show_log.set(bool(self.show_log_pane.get()))
        # ドラッグした仕切り位置を控えてから書く（組み直し時にも控えている）。
        if self._pane_arranger is not None:
            self._pane_arranger.remember_sashes()
            self.settings.pane_sashes.set(
                format_sash_ratios(self._pane_arranger.sash_ratios)
            )
        self.serial_panel.collect_settings(self.settings)
        # 音声は表示名（"番号: 名前"）ではなく番号で保存する。
        # 表示のまま書くと次回開けない（同名重複の曖昧さ・est suffix）。
        self.audio_panel.collect_settings(self.settings)
        self.settings.input_log_enabled.set(self.log_panel.show_input_log.get())
        self.log_panel.collect_settings(self.settings)
        self.settings.save()

    def _remember_geometry(self) -> None:
        """ウィンドウの位置とサイズを設定へ控える。"""
        WindowGeometry.rememberGeometry(self.root, self.settings)

    def _restore_geometry(self) -> None:
        """前回のウィンドウ位置とサイズを復元する。"""
        WindowGeometry.restoreGeometry(self.root, self.settings)

    def _on_setting_changed(self, *event: Any) -> None:
        """GUI の設定が変わったら即座に書き出す。

        保存を終了時だけにすると、強制終了・クラッシュ・OS のシャット
        ダウンで設定が丸ごと失われる。チェックを入れた時点で書いておけば、
        どう終わっても次回に持ち越せる。書き込みは Settings 側が一時
        ファイル＋os.replace の原子的置換なので、途中で落ちても壊れない。
        """
        if not getattr(self, "_settings_ready", False):
            # UI 構築中・設定流し込み中は書かない（既定値で上書きしてしまう）
            return
        # 保存の失敗で操作そのものを止めない。チェックを1つ入れた拍子に
        # 例外が上がると、そのウィジェットのコールバックが切れて以後
        # 反応しなくなる。書けなかったことはログへ出し、操作は続ける。
        try:
            self._save_settings()
        except Exception as e:
            logger.warning(f"設定の保存に失敗しました: {e}")
            print(f"設定の保存に失敗しました: {e}")


def main(argv: list[str] | None = None) -> None:
    """アプリの起動口（エントリ集約）。

    起動場所に依存せず、このファイルのある場所を作業ディレクトリにする。
    Commands や Captures を相対で開く箇所が残っているため、ここで揃える。
    `python Window.py` と `python -m SerialController`（__main__.py 経由）
    のどちらからもここへ来る。launcher.py は従来どおり Window.py を叩く。
    """
    # chdir は起動時に1度だけ。コマンドのリロード等では行わない。
    os.chdir(BASE_DIR)

    PokeConLogger.root_logger()
    logger.info("The root logger is created.")

    # オプションの Recognizer プラグイン（ONNX/YOLO 等の後付け認識器）を隔離読込する。
    try:
        from pathlib import Path

        from pokecon.runtime.recognizer_registry import load_recognizer_plugins

        loaded_recs, rec_errors = load_recognizer_plugins(
            Path(BASE_DIR) / "plugins" / "recognizers"
        )
        if loaded_recs:
            logger.info(f"Recognizer plugins loaded: {loaded_recs}")
        for err in rec_errors:
            logger.warning(f"Recognizer plugin skipped: {err}")
    except Exception as exc:
        logger.warning(f"Recognizer plugins の走査をスキップしました: {exc}")

    parser = argparse.ArgumentParser(description=NAME)
    parser.add_argument(
        "--profile",
        default="",
        help="設定と共有メモリを分ける名前。複数台を並列起動するときに指定する"
        "（例: --profile switch1）。未指定なら従来どおり settings.ini を使う。",
    )
    parser.add_argument(
        "--transport",
        default="",
        help="通信方式のプリセット名（例: --transport legacy_text）。"
        "設定ファイルより優先する。未指定なら settings.ini の [Transport] "
        "name を使う。使える名前は Transport.py の登録簿にあるもの。",
    )
    parser.add_argument(
        "--control-api",
        action="store_true",
        help="オプトインのローカル制御 API（127.0.0.1・読み取り専用）を有効化する。"
        "接続情報は SerialController/.runtime/control.<profile>.json へ書き出される。",
    )
    parser.add_argument(
        "--control-api-write",
        action="store_true",
        help="ローカル制御 API（Level 1）でコマンド実行・停止・ログ書込・中立解放を許可する。"
        "直接ボタン入力は含めない（必要時は --control-api-direct-input を使用）。",
    )
    parser.add_argument(
        "--control-api-direct-input",
        action="store_true",
        help="ローカル制御 API（Level 2）で直接リアルタイム入力（/v1/input/*）も許可する。"
        "自動的に Level 1（--control-api-write）を包含する。",
    )
    args = parser.parse_args(argv)

    app = PokeControllerApp(
        profile=args.profile,
        transport=args.transport,
        control_api=bool(args.control_api),
        control_api_write=bool(args.control_api_write),
        control_api_direct_input=bool(args.control_api_direct_input),
    )

    # 未捕捉の例外を報告窓へ回す。ワーカー内は各所が握って
    # ファイルへ書くため、ここでは GUI スレッド等の未捕捉だけ扱う。
    try:
        from pokecon.ui import error_report_dialog

        def _report_info() -> dict[str, str]:
            try:
                transport = str(app.transport_name.get())
            except Exception:
                transport = ""
            return {
                "app_version": str(getattr(app, "app_version", VERSION)),
                "os_name": str(getattr(app, "os_name", platform.system())),
                "python_version": platform.python_version(),
                "profile": str(getattr(app, "profile", "")),
                "transport": transport,
            }

        error_report_dialog.install_hooks(app.root, _report_info, inbox=app.inbox)
    except Exception:
        logger.warning("エラー報告フックを登録できませんでした")

    app.run()


if __name__ == "__main__":
    main()
