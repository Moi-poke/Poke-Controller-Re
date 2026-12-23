#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bcon_panel.py - Bcon設定タブの出し入れを担う独立 UI パネル。

Bcon設定の中身は BconSetup が持ち、ここでは「Transport が bcon 系のときだけ
『シリアル』の隣へタブを出し、外れたら隠して下書きを保持する」という
Notebook 側の手順だけを受け持つ。

出し入れの基準は選択中の通信方式（transport_name）であって、線が開いて
いるかではない。bcon を選んだ時点で設定を見られるようにし、接続前に
色や有線/無線を準備できるようにするため。
"""

from __future__ import annotations

import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain.pad_layout import JOYCON_L, JOYCON_R, PROCON
from pokecon.ui.BconSetup import BconSetup

BCON_TAB_TEXT = "BCON"


class BconPanel:
    """Bcon 設定タブの独立コンポジション用パネル（PanelHostProxy 非依存）。"""

    def __init__(
        self,
        *,
        serial_provider: Callable[[], Any],
        runner_busy: Callable[[], bool],
        keyboard_enabled: Callable[[], bool],
        transport_name_getter: Callable[[], str],
        inbox_provider: Callable[[], Any] = lambda: None,
        on_emulate_role: Callable[[str], Any] = lambda _layout: None,
        on_refresh_com_ports: Callable[[], Any] = lambda: None,
        viewport_provider: Callable[[], Any] = lambda: None,
    ) -> None:
        self._serial_provider = serial_provider
        self._runner_busy = runner_busy
        self._keyboard_enabled = keyboard_enabled
        self._transport_name_getter = transport_name_getter
        self._inbox_provider = inbox_provider
        self._on_emulate_role = on_emulate_role
        self._on_refresh_com_ports = on_refresh_com_ports
        self._viewport_provider = viewport_provider

        self.setting_nb: Any = None
        self.tab_serial: Any = None
        self.tab_bcon: Any = None
        self._embedded_parent: Any = None
        self._bcon_setup: BconSetup | None = None

    def build(
        self,
        setting_nb: Any,
        tab_serial: Any,
        *,
        embedded_parent: Any = None,
    ) -> ttk.Frame:
        """タブ枠（または接続タブ内の埋め込み枠）だけ作る。"""
        self.setting_nb = setting_nb
        self.tab_serial = tab_serial
        self._embedded_parent = embedded_parent
        parent = embedded_parent if embedded_parent is not None else setting_nb
        self.tab_bcon = ttk.Frame(parent)
        self._bcon_setup = None
        return self.tab_bcon

    def _bcon_tab_shown(self) -> bool:
        if self._embedded_parent is not None:
            return self.tab_bcon is not None and bool(self.tab_bcon.winfo_manager())
        return (
            self.setting_nb is not None
            and self.tab_bcon is not None
            and str(self.tab_bcon) in self.setting_nb.tabs()
            and self.setting_nb.tab(self.tab_bcon, "state") != "hidden"
        )

    def refresh_tab(self) -> None:
        """選択中の通信方式に合わせてタブを出し入れする。何度呼んでもよい。

        通信方式の候補を組んだ後と、画面から選び直した後に呼ぶ。
        例外は外へ出さない（タブが出ないだけで本体の操作は止めない）。
        """
        try:
            serial = self._serial_provider()
            wanted = serial.uses_bcon(self._transport_name_getter())
            if wanted:
                self._show_bcon_tab()
            else:
                self._hide_bcon_tab()
        except Exception:
            logger.exception("Bconタブの更新に失敗しました")

    def _refresh_bcon_tab(self) -> None:
        """他パネルからの既存呼び出し互換。"""
        self.refresh_tab()

    def _show_bcon_tab(self) -> None:
        if self._bcon_setup is not None and self._bcon_tab_shown():
            return
        try:
            if self._embedded_parent is not None:
                self.tab_bcon.pack(side="top", fill="x", pady=(8, 0))
            else:
                # 「シリアル」の直後。位置は都度引く（他のタブの増減に依らない）
                position = list(self.setting_nb.tabs()).index(str(self.tab_serial)) + 1
                # 作る前に Notebook へ足す。未表示の枠へ組むと寸法が定まらない
                self.setting_nb.insert(position, self.tab_bcon, text=BCON_TAB_TEXT)
            if self._bcon_setup is None:
                self._bcon_setup = BconSetup(
                    self.tab_bcon,
                    self._serial_provider(),
                    embedded=True,
                    command_busy=self._runner_busy,
                    keyboard_enabled=self._keyboard_enabled,
                    on_show_serial=self._show_serial_for_recovery,
                    on_emulate_role=self._on_bcon_emulate_role,
                    success_dispatch=self._queue_bcon_success,
                    viewport=self._viewport_provider(),
                )
            else:
                self._bcon_setup.set_visible(True)
        except Exception:
            logger.exception("Bconタブを作れませんでした")
            self.close()
            # 組みかけの部品を残さない（次の試行が同じ枠へ積み増さないように）
            for child in getattr(self.tab_bcon, "winfo_children", lambda: [])():
                try:
                    child.destroy()
                except Exception:
                    pass
            try:
                if self._embedded_parent is not None:
                    self.tab_bcon.pack_forget()
                else:
                    self.setting_nb.forget(self.tab_bcon)
            except Exception:
                pass

    def _hide_bcon_tab(self) -> None:
        if self._bcon_setup is not None:
            self._bcon_setup.set_visible(False)
        if self._bcon_tab_shown():
            if self._embedded_parent is not None:
                self.tab_bcon.pack_forget()
            else:
                self.setting_nb.hide(self.tab_bcon)

    def refresh_controls(self) -> None:
        """BconSetup の操作可否を更新する。"""
        if self._bcon_setup is not None:
            self._bcon_setup._set_busy()

    def _refresh_bcon_controls(self) -> None:
        """他パネルからの既存呼び出し互換。"""
        self.refresh_controls()

    def _queue_bcon_success(self, callback: Any) -> None:
        """BCON 操作の成功後処理をアプリの inbox へ積む（ワーカーから呼ばれる）。

        タブを隠していても届くよう、BCON タブ自身の _poll ではなく、
        全体で回り続けるアプリの inbox を使う。UiInbox.post は Tk を触らない。
        """
        inbox = self._inbox_provider()
        if inbox is None:
            return
        try:
            inbox.post(callback)
        except Exception:
            logger.exception("BCON操作の成功後処理を inbox へ積めませんでした")

    def _on_bcon_emulate_role(self, role: int) -> None:
        """BCON の種別切替が成功したら、操作盤も同じ形へ合わせる。"""
        layout = {0: PROCON, 1: JOYCON_L, 2: JOYCON_R}.get(role)
        if layout is None:
            return
        self._on_emulate_role(layout)

    def _show_serial_for_recovery(self) -> None:
        """モード変更でポートが外れたあとの導線。シリアルタブへ移して一覧を更新する。"""
        try:
            self.setting_nb.select(self.tab_serial)
        except Exception:
            logger.exception("シリアルタブを前面にできませんでした")
            return
        try:
            self._on_refresh_com_ports()
        except Exception:
            logger.exception("COM ポートの一覧を更新できませんでした")

    def close(self) -> None:
        """中身を閉じる。購読・期限予約・poll を残さない。二重に呼んでよい。"""
        setup = self._bcon_setup
        self._bcon_setup = None
        if setup is None:
            return
        try:
            setup.close()
        except Exception:
            logger.exception("Bconタブの後始末に失敗しました")

    def _close_bcon_tab(self) -> None:
        """既存呼び出し互換。"""
        self.close()

    def select_bcon_tab(self) -> bool:
        """タブを前面にする。出ていなければ何もせず偽（メニューの案内用）。"""
        if not self._bcon_tab_shown():
            return False
        try:
            target = (
                self.tab_serial if self._embedded_parent is not None else self.tab_bcon
            )
            self.setting_nb.select(target)
        except Exception:
            logger.exception("Bconタブを前面にできませんでした")
            return False
        return True
