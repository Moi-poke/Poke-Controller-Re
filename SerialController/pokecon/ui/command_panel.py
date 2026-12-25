#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""command_panel.py - コマンド枠の組み立てと選択・実行の画面側。

選ぶこと（一覧・絞り込み・生成）と見た目の反映だけを持ち、開始・停止の
手順そのものは services.CommandRunner が持つ。
"""

from __future__ import annotations

import os
import tkinter as tk
import tkinter.ttk as ttk
import traceback
from collections.abc import Callable
from typing import Any

from Commands import McuCommandBase, PythonCommandBase
from loguru import logger
from pokecon.domain import CommandHistory, CommandStats, CommandTags, Utility as util
from pokecon.domain.CommandLoader import CommandLoader
from pokecon.domain.CommandTags import TAG_ALL
from pokecon.ui import CommandPalette, TagEditor, WindowUtils, input_dialog
from pokecon.ui.GuiAssets import CaptureAreaProxy
from pokecon.ui.theme import palette_for
from pokecon.ui.widgets.inline_inputs import InlineInputState, build_inline_inputs
from pokecon.ui.widgets.tooltip import Tooltip


class CommandPanel:
    """コマンド一覧・実行制御の独立コンポジション用パネル。"""

    def __init__(
        self,
        *,
        root_provider: Callable[[], Any] = lambda: None,
        serial_provider: Callable[[], Any] = lambda: None,
        runner_provider: Callable[[], Any] = lambda: None,
        settings_provider: Callable[[], Any] = lambda: None,
        camera_provider: Callable[[], Any] = lambda: None,
        preview_provider: Callable[[], Any] = lambda: None,
        audio_service_provider: Callable[[], Any] = lambda: None,
        inbox_provider: Callable[[], Any] = lambda: None,
        command_stats_provider: Callable[[], dict[str, dict]] = dict,
        open_folder_img_provider: Callable[[], Any] = lambda: None,
        tabs_scroll_provider: Callable[[], Any] = lambda: None,
        com_port_provider: Callable[[], Any] = lambda: None,
        com_port_name_provider: Callable[[], Any] = lambda: None,
        current_baud_rate: Callable[[], int] = lambda: 0,
        os_name: str = "Windows",
        on_setting_changed: Callable[[], Any] = lambda: None,
        on_update_title: Callable[[], Any] = lambda: None,
        on_refresh_history: Callable[[], Any] = lambda: None,
        on_update_history_buttons: Callable[[], Any] = lambda: None,
        on_refresh_connection_controls: Callable[[], Any] = lambda: None,
        on_running_state_changed: Callable[[str, bool], Any] = lambda _c, _p: None,
        command_history_provider: Callable[[], list[Any]] = list,
    ) -> None:
        self._root_provider = root_provider
        self._serial_provider = serial_provider
        self._runner_provider = runner_provider
        self._settings_provider = settings_provider
        self._camera_provider = camera_provider
        self._preview_provider = preview_provider
        self._audio_service_provider = audio_service_provider
        self._inbox_provider = inbox_provider
        self._command_stats_provider = command_stats_provider
        self._open_folder_img_provider = open_folder_img_provider
        self._tabs_scroll_provider = tabs_scroll_provider
        self._com_port_provider = com_port_provider
        self._com_port_name_provider = com_port_name_provider
        self._current_baud_rate_cb = current_baud_rate
        self.os_name = os_name
        self._on_setting_changed_cb = on_setting_changed
        self._on_update_title_cb = on_update_title
        self._on_refresh_history_cb = on_refresh_history
        self._on_update_history_buttons_cb = on_update_history_buttons
        self._on_refresh_connection_controls_cb = on_refresh_connection_controls
        self._on_running_state_changed_cb = on_running_state_changed
        self._command_history_provider = command_history_provider
        self._kind_filter = "all"  # all | py | mcu
        self._tag_chip_buttons: list[tk.Button] = []
        self._tag_choices_cache: list[str] = [TAG_ALL]
        self._tv_syncing = False
        self._tv_item_meta: dict[str, tuple[str, str]] = {}
        self._inline_input_state: InlineInputState | None = None
        self._last_inline_cmd_cls: type | None = None
        self._last_input_values: dict[str, dict[str, Any]] = {}
        self._palette_colors: dict[str, str] | None = None

        self.py_loader: Any = None
        self.mcu_loader: Any = None
        self.py_classes: list[type] = []
        self.mcu_classes: list[type] = []
        self.py_map: dict[str, type] = {}
        self.mcu_map: dict[str, type] = {}
        self.py_tags: dict[str, list[str]] = {}
        self.mcu_tags: dict[str, list[str]] = {}
        self.py_all_names: list[str] = []
        self.mcu_all_names: list[str] = []
        self._shown_names: dict[Any, dict[str, str]] = {}
        self._tag_editor: Any = None
        self._palette: Any = None
        self.cur_command: Any = None
        self.py_cur_command: Any = None
        self.mcu_cur_command: Any = None
        self._running_command: str = ""
        self._paused: bool = False

        self.tab_command: Any = None
        self.command_lf: Any = None
        self.Commands_f: Any = None
        self.Commands_2_f: Any = None
        self.Command_nb: Any = None
        self.py_name: Any = None
        self.py_cb: Any = None
        self.mcu_name: Any = None
        self.mcu_cb: Any = None
        self.filter_f: Any = None
        self.filter_row: Any = None
        self.search_name: Any = None
        self.search_entry: Any = None
        self.search_hint: Any = None
        self.tag_name: Any = None
        self.tag_cb: Any = None
        self.tagEditButton: Any = None
        self.OpenCommandDirButton: Any = None
        self.reloadCommandButton: Any = None
        self.startButton: Any = None
        self.pauseButton: Any = None
        self._command_tab_fit: Any = None
        self._tooltips: list[Tooltip] = []
        self._tag_choices_key: tuple[tuple[str, ...], str] | None = None
        self._last_chip_width: int = -1

    @property
    def root(self) -> Any:
        return self._root_provider()

    @property
    def serial(self) -> Any:
        return self._serial_provider()

    @property
    def runner(self) -> Any:
        return self._runner_provider()

    @property
    def settings(self) -> Any:
        return self._settings_provider()

    @property
    def camera(self) -> Any:
        return self._camera_provider()

    @property
    def preview(self) -> Any:
        return self._preview_provider()

    @property
    def audio_service(self) -> Any:
        return self._audio_service_provider()

    @property
    def inbox(self) -> Any:
        return self._inbox_provider()

    @property
    def command_stats(self) -> dict[str, dict]:
        return self._command_stats_provider()

    @property
    def open_folder_img(self) -> Any:
        return self._open_folder_img_provider()

    @property
    def com_port(self) -> Any:
        return self._com_port_provider()

    @property
    def com_port_name(self) -> Any:
        return self._com_port_name_provider()

    def _currentBaudRate(self) -> int:
        return int(self._current_baud_rate_cb())

    def _on_setting_changed(self, *event: Any) -> None:
        self._on_setting_changed_cb()

    def _update_title(self) -> None:
        self._on_update_title_cb()

    def refresh_history_view(self) -> None:
        self._on_refresh_history_cb()

    def update_history_buttons(self) -> None:
        self._on_update_history_buttons_cb()

    def build(
        self,
        tab_command: Any,
        *,
        viewport: Any = None,
    ) -> None:
        """コマンドタブを組み立ててツールチップを付与する。"""
        self._build_command_frame(tab_command, viewport=viewport)
        self._tooltips = [
            Tooltip(widget, text)
            for widget, text in (
                (self.startButton, "コマンドを開始 / 停止 (F6 / Esc)"),
                (self.pauseButton, "コマンドを一時停止 / 再開 (F7)"),
                (self.reloadCommandButton, "コマンド一覧を最新にする (F5)"),
                (self.search_entry, "コマンド名で絞り込む (Esc で解除)"),
                (self.tagEditButton, "選択中のコマンドにタグを付ける"),
                (self.OpenCommandDirButton, "コマンドのフォルダを開く"),
            )
            if widget is not None
        ]

    def bind_keys(self) -> None:
        """グローバルショートカットキーを束縛する。"""
        self._bind_keys()

    def selected_command_name(self) -> str:
        """現在タブで選択中の素のコマンド名を返す。"""
        try:
            nb = self.Command_nb
            if nb is None:
                return ""
            idx = int(nb.index(nb.select()))
            combo = self.py_cb if idx == 0 else self.mcu_cb
            return str(self._selectedName(combo) or "")
        except (AttributeError, tk.TclError, TypeError, ValueError):
            return ""

    def OpenCommandDir(self) -> None:
        """現在のコマンドタブに対応するフォルダを開く。"""
        if self.Command_nb is not None and self.Command_nb.index("current") == 0:
            directory = os.path.join(WindowUtils.APP_DIR, "Commands", "PythonCommands")
        else:
            directory = os.path.join(WindowUtils.APP_DIR, "Commands", "McuCommands")
        WindowUtils.openDirectory(directory, self.os_name)

    def close(self) -> None:
        """開いている補助窓（パレット・タグ編集）を片付ける。"""
        for attr in ("_palette", "_tag_editor"):
            win = getattr(self, attr, None)
            if win is None:
                continue
            try:
                win.destroy()
            except Exception:
                pass
            setattr(self, attr, None)

    def _build_command_frame(
        self, tab_command: Any = None, *, viewport: Any = None
    ) -> None:
        if tab_command is not None:
            self.tab_command = tab_command
        self.command_lf = ttk.Frame(self.tab_command, padding=(6, 4))
        self.Commands_f = ttk.Frame(self.command_lf)
        self.Commands_2_f = ttk.Frame(self.command_lf)

        # 既存互換の隠しモデル（Command_nb / py_cb / mcu_cb / tag_cb）。
        # 外部テストや既存呼び出し経路（パレット・履歴選択・タグ編集）が
        # 同じ単一情報源を通るように保持し、画面には Treeview + チップを出す。
        self._hidden_compat = ttk.Frame(self.command_lf)
        self.Command_nb = ttk.Notebook(self._hidden_compat)
        py_page = ttk.Frame(self.Command_nb)
        self.py_name = tk.StringVar()
        self.py_cb = ttk.Combobox(py_page, state="readonly", textvariable=self.py_name)
        self.Command_nb.add(py_page, text="Python コマンド")
        mcu_page = ttk.Frame(self.Command_nb)
        self.mcu_name = tk.StringVar()
        self.mcu_cb = ttk.Combobox(
            mcu_page, state="readonly", textvariable=self.mcu_name
        )
        self.Command_nb.add(mcu_page, text="MCU コマンド")
        self.tag_name = tk.StringVar(value=TAG_ALL)
        self.tag_cb = ttk.Combobox(
            self._hidden_compat, state="readonly", textvariable=self.tag_name
        )
        self.tag_cb["values"] = [TAG_ALL]

        # --- 1) 検索 + 種別コンボ（クリーンルーム時は 1 行に集約） ---
        self.filter_f = ttk.Frame(self.Commands_f)
        self.filter_f.pack(fill="x", side="top", pady=(0, 4))
        search_row = ttk.Frame(self.filter_f)
        search_row.pack(fill="x", side="top")
        search_row.columnconfigure(0, weight=1)

        self.search_name = tk.StringVar()
        self.search_entry = ttk.Entry(
            search_row,
            textvariable=self.search_name,
            style="App.TEntry",
        )
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        field_bg = ttk.Style(self.root).lookup("TEntry", "fieldbackground")
        self.search_hint = tk.Label(
            self.search_entry,
            text="スクリプトを検索...",
            foreground="#767676",
            background=field_bg or "#FFFFFF",
            borderwidth=0,
            highlightthickness=0,
            relief="flat",
            padx=0,
            cursor="xterm",
        )
        self.search_hint.bind("<Button-1>", lambda _e: self.search_entry.focus_set())
        self.search_entry.bind(
            "<FocusIn>", lambda _e: self._sync_search_hint(), add="+"
        )
        self.search_entry.bind(
            "<FocusOut>", lambda _e: self._sync_search_hint(), add="+"
        )
        self.search_name.trace_add("write", lambda *_a: self._sync_search_hint())
        self.root.bind("<<ThemeChanged>>", lambda _e: self._sync_search_hint(), add="+")
        self._sync_search_hint()
        self.search_entry.bind("<KeyRelease>", self.onCommandFilterChanged, add="")
        self.search_entry.bind("<Return>", self._leaveSearchBox, add="")
        self.search_entry.bind("<KP_Enter>", self._leaveSearchBox, add="")
        self.search_entry.bind("<Escape>", self.clearCommandFilter, add="")

        self.reloadCommandButton = ttk.Button(
            search_row, text="↻ F5", width=5, command=self.reloadCommands
        )
        self.OpenCommandDirButton = ttk.Button(
            search_row,
            image=self.open_folder_img,
            command=self.OpenCommandDir,
        )
        self._kind_var = tk.StringVar(value="すべて")
        self.kind_cb = ttk.Combobox(
            search_row,
            textvariable=self._kind_var,
            values=["すべて", "Python", "MCU"],
            state="readonly",
            width=8,
            style="App.TCombobox",
        )
        self.kind_cb.grid(row=0, column=1, sticky="e")
        self.kind_cb.bind(
            "<<ComboboxSelected>>",
            lambda _e: self._set_kind_filter(
                {"すべて": "all", "Python": "py", "MCU": "mcu"}.get(
                    self._kind_var.get(), "all"
                )
            ),
        )

        # --- 2) 種別フィルタ内部状態（サブボタン互換） + タグ編集 ---
        filter_row = ttk.Frame(self.filter_f)
        self.filter_row = filter_row
        self._kind_btns: dict[str, ttk.Button] = {}
        for key, label in (("all", "すべて"), ("py", "Python"), ("mcu", "MCU")):
            btn = ttk.Button(
                filter_row,
                text=label,
                style="ChipActive.TButton" if key == "all" else "Chip.TButton",
                command=self._make_kind_filter_cmd(key),
            )
            btn.pack(side="left", padx=(0, 3))
            self._kind_btns[key] = btn

        self.tagEditButton = ttk.Button(
            filter_row,
            text="タグ編集...",
            style="Chip.TButton",
            command=self.openTagEditor,
        )
        self.tagEditButton.pack(side="right")

        # --- 3) 折り返しタグチップバー ---
        self.tag_chip_frame = ttk.Frame(self.filter_f)
        self.tag_chip_frame.pack(fill="x", side="top", pady=(4, 2))
        self.tag_chip_frame.bind("<Configure>", self._reflow_tag_chips, add="+")

        # --- 4) Treeview コマンド一覧 ---
        list_frame = ttk.Frame(self.Commands_f)
        list_frame.pack(fill="both", expand=True, side="top", pady=(4, 6))
        self.command_tv = ttk.Treeview(
            list_frame,
            columns=("kind", "name"),
            show="headings",
            selectmode="browse",
            height=5,
            style="App.Treeview",
        )
        self.command_tv.heading("kind", text="種別")
        self.command_tv.heading("name", text="スクリプト名")
        self.command_tv.column(
            "kind", width=42, minwidth=36, stretch=False, anchor="center"
        )
        self.command_tv.column(
            "name", width=280, minwidth=140, stretch=True, anchor="w"
        )
        self.command_tv.tag_configure("ok", foreground="#15803D")
        self.command_tv.tag_configure("warn", foreground="#B45309")
        self.command_tv.tag_configure("err", foreground="#B91C1C")
        self.command_tv.tag_configure("py", foreground="#1B2330")
        self.command_tv.tag_configure("mcu", foreground="#0369A1")

        tv_scroll = ttk.Scrollbar(
            list_frame, orient="vertical", command=self.command_tv.yview
        )
        self.command_tv.configure(yscrollcommand=tv_scroll.set)
        self.command_tv.pack(side="left", fill="both", expand=True)
        tv_scroll.pack(side="right", fill="y")
        self.command_tv.bind("<<TreeviewSelect>>", self._on_tv_select, add="+")
        self.command_tv.bind("<Double-1>", lambda _e: self.startPlay(), add="+")
        self.command_tv.bind("<Return>", lambda _e: self.startPlay(), add="+")

        # --- 5) 下部固定「選択中スクリプト実行カード」 ---
        self.run_card_border = tk.Frame(self.Commands_2_f, bd=0, highlightthickness=1)
        self.run_card_border.pack(fill="x", expand=True)
        self.run_card = ttk.Frame(
            self.run_card_border, style="Card.TFrame", padding=(10, 8)
        )
        self.run_card.pack(fill="x", expand=True)

        head_row = ttk.Frame(self.run_card, style="Card.TFrame")
        head_row.pack(fill="x")
        self.selected_kind_lbl = ttk.Label(
            head_row, text="PY", style="CardMuted.TLabel"
        )
        self.selected_kind_lbl.pack(side="left", padx=(0, 6))
        self.selected_title_var = tk.StringVar(value="（未選択）")
        self.selected_title_lbl = ttk.Label(
            head_row, textvariable=self.selected_title_var, style="CardTitle.TLabel"
        )
        self.selected_title_lbl.pack(side="left", fill="x", expand=True)

        self.selected_meta_var = tk.StringVar(value="")
        self.selected_meta_lbl = ttk.Label(
            self.run_card, textvariable=self.selected_meta_var, style="CardMuted.TLabel"
        )
        self.selected_meta_lbl.pack(fill="x", pady=(2, 4))

        # POKECON_INPUTS インライン引数枠
        self.inline_inputs_frame = ttk.Frame(self.run_card, style="Card.TFrame")
        self.inline_inputs_frame.pack(fill="x", pady=(0, 6))

        btn_row = ttk.Frame(self.run_card, style="Card.TFrame")
        btn_row.pack(fill="x")
        btn_row.columnconfigure(0, weight=2)
        btn_row.columnconfigure(1, weight=1)

        self.startButton = ttk.Button(
            btn_row,
            text="▶ 開始 (F6)",
            style="Primary.TButton",
            command=self.startPlay,
        )
        self.startButton.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.pauseButton = ttk.Button(
            btn_row,
            text="⏸ 一時停止",
            command=self.togglePause,
            state="disabled",
        )
        self.pauseButton.grid(row=0, column=1, sticky="ew")

        self.Commands_f.pack(fill="both", expand=True, side="top")
        self.Commands_2_f.pack(fill="x", side="bottom", pady=(2, 2))
        self.command_lf.pack(fill="both", expand=True)
        self._command_tab_fit = None
        self._apply_run_card_border()

    def _make_kind_filter_cmd(self, key: str) -> Any:
        return lambda: self._set_kind_filter(key)

    def _set_kind_filter(self, key: str) -> None:
        self._kind_filter = key if key in ("all", "py", "mcu") else "all"
        for k, btn in self._kind_btns.items():
            btn.configure(
                style="ChipActive.TButton" if k == self._kind_filter else "Chip.TButton"
            )
        if key == "py":
            self.Command_nb.select(0)
        elif key == "mcu":
            self.Command_nb.select(1)
        self.applyCommandFilter()

    def _apply_run_card_border(self) -> None:
        border = getattr(self, "run_card_border", None)
        if border is None:
            return
        color = self._palette_colors["border"] if self._palette_colors else "#CFD8E3"
        try:
            border.configure(highlightbackground=color, highlightcolor=color)
        except tk.TclError:
            pass

    def apply_theme(self, palette: dict[str, str], _mode: str) -> None:
        """テーマパレットを非 ttk 部品と Treeview タグへ反映する。"""
        self._palette_colors = palette
        self._apply_run_card_border()
        self._sync_search_hint()
        self._tag_choices_key = None
        self._rebuild_tag_chips()
        tv = getattr(self, "command_tv", None)
        if tv is not None:
            try:
                tv.tag_configure("ok", foreground=palette["success"])
                tv.tag_configure("warn", foreground=palette["warn"])
                tv.tag_configure("err", foreground=palette["danger"])
                tv.tag_configure("py", foreground=palette["text_primary"])
                tv.tag_configure("mcu", foreground=palette["info"])
            except tk.TclError:
                pass

    def _bind_keys(self) -> None:
        self.root.bind("<Key-F5>", self.ReloadCommandWithF5)
        self.root.bind("<Key-F6>", self.StartCommandWithF6)
        self.root.bind("<Key-Escape>", self.StopCommandWithEsc)
        self.root.bind("<Key-F7>", self.PauseCommandWithF7)
        self.root.bind("<Control-k>", self.openCommandPalette)
        self.root.bind("<Control-K>", self.openCommandPalette)
        logger.debug("Bind F5 / F6 / F7 / Escape / Ctrl+K keys")

    def loadCommands(self) -> None:
        """コマンドを読み込む。パスは import 名になるので相対で渡す。

        Utility.getModuleNames は受け取ったパスの区切りを "." へ置き換えて
        そのまま import 名にする。ここへ絶対パスを渡すと、Windows では
        "c:.PokeCon.....Commands.PythonCommands.MashA" という名前になり、
        先頭の "c:" をパッケージとして探しに行って全件が
        ModuleNotFoundError になる。例外は Utility 側で握られるため
        起動は成功し、「コマンドが1つも出ない」形でしか現れない。

        import 名はカレントディレクトリからの相対でなければならない。
        __main__ で os.chdir(BASE_DIR) しているので、ここは相対のまま
        で BASE_DIR を指す。フォルダを開くボタン（絶対パスでよい）とは
        用途が違うので、同じ書き方に揃えてはいけない。
        """
        python_dir = util.ospath("Commands/PythonCommands")
        mcu_dir = util.ospath("Commands/McuCommands")
        self.py_loader = CommandLoader(python_dir, PythonCommandBase.PythonCommand)
        self.mcu_loader = CommandLoader(mcu_dir, McuCommandBase.McuCommand)

        self.py_classes = self.py_loader.load()
        self._merge_pack_commands()
        self.mcu_classes = self.mcu_loader.load()
        if not self.py_classes and not self.mcu_classes:
            # 全滅は「壊れたコマンドが1つある」とは症状が違う。
            # 黙って空の一覧を出すと原因に辿り着けないので知らせる。
            message = f"コマンドを1つも読み込めませんでした（{python_dir} / {mcu_dir}）"
            print(message)
            logger.error(message)
        self.setCommandItems()
        self.assignCommand()

    def _merge_pack_commands(self) -> None:
        """Packs/ 配下の v1 パックコマンドを self.py_classes へ重複なく合流する。"""
        try:
            from pokecon.runtime.pack_promote import load_pack_command_classes

            existing_ids = {
                (c.__name__, getattr(c, "NAME", "")) for c in self.py_classes
            }
            for cls in load_pack_command_classes(
                WindowUtils.APP_DIR, PythonCommandBase.PythonCommand
            ):
                key = (cls.__name__, getattr(cls, "NAME", ""))
                if key not in existing_ids:
                    self.py_classes.append(cls)
                    existing_ids.add(key)
        except Exception:
            logger.debug("Packs/ 配下のコマンド読込をスキップしました")

    def setCommandItems(self) -> None:
        """対応表とタグを作り直し、絞り込みの選択肢を整える。

        表示位置(current())でクラスを引くと、並び替えや絞り込みを入れた
        瞬間に「選んだものと違うコマンドが起動する」ことになる。しかも
        画面には正しい名前が出たままなので気づけない。名前を鍵にする。
        """
        from pokecon.runtime.command_registry import set_command_catalog

        set_command_catalog(self.py_classes)
        self.py_map = CommandTags.buildCommandMap(self.py_classes)
        self.mcu_map = CommandTags.buildCommandMap(self.mcu_classes)

        overrides = CommandTags.loadOverrides()
        self.py_tags = {
            name: CommandTags.collectTags(cls, name, overrides)
            for name, cls in self.py_map.items()
        }
        self.mcu_tags = {
            name: CommandTags.collectTags(cls, name, overrides)
            for name, cls in self.mcu_map.items()
        }

        self.py_all_names = list(self.py_map.keys())
        self.mcu_all_names = list(self.mcu_map.keys())

        self._refreshTagChoices()
        self.applyCommandFilter(keep_selection=False)

    def _refreshTagChoices(self) -> None:
        """絞り込みの選択肢を作り直す。並びは CommandTags 側で決める。"""
        choices = CommandTags.sortTagChoices([self.py_tags, self.mcu_tags])
        # 履歴由来の仮想タグ（最近使った / よく使う）を後ろへ足す。
        choices = choices + CommandStats.choices(self.command_stats)
        self.tag_cb["values"] = choices
        if self.tag_name.get() not in choices:
            self.tag_name.set(TAG_ALL)
        self._tag_choices_cache = list(choices)
        active = self.tag_name.get() or TAG_ALL
        key = (tuple(choices), active)
        if key == self._tag_choices_key and self._tag_chip_buttons:
            return
        self._tag_choices_key = key
        self._rebuild_tag_chips()

    def _rebuild_tag_chips(self) -> None:
        frame = getattr(self, "tag_chip_frame", None)
        if frame is None:
            return
        for btn in self._tag_chip_buttons:
            try:
                btn.destroy()
            except tk.TclError:
                pass
        self._tag_chip_buttons = []
        active = self.tag_name.get() or TAG_ALL
        pal = self._palette_colors or palette_for("light")
        for tag in self._tag_choices_cache:
            is_on = tag == active
            btn_tk = tk.Button(
                frame,
                text=tag,
                command=self._make_tag_chip_cmd(tag),
                bg=pal["bg_selected"] if is_on else pal["bg_card"],
                fg=pal["fg_selected"] if is_on else pal["text_secondary"],
                activebackground=pal["bg_hover"],
                activeforeground=pal["text_primary"],
                relief="flat",
                bd=0,
                highlightthickness=1,
                highlightbackground=pal["accent"] if is_on else pal["border"],
                padx=6,
                pady=1,
                font=("Yu Gothic UI", 8),
                cursor="hand2",
            )
            self._tag_chip_buttons.append(btn_tk)
        edit_btn = tk.Button(
            frame,
            text="+ タグ編集",
            command=self.openTagEditor,
            bg=pal["bg_panel"],
            fg=pal["text_secondary"],
            activebackground=pal["bg_hover"],
            activeforeground=pal["text_primary"],
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=pal["bg_panel"],
            padx=5,
            pady=1,
            font=("Yu Gothic UI", 8),
            cursor="hand2",
        )
        self._tag_chip_buttons.append(edit_btn)
        self._reflow_tag_chips()

    def _make_tag_chip_cmd(self, tag: str) -> Any:
        return lambda: self._select_tag_chip(tag)

    def _select_tag_chip(self, tag: str) -> None:
        self.tag_name.set(tag)
        self._tag_choices_key = (tuple(self._tag_choices_cache), tag or TAG_ALL)
        self._rebuild_tag_chips()
        self.applyCommandFilter()

    def _reflow_tag_chips(self, event: Any = None) -> None:
        frame = getattr(self, "tag_chip_frame", None)
        if frame is None or not self._tag_chip_buttons:
            return
        width = int(getattr(event, "width", 0) or frame.winfo_width() or 0)
        if width < 60:
            width = 360
        if event is not None and abs(width - self._last_chip_width) < 4:
            return
        self._last_chip_width = width
        for child in frame.winfo_children():
            child.place_forget()
        x = 0
        y = 0
        row_idx = 0
        row_h = 0
        gap_x = 4
        gap_y = 4
        max_rows = 2
        overflow_tags: list[str] = []
        # 末尾の「+ タグ編集」ボタンを除いたタグボタンだけでオーバーフロー判定する。
        chip_items = list(zip(self._tag_choices_cache, self._tag_chip_buttons))
        edit_btn = (
            self._tag_chip_buttons[-1]
            if len(self._tag_chip_buttons) > len(self._tag_choices_cache)
            else None
        )
        more_reserve = 74
        for idx, (_tag, btn) in enumerate(chip_items):
            req_w = int(btn.winfo_reqwidth())
            req_h = int(btn.winfo_reqheight())
            limit_w = (
                width - more_reserve
                if row_idx == max_rows - 1 and idx < len(chip_items) - 1
                else width
            )
            if x > 0 and x + req_w > limit_w:
                if row_idx + 1 >= max_rows:
                    overflow_tags.extend(t for t, _b in chip_items[idx:])
                    break
                row_idx += 1
                x = 0
                y += row_h + gap_y
                row_h = 0
            btn.place(x=x, y=y, width=min(req_w, width), height=req_h)
            x += req_w + gap_x
            row_h = max(row_h, req_h)

        # 溢れたタグは「+N 個 ▾」メニューで選べるようにし、一覧の押しつぶしを防ぐ。
        more_btn = getattr(self, "_tag_more_btn", None)
        if overflow_tags:
            pal = self._palette_colors or palette_for("light")
            if more_btn is None or not more_btn.winfo_exists():
                more_btn = tk.Button(
                    frame,
                    relief="flat",
                    bd=0,
                    highlightthickness=1,
                    padx=6,
                    pady=1,
                    font=("Yu Gothic UI", 8),
                    cursor="hand2",
                )
                self._tag_more_btn = more_btn

            def _make_more_cmd(
                tags: list[str] = overflow_tags, anchor: tk.Button = more_btn
            ) -> Any:
                return lambda: self._open_overflow_tags(tags, anchor)

            more_btn.configure(
                text=f"+{len(overflow_tags)} 個 ▾",
                command=_make_more_cmd(),
                bg=pal["bg_card"],
                fg=pal["text_primary"],
                activebackground=pal["bg_hover"],
                activeforeground=pal["text_primary"],
                highlightbackground=pal["border_strong"],
            )
            mw = int(more_btn.winfo_reqwidth())
            mh = int(more_btn.winfo_reqheight())
            if x > 0 and x + mw > width:
                x = max(0, width - mw)
            more_btn.place(x=x, y=y, width=min(mw, width), height=mh)
            x += mw + gap_x
            row_h = max(row_h, mh)
        elif more_btn is not None:
            try:
                more_btn.place_forget()
            except tk.TclError:
                pass

        if edit_btn is not None:
            ew = int(edit_btn.winfo_reqwidth())
            eh = int(edit_btn.winfo_reqheight())
            if x > 0 and x + ew > width and row_idx + 1 < max_rows:
                row_idx += 1
                x = 0
                y += row_h + gap_y
                row_h = 0
            if x + ew <= width:
                edit_btn.place(x=x, y=y, width=ew, height=eh)
                row_h = max(row_h, eh)
        try:
            frame.configure(height=max(24, y + row_h + 2))
        except tk.TclError:
            pass

    def _open_overflow_tags(self, tags: list[str], anchor: tk.Misc) -> None:
        menu = tk.Menu(anchor, tearoff=False)
        for tag in tags:
            menu.add_command(
                label=tag,
                command=self._make_tag_chip_cmd(tag),
            )
        menu.add_separator()
        menu.add_command(label="タグ編集...", command=self.openTagEditor)
        try:
            menu.tk_popup(
                anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height()
            )
        finally:
            menu.grab_release()

    def _latest_history_badges(self) -> dict[tuple[str, str], tuple[str, str]]:
        """各コマンドの最新実行結果を短い記号と色タグへ写す。"""
        result: dict[tuple[str, str], tuple[str, str]] = {}
        try:
            entries = list(self._command_history_provider() or [])
        except Exception:
            return result
        for entry in reversed(entries):
            key = (str(getattr(entry, "kind", "")), str(getattr(entry, "name", "")))
            if key in result:
                continue
            status = str(getattr(entry, "result", "") or "")
            if status in ("完了", "done", "ok"):
                result[key] = ("✓", "ok")
            elif status in ("失敗", "error", "エラー"):
                result[key] = ("✖", "err")
            elif status in ("停止", "stopped", "中断"):
                result[key] = ("▲", "warn")
            elif status in ("実行中", "running"):
                result[key] = ("●", "ok")
        return result

    def _populate_command_tv(self) -> None:
        tv = getattr(self, "command_tv", None)
        if tv is None:
            return
        sel_kind = (
            "mcu" if self.Command_nb.index(self.Command_nb.select()) != 0 else "py"
        )
        sel_name = self._selectedName(self.mcu_cb if sel_kind == "mcu" else self.py_cb)
        self._tv_syncing = True
        try:
            for item in tv.get_children():
                tv.delete(item)
            self._tv_item_meta = {}
            target_iid = ""
            for kind_key, kind_lbl, combo, tag_table in (
                ("py", "PY", self.py_cb, self.py_tags),
                ("mcu", "MCU", self.mcu_cb, self.mcu_tags),
            ):
                if self._kind_filter not in ("all", kind_key):
                    continue
                shown_map = self._shown_names.get(combo, {})
                for label in combo["values"]:
                    name = shown_map.get(label, label)
                    tags = tag_table.get(name, [])
                    short_name = CommandTags.displayName(name, tags)
                    iid = f"{kind_key}:{name}"
                    tv.insert(
                        "",
                        "end",
                        iid=iid,
                        values=(kind_lbl, short_name),
                        tags=(kind_key,),
                    )
                    self._tv_item_meta[iid] = (kind_key, name)
                    if kind_key == sel_kind and name == sel_name:
                        target_iid = iid
            if target_iid:
                tv.selection_set(target_iid)
                tv.see(target_iid)
            elif tv.get_children():
                first = tv.get_children()[0]
                tv.selection_set(first)
                kind_key, name = self._tv_item_meta[first]
                self._sync_combo_from_tv(kind_key, name)
        finally:
            self._tv_syncing = False

    def _sync_combo_from_tv(self, kind_key: str, name: str) -> None:
        if kind_key == "mcu":
            self.Command_nb.select(1)
            combo = self.mcu_cb
        else:
            self.Command_nb.select(0)
            combo = self.py_cb
        relabel = {n: lb for lb, n in self._shown_names.get(combo, {}).items()}
        if name in relabel:
            combo.set(relabel[name])

    def _on_tv_select(self, _event: Any = None) -> None:
        if self._tv_syncing or self.runner.is_busy():
            return
        sel = self.command_tv.selection()
        if not sel:
            return
        meta = self._tv_item_meta.get(sel[0])
        if meta is None:
            return
        kind_key, name = meta
        self._sync_combo_from_tv(kind_key, name)
        self.assignCommand()

    def applyCommandFilter(self, keep_selection: bool = True) -> None:
        """検索語とタグで一覧を絞り込み、名前順に並べ替えて反映する。

        両方のタブを毎回そろえて更新する。片方だけ直すと、もう一方は
        古い一覧のまま残り、タブを切り替えた瞬間に表示と対応表が食い違う。
        絞り込んだ結果と表示位置は連動しないが、クラスは名前で引くので
        取り違えは起きない（それが名前引きへ変えた理由でもある）。
        """
        keyword = self.search_name.get().strip().lower()
        tag = self.tag_name.get() or TAG_ALL

        for combo, names, tag_table in (
            (self.py_cb, self.py_all_names, self.py_tags),
            (self.mcu_cb, self.mcu_all_names, self.mcu_tags),
        ):
            shown: list[tuple[str, str]] = []
            for name in names:
                tags = tag_table.get(name, [])
                # 絞り込みの判定にだけ仮想タグを混ぜる。表示の前置は
                # 実体のタグだけにして、履歴で見た目が変わらないようにする。
                matched = tags + CommandStats.virtualTags(self.command_stats, name)
                if tag != TAG_ALL and tag not in matched:
                    continue
                label = CommandTags.displayName(name, tags)
                # 使用履歴を名前の後ろへ添える。前置しないのは、並べ替えが
                # タグ順であることを崩さないため。検索は label 全体を見るので、
                # 日付や回数でも絞り込める（副次的だが実用になる）。
                used = CommandStats.summary(self.command_stats, name)
                if used:
                    label = f"{label}  — {used}"
                if keyword and keyword not in label.lower():
                    continue
                shown.append((label, name))

            shown.sort(key=lambda pair: pair[0])
            # 選択の維持は素の名前で行う。表示名には使用履歴（前回・回数）
            # を添えており、実行するたびに文字列が変わる。表示名で突き合わせ
            # ると、走らせた直後に選択が先頭へ飛んでしまう。
            before_name = self._selectedName(combo)
            self._shown_names[combo] = dict(shown)
            combo["values"] = [label for label, _ in shown]
            # 素の名前 → 新しい表示名。選び直しに使う
            relabel = {name: label for label, name in shown}

            # 走行中は選択を動かさない。いま走っているコマンドと画面の
            # 表示が食い違うと、Stop が何に対する操作なのか分からなくなる。
            if self.runner.is_busy():
                if before_name in relabel:
                    combo.set(relabel[before_name])
            elif keep_selection and before_name in relabel:
                combo.set(relabel[before_name])
            elif shown:
                combo.current(0)
            else:
                # 0件でも前の表示が残ると「選べているのに動かない」に
                # 見える。空にして、選べていないことを見た目に出す。
                combo.set("")

        self._populate_command_tv()
        self.assignCommand()

    def _sync_search_hint(self) -> None:
        """検索欄が空のときだけプレースホルダを出す。"""
        hint = getattr(self, "search_hint", None)
        entry = getattr(self, "search_entry", None)
        if hint is None or entry is None:
            return
        try:
            bg = ttk.Style(self.root).lookup("TEntry", "fieldbackground") or "#FFFFFF"
            fg = (
                self._palette_colors["text_muted"]
                if self._palette_colors
                else "#767676"
            )
            if str(hint.cget("background")) != str(bg):
                hint.config(background=bg)
            if str(hint.cget("foreground")) != str(fg):
                hint.config(foreground=fg)
            if str(self.search_name.get()) or entry.focus_get() is entry:
                hint.place_forget()
            else:
                hint.place(x=6, rely=0.5, anchor="w")
        except (tk.TclError, AttributeError):
            pass

    def onCommandFilterChanged(self, *event: Any) -> None:
        """検索欄・タグ・タブの切り替えから呼ばれる。"""
        self.applyCommandFilter()

    def clearCommandFilter(self, *event: Any) -> str:
        """検索語とタグを既定へ戻し、検索欄から抜ける。

        Esc は停止(StopCommandWithEsc)にも割り当ててある。検索欄に
        いるあいだは絞り込みの解除として使い、"break" を返して停止側へ
        伝わらないようにする。打ち間違いで走行中のコマンドが止まると
        困るため、ここで確実に止める。
        """
        self.search_name.set("")
        self.tag_name.set(TAG_ALL)
        self._rebuild_tag_chips()
        self.applyCommandFilter()
        self._leaveSearchBox()
        return "break"

    def _leaveSearchBox(self, *event: Any) -> Any:
        """検索欄からフォーカスを外す。

        入れっぱなしだと、キーボード操作でコントローラを動かすつもりの
        打鍵が検索欄へ入ってしまう。Enter で「入力を終える」操作として
        抜けられるようにした。
        """
        self.Command_nb.focus_set()
        return "break"

    def openCommandPalette(self, *event: Any) -> str:
        """Ctrl+K でコマンドを検索して実行する小窓を開く。

        Combobox を開いて目で探す操作を、キーボードだけで済ませる。
        候補・表示名・並び順はすべて一覧側と同じ材料（タグと使用履歴）を
        使う。ここで独自の規則を作ると、同じ名前で探しているのに一覧と
        結果が違う、という分かりにくい状態になる。

        走行中は開かない。選び直せてしまうと、いま走っているコマンドと
        画面の表示が食い違い、Stop が何に対する操作か分からなくなる。
        """
        if self.runner.is_busy():
            print("実行中はコマンドを切り替えられません")
            return "break"

        if self._palette is not None:
            self._palette.lift()
            return "break"

        # いま見えているタブを対象にする。Python と Mcu で候補が別なので、
        # 画面と違うタブのコマンドを出すと選んだあとに取り違える。
        names = self.py_all_names
        tag_table = self.py_tags
        if self.Command_nb.index(self.Command_nb.select()) != 0:
            names = self.mcu_all_names
            tag_table = self.mcu_tags

        # 表示名は一覧と同じ組み立て方にする（タグ前置＋使用履歴）
        labels = {}
        for name in names:
            tags = tag_table.get(name, [])
            label = CommandTags.displayName(name, tags)
            used = CommandStats.summary(self.command_stats, name)
            labels[name] = f"{label}  — {used}" if used else label

        def onClose() -> None:
            self._palette = None

        self._palette = CommandPalette.CommandPalette(
            self.root,
            list(names),
            labels,
            self.command_stats,
            self._runFromPalette,
            onClose,
        )
        return "break"

    def _commandKind(self, command: Any) -> str:
        """履歴用の種別。MCU コマンドだけ区別し、あとは Python 扱いにする。

        runner が履歴の行へ付ける印。表示名への変換は kind_label が行う。
        """
        if isinstance(command, McuCommandBase.McuCommand):
            return CommandHistory.KIND_MCU
        return CommandHistory.KIND_PYTHON

    def selectCommandByName(self, kind: str, name: str) -> bool:
        """履歴から選び直す。表示を合わせて選ぶだけ（実行しない）。

        実行中は選べない（いま走っている表示と食い違うため）。絞り込みで
        一覧から外れていると選べないので、パレットと同じ条件で先に解除
        する。選べたら True。_runFromPalette の振る舞いは変えない。
        """
        if self.runner.is_busy():
            return False
        combo = self.py_cb
        if kind == CommandHistory.KIND_MCU:
            self.Command_nb.select(1)
            combo = self.mcu_cb
        else:
            self.Command_nb.select(0)

        # 絞り込みで一覧から外れていると選べないので、先に解除する。
        # 検索欄に文字が残ったままだと、実行後の一覧が空に見えて戸惑う。
        if self.search_name.get() or self.tag_name.get() != TAG_ALL:
            self.clearCommandFilter()

        # 素の名前 → いまの表示名。表示名は使用履歴で変わるため毎回引き直す
        relabel = {n: lb for lb, n in self._shown_names.get(combo, {}).items()}
        label = relabel.get(name)
        if label is None:
            print(f"コマンドが見つかりません: {name}")
            logger.warning(f"Command not found in the list: {name}")
            return False

        combo.set(label)
        self._populate_command_tv()
        self.assignCommand()
        return True

    def _runFromPalette(self, name: str) -> None:
        """パレットで選ばれたコマンドを一覧へ反映してから実行する。

        ここで直接コマンドを生成せず、既存の経路（表示を合わせてから
        startPlay）に通す。生成と開始を2か所に持つと、停止や一時停止の
        状態管理が二重になり、どちらが正か決められなくなる。
        """
        combo = self.py_cb
        if self.Command_nb.index(self.Command_nb.select()) != 0:
            combo = self.mcu_cb

        # 絞り込みで一覧から外れていると選べないので、先に解除する。
        # 検索欄に文字が残ったままだと、実行後の一覧が空に見えて戸惑う。
        if self.search_name.get() or self.tag_name.get() != TAG_ALL:
            self.clearCommandFilter()

        # 素の名前 → いまの表示名。表示名は使用履歴で変わるため毎回引き直す
        relabel = {n: lb for lb, n in self._shown_names.get(combo, {}).items()}
        label = relabel.get(name)
        if label is None:
            print(f"コマンドが見つかりません: {name}")
            logger.warning(f"Command not found in the list: {name}")
            return

        combo.set(label)
        self._populate_command_tv()
        self.assignCommand()
        self.startPlay()

    def openTagEditor(self, *event: Any) -> None:
        """選択中のコマンドのタグを編集する小窓を開く。

        窓の中身は TagEditor.py へ切り出した。ここに残すのは「どの
        タブが選ばれているか」「開いている窓を1つに保つ」という、
        この画面にしか分からない判断だけにする。
        """
        combo = self.py_cb
        table = self.py_tags
        if self.Command_nb.index(self.Command_nb.select()) != 0:
            combo = self.mcu_cb
            table = self.mcu_tags

        # 開いている最中に本体を触られると、保存時に食い違う。
        if self._tag_editor is not None:
            self._tag_editor.lift()
            return

        def onClose() -> None:
            self._tag_editor = None

        self._tag_editor = TagEditor.openEditor(
            self.root,
            self._selectedName(combo),
            table,
            self.setCommandItems,
            onClose,
        )

    def _selectedName(self, combo: ttk.Combobox) -> str:
        """Combobox の表示（タグ前置つき）から、素のコマンド名へ戻す。

        表示と鍵を分けておかないと、タグを付け替えただけで別物として
        扱われる。引くのは常に素の名前にする。
        """
        label = combo.get()
        return self._shown_names.get(combo, {}).get(label, label)

    def _restoreSelection(
        self, combo: ttk.Combobox, mapping: dict[str, type], target: type | None
    ) -> None:
        """リロード前に選んでいたクラスと同じ名前のものを選び直す。"""
        if target is None:
            return
        wanted = CommandTags.commandName(target)
        for label, name in self._shown_names.get(combo, {}).items():
            if name == wanted and label in combo["values"]:
                combo.set(label)
                return

    def assignCommand(self) -> None:
        """選択クラスが変わった場合だけ、選択時インスタンスを作り直す。"""
        if self.runner.is_busy():
            return

        def ensure(current: Any, selected: Any) -> Any:
            if selected is None:
                return None
            if current is not None and type(current) is selected:
                return current
            return self._buildCommand(selected)

        mcu_class = self.mcu_map.get(self._selectedName(self.mcu_cb))
        self.mcu_cur_command = ensure(self.mcu_cur_command, mcu_class)
        py_class = self.py_map.get(self._selectedName(self.py_cb))
        self.py_cur_command = ensure(self.py_cur_command, py_class)

        if self.Command_nb.index(self.Command_nb.select()) == 0:
            self.cur_command = self.py_cur_command
            sel_kind = "PY"
            sel_name = self._selectedName(self.py_cb)
        else:
            self.cur_command = self.mcu_cur_command
            sel_kind = "MCU"
            sel_name = self._selectedName(self.mcu_cb)
        enabled = self.cur_command is not None
        self.startButton["state"] = "normal" if enabled else "disabled"
        self._update_run_card(sel_kind, sel_name, self.cur_command)

    def _update_run_card(self, kind_lbl: str, name: str, command: Any) -> None:
        title_var = getattr(self, "selected_title_var", None)
        if title_var is None:
            return
        if not name or command is None:
            self.selected_kind_lbl.configure(text="--")
            title_var.set("（コマンド未選択）")
            self.selected_meta_var.set("")
            self._inline_input_state = build_inline_inputs(
                self.inline_inputs_frame, None, WindowUtils.APP_DIR
            )
            self._last_inline_cmd_cls = None
            return
        self.selected_kind_lbl.configure(text=kind_lbl)
        title_var.set(name)
        used = CommandStats.summary(self.command_stats, name)
        self.selected_meta_var.set(used or "実行履歴なし")
        cmd_cls = type(command)
        if cmd_cls is not self._last_inline_cmd_cls:
            self._last_inline_cmd_cls = cmd_cls
            spec = getattr(cmd_cls, "POKECON_INPUTS", None)
            self._inline_input_state = build_inline_inputs(
                self.inline_inputs_frame,
                spec,
                WindowUtils.APP_DIR,
                initial_values=self._last_input_values.get(name),
                on_open_dialog=lambda c=command: self._open_input_detail_dialog(c),
            )

    def _open_input_detail_dialog(self, command: Any) -> None:
        spec = getattr(type(command), "POKECON_INPUTS", None)
        if not spec or input_dialog.is_open():
            return
        result = input_dialog.prompt(self.root, spec, WindowUtils.APP_DIR)
        if result.values is not None:
            name = CommandTags.commandName(type(command))
            self._last_input_values[name] = dict(result.values)
            command.pokecon_input_values = dict(result.values)

    def _buildCommand(self, cmd_class: Any) -> Any:
        """コマンドを1つ生成する。失敗したら None を返す。

        ダイアログを出すコマンドはワーカースレッドから tk を触ることに
        なるため、生成した時点で GUI のルートを渡しておく。画像認識の
        コマンドは gui（プレビュー）を受け取れるが、通常のコマンドは
        受け取れず、渡し口が無いままだった。属性で渡せば全種類に効く。
        """
        if cmd_class is None:
            return None
        try:
            if issubclass(cmd_class, PythonCommandBase.ImageProcPythonCommand):
                # 旧: except TypeError で握っていたため、コマンド内部で起きた
                # TypeError まで「古い形式」と誤判定し引数1つで再生成していた。
                # シグネチャを見て渡せる引数の数を先に決める。
                # preview は代理越しに渡す。ワーカーから Canvas を直接触ると
                # Tk のスレッド制約に触れるため、描画系は GUI スレッドへ
                # 回す（CaptureAreaProxy）。
                gui = self.preview
                if gui is not None:
                    gui = CaptureAreaProxy(self.root, gui, self.inbox)
                if WindowUtils.acceptsGuiArg(cmd_class):
                    command = cmd_class(self.camera, gui)
                else:
                    command = cmd_class(self.camera)
                # 画像＋音声の併用コマンドには音声源を属性で渡す。
                # gui_root と同じく、渡せなくても致命扱いにしない。
                # 画像コマンドは _initAudio を通らないため _sound_triggers
                # が無い。AudioMixin 持ちだけ空リストを補う（他に影響させない）。
                try:
                    command.audio = self.audio_service.capture
                    if hasattr(command, "onSoundDetected") and not hasattr(
                        command, "_sound_triggers"
                    ):
                        command._sound_triggers = []
                except Exception as e:
                    logger.debug(f"audio を渡せませんでした: {e}")
            elif issubclass(cmd_class, PythonCommandBase.AudioPythonCommand):
                audio = self.audio_service.capture
                if WindowUtils.acceptsAudioArg(cmd_class):
                    command = cmd_class(audio)
                else:
                    command = cmd_class()
            else:
                command = cmd_class()
        except Exception:
            name = getattr(cmd_class, "NAME", getattr(cmd_class, "__name__", "?"))
            logger.error(traceback.format_exc())
            print(f"コマンドの初期化に失敗しました: {name}")
            return None

        # ダイアログを GUI スレッドで作らせるための足がかり。
        # PythonCommandBase._guiRoot がここを最初に見る。
        # McuCommand はダイアログを出さないので渡す意味が無く、
        # 無用な属性を生やさないよう対象を絞る。
        if isinstance(command, PythonCommandBase.PythonCommand):
            # 代入できないコマンド（__slots__ や __setattr__ を持つもの）が
            # あるため握る。ここは初期化の失敗として扱ってはいけない。
            # 失敗を致命扱いにすると __slots__ のコマンドが選べなくなり、
            # 以前に直した後方互換の破壊を再発させる。
            # 渡せなくても従来どおり動く（ダイアログが呼び出し元の
            # スレッドで作られるだけで、これは以前と同じ）。
            try:
                command.gui_root = self.root
            except Exception as e:
                # ログ欄にも出す。debug だけだと、ダイアログまわりで
                # 妙な挙動を追うときに手がかりが残らない。
                name = getattr(cmd_class, "NAME", getattr(cmd_class, "__name__", "?"))
                message = f"gui_root を渡せませんでした（{name}）: {e}"
                print(message)
                logger.debug(message)
        # 設定はここでは渡さない。以前は command.settings = self.settings と
        # 参照ごと渡していたが、それでは reload_com_port が tk 変数の get()
        # をワーカースレッドから呼ぶことになり、Tcl を別スレッドで触る形に
        # なっていた。COM の設定は Start の直前に GUI スレッド
        # で _snapshotSerialConfig() が通常の Python 値へ写す。生成から Start
        # までに COM ポートを選び直される可能性があるため、渡す時点は生成時
        # ではなく Start 直前でなければならない。

        return command

    def _snapshotSerialConfig(self, command: Any) -> None:
        """COM の設定を通常の Python 値へ写してコマンドへ渡す。

        必ず GUI スレッド（Start のコールバック）から呼ぶこと。tk 変数の
        get() は Tcl インタプリタを呼ぶため、コマンド側のワーカー
        スレッドから読むと Tkinter のスレッド制約に触れる。ここで int /
        str へ落としてしまえば、以後は Tk と無関係な値になる。

        写す時点が Start の直前であることも要点。コマンドの生成は選択時に
        行われるので、生成時に渡すと、そのあと COM ポートを選び直しても
        古い値のまま残る。Start のたびに上書きする。

        値そのものは画面の変数（self.com_port など）から取る。settings は
        起動時に読んだ内容で、画面で選び直した分は _on_setting_changed()
        を通るまで入らない。いま繋いでいる先と一致するのは画面側。
        """
        try:
            config = {
                "com_port": int(self.com_port.get()),
                "com_port_name": str(self.com_port_name.get()),
                "baud_rate": self._currentBaudRate(),
            }
        except (tk.TclError, ValueError) as e:
            # 空欄や未選択のときは変換に失敗する。ここで止めはしない
            # （COM を使わないコマンドまで動かせなくなる）。渡さなければ
            # reload_com_port が理由を出して False を返す。
            logger.warning(f"COM の設定を写せませんでした: {e}")
            return

        try:
            command.serial_config = config
        except Exception:
            # __slots__ や __setattr__ を持つコマンドには渡せない。
            # gui_root と同じ扱いで、渡せなくても実行そのものは続ける。
            logger.debug(f"serial_config を渡せませんでした: {type(command)}")

    def _apply_runner_state(self) -> None:
        """runner の状態を実行中の見た目へ映す（状態変更の合図で呼ばれる）。

        状態の持ち主は runner。ここは表示だけを直す。
        一時停止に対応しない種類（MCU コマンド）では Pause を押せない
        ようにする。押せるのに「対応していません」とだけ出るのは、
        壊れて見える。
        """
        state = self.runner.state
        if state == "running":
            command = self.runner.running_command
            self.startButton["text"] = "■ 停止 (Esc)"
            self.startButton["style"] = "Danger.TButton"
            self.startButton["command"] = self.stopPlay
            self.startButton["state"] = "normal"
            self.reloadCommandButton["state"] = "disabled"
            supports_pause = callable(getattr(command, "togglePause", None))
            self.pauseButton["text"] = "⏸ 一時停止"
            self.pauseButton["state"] = "normal" if supports_pause else "disabled"
            self._running_command = str(getattr(command, "NAME", ""))
            self._paused = False
        elif state == "stopping":
            self.startButton["state"] = "disabled"
            if self._paused:
                self._paused = False
                self.pauseButton["text"] = "⏸ 一時停止"
        else:
            self.startButton["text"] = "▶ 開始 (F6)"
            self.startButton["style"] = "Primary.TButton"
            self.startButton["command"] = self.startPlay
            self.startButton["state"] = "normal"
            self.reloadCommandButton["state"] = "normal"
            self.pauseButton["text"] = "⏸ 一時停止"
            self.pauseButton["state"] = "disabled"
            self._paused = False
            self._running_command = ""
        self._on_running_state_changed_cb(self._running_command, self._paused)
        self.update_history_buttons()
        self._on_refresh_connection_controls_cb()
        self._update_title()

    def _refresh_after_run(self) -> None:
        """実行終了後の一覧の作り直し（runner からの合図で呼ばれる）。

        走行中は選択を動かさないため見送っていた分を、空いた時点で
        実際の履歴に合わせる。失敗時の通知は runner 側が行う。
        履歴タブも同じ合図で作り直す（件数と missing 表示のため）。
        """
        self._refreshTagChoices()
        self.applyCommandFilter()
        self.refresh_history_view()

    def reloadCommands(self) -> None:
        """リロード後も同じコマンドが選ばれた状態に戻す。

        復元は表示位置ではなく名前で行う。絞り込みや並び替えが入ると
        位置は当てにならないうえ、タグを前置した表示名も変わりうる。
        """
        # 実行中の再ロードを断る。ボタンは disabled にしてあるが、
        # F5 のキーバインドは生きているため、ここで塞がないと通る。
        # 走っているインスタンスは古いクラス定義を持ったまま、モジュール
        # 側のグローバルやクラス変数だけが新しくなり、新旧が混在する。
        if self.runner.is_busy():
            print("実行中はコマンドを再ロードできません")
            logger.warning("Reload is unavailable while a command is running")
            return

        old_py = self.py_map.get(self._selectedName(self.py_cb))
        old_mcu = self.mcu_map.get(self._selectedName(self.mcu_cb))

        self.py_classes = self.py_loader.reload()
        self._merge_pack_commands()
        self.mcu_classes = self.mcu_loader.reload()

        self.setCommandItems()
        self._restoreSelection(self.py_cb, self.py_map, old_py)
        self._restoreSelection(self.mcu_cb, self.mcu_map, old_mcu)
        self.assignCommand()
        print("Finished reloading command modules.")
        logger.info("Reloaded commands.")
        # 一覧の顔ぶれが変わると履歴の missing 表示も変わるため作り直す。
        self.refresh_history_view()

    def startPlay(self, *event: Any) -> None:
        """選択中のコマンドを開始する。

        選ぶこと（assignCommand）と COM 設定の写しだけをここで行い、
        開始の手順そのものは runner が持つ。写しは Start の直前に
        行う。生成時に渡すと、そのあと COM ポートを選び直しても
        古い値のまま残る。

        `POKECON_INPUTS` を宣言しているコマンドは、ここで実行時引数を
        1回だけ聞く。取消なら開始しない（履歴にも残さない）。
        """
        self.assignCommand()
        command = self.cur_command
        if command is not None:
            if not self._resolve_start_inputs(command):
                return
            self._snapshotSerialConfig(command)
        self.runner.request_start(command, self.serial.sender)

    def _resolve_start_inputs(self, command: Any) -> bool:
        """開始前の引数を確定する。インライン入力があればダイアログを出さず渡す。"""
        spec = getattr(type(command), "POKECON_INPUTS", None)
        if not spec:
            command.pokecon_input_values = {}
            return True
        if self.runner.is_busy():
            print("実行中は引数を指定できません")
            logger.warning("Start refused while a command is running")
            return False
        inline = self._inline_input_state
        cmd_cls = type(command)
        if (
            inline is not None
            and inline.supported
            and cmd_cls is self._last_inline_cmd_cls
        ):
            values, err = inline.collect(WindowUtils.APP_DIR)
            if values is not None:
                self._last_input_values[CommandTags.commandName(cmd_cls)] = dict(values)
                command.pokecon_input_values = values
                return True
            if err:
                print(err)
                logger.warning("Start refused at inline inputs: %s" % err)
                return False
        if input_dialog.is_open():
            print("引数の入力中です（先に閉じてください）")
            return False
        result = input_dialog.prompt(self.root, spec, WindowUtils.APP_DIR)
        if result.values is None:
            if result.error:
                print(result.error)
                logger.warning("Start refused at the input dialog: %s" % result.error)
            else:
                print("引数の指定を取り消しました")
                logger.info("Start cancelled at the input dialog")
            return False
        self._last_input_values[CommandTags.commandName(cmd_cls)] = dict(result.values)
        command.pokecon_input_values = result.values
        return True

    def stopPlay(self) -> None:
        """実行中のコマンドへ停止を要求する（手順は runner が持つ）。"""
        self.runner.request_stop()

    def stopPlayPost(self, token: int | None = None) -> None:
        """後方互換の入口。後始末は runner が受け付ける。

        実行中のコマンド（の _cleanup）が直接呼ぶ場合があるため
        名前だけ残す。新規のコードは runner.stop_post を使うこと。
        """
        self.runner.stop_post(token)

    def _stopPlayPostOnGui(self, token: int | None = None) -> None:
        """後方互換の入口。実体は runner が持つ。"""
        self.runner.post_on_gui(token)

    def ReloadCommandWithF5(self, *event: Any) -> None:
        # 実行中の可否は reloadCommands 側で判断する。入口ごとに条件を
        # 書くと、片方だけ直したときに挙動が食い違う。
        self.reloadCommands()

    def StartCommandWithF6(self, *event: Any) -> None:
        if self.runner.is_busy():
            print("Command is now working!")
            logger.debug("Command is now working!")
            return
        self.startPlay()

    def StopCommandWithEsc(self, *event: Any) -> None:
        # 停止処理の最中は受け付けない。二重に end() を呼ぶ意味が無い。
        if self.runner.state == "running":
            self.runner.request_stop()

    def togglePause(self) -> None:
        """実行中のコマンドを一時停止／再開する。

        停止（Stop）はコマンドを終わらせるため、次に動かすときは最初
        からやり直しになる。長い手順の途中で少し手を離したいだけの
        ときに使えないので、状態を保ったまま足止めする口を分けて置く。

        一時停止に対応しない種類ではボタン自体を disabled にしてある
        （_apply_runner_state）。ここへ来るのは F7 の打鍵だけ。
        """
        # 走っているものを優先する。編集画面の試し実行は一覧の選択
        # （cur_command）とは別の命令で走るため、選択側を止めても効かない。
        cmd = self.runner.running_command or self.cur_command
        if cmd is None or not getattr(cmd, "alive", False):
            return
        if not callable(getattr(cmd, "togglePause", None)):
            # MCU コマンドなど、一時停止に対応しない種類
            print("This command does not support pause.")
            return
        paused = cmd.togglePause()
        self._show_paused(bool(paused))

    def _show_paused(self, paused: bool) -> None:
        """一時停止ボタンの表示と題名を、命令の状態へ揃える。"""
        self.pauseButton["text"] = "再開" if paused else "一時停止"
        self._paused = paused
        self._on_running_state_changed_cb(self._running_command, self._paused)
        self._update_title()

    def set_running_paused(self, paused: bool) -> None:
        """走っている命令を指定の状態（一時停止／再開）へ揃える。

        編集画面のボタンから呼ぶ。切り替え（togglePause）だと、本体側で
        先に押されていたときに逆へ戻してしまうため、状態を指定させる。
        """
        cmd = self.runner.running_command
        is_paused = getattr(cmd, "isPaused", None)
        if self.runner.state != "running" or not callable(is_paused):
            return
        if bool(is_paused()) != bool(paused):
            self.togglePause()

    def syncPauseState(self) -> None:
        """命令が自分から止まった（区切り・1つ進む）ときに表示を揃える。

        GUI スレッドの見回り（編集画面の窓の after）から呼ぶ。作業スレッドは
        Tk を触れないため、命令の状態を読んで表示側を合わせに行く。
        """
        cmd = self.runner.running_command
        is_paused = getattr(cmd, "isPaused", None)
        if self.runner.state != "running" or not callable(is_paused):
            return
        paused = bool(is_paused())
        if paused != bool(self._paused):
            self._show_paused(paused)

    def start_external_command(
        self, cmd_class: Any, input_values: dict[str, Any] | None = None
    ) -> str | None:
        """一覧に無いクラス（編集画面の試し実行）を本体と同じ手順で走らせる。

        GUI スレッドから呼ぶ。開始できたら None、できなければ理由を返す。
        作る（_buildCommand）・COM の写し・開始（runner）は Start と同じ
        経路を通し、カメラ・音声・ダイアログの渡し方を揃える。
        `input_values` は呼び出し側（/run）が確定済みの実行時引数。
        """
        if self.runner.is_busy():
            return "本体で別のコマンドが実行中です（止めてから試してください）"
        if input_dialog.is_open():
            return "実行時引数の入力中です（先に閉じてください）"
        command = self._buildCommand(cmd_class)
        if command is None:
            return "コマンドを作れませんでした（本体のログ欄を確認してください）"
        command.pokecon_input_values = dict(input_values or {})
        self._snapshotSerialConfig(command)
        self.runner.request_start(command, self.serial.sender)
        if self.runner.running_command is not command:
            return "開始できませんでした（本体のログ欄を確認してください）"
        return None

    def PauseCommandWithF7(self, *event: Any) -> None:
        if self.runner.state == "running":
            self.togglePause()
