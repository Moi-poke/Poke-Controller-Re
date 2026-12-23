"""クリーンルーム UI の左ステージ部品（映像カード・ログカード・ツールメニュー配線）。

CaptureArea（Direct3D11/GDI 子 HWND）と LogView を再生成せずに
標準表示・コンパクト表示・ライト／ダーク切替を完結させる。
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import Any

from pokecon.ui.shell.tokens import FONT_UI, FONT_UI_BOLD, FONT_UI_SM
from pokecon.ui.shell.widgets import (
    apply_btn_variant,
    attach_placeholder,
    mk_btn,
    mk_check,
)

PREVIEW_SIZE_CHOICES: tuple[str, ...] = (
    "自動 (16:9)",
    "640×360",
    "960×540",
    "1280×720",
    "1920×1080",
)


class PreviewCard(tk.Frame):
    """左上 16:9 映像プレビューカード（標準バー＋コンパクト上下バー内蔵）。"""

    def __init__(
        self,
        parent: tk.Misc,
        pal: dict[str, str],
        *,
        profile_name: str,
        profile_color: str,
        on_toggle_render: Callable[[], Any],
        on_size_selected: Callable[[str], Any],
        on_open_filter: Callable[[], Any],
        on_disable_filter: Callable[[], Any],
        on_save_capture: Callable[[], Any],
        on_open_capture_dir: Callable[[], Any],
        on_exit_compact: Callable[[], Any],
        on_compact_start_stop: Callable[[], Any],
        on_compact_pause: Callable[[], Any],
        on_compact_toggle_mute: Callable[[], Any],
    ) -> None:
        super().__init__(
            parent,
            bg=pal["bg_card"],
            highlightthickness=1,
            highlightbackground=pal["border"],
        )
        self._pal = pal
        self._profile_name = profile_name or "既定"
        self._profile_color = profile_color or pal["accent"]
        self._render_on = True
        self._filter_on = False
        self._compact = False
        self._run_state = "idle"
        self._muted = False
        self._narrow: bool | None = None

        # --- 標準モード上部ツールバー (33px) ---
        self.toolbar = tk.Frame(self, bg=pal["bg_panel"], height=33)
        self.toolbar.pack(fill="x", side="top")
        self.toolbar.pack_propagate(False)

        self.render_btn = mk_btn(
            self.toolbar,
            "👁 描画 ON",
            on_toggle_render,
            pal,
            variant="chip_on",
            padx=7,
            pady=2,
            font=FONT_UI_SM,
        )
        self.render_btn.pack(side="left", padx=(6, 4), pady=4)

        self.size_var = tk.StringVar(value=PREVIEW_SIZE_CHOICES[0])
        self.size_combo = ttk.Combobox(
            self.toolbar,
            textvariable=self.size_var,
            values=list(PREVIEW_SIZE_CHOICES),
            state="readonly",
            width=11,
            style="App.TCombobox",
            font=FONT_UI_SM,
        )
        self.size_combo.pack(side="left", padx=(0, 4), pady=4)
        self.size_combo.bind(
            "<<ComboboxSelected>>",
            lambda _e: on_size_selected(self.size_var.get()),
        )

        self.open_dir_btn = mk_btn(
            self.toolbar,
            "📂",
            on_open_capture_dir,
            pal,
            variant="default",
            padx=6,
            pady=2,
            font=FONT_UI_SM,
        )
        self.open_dir_btn.pack(side="right", padx=(2, 6), pady=4)

        self.snap_btn = mk_btn(
            self.toolbar,
            "📷 保存",
            on_save_capture,
            pal,
            variant="default",
            padx=7,
            pady=2,
            font=FONT_UI_SM,
        )
        self.snap_btn.pack(side="right", padx=2, pady=4)

        self.filter_btn = mk_btn(
            self.toolbar,
            "🎨 フィルタ: OFF",
            on_open_filter,
            pal,
            variant="default",
            padx=7,
            pady=2,
            font=FONT_UI_SM,
        )
        self.filter_btn.pack(side="right", padx=(4, 2), pady=4)

        self.toolbar_div = tk.Frame(self, bg=pal["border"], height=1)
        self.toolbar_div.pack(fill="x", side="top")

        # --- 表示専用フィルタ ON 警告バナー（映像外・初期非表示） ---
        self.filter_banner = tk.Frame(
            self,
            bg=pal["filter_bg"],
            highlightthickness=1,
            highlightbackground=pal["filter"],
        )
        self.filter_banner_lbl = tk.Label(
            self.filter_banner,
            text="⚠ 表示専用フィルタ ON（画像認識の入力には影響しません）",
            bg=pal["filter_bg"],
            fg=pal["filter_fg"],
            font=FONT_UI_SM,
            anchor="w",
            padx=8,
            pady=3,
        )
        self.filter_banner_lbl.pack(side="left", fill="x", expand=True)
        self.filter_off_btn = mk_btn(
            self.filter_banner,
            "解除",
            on_disable_filter,
            pal,
            variant="filter_on",
            padx=8,
            pady=1,
            font=FONT_UI_SM,
        )
        self.filter_off_btn.pack(side="right", padx=6, pady=2)

        # --- コンパクトモード上下バー（初期非表示・HWND 再生成なし） ---
        self.compact_top = tk.Frame(
            self,
            bg=pal["bg_card"],
            height=28,
            highlightthickness=1,
            highlightbackground=pal["border"],
        )
        self.compact_top.pack_propagate(False)
        self.cmp_dot = tk.Label(
            self.compact_top,
            text="●",
            bg=pal["bg_card"],
            fg=self._profile_color,
            font=FONT_UI_BOLD,
        )
        self.cmp_dot.pack(side="left", padx=(6, 2))
        self.cmp_name = tk.Label(
            self.compact_top,
            text=self._profile_name,
            bg=pal["bg_card"],
            fg=pal["text_primary"],
            font=FONT_UI_BOLD,
        )
        self.cmp_name.pack(side="left", padx=(0, 6))
        self.cmp_status = tk.Label(
            self.compact_top,
            text="■ 待機中",
            bg=pal["bg_card_alt"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
            padx=6,
        )
        self.cmp_status.pack(side="left", pady=4)
        self.cmp_expand_btn = mk_btn(
            self.compact_top,
            "⤢ 標準へ",
            on_exit_compact,
            pal,
            variant="default",
            padx=6,
            pady=1,
            font=FONT_UI_SM,
        )
        self.cmp_expand_btn.pack(side="right", padx=6, pady=3)

        self.compact_bot = tk.Frame(
            self,
            bg=pal["bg_card"],
            height=36,
            highlightthickness=1,
            highlightbackground=pal["border"],
        )
        self.compact_bot.pack_propagate(False)
        self.cmp_mute_btn = mk_btn(
            self.compact_bot,
            "🔊",
            on_compact_toggle_mute,
            pal,
            variant="default",
            padx=5,
            pady=2,
            font=FONT_UI_SM,
        )
        self.cmp_mute_btn.pack(side="right", padx=(2, 6), pady=5)
        self.cmp_snap_btn = mk_btn(
            self.compact_bot,
            "📷",
            on_save_capture,
            pal,
            variant="default",
            padx=5,
            pady=2,
            font=FONT_UI_SM,
        )
        self.cmp_snap_btn.pack(side="right", padx=2, pady=5)
        self.cmp_pause_btn = mk_btn(
            self.compact_bot,
            "⏸",
            on_compact_pause,
            pal,
            variant="default",
            padx=6,
            pady=2,
            font=FONT_UI_SM,
        )
        self.cmp_pause_btn.pack(side="right", padx=2, pady=5)
        self.cmp_run_btn = mk_btn(
            self.compact_bot,
            "▶ 開始",
            on_compact_start_stop,
            pal,
            variant="primary",
            padx=8,
            pady=2,
            font=FONT_UI_SM,
        )
        self.cmp_run_btn.pack(side="right", padx=2, pady=5)
        self.cmp_script_lbl = tk.Label(
            self.compact_bot,
            text="（未選択）",
            bg=pal["bg_card"],
            fg=pal["text_primary"],
            font=FONT_UI_SM,
            anchor="w",
        )
        self.cmp_script_lbl.pack(side="left", fill="x", expand=True, padx=(8, 4))

        # --- 実映像ホスト（CaptureArea がここへ載る） ---
        self.body = tk.Frame(
            self, bg=pal["preview_backdrop"], bd=0, highlightthickness=0
        )
        self.body.rowconfigure(0, weight=1)
        self.body.columnconfigure(0, weight=1)
        self.body.pack(fill="both", expand=True)

        self.toolbar.bind("<Configure>", self._adapt_toolbar)

    def _adapt_toolbar(self, event: Any) -> None:
        narrow = event.width < 560
        if narrow == self._narrow:
            return
        self._narrow = narrow
        if narrow:
            self.filter_btn.configure(text="🎨 ON" if self._filter_on else "🎨")
            self.snap_btn.configure(text="📷")
        else:
            self.filter_btn.configure(
                text="🎨 フィルタ: ON" if self._filter_on else "🎨 フィルタ: OFF"
            )
            self.snap_btn.configure(text="📷 保存")

    def set_render_on(self, on: bool) -> None:
        self._render_on = bool(on)
        self.render_btn.configure(
            text="👁 描画 ON" if self._render_on else "🙈 描画 OFF"
        )
        apply_btn_variant(
            self.render_btn, self._pal, "chip_on" if self._render_on else "default"
        )

    def set_filter_on(self, on: bool) -> None:
        self._filter_on = bool(on)
        apply_btn_variant(
            self.filter_btn, self._pal, "filter_on" if self._filter_on else "default"
        )
        narrow = self.toolbar.winfo_width() < 560
        if narrow:
            self.filter_btn.configure(text="🎨 ON" if self._filter_on else "🎨")
        else:
            self.filter_btn.configure(
                text="🎨 フィルタ: ON" if self._filter_on else "🎨 フィルタ: OFF"
            )
        if self._filter_on and not self._compact:
            if not self.filter_banner.winfo_ismapped():
                self.filter_banner.pack(fill="x", side="top", before=self.body)
        else:
            self.filter_banner.pack_forget()

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        if self._compact:
            self.toolbar.pack_forget()
            self.toolbar_div.pack_forget()
            self.filter_banner.pack_forget()
            self.compact_top.pack(fill="x", side="top", before=self.body)
            self.compact_bot.pack(fill="x", side="bottom", before=self.body)
        else:
            self.compact_top.pack_forget()
            self.compact_bot.pack_forget()
            self.toolbar.pack(fill="x", side="top", before=self.body)
            self.toolbar_div.pack(fill="x", side="top", before=self.body)
            if self._filter_on:
                self.filter_banner.pack(fill="x", side="top", before=self.body)

    def set_profile(self, name: str, color: str) -> None:
        self._profile_name = name or "既定"
        self._profile_color = color or self._pal["accent"]
        self.cmp_dot.configure(fg=self._profile_color)
        self.cmp_name.configure(text=self._profile_name)

    def set_run_state(self, state: str, label: str = "", script_name: str = "") -> None:
        self._run_state = state
        p = self._pal
        if state == "running":
            self.cmp_status.configure(
                text=label or "● 実行中", bg=p["success_bg"], fg=p["success_fg"]
            )
            self.cmp_run_btn.configure(text="■ 停止")
            apply_btn_variant(self.cmp_run_btn, p, "danger")
        elif state == "paused":
            self.cmp_status.configure(
                text=label or "⏸ 一時停止", bg=p["warn_bg"], fg=p["warn_fg"]
            )
            self.cmp_run_btn.configure(text="■ 停止")
            apply_btn_variant(self.cmp_run_btn, p, "danger")
        else:
            self.cmp_status.configure(
                text=label or "■ 待機中", bg=p["bg_card_alt"], fg=p["text_secondary"]
            )
            self.cmp_run_btn.configure(text="▶ 開始")
            apply_btn_variant(self.cmp_run_btn, p, "primary")
        if script_name:
            self.cmp_script_lbl.configure(text=script_name)

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self.cmp_mute_btn.configure(text="🔇" if self._muted else "🔊")

    def apply_theme(self, pal: dict[str, str]) -> None:
        self._pal = pal
        self.configure(bg=pal["bg_card"], highlightbackground=pal["border"])
        self.toolbar.configure(bg=pal["bg_panel"])
        self.toolbar_div.configure(bg=pal["border"])
        self.body.configure(bg=pal["preview_backdrop"])
        self.filter_banner.configure(
            bg=pal["filter_bg"], highlightbackground=pal["filter"]
        )
        self.filter_banner_lbl.configure(bg=pal["filter_bg"], fg=pal["filter_fg"])
        apply_btn_variant(self.filter_off_btn, pal, "filter_on")
        apply_btn_variant(self.open_dir_btn, pal, "default")
        apply_btn_variant(self.snap_btn, pal, "default")
        self.compact_top.configure(bg=pal["bg_card"], highlightbackground=pal["border"])
        self.cmp_dot.configure(bg=pal["bg_card"], fg=self._profile_color)
        self.cmp_name.configure(bg=pal["bg_card"], fg=pal["text_primary"])
        self.compact_bot.configure(bg=pal["bg_card"], highlightbackground=pal["border"])
        self.cmp_script_lbl.configure(bg=pal["bg_card"], fg=pal["text_primary"])
        apply_btn_variant(self.cmp_expand_btn, pal, "default")
        apply_btn_variant(self.cmp_mute_btn, pal, "default")
        apply_btn_variant(self.cmp_snap_btn, pal, "default")
        apply_btn_variant(self.cmp_pause_btn, pal, "default")
        self.set_render_on(self._render_on)
        self.set_filter_on(self._filter_on)
        self.set_run_state(self._run_state)


class LogCard(tk.Frame):
    """左下ログカード（上部タブ＋件数バッジ＋検索バー＋ツール行）。"""

    def __init__(
        self,
        parent: tk.Misc,
        pal: dict[str, str],
        *,
        group_var: tk.BooleanVar,
        wrap_var: tk.BooleanVar,
        input_log_var: tk.BooleanVar,
        search_var: tk.StringVar,
        on_switch_tab: Callable[[str], Any],
        on_jump_severity: Callable[[str], Any],
        on_search_step: Callable[[bool], Any],
        on_toggle_group: Callable[[], Any],
        on_toggle_wrap: Callable[[], Any],
        on_toggle_input_log: Callable[[], Any],
        on_copy: Callable[[], Any],
        on_save: Callable[[], Any],
        on_clear: Callable[[], Any],
    ) -> None:
        super().__init__(
            parent,
            bg=pal["bg_card"],
            highlightthickness=1,
            highlightbackground=pal["border"],
        )
        self._pal = pal
        self._active_tab = "main"
        self.auto_scroll_var = tk.BooleanVar(value=True)
        self._search_var = search_var

        # Row 1: タブピル + ✖/▲ バッジ + 検索
        self.row1 = tk.Frame(self, bg=pal["bg_panel"], height=28)
        self.row1.pack(fill="x", side="top")
        self.row1.pack_propagate(False)

        self.tab_btns: dict[str, tk.Button] = {}
        for key, label in (
            ("main", "出力ログ"),
            ("issues", "問題・重要"),
            ("input", "入力ログ"),
        ):
            b = mk_btn(
                self.row1,
                label,
                lambda k=key: on_switch_tab(k),
                pal,
                variant="chip_on" if key == "main" else "ghost",
                padx=7,
                pady=1,
                font=FONT_UI_SM,
            )
            b.pack(side="left", padx=(4, 0), pady=3)
            self.tab_btns[key] = b

        self.next_btn = mk_btn(
            self.row1,
            "↓",
            lambda: on_search_step(False),
            pal,
            variant="default",
            padx=5,
            pady=1,
            font=FONT_UI_SM,
        )
        self.next_btn.pack(side="right", padx=(1, 6), pady=3)
        self.prev_btn = mk_btn(
            self.row1,
            "↑",
            lambda: on_search_step(True),
            pal,
            variant="default",
            padx=5,
            pady=1,
            font=FONT_UI_SM,
        )
        self.prev_btn.pack(side="right", padx=1, pady=3)

        self.search_entry = ttk.Entry(
            self.row1,
            textvariable=search_var,
            width=14,
            style="App.TEntry",
            font=FONT_UI_SM,
        )
        self.search_entry.pack(side="right", padx=(4, 2), pady=3)
        self.search_entry.bind("<Return>", lambda _e: on_search_step(False))
        attach_placeholder(self.search_entry, search_var, "ログ検索...")

        self.warn_btn = mk_btn(
            self.row1,
            "▲ 0",
            lambda: on_jump_severity("warning"),
            pal,
            variant="warn_outline",
            padx=6,
            pady=1,
            font=FONT_UI_SM,
        )
        self.warn_btn.pack(side="right", padx=(2, 4), pady=3)
        self.err_btn = mk_btn(
            self.row1,
            "✖ 0",
            lambda: on_jump_severity("error"),
            pal,
            variant="danger",
            padx=6,
            pady=1,
            font=FONT_UI_SM,
        )
        self.err_btn.pack(side="right", padx=2, pady=3)
        self.clear_filter_btn = mk_btn(
            self.row1,
            "絞込解除",
            lambda: on_jump_severity(""),
            pal,
            variant="chip",
            padx=6,
            pady=1,
            font=FONT_UI_SM,
        )
        self._severity_filter: str | None = None

        # Row 2: 表示チェック + コピー/保存/消去
        self.row2 = tk.Frame(self, bg=pal["bg_card"], height=25)
        self.row2.pack(fill="x", side="top")
        self.row2.pack_propagate(False)

        self.fold_chk = mk_check(
            self.row2,
            "同一行まとめ",
            group_var,
            pal,
            command=on_toggle_group,
            bg_key="bg_card",
            fg_key="text_secondary",
        )
        self.fold_chk.pack(side="left", padx=(6, 4))

        self.wrap_chk = mk_check(
            self.row2,
            "折返し",
            wrap_var,
            pal,
            command=on_toggle_wrap,
            bg_key="bg_card",
            fg_key="text_secondary",
        )
        self.wrap_chk.pack(side="left", padx=4)

        self.input_chk = mk_check(
            self.row2,
            "入力ログ記録",
            input_log_var,
            pal,
            command=on_toggle_input_log,
            bg_key="bg_card",
            fg_key="info",
        )
        self.input_chk.pack(side="left", padx=(6, 4))

        self.clear_btn = mk_btn(
            self.row2,
            "消去",
            on_clear,
            pal,
            variant="ghost_card",
            padx=6,
            pady=0,
            font=FONT_UI_SM,
        )
        self.clear_btn.pack(side="right", padx=(2, 6), pady=2)
        self.save_btn = mk_btn(
            self.row2,
            "保存",
            on_save,
            pal,
            variant="ghost_card",
            padx=6,
            pady=0,
            font=FONT_UI_SM,
        )
        self.save_btn.pack(side="right", padx=2, pady=2)
        self.copy_btn = mk_btn(
            self.row2,
            "コピー",
            on_copy,
            pal,
            variant="ghost_card",
            padx=6,
            pady=0,
            font=FONT_UI_SM,
        )
        self.copy_btn.pack(side="right", padx=2, pady=2)

        self.divider = tk.Frame(self, bg=pal["border"], height=1)
        self.divider.pack(fill="x", side="top")

        self.body = tk.Frame(self, bg=pal["log_bg"], bd=0, highlightthickness=0)
        self.body.pack(fill="both", expand=True)
        self.body.rowconfigure(0, weight=1)
        self.body.columnconfigure(0, weight=1)

    def set_active_tab(self, tab: str) -> None:
        self._active_tab = tab
        p = self._pal
        for k, b in self.tab_btns.items():
            if k == tab:
                apply_btn_variant(b, p, "chip_on")
            else:
                apply_btn_variant(b, p, "ghost")

    def set_counts(self, errors: int, warnings: int, issues: int) -> None:
        self._err_count = int(errors)
        self._warn_count = int(warnings)
        err_suffix = " ✓" if self._severity_filter == "error" else ""
        warn_suffix = " ✓" if self._severity_filter == "warning" else ""
        self.err_btn.configure(text=f"✖ {errors}{err_suffix}")
        self.warn_btn.configure(text=f"▲ {warnings}{warn_suffix}")
        self.tab_btns["issues"].configure(
            text=f"問題・重要 ({issues})" if issues > 0 else "問題・重要"
        )

    def set_severity_filter(self, level: str | None) -> None:
        """✕/▲ のトグル絞り込み状態をボタン表示と解除ボタンへ反映する。"""
        self._severity_filter = level if level in ("error", "warning") else None
        p = self._pal
        apply_btn_variant(
            self.err_btn,
            p,
            "danger" if self._severity_filter == "error" else "default",
        )
        apply_btn_variant(
            self.warn_btn,
            p,
            "chip_on" if self._severity_filter == "warning" else "warn_outline",
        )
        self.set_counts(
            getattr(self, "_err_count", 0),
            getattr(self, "_warn_count", 0),
            0
            if not self.tab_btns["issues"].cget("text").endswith(")")
            else int(
                self.tab_btns["issues"].cget("text").split("(")[-1].rstrip(")") or 0
            ),
        )
        if self._severity_filter is not None:
            if not self.clear_filter_btn.winfo_ismapped():
                self.clear_filter_btn.pack(
                    side="right", padx=(0, 2), pady=3, before=self.err_btn
                )
        else:
            self.clear_filter_btn.pack_forget()

    def apply_theme(self, pal: dict[str, str]) -> None:
        self._pal = pal
        self.configure(bg=pal["bg_card"], highlightbackground=pal["border"])
        self.row1.configure(bg=pal["bg_panel"])
        self.row2.configure(bg=pal["bg_card"])
        self.divider.configure(bg=pal["border"])
        try:
            if self.body.winfo_exists():
                self.body.configure(bg=pal["log_bg"])
        except tk.TclError:
            pass
        apply_btn_variant(self.next_btn, pal, "default")
        apply_btn_variant(self.prev_btn, pal, "default")
        apply_btn_variant(self.clear_filter_btn, pal, "chip")
        self.set_severity_filter(self._severity_filter)
        for btn in (self.clear_btn, self.save_btn, self.copy_btn):
            apply_btn_variant(btn, pal, "ghost_card")
        for chk, fg_k in (
            (self.fold_chk, "text_secondary"),
            (self.wrap_chk, "text_secondary"),
            (self.input_chk, "info"),
        ):
            chk.configure(
                bg=pal["bg_card"],
                fg=pal[fg_k],
                selectcolor=pal["check_select"],
                activebackground=pal["bg_card"],
                activeforeground=pal["text_primary"],
            )
        self.set_active_tab(self._active_tab)


def populate_tools_menu_from_menubar(
    target_menu: tk.Menu,
    menubar: Any,
    *,
    theme_var: tk.StringVar,
    on_set_theme: Callable[[str], Any],
    on_open_filter: Callable[[], Any],
    on_open_serial_monitor: Callable[[], Any],
) -> None:
    """ヘッドレス保持した PokeController_Menubar の全項目をツールメニューへ載せる。"""
    target_menu.delete(0, "end")

    # よく使うショートカットを先頭に
    target_menu.add_command(
        label="🎨 表示専用フィルタ調整...",
        command=on_open_filter,
        font=FONT_UI,
    )
    target_menu.add_command(
        label="📡 シリアルモニター起動...",
        command=on_open_serial_monitor,
        font=FONT_UI,
    )
    theme_menu = tk.Menu(target_menu, tearoff=False, font=FONT_UI)
    theme_menu.add_radiobutton(
        label="☀ ライトテーマ",
        value="light",
        variable=theme_var,
        command=lambda: on_set_theme("light"),
    )
    theme_menu.add_radiobutton(
        label="🌙 ダークテーマ",
        value="dark",
        variable=theme_var,
        command=lambda: on_set_theme("dark"),
    )
    target_menu.add_cascade(label="🌓 外観テーマ", menu=theme_menu)
    target_menu.add_separator()

    # 既存メニューバーの全カスケードをそのまま公開（機能欠落ゼロ）
    for attr, label in (
        ("menu_file", "ファイル"),
        ("menu_command", "コマンド"),
        ("menu_view", "表示・レイアウト"),
        ("menu_connect", "接続"),
        ("menu_tools", "ツール"),
        ("menu_help", "ヘルプ"),
    ):
        cascade = getattr(menubar, attr, None)
        if cascade is not None:
            target_menu.add_cascade(label=label, menu=cascade)
