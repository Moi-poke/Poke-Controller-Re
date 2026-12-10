#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scroll_host.py - 窓が中身より小さいときだけスクロールバーを出す入れ物。

本体のフレーム（inner）を Canvas の窓として載せる。窓が中身の要求サイズより
小さければバーを出して中身を要求サイズのまま見せ、大きければバーを出さずに
中身を窓いっぱいへ伸ばす。後者を守らないと、fit 表示（窓に合わせてプレビューが
伸び縮みする）が効かなくなる。

バーの出し入れは、この入れ物自身の大きさと中身の要求サイズだけで決める。
Canvas の実寸を見ると「バーが出る → Canvas が縮む → 判定が変わる」と循環する。
"""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
import weakref
from typing import Any

# Tk ルートごとに 1 つだけ <MouseWheel> ディスパッチャを bind_all し、
# 各 ScrollHost は WeakSet で登録・破棄時自動解除する（bind_all リーク防止）。
_WHEEL_HOSTS: weakref.WeakKeyDictionary[Any, weakref.WeakSet[ScrollHost]] = (
    weakref.WeakKeyDictionary()
)


def _dispatch_mousewheel(root: Any, event: Any) -> str | None:
    hosts = _WHEEL_HOSTS.get(root)
    if not hosts:
        return None
    for host in list(hosts):
        result = host._on_mousewheel(event)
        if result == "break":
            return "break"
    return None


def _register_wheel_host(host: ScrollHost) -> Any | None:
    try:
        root = host.winfo_toplevel().nametowidget(".")
    except Exception:
        return None
    hosts = _WHEEL_HOSTS.get(root)
    if hosts is None:
        hosts = weakref.WeakSet()
        _WHEEL_HOSTS[root] = hosts
        root.bind_all(
            "<MouseWheel>",
            lambda event, r=root: _dispatch_mousewheel(r, event),
            add="+",
        )
    hosts.add(host)
    return root


class ScrollHost(ttk.Frame):
    """スクロール可能な入れ物。中身は ``inner`` の子として作る。"""

    def __init__(self, master: Any) -> None:
        super().__init__(master)
        self.canvas = tk.Canvas(self, borderwidth=0, highlightthickness=0)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(
            yscrollcommand=self.vbar.set, xscrollcommand=self.hbar.set
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self.inner = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        # 縦バーの表示状態。中身の高さとバー幅が同じ桁で変わると、
        # 「バーが出る→中身が縮む→バーが消える→中身が伸びる」が
        # 往復する。バー幅に対するパッドの縦横比から余裕を毎回計算する。
        self._vbar_shown = False
        self.bind("<Configure>", self._relayout, add="+")
        self.inner.bind("<Configure>", self._relayout, add="+")
        # マウスホイールで縦スクロールする。ポインタがこの欄の上にあるときだけ
        # 動かし、Text/Listbox など自前でスクロールする部品では邪魔をしない。
        self._wheel_root = _register_wheel_host(self)
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _on_destroy(self, event: Any = None) -> None:
        if event is not None and event.widget is not self:
            return
        root = self._wheel_root
        self._wheel_root = None
        if root is not None:
            hosts = _WHEEL_HOSTS.get(root)
            if hosts is not None:
                hosts.discard(self)

    def relayout(self) -> None:
        """中身の要求サイズが変わったときに呼ぶ。

        中身の大きさはここで決め打ちしているため、要求サイズだけが変わっても
        中身の <Configure> は来ない。変えた側から呼んで決め直させる。
        """
        self._relayout()

    def _relayout(self, _event: Any = None) -> None:
        """バーの要否を決め、中身の大きさとスクロール範囲を合わせる。"""
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:
            return  # まだ配置前。実寸が出てから 1 回で決める。
        req_w, req_h = self.inner.winfo_reqwidth(), self.inner.winfo_reqheight()
        bar_w = self.vbar.winfo_reqwidth()
        bar_h = self.hbar.winfo_reqheight()

        # 片方のバーが出ると、もう片方の判定に使える面積が減る。2 回回せば収束する。
        need_v = need_h = False
        for _ in range(2):
            avail_w = width - (bar_w if need_v else 0)
            avail_h = height - (bar_h if need_h else 0)
            need_v = req_h > height - (bar_h if need_h else 0)
            need_h = req_w > width - (bar_w if need_v else 0)
        # 縦バーの表示には状態で余裕を持たせる。バーの有無で中身の幅・
        # パッドの高さが変わるため、境界で往復しないようにする。余裕は
        # バー幅×パッドの縦横比（約0.41）＋4px。DPIが上がっても足りる。
        hysteresis = max(8, round(bar_w * 0.41) + 4)
        if self._vbar_shown:
            need_v = req_h > height - (bar_h if need_h else 0) - hysteresis
        else:
            need_v = req_h > height - (bar_h if need_h else 0)
        self._vbar_shown = need_v
        avail_w = width - (bar_w if need_v else 0)
        avail_h = height - (bar_h if need_h else 0)

        self._set_bar(self.vbar, need_v, row=0, column=1, sticky="ns")
        self._set_bar(self.hbar, need_h, row=1, column=0, sticky="ew")

        # 大きい窓では中身を窓いっぱいへ、小さい窓では要求のままにする。
        item_w, item_h = max(req_w, avail_w), max(req_h, avail_h)
        self.canvas.itemconfigure(self._window, width=item_w, height=item_h)
        self.canvas.configure(scrollregion=(0, 0, item_w, item_h))
        if not need_v:
            self.canvas.yview_moveto(0.0)
        if not need_h:
            self.canvas.xview_moveto(0.0)

    def _on_mousewheel(self, event: Any) -> str | None:
        """ホイールで中身を縦スクロールする（この欄の上だけ）。"""
        try:
            if not self.winfo_exists():
                return None
            widget: Any = event.widget
            inside = False
            while widget is not None:
                if widget is self.inner or widget is self or widget is self.canvas:
                    inside = True
                    break
                try:
                    if widget.winfo_class() in (
                        "Text",
                        "Listbox",
                        "TListbox",
                        "Treeview",
                    ):
                        return None
                except Exception:
                    pass
                widget = getattr(widget, "master", None)
            if not inside:
                return None
            if not self.vbar.winfo_ismapped():
                return None
            delta = getattr(event, "delta", 0)
            if not delta:
                return None
            steps = max(1, abs(int(delta)) // 120)
            self.canvas.yview_scroll(-steps if delta > 0 else steps, "units")
        except Exception:
            return None
        return "break"

    @staticmethod
    def _set_bar(bar: Any, needed: bool, *, row: int, column: int, sticky: str) -> None:
        if needed:
            bar.grid(row=row, column=column, sticky=sticky)
        else:
            bar.grid_remove()
