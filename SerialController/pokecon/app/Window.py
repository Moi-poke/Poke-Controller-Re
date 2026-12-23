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
from pokecon.domain.display_mode import DEFAULT_LAYOUT, PROFILE_COLORS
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
from pokecon.ui.theme import DEFAULT_THEME, ThemeManager, normalize_theme
from pokecon.ui.widgets.command_header import CommandHeader
from pokecon.ui.widgets.notebook_fit import SelectedTabHeight
from pokecon.ui.widgets.pane_layout import PaneArranger
from pokecon.ui.widgets.scroll_host import ScrollHost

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


class PokeControllerApp:
    """メインウィンドウ（組立専用・コンポジション構成）。

    画面の部品ごとの手順は ui/ の各 Panel インスタンス（camera / audio /
    serial / bcon / command / history / log / layout）が持つ。ここに残すのは
    起動の組み立て・パネル委譲・設定の出し入れ・終了処理だけ。
    """

    runner: CommandRunner
    _closing: bool
    layout_mode: tk.StringVar
    command_header: CommandHeader
    frame_1: ttk.Frame
    tabs_scroll: ScrollHost
    setting_nb: ttk.Notebook
    tab_command: ttk.Frame
    tab_controller: ttk.Frame
    tab_serial: ttk.Frame
    tab_device: ttk.Frame
    setting_tab_height: SelectedTabHeight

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
            on_apply_layout=lambda: self.layout_panel.applyLayout(),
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
            header_provider=lambda: self.__dict__.get("command_header"),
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
            apply_display_settings=self.camera_panel.applyDisplaySettings,
            reload_commands=self.command_panel.reloadCommands,
            exit_app=self.exit,
        )

    def __init__(
        self, master: Tk | None = None, profile: str = "", transport: str = ""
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
        self.profile = Settings.GuiSettings.sanitize_profile(profile)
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
        self.root.config(menu=self.menu)
        self.command_header.populate_tools_menu(
            menu=self.menu,
            theme_var=self.theme_var,
            on_set_theme=self.set_theme,
            on_select_device_tab=lambda: self.select_tab("device"),
        )
        self.root.bind("<Control-Shift-M>", lambda _e: self.toggle_compact_mode())
        self.root.bind("<Control-Shift-m>", lambda _e: self.toggle_compact_mode())
        # プレビュー確定後に設定どおりのレイアウトを適用する。ここで入れ替えないと、
        # 隠す部品があるのに標準のまま見せる、またはプレビューが標準用の要求
        # サイズのままになる（起動が 1 回ぶんずれる）。
        self.layout_panel._apply_layout()
        # プレビュー確定後に中身の実寸で最小化を制限する。
        # _build_ui 時点では canvas が最終寸法になっていないため、
        # ここで測り直す（早すぎると小さな値で無意味になる）。
        self._apply_content_minsize()
        # 窓の縁をドラッグしている間は中身を並べ直さない（部品の多い画面で
        # 1 段ごとに全部を動かすと、ドラッグが 8fps 前後まで落ちる）。
        self._resize_freeze = ResizeFreeze(self.root, self.frame_1)
        # 描画ループの開始は寸法確定の後にする。PreviewClock は after_idle の
        # 自己再予約チェーンで動き、update_idletasks() は idle queue が空に
        # なるまで戻らないため、先に起こすとここで無限に回って mainloop に
        # 届かず GUI が出ない。順序を変えても描画開始が数十 ms 遅れるだけ。
        self.camera_panel.preview.startCapture()
        self._start_inbox_pump()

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
        self._kb_window_active = self.controller.kb_window_active
        self._gamepad_active = self.controller.gamepad_active
        self.serial = self.controller.serial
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
                from pokecon.ui import blockly_editor

                return bool(blockly_editor.is_recording())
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
        # 上端の常設コマンドヘッダ（プロファイル色帯 + 40px コマンド行）
        self.command_header = CommandHeader(
            self.root,
            profile_name=self.profile,
            profile_color=self.profile_color.get(),
            on_open_command_palette=self.command_panel.openCommandPalette,
            on_start_stop=self._header_start_stop,
            on_pause=self.command_panel.PauseCommandWithF7,
            on_open_blockly=lambda: (
                self.menu.OpenBlocklyEditor()
                if getattr(self, "menu", None) is not None
                else None
            ),
            on_toggle_compact=self.toggle_compact_mode,
            on_toggle_theme=self.toggle_theme,
            on_select_device_tab=lambda: self.select_tab("device"),
        )
        self.theme_manager.subscribe(self.command_header.apply_theme)
        self.command_header.pack(side="top", fill="x")

        # 本体は窓いっぱいの枠。窓全体はスクロールさせず、欄ごとに窓の大きさへ
        # 合わせる（ログは折り返し、プレビューは縮む）。収まらない設定タブだけ
        # 欄の中でスクロールする（_build_setting_tabs）。
        self.frame_1 = ttk.Frame(self.root, style="Root.TFrame")
        # カメラ枠と実行バーを縦に並べる入れ物。実行バーをカメラの
        # Labelframe の外へ出し、カメラの操作に見えないようにする。
        self.preview_area = ttk.Frame(self.frame_1)
        self.preview_area.rowconfigure(0, weight=1)
        self.preview_area.columnconfigure(0, weight=1)
        self.camera_panel.build_frame(self.preview_area)
        self._build_setting_tabs()
        # --- 実行タブ: スクリプト一覧 / 実行履歴 ---
        self._build_run_tab_contents()
        # --- 操作タブ ---
        self.controller_panel.build(self.tab_controller, viewport=self.tabs_scroll)
        # --- 接続タブ: シリアル + BCON（bcon 系選択時） ---
        self.serial_panel.build(self.tab_serial)
        self.bcon_embedded_host = self.serial_panel.bcon_host
        self.bcon_panel.build(
            self.setting_nb, self.tab_serial, embedded_parent=self.bcon_embedded_host
        )
        # --- 機器タブ: カメラ / 音声 / プロファイル・外観テーマ ---
        self._build_device_tab_contents()
        log_area = self.log_panel.build(self.frame_1)
        # 3 つの欄を仕切りに載せる道具。並べ方は _apply_layout が決める。
        self._pane_arranger = PaneArranger(
            self.frame_1,
            {
                "preview": self.preview_area,
                "tabs": self.tabs_scroll,
                "log": log_area,
            },
        )
        # レイアウト切替の部品（色の帯とコンパクトバー）。他の欄が
        # 揃った後に作る（コンパクトバーはカメラ欄の子として載せる）。
        self.layout_panel.build()

        self.theme_manager.subscribe(self.camera_panel.apply_theme)
        self.theme_manager.subscribe(self.log_panel.apply_theme)
        self.theme_manager.subscribe(self.audio_panel.apply_theme)
        if getattr(self.controller_panel, "controller_dock", None) is not None:
            self.theme_manager.subscribe(
                self.controller_panel.controller_dock.apply_theme
            )
            self.controller_panel.controller_dock.apply_theme(
                self.theme_manager.palette, self.theme_manager.mode
            )
        self.camera_panel.apply_theme(
            self.theme_manager.palette, self.theme_manager.mode
        )
        self.log_panel.apply_theme(self.theme_manager.palette, self.theme_manager.mode)
        self.audio_panel.apply_theme(
            self.theme_manager.palette, self.theme_manager.mode
        )
        self.frame_1.config(height=720, padding=4, relief="flat", width=1280)
        self.frame_1.pack(expand=True, fill="both", side="top")
        self.root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)

    def _build_run_tab_contents(self) -> None:
        """実行タブ内に『スクリプト一覧 / 実行履歴』切替を組む。"""
        bar = ttk.Frame(self.tab_command, padding=(6, 6, 6, 2))
        bar.pack(side="top", fill="x")
        self._run_subview = "list"
        self.run_list_btn = ttk.Button(
            bar,
            text="スクリプト一覧",
            style="ChipActive.TButton",
            command=lambda: self.set_run_subview("list"),
        )
        self.run_list_btn.pack(side="left", padx=(0, 4))
        self.run_history_btn = ttk.Button(
            bar,
            text="実行履歴",
            style="Chip.TButton",
            command=lambda: self.set_run_subview("history"),
        )
        self.run_history_btn.pack(side="left")

        self.run_list_host = ttk.Frame(self.tab_command)
        self.run_history_host = ttk.Frame(self.tab_command)
        self.tab_history = self.run_history_host
        self.run_list_host.pack(side="top", fill="both", expand=True)

        self.command_panel.build(self.run_list_host, viewport=self.tabs_scroll)
        self.history_panel.build(self.run_history_host, viewport=self.tabs_scroll)
        self.theme_manager.subscribe(self.command_panel.apply_theme)
        self.theme_manager.subscribe(self.history_panel.apply_theme)
        self.command_panel.apply_theme(
            self.theme_manager.palette, self.theme_manager.mode
        )
        self.history_panel.apply_theme(
            self.theme_manager.palette, self.theme_manager.mode
        )

    def set_run_subview(self, view: str) -> None:
        """実行タブ内の表示（list / history）を切り替える。"""
        target = "history" if view == "history" else "list"
        self._run_subview = target
        if target == "history":
            self.run_list_host.pack_forget()
            self.run_history_host.pack(side="top", fill="both", expand=True)
            self.run_list_btn.configure(style="Chip.TButton")
            self.run_history_btn.configure(style="ChipActive.TButton")
            self.history_panel.refresh_history_view()
        else:
            self.run_history_host.pack_forget()
            self.run_list_host.pack(side="top", fill="both", expand=True)
            self.run_list_btn.configure(style="ChipActive.TButton")
            self.run_history_btn.configure(style="Chip.TButton")
        if getattr(self, "setting_tab_height", None) is not None:
            self.setting_tab_height.sync()

    def _build_device_tab_contents(self) -> None:
        """機器タブ内にカメラ・音声・プロファイル／外観テーマを並べる。"""
        cam_lf = ttk.Labelframe(self.tab_device, text="カメラ", padding=(4, 2))
        cam_lf.pack(side="top", fill="x", padx=6, pady=(4, 2))
        self.camera_panel.build_tab(
            self.setting_nb, self.tab_device, viewport=self.tabs_scroll, parent=cam_lf
        )

        audio_lf = ttk.Labelframe(self.tab_device, text="オーディオ", padding=(4, 2))
        audio_lf.pack(side="top", fill="x", padx=6, pady=(0, 2))
        self.tab_audio = ttk.Frame(audio_lf)
        self.tab_audio.pack(side="top", fill="x")
        self.audio_panel.build(self.tab_audio, viewport=self.tabs_scroll, min_height=0)

        prof_lf = ttk.Labelframe(
            self.tab_device, text="プロファイル・外観", padding=(6, 4)
        )
        prof_lf.pack(side="top", fill="x", padx=6, pady=(0, 4))
        prof_lf.columnconfigure(1, weight=1)

        ttk.Label(prof_lf, text="プロファイル").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 4)
        )
        prof_name = self.profile if self.profile else "既定 (settings.ini)"
        ttk.Label(prof_lf, text=prof_name, style="Title.TLabel").grid(
            row=0, column=1, sticky="w", pady=(0, 4)
        )

        ttk.Label(prof_lf, text="識別色").grid(
            row=1, column=0, sticky="nw", padx=(0, 8), pady=(2, 4)
        )
        swatch_row = ttk.Frame(prof_lf)
        swatch_row.grid(row=1, column=1, sticky="w", pady=(2, 4))
        for idx, (_label, hex_color) in enumerate(PROFILE_COLORS):
            r, c = divmod(idx, 5)
            btn_text = "なし" if not hex_color else "  "
            sw = tk.Button(
                swatch_row,
                text=btn_text,
                width=4 if not hex_color else 2,
                relief="groove",
                bd=1,
                bg=hex_color or "#E5E7EB",
                activebackground=hex_color or "#D1D5DB",
                command=self._make_profile_color_cmd(hex_color),
            )
            sw.grid(row=r, column=c, padx=2, pady=2)

        ttk.Label(prof_lf, text="外観テーマ").grid(
            row=2, column=0, sticky="w", padx=(0, 8), pady=(4, 0)
        )
        theme_row = ttk.Frame(prof_lf)
        theme_row.grid(row=2, column=1, sticky="w", pady=(4, 0))
        ttk.Radiobutton(
            theme_row,
            text="ライト",
            value="light",
            variable=self.theme_var,
            command=lambda: self.set_theme("light"),
        ).pack(side="left", padx=(0, 10))
        ttk.Radiobutton(
            theme_row,
            text="ダーク",
            value="dark",
            variable=self.theme_var,
            command=lambda: self.set_theme("dark"),
        ).pack(side="left")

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
        mapping = {
            "run": self.tab_command,
            "control": self.tab_controller,
            "connect": self.tab_serial,
            "device": self.tab_device,
        }
        tab = mapping.get(key)
        if tab is not None:
            self.setting_nb.select(tab)

    def _apply_content_minsize(self) -> None:
        """レイアウトに合わせて最小サイズを決める。

        中身が収まらない分は ScrollHost のスクロールバーで届くので、中身の
        要求寸法までは縮め止めない。標準は操作欄が読める下限、コンパクト /
        プレビューは 4 台を 1 画面に並べられる小さい下限にする。
        """
        if self.layout_panel._layout_plan().enforce_min_window:
            self.root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        else:
            self.root.minsize(MIN_COMPACT_WIDTH, MIN_COMPACT_HEIGHT)

    def _build_setting_tabs(self) -> None:
        """承認済みの 4 シーンタブ（実行 / 操作 / 接続 / 機器）を作る。

        各タブの低頻度・詳細設定はダイアログ（Toplevel）へ分離する。
        """
        self.tabs_scroll = ScrollHost(self.frame_1)
        self.tabs_scroll.inner.rowconfigure(0, weight=1)
        self.tabs_scroll.inner.columnconfigure(0, weight=1)
        self.setting_nb = ttk.Notebook(self.tabs_scroll.inner)
        self.setting_nb.grid(row=0, column=0, sticky="nsew")
        self.tab_command = ttk.Frame(self.setting_nb)
        self.tab_controller = ttk.Frame(self.setting_nb)
        self.tab_serial = ttk.Frame(self.setting_nb)
        self.tab_device = ttk.Frame(self.setting_nb)
        self.setting_nb.add(self.tab_command, text="実行")
        self.setting_nb.add(self.tab_controller, text="操作")
        self.setting_nb.add(self.tab_serial, text="接続")
        self.setting_nb.add(self.tab_device, text="機器")
        self.setting_nb.select(self.tab_command)
        self.setting_nb.bind(
            "<<NotebookTabChanged>>", self._unfocus_setting_tab, add="+"
        )
        self.setting_tab_height = SelectedTabHeight(
            self.setting_nb, on_change=self.tabs_scroll.relayout
        )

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
    args = parser.parse_args(argv)

    app = PokeControllerApp(profile=args.profile, transport=args.transport)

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
