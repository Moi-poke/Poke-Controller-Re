#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""command_header.py - 常設のトップコマンドヘッダ。

承認済みクリーンルーム設計（スタジオ・コントロールデッキ）の上端バー。
- 3px プロファイル識別カラーバー
- 40px コマンドヘッダ:
  - 左: プロファイル名・色ドット / `⌘ 検索 Ctrl+K`
  - 中右: 実行状態ピル / `開始`・`停止` (F6/Esc) / `一時停止` (F7)
  - 右: `🧩 Blockly`（常設） / `ツール ▾` / `◱ コンパクト` (Ctrl+Shift+M)
狭幅（900px 前後）ではボタン文言を段階的に短縮し、右端の切れを防ぐ。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from pokecon.ui.theme import (
    DEFAULT_THEME,
    FONT_UI_BOLD,
    FONT_UI_SM,
    palette_for,
)
from pokecon.ui.widgets.tooltip import Tooltip

_NARROW_BREAKPOINT = 1060
_COMPACT_BREAKPOINT = 860


class CommandHeader(ttk.Frame):
    """プロファイル色帯 + 40px コマンドヘッダ。"""

    def __init__(
        self,
        master: tk.Misc,
        *,
        profile_name: str = "",
        profile_color: str = "",
        on_open_command_palette: Callable[[], Any] = lambda: None,
        on_start_stop: Callable[[], Any] = lambda: None,
        on_pause: Callable[[], Any] = lambda: None,
        on_open_blockly: Callable[[], Any] = lambda: None,
        on_toggle_compact: Callable[[], Any] = lambda: None,
        on_toggle_theme: Callable[[], Any] = lambda: None,
        on_select_device_tab: Callable[[], Any] = lambda: None,
    ) -> None:
        super().__init__(master, style="Header.TFrame")
        self._palette = palette_for(DEFAULT_THEME)
        self._mode = DEFAULT_THEME
        self._profile_name = profile_name
        self._profile_color = profile_color
        self._is_busy = False
        self._is_paused = False
        self._status_kind = "idle"
        self._status_text = "待機中"
        self._compact_active = False
        self._density = "wide"  # wide | medium | narrow

        self._on_open_command_palette = on_open_command_palette
        self._on_start_stop = on_start_stop
        self._on_pause = on_pause
        self._on_open_blockly = on_open_blockly
        self._on_toggle_compact = on_toggle_compact
        self._on_toggle_theme = on_toggle_theme
        self._on_select_device_tab = on_select_device_tab

        self._tooltips: list[Tooltip] = []
        self._build()
        self.apply_theme(self._palette, self._mode)
        self.set_profile(profile_name, profile_color)
        self.bind("<Configure>", self._on_configure, add="+")

    def _build(self) -> None:
        # 3px プロファイル色バー（色が未設定ならアクセント色で控えめに示す）
        self.profile_bar = tk.Frame(self, height=3, bd=0, highlightthickness=0)
        self.profile_bar.pack(side="top", fill="x")

        # 40px メイン行
        self.bar = ttk.Frame(self, style="Header.TFrame", height=40, padding=(8, 4))
        self.bar.pack(side="top", fill="x")
        self.bar.pack_propagate(False)

        # 下端 1px 区切り線
        self.divider = tk.Frame(self, height=1, bd=0, highlightthickness=0)
        self.divider.pack(side="top", fill="x")

        # --- 左クラスタ: プロファイルバッジ + コマンド検索 ---
        left = ttk.Frame(self.bar, style="Header.TFrame")
        left.pack(side="left", fill="y")

        self.profile_btn = tk.Frame(left, bd=0, highlightthickness=0, cursor="hand2")
        self.profile_btn.pack(side="left", padx=(0, 8), pady=2)
        self.profile_dot = tk.Canvas(
            self.profile_btn, width=10, height=10, bd=0, highlightthickness=0
        )
        self.profile_dot.pack(side="left", padx=(4, 4), pady=2)
        self._dot_item = self.profile_dot.create_oval(1, 1, 9, 9, outline="", width=0)
        self.profile_label = tk.Label(
            self.profile_btn,
            text=self._profile_label_text(),
            font=FONT_UI_BOLD,
            bd=0,
            padx=2,
            pady=1,
            cursor="hand2",
        )
        self.profile_label.pack(side="left", padx=(0, 4))
        for w in (self.profile_btn, self.profile_dot, self.profile_label):
            w.bind("<Button-1>", lambda _e: self._on_select_device_tab(), add="+")

        self.search_btn = ttk.Button(
            left,
            text="⌘ 検索 Ctrl+K",
            style="Chip.TButton",
            command=self._on_open_command_palette,
        )
        self.search_btn.pack(side="left", padx=(0, 8), pady=1)

        # --- 右クラスタ: コンパクト / ツール / Blockly / 一時停止 / 開始・停止 / 状態ピル ---
        right = ttk.Frame(self.bar, style="Header.TFrame")
        right.pack(side="right", fill="y")

        self.compact_btn = ttk.Button(
            right,
            text="◱ コンパクト",
            command=self._on_toggle_compact,
        )
        self.compact_btn.pack(side="right", padx=(4, 0), pady=1)

        self.tools_menu = tk.Menu(self, tearoff=False)
        self.tools_btn = ttk.Menubutton(
            right,
            text="ツール ▾",
            menu=self.tools_menu,
            direction="below",
        )
        self.tools_btn.pack(side="right", padx=(4, 0), pady=1)

        self.blockly_btn = ttk.Button(
            right,
            text="🧩 Blockly",
            command=self._on_open_blockly,
        )
        self.blockly_btn.pack(side="right", padx=(6, 0), pady=1)

        self.pause_btn = ttk.Button(
            right,
            text="⏸ 一時停止",
            state="disabled",
            command=self._on_pause,
        )
        self.pause_btn.pack(side="right", padx=(4, 0), pady=1)

        self.start_stop_btn = ttk.Button(
            right,
            text="▶ 開始",
            style="Primary.TButton",
            command=self._on_start_stop,
        )
        self.start_stop_btn.pack(side="right", padx=(6, 0), pady=1)

        self.status_pill = tk.Label(
            right,
            text="● 待機中",
            font=FONT_UI_SM,
            padx=8,
            pady=2,
            bd=0,
            highlightthickness=1,
        )
        self.status_pill.pack(side="right", padx=(4, 2), pady=3)

        self._tooltips = [
            Tooltip(self.profile_btn, "プロファイル設定・テーマ切替（機器タブ）"),
            Tooltip(self.search_btn, "コマンドを検索して選択 (Ctrl+K)"),
            Tooltip(self.start_stop_btn, "選択中コマンドを開始 / 停止 (F6 / Esc)"),
            Tooltip(self.pause_btn, "実行を一時停止 / 再開 (F7)"),
            Tooltip(self.blockly_btn, "Blockly ビジュアルエディタを開く"),
            Tooltip(self.tools_btn, "各種ツール・設定ダイアログ・外観テーマ"),
            Tooltip(self.compact_btn, "コンパクトモード切替 (Ctrl+Shift+M)"),
        ]

    def _profile_label_text(self) -> str:
        return self._profile_name if self._profile_name else "既定"

    def set_profile(self, name: str, color: str) -> None:
        """プロファイル名と識別色を反映する。"""
        self._profile_name = (name or "").strip()
        self._profile_color = (color or "").strip()
        self.profile_label.configure(text=self._profile_label_text())
        dot_color = self._profile_color or self._palette["accent"]
        self.profile_bar.configure(
            background=self._profile_color or self._palette["border"]
        )
        self.profile_dot.itemconfigure(self._dot_item, fill=dot_color)

    def set_compact(self, active: bool) -> None:
        self._compact_active = bool(active)
        self._apply_density_labels()

    def update_status(
        self,
        *,
        kind: str,
        text: str,
        is_busy: bool,
        is_paused: bool,
        start_enabled: bool = True,
    ) -> None:
        """実行状態ピルと開始・停止／一時停止ボタンを同期する。"""
        self._status_kind = kind
        self._status_text = text or "待機中"
        self._is_busy = bool(is_busy)
        self._is_paused = bool(is_paused)
        self._apply_status_colors()
        self._apply_density_labels()
        if self._is_busy:
            self.start_stop_btn.configure(style="Danger.TButton", state="normal")
            self.pause_btn.configure(state="normal")
        else:
            self.start_stop_btn.configure(
                style="Primary.TButton",
                state="normal" if start_enabled else "disabled",
            )
            self.pause_btn.configure(state="disabled")

    def _apply_status_colors(self) -> None:
        p = self._palette
        if self._status_kind == "running":
            bg, fg, border = p["success_bg"], p["success_fg"], p["success"]
        elif self._status_kind in ("paused", "stopping"):
            bg, fg, border = p["warn_bg"], p["warn_fg"], p["warn"]
        elif self._status_kind == "error":
            bg, fg, border = p["danger_bg"], p["danger_fg"], p["danger"]
        else:
            bg, fg, border = p["bg_card_alt"], p["text_secondary"], p["border"]
        max_len = 14 if self._density == "narrow" else 28
        shown = self._status_text
        if len(shown) > max_len:
            shown = shown[: max_len - 1] + "…"
        self.status_pill.configure(
            text=f"● {shown}",
            background=bg,
            foreground=fg,
            highlightbackground=border,
            highlightcolor=border,
        )

    def _on_configure(self, event: Any = None) -> None:
        width = int(getattr(event, "width", 0) or self.winfo_width() or 0)
        if width <= 0:
            return
        if width < _COMPACT_BREAKPOINT:
            density = "narrow"
        elif width < _NARROW_BREAKPOINT:
            density = "medium"
        else:
            density = "wide"
        if density != self._density:
            self._density = density
            self._apply_density_labels()
            self._apply_status_colors()

    def _apply_density_labels(self) -> None:
        d = self._density
        if d == "wide":
            self.search_btn.configure(text="⌘ 検索 Ctrl+K")
            self.start_stop_btn.configure(text="■ 停止" if self._is_busy else "▶ 開始")
            self.pause_btn.configure(text="▶ 再開" if self._is_paused else "⏸ 一時停止")
            self.blockly_btn.configure(text="🧩 Blockly")
            self.tools_btn.configure(text="ツール ▾")
            self.compact_btn.configure(
                text="◱ 標準へ" if self._compact_active else "◱ コンパクト"
            )
        elif d == "medium":
            self.search_btn.configure(text="⌘ 検索")
            self.start_stop_btn.configure(text="■ 停止" if self._is_busy else "▶ 開始")
            self.pause_btn.configure(text="▶" if self._is_paused else "⏸")
            self.blockly_btn.configure(text="Blockly")
            self.tools_btn.configure(text="ツール ▾")
            self.compact_btn.configure(text="◱")
        else:
            self.search_btn.configure(text="⌘")
            self.start_stop_btn.configure(text="■" if self._is_busy else "▶")
            self.pause_btn.configure(text="▶" if self._is_paused else "⏸")
            self.blockly_btn.configure(text="Blockly")
            self.tools_btn.configure(text="⋯")
            self.compact_btn.configure(text="◱")

    def apply_theme(self, palette: dict[str, str], mode: str) -> None:
        """テーマパレットを非 ttk 部品へ適用する。"""
        self._palette = palette
        self._mode = mode
        self.divider.configure(background=palette["border"])
        self.profile_btn.configure(background=palette["bg_card_alt"])
        self.profile_dot.configure(background=palette["bg_card_alt"])
        self.profile_label.configure(
            background=palette["bg_card_alt"],
            foreground=palette["text_primary"],
        )
        self.profile_bar.configure(background=self._profile_color or palette["border"])
        dot_color = self._profile_color or palette["accent"]
        self.profile_dot.itemconfigure(self._dot_item, fill=dot_color)
        try:
            self.tools_menu.configure(
                background=palette["bg_card"],
                foreground=palette["text_primary"],
                activebackground=palette["accent"],
                activeforeground="#FFFFFF",
                borderwidth=1,
            )
        except tk.TclError:
            pass
        self._apply_status_colors()

    def populate_tools_menu(
        self,
        *,
        menu: Any,
        theme_var: tk.StringVar | None = None,
        on_set_theme: Callable[[str], Any] | None = None,
        on_select_device_tab: Callable[[], Any] | None = None,
    ) -> None:
        """既存の PokeController_Menubar を再利用して `ツール ▾` メニューを構成する。"""
        tm = self.tools_menu
        tm.delete(0, "end")
        if menu is not None:
            tm.add_command(label="キーコンフィグ...", command=menu.OpenKeyConfig)
            tm.add_command(label="シリアルモニター...", command=menu.OpenSerialMonitor)
            tm.add_command(label="入力ログの書式...", command=menu.OpenInputLogConfig)
            tm.add_command(label="表示設定...", command=menu.OpenDisplaySettings)
            tm.add_command(
                label="Discord通知の設定...", command=menu.open_discord_notify_setting
            )
            tm.add_command(label="Gemini 画面判定...", command=menu.OpenGeminiDecision)
            tm.add_command(label="HidHide 設定...", command=menu.OpenHidHideSetup)
            tm.add_separator()
            tm.add_command(label="スクリプトの導入...", command=menu.OpenScriptInstall)
            tm.add_command(
                label="スクリプトの削除...", command=menu.OpenScriptUninstall
            )
            tm.add_command(label="エラー報告をコピー...", command=menu.OpenErrorReport)
            tm.add_separator()
            tm.add_command(label="設定フォルダを開く", command=menu.OpenSettingsDir)
            tm.add_command(label="ログフォルダを開く", command=menu.OpenLogDir)
            tm.add_command(label="ドキュメント", command=menu.OpenDocs)
        if on_select_device_tab is not None:
            tm.add_separator()
            tm.add_command(
                label="機器・プロファイル設定を開く", command=on_select_device_tab
            )
        if on_set_theme is not None:
            tm.add_separator()
            theme_sub = tk.Menu(tm, tearoff=False)
            theme_sub.configure(
                background=self._palette["bg_card"],
                foreground=self._palette["text_primary"],
                activebackground=self._palette["accent"],
                activeforeground="#FFFFFF",
            )
            if theme_var is not None:
                theme_sub.add_radiobutton(
                    label="ライト",
                    value="light",
                    variable=theme_var,
                    command=lambda: on_set_theme("light"),
                )
                theme_sub.add_radiobutton(
                    label="ダーク",
                    value="dark",
                    variable=theme_var,
                    command=lambda: on_set_theme("dark"),
                )
            else:
                theme_sub.add_command(
                    label="ライト", command=lambda: on_set_theme("light")
                )
                theme_sub.add_command(
                    label="ダーク", command=lambda: on_set_theme("dark")
                )
            tm.add_cascade(label="外観テーマ", menu=theme_sub)
