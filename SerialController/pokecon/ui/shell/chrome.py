"""クリーンルーム UI の常設クローム部品.

- 3px プロファイル色帯 + 単一 40px コマンドヘッダ（ネイティブ Win32 メニューバーなし）
- 下部 26px ステータスバー
- カスタム 4 タブ切替ドック（実行 / 操作 / 接続 / 機器）
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from typing import Any

from pokecon.ui.shell.tokens import FONT_UI, FONT_UI_BOLD, FONT_UI_SM
from pokecon.ui.shell.widgets import apply_btn_variant, mk_btn
from pokecon.ui.widgets.tooltip import Tooltip


class HeaderBar(tk.Frame):
    """ネイティブメニューバーを代替する単一 40px ヘッダバー。"""

    def __init__(
        self,
        parent: tk.Misc,
        pal: dict[str, str],
        *,
        profile_name: str,
        profile_color: str,
        on_open_palette: Callable[[], Any],
        on_start_stop: Callable[[], Any],
        on_pause: Callable[[], Any],
        on_open_blockly: Callable[[], Any],
        on_toggle_compact: Callable[[], Any],
        on_select_device_tab: Callable[[], Any],
    ) -> None:
        super().__init__(
            parent,
            bg=pal["bg_card"],
            height=40,
            bd=0,
            highlightthickness=0,
        )
        self.pack_propagate(False)
        self._bottom_div = tk.Frame(self, bg=pal["border"], height=1)
        self._bottom_div.pack(fill="x", side="bottom")
        self._pal = pal
        self._profile_name = profile_name or "既定"
        self._profile_color = profile_color or pal["accent"]
        self._run_state = "idle"
        self._narrow = False

        # 左: プロファイル識別ピル + ⌘ コマンド検索
        self._left = tk.Frame(self, bg=pal["bg_card"])
        self._left.pack(side="left", fill="y", padx=(8, 4))

        self.profile_pill = tk.Frame(
            self._left,
            bg=pal["bg_panel"],
            highlightthickness=1,
            highlightbackground=self._profile_color,
            cursor="hand2",
        )
        self.profile_pill.pack(side="left", pady=6)
        self.profile_dot = tk.Label(
            self.profile_pill,
            text="●",
            bg=pal["bg_panel"],
            fg=self._profile_color,
            font=FONT_UI_BOLD,
            cursor="hand2",
        )
        self.profile_dot.pack(side="left", padx=(6, 2))
        self.profile_label = tk.Label(
            self.profile_pill,
            text=self._profile_name,
            bg=pal["bg_panel"],
            fg=pal["text_primary"],
            font=FONT_UI_BOLD,
            cursor="hand2",
        )
        self.profile_label.pack(side="left", padx=(0, 8), pady=2)
        for w in (self.profile_pill, self.profile_dot, self.profile_label):
            w.bind("<Button-1>", lambda _e: on_select_device_tab())

        self.palette_btn = mk_btn(
            self._left,
            "⌘ コマンド検索  Ctrl+K",
            on_open_palette,
            pal,
            variant="chip",
            padx=8,
            pady=2,
            font=FONT_UI_SM,
        )
        self.palette_btn.pack(side="left", padx=(8, 0), pady=6)

        # 中央左: 実行状態ピル + 開始/停止 + 一時停止
        self._mid = tk.Frame(self, bg=pal["bg_card"])
        self._mid.pack(side="left", fill="y", padx=8)

        self.run_pill = tk.Label(
            self._mid,
            text="■ 待機中",
            bg=pal["bg_card_alt"],
            fg=pal["text_secondary"],
            font=FONT_UI_BOLD,
            padx=8,
            pady=2,
        )
        self.run_pill.pack(side="left", pady=6)

        self.start_btn = mk_btn(
            self._mid,
            "▶ 開始",
            on_start_stop,
            pal,
            variant="primary",
            padx=8,
            pady=2,
            font=FONT_UI_SM,
        )
        self.start_btn.pack(side="left", padx=(6, 0), pady=6)

        self.pause_btn = mk_btn(
            self._mid,
            "⏸ 一時停止",
            on_pause,
            pal,
            variant="default",
            padx=7,
            pady=2,
            font=FONT_UI_SM,
        )
        self.pause_btn.pack(side="left", padx=(4, 0), pady=6)

        # 右: Blockly / ツール ▾ / コンパクト
        self._right = tk.Frame(self, bg=pal["bg_card"])
        self._right.pack(side="right", fill="y", padx=(4, 8))

        self.compact_btn = mk_btn(
            self._right,
            "◱ コンパクト",
            on_toggle_compact,
            pal,
            variant="default",
            padx=8,
            pady=2,
            font=FONT_UI_SM,
        )
        self.compact_btn.pack(side="right", pady=6)

        self.tools_mb = tk.Menubutton(
            self._right,
            text="ツール ▾",
            bg=pal["bg_card_alt"],
            fg=pal["text_primary"],
            activebackground=pal["bg_hover"],
            activeforeground=pal["text_primary"],
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=pal["border"],
            padx=8,
            pady=3,
            font=FONT_UI_SM,
            cursor="hand2",
        )
        self.tools_menu = tk.Menu(
            self.tools_mb,
            tearoff=0,
            bg=pal["bg_card"],
            fg=pal["text_primary"],
            activebackground=pal["accent"],
            activeforeground="#FFFFFF",
            font=FONT_UI,
        )
        self.tools_mb.configure(menu=self.tools_menu)
        self.tools_mb.pack(side="right", padx=(0, 6), pady=6)

        self.blockly_btn = mk_btn(
            self._right,
            "🧩 Blockly",
            on_open_blockly,
            pal,
            variant="default",
            padx=7,
            pady=2,
            font=FONT_UI_SM,
        )
        self.blockly_btn.pack(side="right", padx=(0, 6), pady=6)

    def set_profile(self, name: str, color: str) -> None:
        """プロファイル名と識別色を更新する。"""
        self._profile_name = name or "既定"
        self._profile_color = color or self._pal["accent"]
        self.profile_pill.configure(highlightbackground=self._profile_color)
        self.profile_dot.configure(fg=self._profile_color)
        self._apply_responsive_labels()

    def set_run_state(self, state: str, label: str = "") -> None:
        """実行状態（idle / running / paused）をヘッダへ反映する。"""
        self._run_state = state
        p = self._pal
        if state == "running":
            self.run_pill.configure(
                text=label or "● 実行中",
                bg=p["success_bg"],
                fg=p["success_fg"],
            )
            self.start_btn.configure(text="■ 停止")
            apply_btn_variant(self.start_btn, p, "danger")
        elif state == "paused":
            self.run_pill.configure(
                text=label or "⏸ 一時停止",
                bg=p["warn_bg"],
                fg=p["warn_fg"],
            )
            self.start_btn.configure(text="■ 停止")
            apply_btn_variant(self.start_btn, p, "danger")
        else:
            self.run_pill.configure(
                text=label or "■ 待機中",
                bg=p["bg_card_alt"],
                fg=p["text_secondary"],
            )
            self.start_btn.configure(text="▶ 開始")
            apply_btn_variant(self.start_btn, p, "primary")
        self._apply_responsive_labels()

    def set_narrow(self, narrow: bool) -> None:
        """窓幅に応じてボタンラベルを短縮表示へ切り替える。"""
        if narrow == self._narrow:
            return
        self._narrow = narrow
        self._apply_responsive_labels()

    def _apply_responsive_labels(self) -> None:
        n = self._narrow
        pt = self._profile_name
        self.profile_label.configure(text=(pt[:10] + "…" if n and len(pt) > 10 else pt))
        self.palette_btn.configure(text="⌘ Ctrl+K" if n else "⌘ コマンド検索  Ctrl+K")
        if self._run_state == "paused":
            self.pause_btn.configure(text="▶" if n else "▶ 再開")
        else:
            self.pause_btn.configure(text="⏸" if n else "⏸ 一時停止")
        self.compact_btn.configure(text="◱" if n else "◱ コンパクト")
        self.blockly_btn.configure(text="🧩" if n else "🧩 Blockly")

    def apply_theme(self, pal: dict[str, str]) -> None:
        self._pal = pal
        self.configure(bg=pal["bg_card"])
        self._bottom_div.configure(bg=pal["border"])
        for f in (self._left, self._mid, self._right):
            f.configure(bg=pal["bg_card"])
        self.profile_pill.configure(
            bg=pal["bg_panel"], highlightbackground=self._profile_color
        )
        self.profile_dot.configure(bg=pal["bg_panel"], fg=self._profile_color)
        self.profile_label.configure(bg=pal["bg_panel"], fg=pal["text_primary"])
        apply_btn_variant(self.palette_btn, pal, "chip")
        apply_btn_variant(self.pause_btn, pal, "default")
        apply_btn_variant(self.compact_btn, pal, "default")
        apply_btn_variant(self.blockly_btn, pal, "default")
        self.tools_mb.configure(
            bg=pal["bg_card_alt"],
            fg=pal["text_primary"],
            activebackground=pal["bg_hover"],
            activeforeground=pal["text_primary"],
            highlightbackground=pal["border"],
        )
        self.tools_menu.configure(
            bg=pal["bg_card"],
            fg=pal["text_primary"],
            activebackground=pal["accent"],
            activeforeground="#FFFFFF",
        )
        self.set_run_state(self._run_state)


class StatusBar(tk.Frame):
    """下部 26px のグローバルステータスバー。"""

    def __init__(self, parent: tk.Misc, pal: dict[str, str]) -> None:
        super().__init__(
            parent,
            bg=pal["bg_card"],
            height=26,
            bd=0,
            highlightthickness=0,
        )
        self.pack_propagate(False)
        self._top_div = tk.Frame(self, bg=pal["border"], height=1)
        self._top_div.pack(fill="x", side="top")
        self._pal = pal
        self._seps: list[tk.Label] = []

        self.sb_run = tk.Label(
            self,
            text="● 待機中",
            bg=pal["bg_card"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
        )
        self.sb_run.pack(side="left", padx=(8, 6))
        self._add_sep("left")

        self.sb_conn = tk.Label(
            self,
            text="🔌 未接続",
            bg=pal["bg_card"],
            fg=pal["text_muted"],
            font=FONT_UI_SM,
        )
        self.sb_conn.pack(side="left", padx=6)
        self._add_sep("left")

        self.sb_input = tk.Label(
            self,
            text="⌨ キーOFF / パッドOFF",
            bg=pal["bg_card"],
            fg=pal["text_primary"],
            font=FONT_UI_SM,
        )
        self.sb_input.pack(side="left", padx=6)

        self.sb_script = tk.Label(
            self,
            text="",
            bg=pal["bg_card"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
        )
        self.sb_script.pack(side="left", padx=(10, 6))
        self._sb_script_tip = Tooltip(self.sb_script, "")
        self._last_selected_cmd = ""

        self.sb_bcon_led = tk.Label(
            self,
            text="",
            bg=pal["bg_card"],
            fg=pal["success"],
            font=FONT_UI_SM,
        )
        self.sb_bcon_led.pack(side="left", padx=(6, 6))
        self._last_bcon_led_text = ""

        self.sb_audio = tk.Label(
            self,
            text="🔊 モニター OFF",
            bg=pal["bg_card"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
        )
        self.sb_audio.pack(side="right", padx=(6, 8))
        self._add_sep("right")

        self.sb_cam = tk.Label(
            self,
            text="📷 --",
            bg=pal["bg_card"],
            fg=pal["text_secondary"],
            font=FONT_UI_SM,
        )
        self.sb_cam.pack(side="right", padx=6)

    def _add_sep(self, side: str) -> None:
        sep = tk.Label(
            self,
            text="|",
            bg=self._pal["bg_card"],
            fg=self._pal["border_strong"],
            font=FONT_UI_SM,
        )
        sep.pack(side=side)  # type: ignore[arg-type]
        self._seps.append(sep)

    def set_selected_command(self, name: str) -> None:
        """選択中コマンド名をステータスバーへ短く表示する（全文はツールチップ）。"""
        raw = str(name or "").strip()
        if raw == self._last_selected_cmd:
            return
        self._last_selected_cmd = raw
        if not raw:
            self.sb_script.configure(text="")
            self._sb_script_tip.text = ""
            return
        shown = f"{raw[:23]}…" if len(raw) > 24 else raw
        self.sb_script.configure(text=f"次: {shown}")
        self._sb_script_tip.text = raw

    def set_bcon_lamps(
        self,
        lamps: tuple[bool, bool, bool, bool] | None,
        player_num: int | None = None,
    ) -> None:
        """BCON 接続時のプレイヤー LED（1P〜8P）をステータスバーへ表示する。"""
        if lamps is None:
            txt = ""
            fg = self._pal["text_muted"]
        else:
            dots = "".join("●" if on else "○" for on in lamps)
            suffix = f" {player_num}P" if player_num is not None else ""
            txt = f"{dots}{suffix}"
            fg = self._pal["success"] if any(lamps) else self._pal["text_muted"]
        if txt == self._last_bcon_led_text:
            return
        self._last_bcon_led_text = txt
        self.sb_bcon_led.configure(text=txt, fg=fg)

    def apply_theme(self, pal: dict[str, str]) -> None:
        self._pal = pal
        self.configure(bg=pal["bg_card"])
        self._top_div.configure(bg=pal["border"])
        for lbl in (
            self.sb_run,
            self.sb_conn,
            self.sb_input,
            self.sb_script,
            self.sb_bcon_led,
            self.sb_audio,
            self.sb_cam,
        ):
            lbl.configure(bg=pal["bg_card"])
        self.sb_input.configure(fg=pal["text_primary"])
        self.sb_script.configure(fg=pal["text_secondary"])
        self.sb_audio.configure(fg=pal["text_secondary"])
        self.sb_cam.configure(fg=pal["text_secondary"])
        for sep in self._seps:
            sep.configure(bg=pal["bg_card"], fg=pal["border_strong"])


class RightDockShell(tk.Frame):
    """右ドックのカスタム 4 タブ（実行 / 操作 / 接続 / 機器）シェル。"""

    def __init__(
        self,
        parent: tk.Misc,
        pal: dict[str, str],
        *,
        on_tab_changed: Callable[[str], Any] | None = None,
    ) -> None:
        super().__init__(
            parent,
            bg=pal["bg_panel"],
            width=430,
            highlightthickness=1,
            highlightbackground=pal["border"],
        )
        self._pal = pal
        self._on_tab_changed = on_tab_changed
        self.active_tab = "run"

        self.nav = tk.Frame(self, bg=pal["bg_card_alt"], height=34)
        self.nav.pack(fill="x", side="top")
        self.nav.pack_propagate(False)
        self.nav.grid_rowconfigure(0, weight=1)

        # タブ名はユーザー合意どおり簡潔に（接続は「接続」のみ）
        self._tab_defs: list[tuple[str, str]] = [
            ("run", "▶ コマンド"),
            ("control", "🎮 操作"),
            ("connect", "🔌 接続"),
            ("device", "⚙ 機器"),
        ]
        self.tab_btns: dict[str, tk.Button] = {}

        def _make_select_cmd(tab_key: str) -> Callable[[], None]:
            return lambda: self.select(tab_key)

        for col, (key, label) in enumerate(self._tab_defs):
            self.nav.grid_columnconfigure(col, weight=1, uniform="rtabs")
            btn = tk.Button(
                self.nav,
                text=label,
                command=_make_select_cmd(key),
                bg=pal["bg_selected"] if key == "run" else pal["bg_card_alt"],
                fg=pal["fg_selected"] if key == "run" else pal["text_secondary"],
                activebackground=pal["bg_hover"],
                activeforeground=pal["text_primary"],
                relief="flat",
                bd=0,
                font=FONT_UI_BOLD if key == "run" else FONT_UI_SM,
                cursor="hand2",
            )
            btn.grid(row=0, column=col, sticky="nsew", padx=(0, 1), pady=(0, 1))
            self.tab_btns[key] = btn

        self._divider = tk.Frame(self, bg=pal["border"], height=1)
        self._divider.pack(fill="x", side="top")

        self.pages_host = tk.Frame(self, bg=pal["bg_panel"])
        self.pages_host.pack(fill="both", expand=True)

        self.pages: dict[str, tk.Frame] = {
            key: tk.Frame(self.pages_host, bg=pal["bg_panel"])
            for key, _lbl in self._tab_defs
        }
        self.select("run")

    def select(self, key: str) -> None:
        if key not in self.pages:
            return
        self.active_tab = key
        p = self._pal
        for k, page in self.pages.items():
            if k == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        for k, btn in self.tab_btns.items():
            if k == key:
                btn.configure(
                    bg=p["bg_selected"],
                    fg=p["fg_selected"],
                    font=FONT_UI_BOLD,
                )
            else:
                btn.configure(
                    bg=p["bg_card_alt"],
                    fg=p["text_secondary"],
                    font=FONT_UI_SM,
                )
        if self._on_tab_changed is not None:
            self._on_tab_changed(key)

    def apply_theme(self, pal: dict[str, str]) -> None:
        self._pal = pal
        self.configure(bg=pal["bg_panel"], highlightbackground=pal["border"])
        self.nav.configure(bg=pal["bg_card_alt"])
        self._divider.configure(bg=pal["border"])
        self.pages_host.configure(bg=pal["bg_panel"])
        for page in self.pages.values():
            page.configure(bg=pal["bg_panel"])
        self.select(self.active_tab)
