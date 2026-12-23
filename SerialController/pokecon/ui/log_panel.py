#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""log_panel.py - ログ欄の組み立てと表示ポンプを受け持つ独立パネル.

LogPanel はコンポジションで Window から依存を受け取り、1欄ぶんの描画は
ui/log_view.py の LogView、キューは LogPane が持つ。
ここは欄どうしの連携（下の欄から上へ飛ぶ・検索の対象・絞り込み）と、
一定間隔の取り出しを行う。

ログ欄の形（2026-10 に作り直し）
--------------------------------
「ログ」タブ
  上の欄 … すべての出力を時系列で。水準ごとに色と記号、時刻、
           同じ行のまとめ（×N）、末尾にいる間だけ追従。
  下の欄 … 結果とエラー。print2 の出力、エラー・警告、手でピン留め
           した行だけが残る。上の欄は流れて消えるが、こちらは残る。
           行をクリックすると、上の欄のその時点へ飛んで前後が見える
           （IDE の「問題」パネルと出力の関係）。
「入力」タブ
  シリアルへ送った操作のログ（量の桁が違うので別タブのまま）。
下端のツールバー
  検索（Ctrl+F、Enter で次・Shift+Enter で前）、エラー/警告の件数
  （押すと次の箇所へ）、「表示」メニュー（絞り込み・時刻・折り返し・
  まとめ・集約・入力ログの記録・コピー・保存・消去）。
"""

from __future__ import annotations

import functools
import time
import tkinter as tk
import tkinter.filedialog as filedialog
import tkinter.ttk as ttk
import traceback
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain.log_model import (
    FILTER_GROUPS,
    FILTER_LABELS,
    PROBLEM_LEVELS,
    LineClassifier,
    LogClearCommand,
    LogEntry,
    entries_for,
    visible_levels,
)
from pokecon.ui import LogPane, WindowGeometry
from pokecon.ui.log_view import LogView, level_tag
from pokecon.ui.widgets.tooltip import Tooltip

_STREAM_HINT = "コマンドの出力がここに流れます。"
_PIN_HINT = "エラー・警告・ピン留めした行がここに残ります"
_INPUT_HINT = "コントローラーへ送った操作がここに出ます。"
_INPUT_OFF_HINT = "入力ログの記録は止まっています。\n「表示」メニューから再開できます。"
#: 下の欄の見出しに出す知らせを消すまでの時間。
_STATUS_MS = 4000
#: 検索語の入力から実際に探すまでの待ち（打つたびに全文を走らせない）。
_FIND_DEBOUNCE_MS = 200


class LogPanel:
    """ログ表示・フィルタ・検索の独立コンポジション用パネル。"""

    def __init__(
        self,
        *,
        root_provider: Callable[[], Any] = lambda: None,
        serial_provider: Callable[[], Any] = lambda: None,
        settings_provider: Callable[[], Any] = lambda: None,
        camera_provider: Callable[[], Any] = lambda: None,
        preview_provider: Callable[[], Any] = lambda: None,
        runner_provider: Callable[[], Any] = lambda: None,
        on_setting_changed: Callable[[], Any] = lambda: None,
        on_pin_visibility: Callable[[bool], Any] = lambda _opened: None,
        on_video_stats: Callable[[float], Any] = lambda _fps: None,
        is_closing: Callable[[], bool] = lambda: False,
    ) -> None:
        self._root_provider = root_provider
        self._serial_provider = serial_provider
        self._settings_provider = settings_provider
        self._camera_provider = camera_provider
        self._preview_provider = preview_provider
        self._runner_provider = runner_provider
        self._on_setting_changed_cb = on_setting_changed
        self._on_log_pin_visibility = on_pin_visibility
        self.publishVideoStats = on_video_stats
        self._is_closing_cb = is_closing
        self._closed = False

        self.frame_1: Any = None
        self.log_area: Any = None
        self.log_nb: Any = None
        self.log_pane: Any = None
        self.logView: Any = None
        self.pinView: Any = None
        self.pinTabView: Any = None
        self.pin_tab_frame: Any = None
        self._pin_frame: Any = None
        self._pin_visible = False
        self._log_pin_tab_mode = False
        self.inputView: Any = None
        self.logArea: Any = None
        self.subLogArea: Any = None
        self.inputLogArea: Any = None
        self.show_input_log: Any = None
        self.log_show_time: Any = None
        self.log_wrap: Any = None
        self.log_group_similar: Any = None
        self.log_collect_problems: Any = None
        self.log_bar: Any = None
        self.log_search_var: Any = None
        self.log_find_status: Any = None
        self.log_status_var: Any = None
        self.log_filter_vars: dict[str, Any] = {}
        self.log_problem_buttons: dict[str, Any] = {}
        self._log_search_entry: Any = None
        self._log_search_hint: Any = None
        self._log_find_after: Any = None
        self._log_status_after: Any = None
        self._log_target: Any = None
        self._log_classifier: LineClassifier = LineClassifier()
        self._log_problem_counts: dict[str, int] = {
            level: 0 for level in PROBLEM_LEVELS
        }
        self._pin_title: Any = None
        self._display_after_id: Any = None
        self._sash_after_id: Any = None
        self._sash_restore_attempts = 0
        self._stat_ticks = 0
        self._log_flush_ms = 0.0
        self._log_flush_max_ms = 0.0
        self._pump_gap_max_ms = 0.0
        self._pump_last_at: float | None = None
        self._log_trim_noticed = False
        self._video_telemetry: Any = None

    @property
    def root(self) -> Any:
        return self._root_provider()

    @property
    def serial(self) -> Any:
        return self._serial_provider()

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
    def runner(self) -> Any:
        return self._runner_provider()

    @property
    def _closing(self) -> bool:
        return self._closed or bool(self._is_closing_cb())

    def _on_setting_changed(self) -> None:
        self._on_setting_changed_cb()

    def build(self, parent: Any) -> ttk.Frame:
        """ログ欄を親フレーム内に組み立てる。"""
        self.frame_1 = parent
        self._build_log_area()
        return self.log_area

    def apply_settings(self, settings: Any) -> None:
        self._load_log_view_settings(settings)

    def collect_settings(self, settings: Any) -> None:
        self._store_log_view_settings(settings)

    def start_pump(self) -> None:
        """ログ表示ポンプを開始する。"""
        if self.logArea is None:
            return
        self._closed = False
        self._display_after_id = self.logArea.after(
            LogPane.FLUSH_INTERVAL_MS, self.display_text
        )

    def close(self) -> None:
        """ログ欄が持つすべての after 予約を取り消す。二重呼び出し安全。"""
        self._closed = True
        root = self.root
        for widget, attr in (
            (self.logArea, "_display_after_id"),
            (root, "_sash_after_id"),
            (root, "_log_find_after"),
            (root, "_log_status_after"),
        ):
            after_id = getattr(self, attr, None)
            if after_id is None or widget is None:
                continue
            try:
                widget.after_cancel(after_id)
            except (tk.TclError, ValueError):
                pass
            setattr(self, attr, None)

    # -- 組み立て ------------------------------------------------------------

    def _build_log_area(self) -> None:
        """ログ欄を組み立てる。

        入力ログは1操作で press と release の2行が出るため、コマンドの
        print と同じ欄に流すと押し流されて読めなくなる（量の桁が違う）。
        タブを分けて、必要なときだけ見に行けるようにしている。

        「ログ」タブの上下は役割で分ける。上は流れる時系列、下は残す一覧。
        従来は下が print2 専用で、使わないスクリプトでは常に空だった。
        エラー・警告も下へ集めることで、どのスクリプトでも下の欄が働く。
        """
        self._log_classifier = LineClassifier()
        self._log_problem_counts = {level: 0 for level in PROBLEM_LEVELS}
        self._log_find_after = None
        self._log_status_after = None
        # 表示の設定。設定ファイルはこの後（Window.loadSettings）で読まれる
        # ため、ここでは既定値で組み、_load_log_view_settings で合わせる。
        self.log_show_time = tk.BooleanVar(master=self.root, value=True)
        self.log_wrap = tk.BooleanVar(master=self.root, value=True)
        self.log_group_similar = tk.BooleanVar(master=self.root, value=True)
        self.log_collect_problems = tk.BooleanVar(master=self.root, value=True)
        self.show_input_log = tk.BooleanVar(master=self.root, value=True)

        self.log_area = ttk.Frame(self.frame_1)
        self.log_area.rowconfigure(0, weight=1)
        self.log_area.columnconfigure(0, weight=1)
        self.log_nb = ttk.Notebook(self.log_area)

        self.log_pane = ttk.PanedWindow(self.log_nb, orient="vertical")
        self.logView = LogView(self.log_pane, empty_hint=_STREAM_HINT)
        # weight を付けておくと、ウィンドウを広げた分が両方へ配分される
        self.log_pane.add(self.logView, weight=3)

        pin_frame = ttk.Frame(self.log_pane, width=320, height=120)
        pin_frame.rowconfigure(1, weight=1)
        pin_frame.columnconfigure(0, weight=1)
        head = ttk.Frame(pin_frame)
        head.grid(row=0, column=0, sticky="ew")
        self._pin_title = ttk.Label(head, text="結果とエラー")
        self._pin_title.pack(side="left", padx=(4, 0))
        self.log_status_var = tk.StringVar(master=self.root, value="")
        self._log_status_label = ttk.Label(
            head, textvariable=self.log_status_var, foreground="#7A4A00"
        )
        self._log_status_label.pack(side="left", padx=(8, 0))
        clear_pins = ttk.Button(
            head, text="消去", width=5, command=self._clear_pins, takefocus=False
        )
        clear_pins.pack(side="right")
        Tooltip(clear_pins, "この欄の内容を消します（ログ全体は消えません）")
        self.pinView = LogView(
            pin_frame, empty_hint=_PIN_HINT, on_activate=self._on_pin_activated
        )
        self.pinView.text.configure(cursor="hand2", height=4)
        Tooltip(
            self.pinView.text,
            "行をクリックすると、上のログのその時点へ移動します",
        )
        self.pinView.grid(row=1, column=0, sticky="nsew")
        # tabs_right では結果を「ログ | 入力 | 結果とエラー」の3番目のタブに
        # 出す。pinView と同じ内容を写す別ビュー（親を付け替えられないため）。
        self.pin_tab_frame = ttk.Frame(self.log_nb)
        self.pin_tab_frame.rowconfigure(0, weight=1)
        self.pin_tab_frame.columnconfigure(0, weight=1)
        self.pinTabView = LogView(
            self.pin_tab_frame, empty_hint=_PIN_HINT, on_activate=self._on_pin_activated
        )
        self.pinTabView.text.configure(cursor="hand2")
        self.pinTabView.grid(row=0, column=0, sticky="nsew")
        Tooltip(
            self.pinTabView.text,
            "行をクリックすると、ログのその時点へ移動します",
        )
        self.log_nb.add(self.pin_tab_frame, text="問題・重要")
        self.log_nb.hide(self.pin_tab_frame)
        self._log_pin_tab_mode = False
        # 既定は畳む。件数（✖/⚠）を押したときだけ出す。狭いログ欄で
        # 上下 2 段に分けると、どちらも読めない高さになるため。
        self._pin_frame = pin_frame
        self._pin_visible = False
        self.log_nb.add(self.log_pane, text="出力ログ")

        # 入力ログは書式（InputLogConfig）が時刻を持つので、ここでは出さない。
        # 押下ごとの行は回数より時刻の並びが大事なのでまとめない。
        self.inputView = LogView(
            self.log_nb, empty_hint=_INPUT_HINT, show_time=False, group_similar=False
        )
        self.log_nb.add(self.inputView, text="入力ログ")
        # タブ順は 出力ログ → 入力ログ → 問題・重要。作成順の都合で先頭に
        # 入っている結果タブを、入力の後ろへ移す。
        try:
            self.log_nb.forget(self.pin_tab_frame)
            self.log_nb.add(self.pin_tab_frame, text="問題・重要")
            self.log_nb.hide(self.pin_tab_frame)
        except tk.TclError:
            pass
        self.log_nb.grid(column=0, padx="5", pady=(5, 2), row=0, sticky="nsew")

        # 従来の名前（Window・E2E が参照）。実体は各欄の Text。
        self.logArea = self.logView.text
        self.subLogArea = self.pinView.text
        self.inputLogArea = self.inputView.text
        self._log_target = self.logView
        self._log_font_size = 9
        for view in (self.logView, self.pinView, self.inputView, self.pinTabView):
            view.text.bind(
                "<FocusIn>", lambda _e, v=view: self._set_log_target(v), add="+"
            )
            view.text.bind(
                "<ButtonPress-1>", lambda _e, v=view: self._set_log_target(v), add="+"
            )
            view.text.bind("<Button-3>", lambda e, v=view: self._log_menu(e, v))
            # Ctrl+ホイール / Ctrl+± / Ctrl+0 で全ログ欄の文字サイズを同期拡大縮小
            view.text.bind("<Control-MouseWheel>", self._on_log_wheel_zoom)
            view.text.bind("<Control-Button-4>", lambda _e: self._zoom_log_font(1))
            view.text.bind("<Control-Button-5>", lambda _e: self._zoom_log_font(-1))
            view.text.bind("<Control-plus>", lambda _e: self._zoom_log_font(1))
            view.text.bind("<Control-equal>", lambda _e: self._zoom_log_font(1))
            view.text.bind("<Control-minus>", lambda _e: self._zoom_log_font(-1))
            view.text.bind("<Control-0>", lambda _e: self._set_log_font_size(9))
        self.log_nb.bind("<<NotebookTabChanged>>", self._on_log_tab_changed, add="+")

        self._build_log_toolbar()
        # 仕切り位置の復元は、ウィジェットの大きさが確定してからでないと
        # 効かない（構築直後は高さが1のため sashpos が無視される）。
        self._sash_after_id = self.root.after_idle(self._restore_sash)

    def _build_log_toolbar(self) -> None:
        """ログ欄の下の1段。左に検索、右に件数と「表示」メニュー。

        欄が狭くても1段に収まるよう、常に使う物（検索・件数）だけを出し、
        たまにしか変えない物はメニューへ入れる。
        """
        bar = ttk.Frame(self.log_area)
        bar.grid(column=0, padx="5", pady=(0, 4), row=1, sticky="ew")
        # レイアウト切替（layout_panel の _apply_layout）で出し入れするため、
        # ローカル変数だと外から触れず「隠せない」バーになる。
        self.log_bar = bar
        bar.columnconfigure(3, weight=1)

        self.log_search_var = tk.StringVar(master=self.root, value="")
        self.log_find_status = tk.StringVar(master=self.root, value="")
        entry = ttk.Entry(bar, textvariable=self.log_search_var, width=18)
        entry.grid(row=0, column=0, sticky="w")
        self._log_search_entry = entry
        Tooltip(entry, "ログを検索（Ctrl+F）。Enter で次、Shift+Enter で前、Esc で解除")
        entry.bind("<Return>", lambda _e: self._log_find_step(False))
        entry.bind("<Shift-Return>", lambda _e: self._log_find_step(True))
        entry.bind("<Escape>", self._log_find_cancel)
        # 何の欄か分かるよう、空のときだけ薄く書いておく（ttk.Entry には
        # placeholder が無いので、ラベルを重ねて出し入れする）。
        hint = ttk.Label(
            entry, text="ログを検索", foreground="#767676", background="#FFFFFF"
        )
        self._log_search_hint = hint
        hint.bind("<Button-1>", lambda _e: entry.focus_set())

        def _sync_hint(*_args: Any) -> None:
            if self.log_search_var.get() or entry.focus_get() is entry:
                hint.place_forget()
            else:
                hint.place(x=4, rely=0.5, anchor="w")

        entry.bind("<FocusIn>", _sync_hint, add="+")
        entry.bind("<FocusOut>", _sync_hint, add="+")
        self.log_search_var.trace_add("write", _sync_hint)
        _sync_hint()
        self.log_search_var.trace_add("write", self._on_search_typed)
        prev_btn = ttk.Button(
            bar, text="▲", width=2, command=lambda: self._log_find_step(True)
        )
        prev_btn.grid(row=0, column=1)
        next_btn = ttk.Button(
            bar, text="▼", width=2, command=lambda: self._log_find_step(False)
        )
        next_btn.grid(row=0, column=2)
        Tooltip(prev_btn, "前の一致へ（Shift+Enter）")
        Tooltip(next_btn, "次の一致へ（Enter）")
        self._log_find_status_label = ttk.Label(
            bar, textvariable=self.log_find_status, foreground="#6B6B6B"
        )
        self._log_find_status_label.grid(row=0, column=3, sticky="w", padx=(4, 0))

        style = ttk.Style(self.root)
        style.configure("LogError.TButton", foreground="#A0001C")
        style.configure("LogWarning.TButton", foreground="#7A4A00")
        self.log_problem_buttons = {}
        for col, (level, mark, name) in enumerate(
            (("error", "✖", "エラー"), ("warning", "⚠", "警告")), start=4
        ):
            btn = ttk.Button(
                bar,
                text=f"{mark} 0",
                width=5,
                style=f"Log{level.capitalize()}.TButton",
                command=functools.partial(self._on_problem_button, level),
            )
            btn.grid(row=0, column=col, padx=(2, 0))
            Tooltip(btn, f"{name}の件数。押すと下の欄を開き、次の{name}へ移動します")
            self.log_problem_buttons[level] = btn

        menu_btn = ttk.Menubutton(bar, text="表示", width=5)
        menu_btn.grid(row=0, column=6, padx=(4, 0))
        Tooltip(menu_btn, "ログの表示方法を切り替える")
        menu_btn["menu"] = self._build_log_view_menu(menu_btn)

        # Ctrl+F はどこにフォーカスがあっても検索欄へ。Ctrl+K（コマンド
        # パレット）と同じく root に結ぶ。
        self.root.bind("<Control-f>", self._focus_log_search, add="+")
        self.root.bind("<Control-F>", self._focus_log_search, add="+")

    def apply_theme(self, palette: dict[str, str], mode: str) -> None:
        """テーマパレットをログ 4 ビューと件数バッジへ反映する。"""
        for view in (self.logView, self.pinView, self.inputView, self.pinTabView):
            if view is not None:
                view.apply_theme(palette, mode)
        try:
            style = ttk.Style(self.root)
            style.configure(
                "LogError.TButton",
                foreground=palette["danger_fg"],
                background=palette["danger_bg"],
                bordercolor=palette["danger"],
            )
            style.configure(
                "LogWarning.TButton",
                foreground=palette["warn_fg"],
                background=palette["warn_bg"],
                bordercolor=palette["warn"],
            )
        except tk.TclError:
            pass
        hint = getattr(self, "_log_search_hint", None)
        if hint is not None:
            try:
                hint.configure(
                    background=palette["bg_input"],
                    foreground=palette["text_muted"],
                )
            except tk.TclError:
                pass
        status_lbl = getattr(self, "_log_status_label", None)
        if status_lbl is not None:
            try:
                status_lbl.configure(foreground=palette["warn"])
            except tk.TclError:
                pass
        find_lbl = getattr(self, "_log_find_status_label", None)
        if find_lbl is not None:
            try:
                find_lbl.configure(foreground=palette["text_secondary"])
            except tk.TclError:
                pass

    def _build_log_view_menu(self, owner: Any) -> tk.Menu:
        menu = tk.Menu(owner, tearoff=False)
        self.log_filter_vars = {}
        for group in FILTER_GROUPS:
            # 絞り込みは保存しない。次の起動で「行が出ない」と迷わせないため。
            var = tk.BooleanVar(master=self.root, value=True)
            self.log_filter_vars[group] = var
            menu.add_checkbutton(
                label=f"{FILTER_LABELS[group]}を表示",
                variable=var,
                command=self._apply_log_filters,
            )
        menu.add_separator()
        menu.add_checkbutton(
            label="時刻を表示",
            variable=self.log_show_time,
            command=self._apply_log_view_settings,
        )
        menu.add_checkbutton(
            label="長い行を折り返す",
            variable=self.log_wrap,
            command=self._apply_log_view_settings,
        )
        menu.add_checkbutton(
            label="同じ行の繰り返しを ×N にまとめる",
            variable=self.log_group_similar,
            command=self._apply_log_view_settings,
        )
        menu.add_checkbutton(
            label="エラーと警告を下の欄にも集める",
            variable=self.log_collect_problems,
            command=self._apply_log_view_settings,
        )
        menu.add_checkbutton(
            label="入力ログを記録する",
            variable=self.show_input_log,
            command=self._on_input_log_toggled,
        )
        menu.add_separator()
        menu.add_command(label="この欄をすべてコピー", command=self._log_copy_all)
        menu.add_command(label="この欄をファイルに保存...", command=self._log_save)
        menu.add_separator()
        menu.add_command(label="ログをすべて消去", command=self.clearAllLogs)
        return menu

    # -- 設定の反映 ----------------------------------------------------------

    def _apply_log_view_settings(self) -> None:
        """メニューで変えたとき。反映して保存する。"""
        self._reflect_log_view()
        self._on_setting_changed()

    def _reflect_log_view(self) -> None:
        show_time = bool(self.log_show_time.get())
        wrap = bool(self.log_wrap.get())
        group = bool(self.log_group_similar.get())
        for view in (self.logView, self.pinView, self.pinTabView):
            view.set_show_time(show_time)
            view.group_similar = group
        for view in (self.logView, self.pinView, self.inputView, self.pinTabView):
            view.set_wrap(wrap)
        self.inputView.set_empty_hint(
            _INPUT_HINT if self.show_input_log.get() else _INPUT_OFF_HINT
        )

    def _load_log_view_settings(self, settings: Any) -> None:
        """設定ファイルの値を表示へ（Window._apply_settings_to_widgets から）。"""
        self.log_show_time.set(bool(settings.log_show_time.get()))
        self.log_wrap.set(bool(settings.log_wrap.get()))
        self.log_group_similar.set(bool(settings.log_group_similar.get()))
        self.log_collect_problems.set(bool(settings.log_collect_problems.get()))
        self.show_input_log.set(bool(settings.input_log_enabled.get()))
        self._reflect_log_view()

    def _store_log_view_settings(self, settings: Any) -> None:
        """表示の値を設定へ（保存の直前に Window から）。"""
        settings.log_show_time.set(bool(self.log_show_time.get()))
        settings.log_wrap.set(bool(self.log_wrap.get()))
        settings.log_group_similar.set(bool(self.log_group_similar.get()))
        settings.log_collect_problems.set(bool(self.log_collect_problems.get()))
        settings.input_log_enabled.set(bool(self.show_input_log.get()))

    def _apply_log_filters(self) -> None:
        groups = {g: bool(v.get()) for g, v in self.log_filter_vars.items()}
        shown = visible_levels(groups)
        sev = getattr(self, "_severity_filter", None)
        if sev == "error":
            shown = {"error"}
        elif sev == "warning":
            shown = {"warning"}
        hidden = {lv for levels in FILTER_GROUPS.values() for lv in levels} - shown
        self.logView.set_hidden_levels(hidden)
        # 絞り込みで行が消えたら、検索の件数も見えている物に合わせ直す。
        if self.log_search_var.get():
            self.log_find()

    def _on_input_log_toggled(self) -> None:
        """入力ログの ON/OFF。切ると Sender 側で出力そのものを止める。

        表示だけ止めても、行を作る処理とキューの往復は残る。元を止めた
        ほうが軽く、意図も分かりやすい。
        """
        enabled = bool(self.show_input_log.get())
        self.serial.set_input_log_enabled(enabled)
        self.settings.input_log_enabled.set(enabled)
        self.inputView.set_empty_hint(_INPUT_HINT if enabled else _INPUT_OFF_HINT)
        self._on_setting_changed()

    # -- 欄の選択（検索・コピーの対象） --------------------------------------

    def _on_log_wheel_zoom(self, event: Any) -> str:
        delta = getattr(event, "delta", 0)
        if delta > 0:
            return self._zoom_log_font(1)
        if delta < 0:
            return self._zoom_log_font(-1)
        return "break"

    def _zoom_log_font(self, step: int) -> str:
        return self._set_log_font_size(self._log_font_size + step)

    def _set_log_font_size(self, size: int) -> str:
        applied = size
        for view in (self.logView, self.pinView, self.inputView, self.pinTabView):
            if view is not None:
                applied = view.set_font_size(size)
        self._log_font_size = applied
        self._log_status(f"ログ文字サイズ: {applied}pt")
        return "break"

    def _set_log_target(self, view: LogView) -> None:
        if view is not self._log_target:
            self._log_target.clear_find()
            self._log_target = view
            self.log_find_status.set("")

    def _on_log_tab_changed(self, _event: Any = None) -> None:
        try:
            idx = self.log_nb.index("current")
        except tk.TclError:
            return
        if idx == 1:
            self._set_log_target(self.inputView)
            placeholder = "入力を検索"
        elif idx == 2:
            self._set_log_target(self.pinTabView)
            placeholder = "結果を検索"
        else:
            self._set_log_target(self.logView)
            placeholder = "ログを検索"
        hint = getattr(self, "_log_search_hint", None)
        if hint is not None:
            try:
                hint.configure(text=placeholder)
            except tk.TclError:
                pass

    # -- 検索 ----------------------------------------------------------------

    def log_find(self, backwards: bool = False) -> tuple[int, int]:
        """検索語で対象の欄を探し、(何件目, 全件) を返す。状態欄も更新する。"""
        pattern = self.log_search_var.get()
        found = self._log_target.find(pattern, backwards)
        if not pattern:
            self.log_find_status.set("")
        elif found[1] == 0:
            self.log_find_status.set("見つかりません")
        else:
            self.log_find_status.set(f"{found[0]}/{found[1]}")
        return found

    def _log_find_step(self, backwards: bool) -> str:
        self.log_find(backwards)
        return "break"

    def _on_search_typed(self, *_args: Any) -> None:
        if self._log_find_after is not None:
            try:
                self.root.after_cancel(self._log_find_after)
            except (tk.TclError, ValueError):
                pass
        self._log_find_after = self.root.after(_FIND_DEBOUNCE_MS, self._run_typed_find)

    def _run_typed_find(self) -> None:
        self._log_find_after = None
        if self._closing:
            return
        # 語が変わったら一致の並びも変わる。読んでいる位置から探し直す。
        self._log_target.clear_find()
        self.log_find()

    def _log_find_cancel(self, _event: Any = None) -> str:
        self.log_search_var.set("")
        self._log_target.clear_find()
        self.log_find_status.set("")
        self._log_target.text.focus_set()
        return "break"

    def _focus_log_search(self, _event: Any = None) -> str:
        self._log_search_entry.focus_set()
        self._log_search_entry.select_range(0, "end")
        return "break"

    # -- エラー・警告への移動 ------------------------------------------------

    def _log_next_problem(self, level: str) -> None:
        """上の欄の次のエラー（警告）へ。隠していれば見えるようにする。"""
        group = "error" if level == "error" else "warning"
        var = self.log_filter_vars.get(group)
        if var is not None and not var.get():
            var.set(True)
            self._apply_log_filters()
        if not self._log_pin_tab_mode:
            self.log_nb.select(0)
        if self.logView.next_tagged(level_tag(level)) is None:
            self._log_status(f"{'エラー' if level == 'error' else '警告'}はありません")

    def _on_problem_button(self, level: str) -> None:
        """✕/▲ ボタンでエラーのみ / 警告のみをトグル絞り込みする（空文字で解除）。"""
        cur = getattr(self, "_severity_filter", None)
        if not level or cur == level:
            self._severity_filter = None
        else:
            self._severity_filter = level
            if getattr(self, "_clean_log_card", None) is not None:
                self.switch_clean_tab("log")
        self._apply_log_filters()
        card = getattr(self, "_clean_log_card", None)
        if card is not None:
            card.set_severity_filter(self._severity_filter)
        if self._severity_filter == "error":
            self._log_status("エラーのみ表示中（もう一度 ✕ または「絞込解除」で復帰）")
        elif self._severity_filter == "warning":
            self._log_status("警告のみ表示中（もう一度 ▲ または「絞込解除」で復帰）")
        else:
            self._log_status("絞り込みを解除しました")

    def _show_pin(self) -> None:
        """結果とエラーの欄を開く（既定は畳んだ状態）。"""
        if self._log_pin_tab_mode:
            self.log_nb.select(self.pin_tab_frame)
            return
        if self._pin_visible:
            return
        self.log_pane.add(self._pin_frame, weight=2)
        self._pin_visible = True
        callback = getattr(self, "_on_log_pin_visibility", None)
        if callable(callback):
            callback(True)
        self.root.after_idle(self._place_pin_sash)
        # 追加直後はまだ前の高さで計算されることがある。配置後に一度直す。
        self.root.after(150, self._place_pin_sash)

    def _place_pin_sash(self) -> None:
        if self._log_pin_tab_mode or not self._pin_visible:
            return
        try:
            height = self.log_pane.winfo_height()
            if height > 1:
                # 下段はログ欄の半分まで。ただし上段に 3〜4 行を残す。
                pin_h = min(height // 2, max(24, height - 60))
                self.log_pane.sashpos(0, height - pin_h)
        except tk.TclError:
            pass

    def setLogPinTabMode(self, enabled: bool) -> None:
        """tabs_right では結果を3番目のタブ、それ以外は従来の下段にする。"""
        enabled = bool(enabled)
        if enabled == getattr(self, "_log_pin_tab_mode", False):
            return
        self._log_pin_tab_mode = enabled
        if enabled:
            if self._pin_visible:
                try:
                    self.log_pane.forget(self._pin_frame)
                except tk.TclError:
                    pass
                self._pin_visible = False
            try:
                self.log_nb.tab(self.pin_tab_frame, state="normal")
            except tk.TclError:
                pass
        else:
            try:
                self.log_nb.hide(self.pin_tab_frame)
            except tk.TclError:
                pass
            try:
                if self.log_nb.index("current") == 2:
                    self.log_nb.select(0)
            except tk.TclError:
                pass

    def enable_clean_chrome(self, log_card: Any) -> None:
        """クリーンルーム LogCard 内へ埋め込む際に旧タブ帯・旧下部バーを隠す。"""
        self._clean_log_card = log_card
        self._log_pin_tab_mode = True
        try:
            self.log_nb.configure(style="CleanLog.TNotebook")
            self.log_nb.grid_configure(padx=0, pady=0)
            self.log_nb.add(self.pin_tab_frame, text="問題・重要")
            self.log_nb.select(self.log_pane)
        except tk.TclError:
            pass
        try:
            if self.log_bar is not None:
                self.log_bar.grid_remove()
        except tk.TclError:
            pass
        self._update_problem_buttons()

    def switch_clean_tab(self, tab: str) -> None:
        """LogCard 上部のピルボタンから表示タブを切り替える。"""
        try:
            if tab == "input":
                self.log_nb.select(self.inputView)
            elif tab == "issues":
                self.log_nb.select(self.pin_tab_frame)
            else:
                self.log_nb.select(self.log_pane)
        except tk.TclError:
            pass
        card = getattr(self, "_clean_log_card", None)
        if card is not None:
            card.set_active_tab(tab)

    def _update_problem_buttons(self) -> None:
        marks = {"error": "✖", "warning": "⚠"}
        for level, btn in self.log_problem_buttons.items():
            btn.configure(text=f"{marks[level]} {self._log_problem_counts[level]}")
        count = self.pinView.line_count()
        title = f"結果とエラー（{count}）" if count else "結果とエラー"
        self._pin_title.configure(text=title)
        try:
            self.log_nb.tab(self.pin_tab_frame, text=title)
        except tk.TclError:
            pass
        card = getattr(self, "_clean_log_card", None)
        if card is not None:
            card.set_counts(
                int(self._log_problem_counts.get("error", 0)),
                int(self._log_problem_counts.get("warning", 0)),
                int(count),
            )

    # -- 下の欄から上の欄へ --------------------------------------------------

    def _on_pin_activated(self, pin_abs: int) -> None:
        anchor = self.pinView.anchors.get(pin_abs)
        if anchor is None:
            self._log_status("この行は上の欄に対応する位置がありません")
            return
        line = self.logView.line_of(anchor)
        if line is None:
            self._log_status("元の行は上の欄から消えています（上限超過または消去）")
            return
        if self.logView.is_line_hidden(line):
            for var in self.log_filter_vars.values():
                var.set(True)
            self._apply_log_filters()
        if getattr(self, "_log_pin_tab_mode", False):
            try:
                self.log_nb.select(self.log_pane)
            except tk.TclError:
                pass
        self.logView.jump_to_line(line)

    def _log_status(self, message: str) -> None:
        self.log_status_var.set(message)
        if self._log_status_after is not None:
            try:
                self.root.after_cancel(self._log_status_after)
            except (tk.TclError, ValueError):
                pass
        self._log_status_after = self.root.after(_STATUS_MS, self._clear_log_status)

    def _clear_log_status(self) -> None:
        self._log_status_after = None
        try:
            self.log_status_var.set("")
        except tk.TclError:
            pass

    def _pin_line(self, line: int) -> None:
        """上の欄の1行を下の欄へピン留めする（右クリックから）。"""
        view = self.logView
        tags = view.text.tag_names(f"{line}.0 lineend")
        level = next((t[3:] for t in tags if t.startswith("lv_")), "info")
        entry = LogEntry(view.line_text(line), level)
        entry_list = [entry]
        anchor_list = [view.abs_of(line)]
        self.pinView.append(entry_list, anchors=anchor_list)
        self.pinTabView.append(entry_list, anchors=anchor_list)
        self._update_problem_buttons()

    # -- 右クリック ----------------------------------------------------------

    def _log_menu(self, event: Any, view: LogView) -> str:
        self._set_log_target(view)
        line = view.line_at(event.x, event.y)
        has_line = 1 <= line <= view.line_count()
        has_sel = bool(view.text.tag_ranges("sel"))
        menu = tk.Menu(view.text, tearoff=False)
        if view is self.logView:
            menu.add_command(
                label="この行を下の欄にピン留め",
                command=lambda: self._pin_line(line),
                state="normal" if has_line else "disabled",
            )
            menu.add_separator()
        if view is self.pinView or view is self.pinTabView:
            menu.add_command(
                label="上の欄のこの位置へ移動",
                command=lambda: self._on_pin_activated(view.abs_of(line)),
                state="normal" if has_line else "disabled",
            )
            menu.add_separator()
        menu.add_command(
            label="選択範囲をコピー",
            command=lambda: self._copy_text(view.text.get("sel.first", "sel.last")),
            state="normal" if has_sel else "disabled",
        )
        menu.add_command(
            label="この行をコピー",
            command=lambda: self._copy_text(view.line_text(line)),
            state="normal" if has_line else "disabled",
        )
        menu.add_command(label="この欄をすべてコピー", command=self._log_copy_all)
        menu.add_command(label="この欄をファイルに保存...", command=self._log_save)
        menu.add_separator()
        menu.add_command(label="この欄を消去", command=lambda: self._clear_view(view))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _copy_text(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _log_copy_all(self) -> None:
        self._copy_text(self._log_target.all_text())
        self._log_status("コピーしました")

    def _log_save(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="ログを保存",
            defaultextension=".txt",
            initialfile=time.strftime("pokecon-log-%Y%m%d-%H%M%S.txt"),
            filetypes=[("テキスト", "*.txt"), ("すべて", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(self._log_target.all_text())
        except OSError as exc:
            logger.warning(f"ログを保存できませんでした: {exc}")
            print(f"ログを保存できませんでした: {exc}")
            return
        self._log_status("保存しました")

    # -- 消去 ----------------------------------------------------------------

    def _clear_view(self, view: LogView) -> None:
        view.clear()
        if view is self.logView:
            self._log_classifier = LineClassifier()
        if view is self.pinView:
            self.pinTabView.clear()
            self._log_problem_counts = {level: 0 for level in PROBLEM_LEVELS}
        elif view is self.pinTabView:
            self.pinView.clear()
            self._log_problem_counts = {level: 0 for level in PROBLEM_LEVELS}
        self._update_problem_buttons()

    def _clear_pins(self) -> None:
        self._clear_view(self.pinView)

    def clearLog(self) -> None:
        """いま見えているタブのログを消す（ログタブは上下とも）。"""
        for view in self._active_log_views():
            self._clear_view(view)

    def clearAllLogs(self) -> None:
        for view in (self.logView, self.pinView, self.inputView):
            self._clear_view(view)

    def _active_log_views(self) -> list[LogView]:
        try:
            idx = self.log_nb.index("current")
            if idx == 1:
                return [self.inputView]
            if idx == 2:
                return [self.pinTabView]
            if self._log_pin_tab_mode:
                return [self.logView]
        except tk.TclError:
            pass
        return [self.logView, self.pinView]

    def _active_log_areas(self) -> list:
        """選択中のタブに対応する Text を返す（ログタブは2枚）。"""
        return [view.text for view in self._active_log_views()]

    def _active_log_area(self) -> tk.Text:
        """後方互換。主たる1枚を返す。"""
        return self._active_log_areas()[0]

    # -- 映像の実測 ----------------------------------------------------------

    def _log_video_stats(self) -> None:
        """取込fpsと表示fpsを5秒ごとに1行出す（ラグの切り分け用）。"""
        telemetry = getattr(self, "_video_telemetry", None)
        if telemetry is None:
            from pokecon.runtime.video_telemetry import VideoTelemetryLogger

            telemetry = VideoTelemetryLogger()
            self._video_telemetry = telemetry
        emitted = telemetry.tick(
            camera=getattr(self, "camera", None),
            preview=getattr(self, "preview", None),
            runner=getattr(self, "runner", None),
            log_flush_ms=float(getattr(self, "_log_flush_ms", 0.0)),
            log_flush_max_ms=float(getattr(self, "_log_flush_max_ms", 0.0)),
            pump_gap_max_ms=float(getattr(self, "_pump_gap_max_ms", 0.0)),
            publish_video_stats=getattr(self, "publishVideoStats", None),
        )
        if emitted:
            self._log_flush_max_ms = 0.0
            self._pump_gap_max_ms = 0.0

    # -- 仕切り位置 ---------------------------------------------------------

    def _restore_sash(self) -> None:
        if self._closing or getattr(self, "_log_pin_tab_mode", False):
            return
        self._sash_after_id = None
        self._sash_restore_attempts += 1
        try:
            restored = WindowGeometry.restoreSash(self.log_pane, self.settings)
            if not restored and self._sash_restore_attempts < 50:
                self._sash_after_id = self.root.after(100, self._restore_sash)
                return
        except (tk.TclError, RuntimeError):
            return
        if not restored:
            logger.warning("ログ欄の仕切り位置を復元できませんでした")
        self.log_pane.bind("<ButtonRelease-1>", self._remember_sash, add="+")

    def _remember_sash(self, *event: Any) -> None:
        if self._log_pin_tab_mode or not self._pin_visible:
            return
        if WindowGeometry.rememberSash(self.log_pane, self.settings):
            self._on_setting_changed()

    # -- 取り出しポンプ ------------------------------------------------------

    def _to_entries(self, items: list[Any], dropped: int, kind: str) -> list[LogEntry]:
        """キューの中身を LogEntry へそろえる。kind は stream / result / input。"""
        entries: list[LogEntry] = []
        if dropped:
            entries.append(
                LogEntry(
                    f"… {dropped} 行を省略しました（出力が速すぎて表示が追いつきません）",
                    "system",
                )
            )
        for item in items:
            if isinstance(item, LogEntry):
                entries.append(item)
                continue
            # 書かれた時刻（LogPane.StampedLine）があればそれを使う。
            ts = getattr(item, "ts", None)
            if kind == "stream":
                entries.extend(self._log_classifier.entries(str(item), ts))
            elif kind == "result":
                entries.extend(entries_for(str(item), "result", "all", ts))
            else:
                entries.extend(entries_for(str(item), "input", ts=ts))
        return entries

    def _apply_log_clear(self, target: str) -> None:
        """キュー経由の消去命令を GUI スレッドで実行する。"""
        if target == "pins":
            self._clear_pins()
        elif target == "all":
            self._clear_view(self.logView)
            self._clear_pins()
        else:
            self._clear_view(self.logView)

    def _append_stream_batch(self, stream: list[LogEntry]) -> None:
        if not stream:
            return
        base_before = self.logView._base
        abs_lines = self.logView.append(stream)
        if self.logView._base != base_before and not getattr(
            self, "_log_trim_noticed", False
        ):
            # 黙って消えると「出たはずの行が無い」と迷わせる。一度だけ知らせる。
            self._log_trim_noticed = True
            self._log_status(
                f"上の欄は最新 {self.logView.max_lines} 行だけを残します"
                "（下の欄の行は残ります）"
            )
        collect = bool(self.log_collect_problems.get())
        pins: list[LogEntry] = []
        anchors: list[int] = []
        problem_added = False
        for entry, abs_line in zip(stream, abs_lines):
            if not entry.pin:
                continue
            if entry.level in PROBLEM_LEVELS:
                self._log_problem_counts[entry.level] += 1
                problem_added = True
                if not collect:
                    continue
            pins.append(entry)
            anchors.append(abs_line)
        if pins:
            self.pinView.append(pins, anchors=anchors)
            self.pinTabView.append(pins, anchors=anchors)
        if pins or problem_added:
            self._update_problem_buttons()

    def _pump_logs(self) -> None:
        """キューを取り出し、上の欄へ流し、残す行を下の欄へ写す。"""
        items, dropped = LogPane.drain(LogPane.text_queue)
        sub_items, sub_dropped = LogPane.drain(LogPane.sub_log_queue)
        pending: list[LogEntry] = []
        if dropped:
            pending.extend(self._to_entries([], dropped, "stream"))
        for item in items:
            if isinstance(item, LogClearCommand):
                self._append_stream_batch(pending)
                pending.clear()
                self._apply_log_clear(item.target)
                continue
            pending.extend(self._to_entries([item], 0, "stream"))
        if sub_dropped:
            pending.extend(self._to_entries([], sub_dropped, "result"))
        for item in sub_items:
            if isinstance(item, LogClearCommand):
                self._append_stream_batch(pending)
                pending.clear()
                self._apply_log_clear(item.target)
                continue
            pending.extend(self._to_entries([item], 0, "result"))
        self._append_stream_batch(pending)
        in_items, in_dropped = LogPane.drain(LogPane.input_log_queue)
        if in_items or in_dropped:
            self.inputView.append(self._to_entries(in_items, in_dropped, "input"))

    def display_text(self) -> None:
        self._display_after_id = None
        if self._closing:
            return
        # ポンプ自体の間隔の最大も見る。GUI スレッドが詰まると
        # 200ms 周期が崩れる。描画もログ流しも軽いのに間隔だけ
        # 開くなら、別の after 予約や重い処理が主犯である。
        now = time.perf_counter()
        last_at = getattr(self, "_pump_last_at", None)
        self._pump_last_at = now
        if last_at is not None:
            gap_ms = (now - last_at) * 1000.0
            if gap_ms > getattr(self, "_pump_gap_max_ms", 0.0):
                self._pump_gap_max_ms = gap_ms
        try:
            flush_began = time.perf_counter()
            # シリアルが開いている間は未フラッシュの入力ログをキューへ流してから
            # アイドル判定を行う（入力ログ取りこぼし防止）。
            serial = getattr(self, "serial", None)
            if serial is not None and serial.is_open():
                flush = getattr(serial, "flush_input_log", None)
                if callable(flush):
                    flush()
            # 待機時高速路：全キュー空ならTcl往復を省く。
            # qsizeは目安であり、競合で残っていても次周期で拾うだけ（欠落なし）。
            if not LogPane.queues_idle_hint():
                self._pump_logs()
            flush_ms = (time.perf_counter() - flush_began) * 1000.0
            prev = getattr(self, "_log_flush_ms", 0.0)
            self._log_flush_ms = (
                flush_ms if prev <= 0.0 else prev * 0.9 + flush_ms * 0.1
            )
            if flush_ms > getattr(self, "_log_flush_max_ms", 0.0):
                self._log_flush_max_ms = flush_ms
            self._log_video_stats()
        except tk.TclError:
            if not self._closing:
                logger.debug("ログWidget破棄中の更新を停止しました")
        except Exception:
            # ここの失敗をログ欄へ流すと、壊れたポンプが自分の失敗を
            # 流し続けることになる。ファイルにだけ残す。
            logger.bind(gui=False).error(traceback.format_exc())
        finally:
            if not self._closing:
                try:
                    self._display_after_id = self.logArea.after(
                        LogPane.FLUSH_INTERVAL_MS, self.display_text
                    )
                except (tk.TclError, RuntimeError):
                    self._display_after_id = None
