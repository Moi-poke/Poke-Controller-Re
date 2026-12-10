#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bcon_panel.py - Bcon設定タブの出し入れ。

PokeControllerApp に混ぜて使う（多重継承）。Bcon設定の中身は BconSetup が
持ち、ここでは「Transport が bcon 系のときだけ『シリアル』の隣へタブを出し、
外れたら隠して下書きを保持する」という Notebook 側の手順だけを受け持つ。

出し入れの基準は選択中の通信方式（transport_name）であって、線が開いて
いるかではない。bcon を選んだ時点で設定を見られるようにし、接続前に
色や有線/無線を準備できるようにするため。
"""

from __future__ import annotations

import tkinter.ttk as ttk
from typing import Any

from loguru import logger
from pokecon.domain.pad_layout import JOYCON_L, JOYCON_R, PROCON
from pokecon.runtime.serial_service import SerialService
from pokecon.ui.BconSetup import BconSetup
from pokecon.ui.app_context import PanelHostProxy

BCON_TAB_TEXT = "BCON"


class BconPanelMixin:
    """Bconタブ Mixin。単体では使わない。"""

    setting_nb: Any
    tab_serial: Any
    tab_bcon: Any
    serial: SerialService
    runner: Any
    is_use_keyboard: Any
    transport_name: Any
    _bcon_setup: BconSetup | None

    def _build_bcon_tab(self) -> None:
        """タブ枠だけ作る。Notebook へは足さない（bcon 選択時に足す）。"""
        self.tab_bcon = ttk.Frame(self.setting_nb)
        self._bcon_setup = None

    def _bcon_tab_shown(self) -> bool:
        return (
            str(self.tab_bcon) in self.setting_nb.tabs()
            and self.setting_nb.tab(self.tab_bcon, "state") != "hidden"
        )

    def _refresh_bcon_tab(self) -> None:
        """選択中の通信方式に合わせてタブを出し入れする。何度呼んでもよい。

        通信方式の候補を組んだ後と、画面から選び直した後に呼ぶ。
        例外は外へ出さない（タブが出ないだけで本体の操作は止めない）。
        """
        try:
            wanted = self.serial.uses_bcon(self.transport_name.get())
            if wanted:
                self._show_bcon_tab()
            else:
                self._hide_bcon_tab()
        except Exception:
            logger.exception("Bconタブの更新に失敗しました")

    def _show_bcon_tab(self) -> None:
        if self._bcon_setup is not None and self._bcon_tab_shown():
            return
        # 「シリアル」の直後。位置は都度引く（他のタブの増減に依らない）
        position = list(self.setting_nb.tabs()).index(str(self.tab_serial)) + 1
        try:
            # 作る前に Notebook へ足す。未表示の枠へ組むと寸法が定まらない
            self.setting_nb.insert(position, self.tab_bcon, text=BCON_TAB_TEXT)
            if self._bcon_setup is None:
                self._bcon_setup = BconSetup(
                    self.tab_bcon,
                    self.serial,
                    embedded=True,
                    command_busy=lambda: self.runner.is_busy(),
                    keyboard_enabled=lambda: bool(self.is_use_keyboard.get()),
                    on_show_serial=self._show_serial_for_recovery,
                    on_emulate_role=self._on_bcon_emulate_role,
                    success_dispatch=self._queue_bcon_success,
                    viewport=getattr(self, "tabs_scroll", None),
                )
            else:
                self._bcon_setup.set_visible(True)
        except Exception:
            logger.exception("Bconタブを作れませんでした")
            self._close_bcon_tab()
            # 組みかけの部品を残さない（次の試行が同じ枠へ積み増さないように）
            for child in getattr(self.tab_bcon, "winfo_children", lambda: [])():
                try:
                    child.destroy()
                except Exception:
                    pass
            try:
                self.setting_nb.forget(self.tab_bcon)
            except Exception:
                pass

    def _hide_bcon_tab(self) -> None:
        if self._bcon_setup is not None:
            self._bcon_setup.set_visible(False)
        if self._bcon_tab_shown():
            self.setting_nb.hide(self.tab_bcon)

    def _refresh_bcon_controls(self) -> None:
        setup = getattr(self, "_bcon_setup", None)
        if setup is not None:
            setup._set_busy()

    def _queue_bcon_success(self, callback: Any) -> None:
        """BCON 操作の成功後処理をアプリの inbox へ積む（ワーカーから呼ばれる）。

        タブを隠していても届くよう、BCON タブ自身の _poll ではなく、
        全体で回り続けるアプリの inbox を使う。UiInbox.post は Tk を触らない。
        """
        inbox = getattr(self, "inbox", None)
        if inbox is None:
            return
        try:
            inbox.post(callback)
        except Exception:
            logger.exception("BCON操作の成功後処理を inbox へ積めませんでした")

    def _on_bcon_emulate_role(self, role: int) -> None:
        """BCON の種別切替が成功したら、操作盤も同じ形へ合わせる。

        Switch 側が Joy-Con (L)/(R) になったのに操作盤がプロコンのままだと、
        送れないボタンを押す導線になる。auto のままではなく、選んだ種別を
        明示値として保存する（パッド名より優先させる）。
        """
        layout = {0: PROCON, 1: JOYCON_L, 2: JOYCON_R}.get(role)
        if layout is None:
            return
        setter = getattr(self, "_set_controller_layout_choice", None)
        if callable(setter):
            setter(layout)

    def _show_serial_for_recovery(self) -> None:
        """モード変更でポートが外れたあとの導線。シリアルタブへ移して一覧を更新する。"""
        try:
            self.setting_nb.select(self.tab_serial)
        except Exception:
            logger.exception("シリアルタブを前面にできませんでした")
            return
        refresh = getattr(self, "refreshComPorts", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                logger.exception("COM ポートの一覧を更新できませんでした")

    def _close_bcon_tab(self) -> None:
        """中身を閉じる。購読・期限予約・poll を残さない。二重に呼んでよい。"""
        # 組み立て前の殻（テスト・起動途中の終了）でも終了処理を落とさない
        setup = getattr(self, "_bcon_setup", None)
        self._bcon_setup = None
        if setup is None:
            return
        try:
            setup.close()
        except Exception:
            logger.exception("Bconタブの後始末に失敗しました")

    def select_bcon_tab(self) -> bool:
        """タブを前面にする。出ていなければ何もせず偽（メニューの案内用）。"""
        if not self._bcon_tab_shown():
            return False
        try:
            self.setting_nb.select(self.tab_bcon)
        except Exception:
            logger.exception("Bconタブを前面にできませんでした")
            return False
        return True


class BconPanel(PanelHostProxy, BconPanelMixin):
    """Bcon 設定タブのコンポジション用パネル。"""
