#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""history_panel.py - 実行履歴タブの組み立てと選び直し・再実行を担う独立 UI パネル。

1 回の実行 = 1 行を新しい順に並べ、ダブルクリック / Enter で選び直して
実行できる。存在しない命令の行は薄く出し、実行の対象にしない。

CommandStats（回数 + 最終日時）とは別物で、そちらには触らない。
Tk ウィジェットに触るのは GUI スレッドだけにする。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.messagebox as tkmsg
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain import CommandHistory
from pokecon.ui.widgets.tab_fit import TabFit
from pokecon.ui.widgets.tooltip import Tooltip

_HISTORY_TITLES: dict[str, str] = {
    "started": "日時",
    "kind": "種別",
    "name": "コマンド",
    "result": "結果",
    "seconds": "所要時間",
}

_HISTORY_COLUMNS: tuple[str, ...] = ("started", "kind", "name", "result", "seconds")
_HISTORY_SEARCH_DEBOUNCE_MS = 120


class HistoryPanel:
    """実行履歴タブの独立コンポジション用パネル（PanelHostProxy 非依存）。"""

    def __init__(
        self,
        *,
        runner_provider: Callable[[], Any],
        history_provider: Callable[[], list[Any]],
        py_map_provider: Callable[[], dict[str, Any]],
        mcu_map_provider: Callable[[], dict[str, Any]],
        on_start_play: Callable[[], Any],
        on_stop_play: Callable[[], Any],
        on_select_command: Callable[[str, str], bool],
        root_provider: Callable[[], Any] = lambda: None,
        notebook_provider: Callable[[], Any] = lambda: None,
        command_tab_provider: Callable[[], Any] = lambda: None,
    ) -> None:
        self._runner_provider = runner_provider
        self._history_provider = history_provider
        self._py_map_provider = py_map_provider
        self._mcu_map_provider = mcu_map_provider
        self._on_start_play = on_start_play
        self._on_stop_play = on_stop_play
        self._on_select_command = on_select_command
        self._root_provider = root_provider
        self._notebook_provider = notebook_provider
        self._command_tab_provider = command_tab_provider

        self.tab_history: Any = None
        self.history_lf: Any = None
        self.history_tv: Any = None
        self.history_query: Any = None
        self.history_search_entry: Any = None
        self.history_count_label: Any = None
        self.history_empty_label: Any = None
        self.historyRunButton: Any = None
        self.historyStopButton: Any = None
        self.historySelectButton: Any = None
        self.historyDeleteButton: Any = None
        self.historyClearButton: Any = None
        self.history_menu: Any = None
        self._history_tab_fit: TabFit | None = None
        self._history_sort_column: str = "started"
        self._history_sort_desc: bool = True
        self._history_visible_columns: list[str] = list(_HISTORY_COLUMNS)
        self._history_by_id: dict[int, Any] | None = None
        self._history_search_after_id: str | None = None
        self._history_confirm: Callable[[], bool] = self._ask_history_clear_confirm

    def build(self, tab_history: Any, *, viewport: Any = None) -> ttk.Frame:
        """実行履歴タブの UI を組み立てる。"""
        self.tab_history = tab_history
        self._history_sort_column = "started"
        self._history_sort_desc = True
        self.history_lf = ttk.Frame(tab_history, padding=(6, 4))

        search_f = ttk.Frame(self.history_lf)
        search_f.pack(fill="x", padx=5, pady=2, side="top")
        ttk.Label(search_f, text="検索").pack(side="left", padx="2")
        self.history_query = tk.StringVar()
        self.history_search_entry = ttk.Entry(search_f, textvariable=self.history_query)
        self.history_search_entry.pack(side="left", fill="x", expand=True, padx="2")
        Tooltip(
            self.history_search_entry,
            "実行履歴を名前・結果・種別・日時で絞り込む（Esc で解除）",
        )
        self.history_search_entry.bind(
            "<KeyRelease>", self._on_history_search_changed, add=""
        )
        self.history_search_entry.bind(
            "<Escape>", self._on_history_search_escape, add=""
        )
        self.history_search_entry.bind(
            "<Return>", self._on_history_search_leave, add=""
        )
        self.history_search_entry.bind(
            "<KP_Enter>", self._on_history_search_leave, add=""
        )
        self.history_count_label = ttk.Label(search_f, text="0 件")
        self.history_count_label.pack(side="right", padx="2")

        list_f = ttk.Frame(self.history_lf)
        list_f.pack(fill="both", expand=True, padx=5, pady="2", side="top")
        self.history_tv = ttk.Treeview(
            list_f,
            columns=_HISTORY_COLUMNS,
            show="headings",
            selectmode="extended",
            height=8,
        )
        for column in _HISTORY_COLUMNS:
            self.history_tv.heading(
                column,
                text=_HISTORY_TITLES[column],
                command=lambda c=column: self.sort_history_by(c),
            )
        self.history_tv.column("started", width=130, stretch=False)
        self.history_tv.column("kind", width=60, stretch=False)
        self.history_tv.column("name", width=150, stretch=True)
        self.history_tv.column("result", width=90, stretch=False)
        self.history_tv.column("seconds", width=60, stretch=False, anchor="e")
        self.history_tv.tag_configure("running", foreground="#0066CC")
        self.history_tv.tag_configure("error", foreground="#CC0000")
        self.history_tv.tag_configure("missing", foreground="gray50")
        scrollbar = ttk.Scrollbar(
            list_f, orient="vertical", command=self.history_tv.yview
        )
        self.history_tv.configure(yscrollcommand=scrollbar.set)
        self._history_visible_columns = list(_HISTORY_COLUMNS)
        self.history_tv.bind("<Configure>", self._fit_history_columns, add="+")
        self.history_tv.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.history_tv.bind("<Double-1>", self._on_history_double_click)
        self.history_tv.bind("<Return>", self._on_history_return_key)
        self.history_tv.bind("<KP_Enter>", self._on_history_return_key)
        self.history_tv.bind("<Delete>", self._on_history_delete_key)
        self.history_tv.bind("<Control-c>", self._on_history_copy_key)
        self.history_tv.bind("<Control-C>", self._on_history_copy_key)
        self.history_tv.bind("<<TreeviewSelect>>", self._on_history_selected)
        self.history_tv.bind("<Button-3>", self._on_history_right_click)

        self.history_empty_label = ttk.Label(
            list_f,
            text="実行履歴はまだありません",
            anchor="center",
            justify="center",
            wraplength=260,
        )

        button_f = ttk.Frame(self.history_lf)
        button_f.pack(fill="x", padx=5, pady=(0, 5), side="top")
        for col in range(3):
            button_f.columnconfigure(col, weight=1)
        self.historyRunButton = ttk.Button(
            button_f, text="実行", command=self.run_history_selection
        )
        self.historyRunButton.grid(row=0, column=0, padx=2, pady=1, sticky="ew")
        self.historyStopButton = ttk.Button(
            button_f, text="停止", command=self.stop_from_history
        )
        self.historyStopButton.grid(row=0, column=1, padx=2, pady=1, sticky="ew")
        self.historySelectButton = ttk.Button(
            button_f, text="コマンドに設定", command=self.select_history_selection
        )
        self.historySelectButton.grid(row=0, column=2, padx=2, pady=1, sticky="ew")
        self.historyDeleteButton = ttk.Button(
            button_f, text="削除", command=self.delete_history_selection
        )
        self.historyDeleteButton.grid(row=1, column=0, padx=2, pady=1, sticky="ew")
        self.historyClearButton = ttk.Button(
            button_f, text="全消去", command=self.clear_history
        )
        self.historyClearButton.grid(row=1, column=2, padx=2, pady=1, sticky="ew")

        self.history_menu = tk.Menu(self._root_provider(), tearoff=0)
        self.history_menu.add_command(label="実行", command=self.run_history_selection)
        self.history_menu.add_command(label="停止", command=self.stop_from_history)
        self.history_menu.add_command(
            label="コマンドタブで選択", command=self.select_history_selection
        )
        self.history_menu.add_command(
            label="コマンド名をコピー", command=self.copy_history_selection
        )
        self.history_menu.add_separator()
        self.history_menu.add_command(
            label="履歴から削除", command=self.delete_history_selection
        )
        self.history_menu.add_command(
            label="履歴をすべて消去", command=self.clear_history
        )
        self._history_tab_fit = TabFit(
            tab_history,
            self.history_lf,
            viewport,
            expand_height=True,
        )
        self._update_history_heading_marks()
        self.refresh_history_view()
        return self.history_lf

    def apply_theme(self, palette: dict[str, str], _mode: str) -> None:
        """テーマパレットを履歴 Treeview タグへ反映する。"""
        tv = getattr(self, "history_tv", None)
        if tv is None:
            return
        try:
            tv.tag_configure("running", foreground=palette["accent"])
            tv.tag_configure("error", foreground=palette["danger"])
            tv.tag_configure("missing", foreground=palette["text_muted"])
        except tk.TclError:
            pass

    def _ask_history_clear_confirm(self) -> bool:
        """全消去の確認。検証では差し替えて使う。"""
        try:
            return bool(
                tkmsg.askyesno(
                    "履歴の消去",
                    "実行履歴をすべて消去しますか？",
                    parent=self._root_provider(),
                )
            )
        except Exception as e:
            logger.warning(f"履歴消去の確認が出せませんでした: {e}")
            return False

    def _history_entry_by_iid(self, iid: str) -> Any | None:
        """行番号（entry.id の文字）から履歴の行を引く。無ければ None。"""
        try:
            wanted = int(iid)
        except (TypeError, ValueError):
            return None
        history = self._history_provider()
        if self._history_by_id is not None:
            hit = self._history_by_id.get(wanted)
            if hit is not None and hit in history:
                return hit
        for entry in history:
            if getattr(entry, "id", None) == wanted:
                return entry
        return None

    def _history_is_missing(self, entry: Any) -> bool:
        """その行のコマンドが現在の一覧に無いか。"""
        if entry.kind == CommandHistory.KIND_MCU:
            return entry.name not in self._mcu_map_provider()
        return entry.name not in self._py_map_provider()

    def _fit_history_columns(self, _event: Any = None) -> None:
        """表の幅に合わせて、補助列を隠す（横スクロールを要求しない）。"""
        tv = self.history_tv
        if tv is None:
            return
        width = int(tv.winfo_width())
        if width <= 1:
            return
        if width < 380:
            columns = ["started", "name"]
        elif width < 520:
            columns = ["started", "name", "result"]
        else:
            columns = list(_HISTORY_COLUMNS)
        if columns == self._history_visible_columns:
            return
        self._history_visible_columns = columns
        try:
            tv.configure(displaycolumns=columns)
        except Exception:
            pass
        if self.history_empty_label is not None:
            try:
                self.history_empty_label.configure(wraplength=max(140, width - 24))
            except Exception:
                pass

    def refresh_history_view(self) -> None:
        """一覧を作り直す。選択と先頭位置はできるだけ保つ。"""
        tv = self.history_tv
        if tv is None:
            return
        history = self._history_provider()
        self._history_by_id = {
            int(e.id): e for e in history if getattr(e, "id", None) is not None
        }
        query = str(self.history_query.get())
        entries = CommandHistory.filtered(history, query)
        ordered = sorted(
            entries,
            key=lambda e: CommandHistory.sort_key(e, self._history_sort_column),
            reverse=self._history_sort_desc,
        )
        kept = set(tv.selection())
        try:
            top = tv.yview()[0]
        except Exception:
            top = None
        for iid in tv.get_children():
            tv.delete(iid)
        for entry in ordered:
            tags: list[str] = []
            if entry.result == CommandHistory.RESULT_RUNNING:
                tags.append("running")
            if entry.result == CommandHistory.RESULT_ERROR or str(
                entry.result
            ).startswith("打切り"):
                tags.append("error")
            if self._history_is_missing(entry):
                tags.append("missing")
            tv.insert(
                "",
                "end",
                iid=str(entry.id),
                values=(
                    entry.started,
                    CommandHistory.kind_label(entry.kind),
                    entry.name,
                    entry.result,
                    CommandHistory.format_duration(entry.seconds),
                ),
                tags=tuple(tags),
            )
        still = [iid for iid in tv.get_children() if iid in kept]
        if still:
            tv.selection_set(tuple(still))
        if top is not None:
            try:
                tv.yview_moveto(top)
            except Exception:
                pass
        total = len(history)
        if query.strip():
            self.history_count_label["text"] = f"{len(ordered)} / {total} 件"
        else:
            self.history_count_label["text"] = f"{total} 件"
        self._fit_history_columns()
        if self.history_empty_label is not None:
            if ordered:
                self.history_empty_label.place_forget()
            else:
                text = (
                    "該当する履歴はありません\n検索語を変えてください"
                    if query.strip()
                    else "実行履歴はまだありません\nコマンドタブで実行すると残ります"
                )
                self.history_empty_label.configure(
                    text=text, wraplength=max(120, int(tv.winfo_width()) - 24)
                )
                self.history_empty_label.place(relx=0.5, rely=0.45, anchor="center")
        self._update_history_buttons()

    def _update_history_buttons(self) -> None:
        """ボタンが押せるかを今の選択に合わせる。"""
        tv = self.history_tv
        if tv is None:
            return
        runner = self._runner_provider()
        history = self._history_provider()
        sel = tv.selection()
        entry = self._history_entry_by_iid(sel[0]) if len(sel) == 1 else None
        busy = bool(runner.is_busy())
        can_run = entry is not None and not self._history_is_missing(entry) and not busy
        runnable = "normal" if can_run else "disabled"
        self.historyRunButton["state"] = runnable
        running = str(getattr(runner, "state", "idle")) == "running"
        self.historyStopButton["state"] = "normal" if running else "disabled"
        self.historySelectButton["state"] = runnable
        self.historyDeleteButton["state"] = "normal" if len(sel) >= 1 else "disabled"
        self.historyClearButton["state"] = "normal" if len(history) >= 1 else "disabled"

    def _update_history_heading_marks(self) -> None:
        """並べ替えの印（▲▼）を今の列へ付ける。"""
        tv = self.history_tv
        if tv is None:
            return
        for name in _HISTORY_COLUMNS:
            text = _HISTORY_TITLES[name]
            if name == self._history_sort_column:
                text += " ▼" if self._history_sort_desc else " ▲"
            try:
                tv.heading(name, text=text)
            except Exception:
                pass

    def sort_history_by(self, column: str) -> None:
        """見出し押しで並べ替える。同じ列は昇順・降順を反転する。"""
        if column not in _HISTORY_COLUMNS:
            column = "started"
        if self._history_sort_column == column:
            self._history_sort_desc = not self._history_sort_desc
        elif column == "started":
            self._history_sort_column = column
            self._history_sort_desc = True
        else:
            self._history_sort_column = column
            self._history_sort_desc = False
        self._update_history_heading_marks()
        self.refresh_history_view()

    def run_history_selection(self) -> None:
        """選んだ 1 行を選び直して実行する。"""
        if self._runner_provider().is_busy():
            print("実行中は履歴から開始できません")
            return
        sel = self.history_tv.selection()
        if len(sel) != 1:
            return
        entry = self._history_entry_by_iid(sel[0])
        if entry is None:
            return
        if self._history_is_missing(entry):
            print(f"コマンドが見つかりません: {entry.name}")
            return
        if self._on_select_command(entry.kind, entry.name):
            self._on_start_play()

    def stop_from_history(self) -> None:
        """走っているコマンドを止める。手順はコマンドタブの停止と同じ。"""
        if str(getattr(self._runner_provider(), "state", "idle")) != "running":
            return
        self._on_stop_play()

    def update_history_buttons(self) -> None:
        """実行状態の合図で呼ぶ入口。一覧は作り直さずボタンだけ見直す。"""
        self._update_history_buttons()

    def select_history_selection(self) -> None:
        """選んだ 1 行をコマンドタブで選ぶだけ（実行しない）。"""
        if self._runner_provider().is_busy():
            print("実行中は履歴から選択できません")
            return
        sel = self.history_tv.selection()
        if len(sel) != 1:
            return
        entry = self._history_entry_by_iid(sel[0])
        if entry is None:
            return
        if self._history_is_missing(entry):
            print(f"コマンドが見つかりません: {entry.name}")
            return
        if not self._on_select_command(entry.kind, entry.name):
            return
        notebook = self._notebook_provider()
        tab = self._command_tab_provider()
        if notebook is None or tab is None:
            return
        try:
            notebook.select(tab)
        except Exception as e:
            logger.warning(f"コマンドタブを開けませんでした: {e}")

    def delete_history_selection(self) -> None:
        """選んだ行を履歴から消す。実行中の行は残す。"""
        sel = self.history_tv.selection()
        if not sel:
            return
        ids: list[int] = []
        for iid in sel:
            try:
                ids.append(int(iid))
            except (TypeError, ValueError):
                continue
        if not ids:
            return
        runner = self._runner_provider()
        running = runner.current_history_entry
        running_id = getattr(running, "id", None)
        targets = [i for i in ids if i != running_id]
        if not targets:
            return
        removed = CommandHistory.remove(self._history_provider(), targets)
        if removed:
            runner.history_dirty = True
            self.refresh_history_view()

    def clear_history(self) -> None:
        """履歴をすべて消す。実行中の行は残す。確認が要る。"""
        if not self._history_confirm():
            return
        runner = self._runner_provider()
        CommandHistory.clear(
            self._history_provider(), keep=runner.current_history_entry
        )
        runner.history_dirty = True
        self.refresh_history_view()

    def copy_history_selection(self) -> None:
        """選んだ行のコマンド名を表示順に改行区切りで写す。"""
        sel = set(self.history_tv.selection())
        if not sel:
            return
        names: list[str] = []
        for iid in self.history_tv.get_children():
            if iid in sel:
                values = self.history_tv.item(iid, "values")
                if values:
                    names.append(str(values[2]))
        if not names:
            return
        text = "\n".join(names)
        root = self._root_provider()
        if root is None:
            return
        try:
            root.clipboard_clear()
            root.clipboard_append(text)
        except Exception as e:
            logger.warning(f"履歴の写しに失敗しました: {e}")

    def _cancel_history_search_debounce(self) -> None:
        aid = self._history_search_after_id
        if aid is not None:
            self._history_search_after_id = None
            root = self._root_provider()
            if root is not None:
                try:
                    root.after_cancel(aid)
                except Exception:
                    pass

    def close(self) -> None:
        """検索デバウンス予約を止める。二重呼び出し安全。"""
        self._cancel_history_search_debounce()

    def _flush_history_search(self) -> None:
        self._history_search_after_id = None
        self.refresh_history_view()

    def _on_history_search_changed(self, event: Any = None) -> None:
        _ = event
        self._cancel_history_search_debounce()
        root = self._root_provider()
        if root is None:
            self.refresh_history_view()
            return
        try:
            self._history_search_after_id = root.after(
                _HISTORY_SEARCH_DEBOUNCE_MS, self._flush_history_search
            )
        except Exception:
            self.refresh_history_view()

    def _on_history_search_escape(self, event: Any = None) -> str:
        _ = event
        self._cancel_history_search_debounce()
        self.history_query.set("")
        self.refresh_history_view()
        root = self._root_provider()
        if root is not None:
            try:
                root.focus_set()
            except Exception:
                pass
        return "break"

    def _on_history_search_leave(self, event: Any = None) -> Any:
        _ = event
        root = self._root_provider()
        if root is not None:
            try:
                root.focus_set()
            except Exception:
                pass
        return "break"

    def _on_history_double_click(self, event: Any) -> None:
        try:
            region = self.history_tv.identify_region(event.x, event.y)
        except Exception:
            return
        if region not in ("cell", "tree"):
            return
        try:
            row = self.history_tv.identify_row(event.x, event.y)
        except Exception:
            row = ""
        if row:
            self.history_tv.selection_set(row)
            self.history_tv.focus(row)
            self._update_history_buttons()
        self.run_history_selection()

    def _on_history_return_key(self, event: Any = None) -> None:
        _ = event
        self.run_history_selection()

    def _on_history_delete_key(self, event: Any = None) -> None:
        _ = event
        self.delete_history_selection()

    def _on_history_copy_key(self, event: Any = None) -> None:
        _ = event
        self.copy_history_selection()

    def _on_history_selected(self, event: Any = None) -> None:
        _ = event
        self._update_history_buttons()

    def _on_history_right_click(self, event: Any) -> None:
        try:
            row = self.history_tv.identify_row(event.x, event.y)
        except Exception:
            return
        if row and row not in self.history_tv.selection():
            self.history_tv.selection_set(row)
            self.history_tv.focus(row)
            self._update_history_buttons()
        try:
            self.history_menu.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass
        finally:
            try:
                self.history_menu.grab_release()
            except Exception:
                pass
