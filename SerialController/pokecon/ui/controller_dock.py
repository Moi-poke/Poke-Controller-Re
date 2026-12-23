#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""controller_dock.py - 仮想コントローラをタブに埋め込み、別窓へ出し入れする。

別窓だけだと他の窓の後ろに隠れ、探しに行く手間が出る。コントローラタブの中に
常に置き、広く使いたいときは別ウィンドウへ出せるようにする。別窓を閉じたら
タブへ戻す。入力の送り口が 2 つにならないよう、出している場所は常に 1 つ。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain.pad_layout import PROCON, normalize_layout
from pokecon.ui.controller_pad import ControllerGUI

TITLE = "仮想コントローラ"
POP_TEXT = "別ウィンドウで開く"
BACK_TEXT = "タブに戻す"
# 見える範囲に収めて描くとき、欄の下端との間に空ける px。
_BOTTOM_GAP = 8


class ControllerDock:
    """holder の中に枠を作って仮想コントローラを置き、別窓と行き来させる。

    companion_factory を渡すと、操作盤の下に連れの部品（ジャイロ欄など）も
    一緒に置き、別窓への出し入れに追従させる。factoryは (master) → 部品
    （close() を持つこと）を返す関数。部品の作り直し時は旧部品の close()
    が走るため、ジャイロ送出は止まる（再開は新しい部品で操作する）。
    """

    def __init__(
        self,
        root: Any,
        holder: Any,
        sender: Callable[[], Any],
        viewport: Any = None,
        companion_factory: Callable[[Any], Any] | None = None,
        layout: str = PROCON,
    ) -> None:
        """viewport は holder を収めたスクロールする欄（ui.scroll_host.ScrollHost）。

        渡すと、操作盤はその欄で見えている高さに収めて描く。layout は
        操作盤の種類（core.pad_layout の PROCON / JOYCON_L / JOYCON_R）。
        """
        self.root = root
        self.holder = holder
        self._viewport = viewport
        # 送り先は押すたびに引く（再接続で差し替わっても古い物を掴まない）。
        self._sender = sender
        self._companion_factory = companion_factory
        # いま描いている操作盤の種類。別窓・埋め込みの作り直しにも引き継ぐ。
        self._layout = normalize_layout(layout)
        self.embedded: ControllerGUI | None = None
        self.floating: ControllerGUI | None = None
        self.embedded_companion: Any = None
        self.floating_companion: Any = None
        self._theme_palette: dict[str, str] | None = None
        self._theme_mode: str = "light"
        self._refit_pending = False
        self._last_float_pos: tuple[int, int] | None = None
        self.frame = ttk.Frame(holder)
        # タブの残りの高さまで伸ばし、操作盤をそこいっぱいに描く。
        self.frame.pack(fill="both", expand=True)
        # 枠線は使わず、見出しと出し入れボタンを 1 行に置く。
        # 同じボタンが「開く」と「戻す」を兼ねる（今どちらか文字で分かる）。
        self._header = ttk.Frame(self.frame)
        self._header.pack(side="top", fill="x", padx=0, pady=(2, 0))
        title_font = tkfont.nametofont("TkDefaultFont", root=self.root).copy()
        title_font.configure(weight="bold")
        self._title_font = title_font
        ttk.Label(self._header, text=TITLE, font=title_font).pack(side="left")
        self.pop_button = ttk.Button(self._header, text=POP_TEXT, command=self.toggle)
        self.pop_button.pack(side="right")
        # 別窓で出している間だけ見せる 1 行の案内。操作盤の場所は畳む。
        self._away = ttk.Label(
            self.frame, text="別ウィンドウで表示中", foreground="#5f6670"
        )
        self._pad_area = ttk.Frame(self.frame)
        if viewport is not None:
            # 欄の大きさが変わっても操作盤の割り当ては変わらない（中身は一番
            # 高いタブに合わせて決まる）ので、欄の側の変化で描き直す。
            # 埋め込みは出し入れで作り直すため、結び付けはここで 1 回だけ。
            viewport.bind("<Configure>", self._refit_embedded, add="+")
        self._embed()

    def _make_companion(self, master: Any, before: Any = None) -> Any:
        """連れ部品を作る。factory無し・失敗はNone。"""
        factory = self._companion_factory
        if factory is None:
            return None
        try:
            part = factory(master)
            pack = getattr(part, "pack", None)
            if callable(pack):
                options = {"fill": "x", "padx": 0, "pady": (0, 4)}
                if before is not None:
                    options["before"] = before
                pack(**options)
            return part
        except Exception as exc:
            logger.warning(f"操作盤の連れ部品の作成に失敗しました: {exc!r}")
            return None

    @staticmethod
    def _close_companion(part: Any) -> None:
        """連れ部品を閉じる。例外は投げない。"""
        if part is None:
            return
        try:
            close = getattr(part, "close", None)
            if callable(close):
                close()
        except Exception:
            pass
        try:
            frame = getattr(part, "frame", None)
            if frame is not None:
                frame.destroy()
        except Exception:
            pass

    def _embed(self) -> None:
        self._away.pack_forget()
        # 他の見出し（control_lf 直下）と同じ左右端に揃える。ここに
        # padx を足すと、ジャイロ行だけ右へずれる。
        self._pad_area.pack(fill="both", expand=True, padx=0, pady=4)
        self.pop_button.config(text=POP_TEXT)
        # 送り先は関数のまま渡す。埋め込みは起動時から置きっぱなしなので、
        # 組み立て時の送り先（まだ無い／作り直し前）を掴まないようにする。
        self.embedded = ControllerGUI(
            self.root,
            self._sender,
            container=self._pad_area,
            # 埋め込み先はスクロールする。見えている高さで描き縮めず、
            # 要求した大きさで描いて、はみ出た分をスクロールで見せる。
            height_limit=None,
            layout=self._layout,
        )
        self.embedded_companion = self._make_companion(self._pad_area)

    @property
    def layout(self) -> str:
        """いま置いている操作盤の種類。"""
        return self._layout

    def set_layout(self, layout: str) -> None:
        """操作盤の種類を変える。埋め込み・別窓の両方へ同じ種類を渡す。

        同じ種類なら何もしない（押下や描画を無駄に作り直さない）。
        """
        new_layout = normalize_layout(layout)
        if new_layout == self._layout:
            return
        self._layout = new_layout
        for pad in (self.embedded, self.floating):
            if pad is None:
                continue
            try:
                pad.set_layout(new_layout)
            except tk.TclError:
                pass
        # 縦横比が変わったので、埋め込みは見えている高さへ測り直す。
        self._refit_embedded()

    def _visible_height(self) -> int | None:
        """操作盤の上端から、スクロールする欄の見えている下端までの高さ。

        スクロール位置に左右されないよう、欄の中身の上端からの位置で測る。
        """
        pad = self.embedded
        viewport = self._viewport
        if pad is None or viewport is None:
            return None
        top = pad.canvas.winfo_rooty() - viewport.inner.winfo_rooty()
        # 下端に枠の線と余白の分だけ空ける（欄の縁に貼り付けない）。
        return int(viewport.canvas.winfo_height()) - top - _BOTTOM_GAP

    def apply_theme(self, palette: dict[str, str], mode: str) -> None:
        """保持中のパレットを更新し、表示中の操作盤へ適用する。"""
        self._theme_palette = palette
        self._theme_mode = mode
        for pad in (self.embedded, self.floating):
            if pad is not None:
                pad.apply_theme(palette, mode)
        try:
            self._away.configure(foreground=palette["text_secondary"])
        except tk.TclError:
            pass

    def _refit_embedded(self, _event: Any = None) -> None:
        if self.embedded is not None and not self._refit_pending:
            self._refit_pending = True
            # 欄の配置が決まりきってから測る（並べ直しの途中の値を拾わない）。
            self.root.after_idle(self._refit_now)

    def _refit_now(self) -> None:
        self._refit_pending = False
        if self.embedded is not None:
            self.embedded.refit()

    def toggle(self) -> None:
        """見出しのボタン。タブにあれば別窓へ、別窓にあればタブへ。"""
        if self.floating is None:
            self.pop_out()
        else:
            self.close_floating()

    def pop_out(self) -> None:
        """別ウィンドウで開く。既に開いていれば前に出すだけ。"""
        if self.floating is not None:
            self.floating.focus_force()
            return
        if self.embedded is not None:
            # 押しっぱなしを離してから消す（destroy が解放まで行う）。
            self.embedded.destroy()
            self.embedded = None
        self._close_companion(self.embedded_companion)
        self.embedded_companion = None
        self._pad_area.pack_forget()
        self._away.pack(anchor="w", padx=8, pady=4)
        self.pop_button.config(text=BACK_TEXT)
        self.floating = ControllerGUI(self.root, self._sender, layout=self._layout)
        if self._theme_palette is not None:
            self.floating.apply_theme(self._theme_palette, self._theme_mode)
        self.floating.protocol("WM_DELETE_WINDOW", self.close_floating)
        floating_window = getattr(self.floating, "window", None)
        if floating_window is None:
            floating_window = getattr(self.floating, "_window", self.floating)
        self._setup_floating_chrome(floating_window)
        self.floating_companion = self._make_companion(
            floating_window, before=getattr(self.floating, "canvas", None)
        )

    def _setup_floating_chrome(self, win: Any) -> None:
        """軽量フロート窓化（親追従・タイトルバーなし・ドラッグ移動・位置記憶）。"""
        if not isinstance(win, tk.Toplevel):
            return
        try:
            win.transient(self.root)
            win.overrideredirect(True)
            pal = self._theme_palette or {}
            bg = pal.get("bg_card", "#FFFFFF")
            bar_bg = pal.get("bg_panel", "#F1F5F9")
            fg = pal.get("text_primary", "#1E293B")
            border = pal.get("border_strong", "#94A3B8")
            win.configure(bg=bg, highlightthickness=1, highlightbackground=border)

            if self._last_float_pos is not None:
                lx, ly = self._last_float_pos
                win.geometry(f"+{lx}+{ly}")

            bar = tk.Frame(win, bg=bar_bg, height=24, cursor="fleur")
            canvas = getattr(self.floating, "canvas", None)
            if canvas is not None:
                bar.pack(side="top", fill="x", before=canvas)
            else:
                bar.pack(side="top", fill="x")
            bar.pack_propagate(False)
            grip = tk.Label(
                bar,
                text="⠿ 仮想コントローラ",
                bg=bar_bg,
                fg=fg,
                font=("Yu Gothic UI", 8, "bold"),
                cursor="fleur",
            )
            grip.pack(side="left", padx=(6, 0))
            close_btn = tk.Button(
                bar,
                text="タブに戻す",
                command=self.close_floating,
                bg=pal.get("bg_card_alt", "#E2E8F0"),
                fg=fg,
                relief="flat",
                bd=0,
                padx=6,
                pady=1,
                font=("Yu Gothic UI", 8),
                cursor="hand2",
            )
            close_btn.pack(side="right", padx=(0, 3), pady=2)

            drag = {"ox": 0, "oy": 0}

            def _on_press(e: Any) -> None:
                drag["ox"] = int(e.x_root) - int(win.winfo_x())
                drag["oy"] = int(e.y_root) - int(win.winfo_y())

            def _on_drag(e: Any) -> None:
                nx = int(e.x_root) - drag["ox"]
                ny = int(e.y_root) - drag["oy"]
                win.geometry(f"+{nx}+{ny}")
                self._last_float_pos = (nx, ny)

            for w in (bar, grip):
                w.bind("<ButtonPress-1>", _on_press, add="+")
                w.bind("<B1-Motion>", _on_drag, add="+")
        except tk.TclError:
            pass

    def close_floating(self) -> None:
        """別ウィンドウを閉じ、位置を覚えてタブへ戻す。"""
        if self.floating is None:
            return
        win = getattr(self.floating, "window", None)
        if isinstance(win, tk.Toplevel):
            try:
                self._last_float_pos = (int(win.winfo_x()), int(win.winfo_y()))
            except tk.TclError:
                pass
        self.floating.destroy()
        self.floating = None
        self._close_companion(self.floating_companion)
        self.floating_companion = None
        try:
            self._embed()
            if self.embedded is not None and self._theme_palette is not None:
                self.embedded.apply_theme(self._theme_palette, self._theme_mode)
        except tk.TclError:
            # 終了の途中でタブが先に消えていれば、戻す先は無い。
            self.embedded = None

    def shutdown(self) -> None:
        """終了時。どちらに出ていても押しっぱなしを離してから消す。"""
        for pad in (self.floating, self.embedded):
            if pad is not None:
                try:
                    pad.destroy()
                except tk.TclError:
                    pass
        self.floating = None
        self.embedded = None
        self._close_companion(self.floating_companion)
        self.floating_companion = None
        self._close_companion(self.embedded_companion)
        self.embedded_companion = None
