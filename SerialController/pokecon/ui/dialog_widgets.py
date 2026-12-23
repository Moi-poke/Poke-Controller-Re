#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dialog_widgets.py - PokeConDialogue および mode1 テーブル駆動ウィジェットビルダー群。

command_dialog.py からウィジェット組み立て責務（_ChoiceGrid / _IntLimitValue /
PokeConDialogue と種別ごとのビルダー関数テーブル）を分離したもの。
"""

from __future__ import annotations

import base64
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any, cast

from loguru import logger
from pokecon.domain import dialog_gallery


class _ChoiceValue:
    """choice widget の値。`ok_command` は `.get()` だけを使う。"""

    def __init__(self, grid: _ChoiceGrid) -> None:
        self._grid = grid

    def get(self) -> str | list[str]:
        return self._grid.value()

    def valid(self) -> bool:
        return self._grid.valid()


class _ChoiceGrid:
    """アイコン付きのチェック式グリッド（GUI スレッド専用）。

    項目は `(値, 表示名, アイコンの実パス)`。アイコンが無い/読めない
    ときは文字だけ出す。選択状態はフィルタとは別に持ち、検索中も
    消えない。複数選択で0件のときは `valid()` が False になり、OK を
    無効にする。
    """

    def __init__(
        self,
        parent: Any,
        items: list[Any],
        default: Any = None,
        *,
        multi: bool = False,
        thumb: int = 40,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.frame = ttk.Frame(parent)
        self._multi = bool(multi)
        self._thumb = max(16, min(96, int(thumb)))
        self._on_change = on_change or (lambda: None)
        self._items: list[tuple[str, str, str]] = []
        for entry in items:
            if isinstance(entry, (list, tuple)) and entry:
                value = str(entry[0])
                label = str(entry[1]) if len(entry) > 1 else value
                icon = str(entry[2]) if len(entry) > 2 else ""
                self._items.append((value, label, icon))
            elif isinstance(entry, str):
                self._items.append((entry, entry, ""))
        self._values = [value for value, _, _ in self._items]
        self._selected: set[str] = set()
        self._images: list[Any] = []
        self._tiles: dict[str, tk.Frame] = {}
        self._marks: dict[str, tk.Label] = {}
        self._query = tk.StringVar(value="")
        self._count = ttk.Label(self.frame, text="")
        self._canvas: tk.Canvas | None
        self._body: ttk.Frame
        self._search: ttk.Entry | None = None

        self._build_toolbar()
        self._build_canvas()
        self._build_tiles()
        self._apply_initial(default)
        self._apply_filter()
        self._refresh()

    # -- 組み立て ---------------------------------------------------------
    def _build_toolbar(self) -> None:
        bar = ttk.Frame(self.frame)
        bar.pack(fill="x", padx=2, pady=(2, 4))
        if self._multi:
            ttk.Button(bar, text="全選択", command=self._select_all).pack(side="left")
            ttk.Button(bar, text="全解除", command=self._clear_all).pack(
                side="left", padx=(4, 8)
            )
        self._count.pack(side="right")
        if len(self._items) > 12:
            self._search = ttk.Entry(bar, textvariable=self._query)
            self._search.pack(side="left", fill="x", expand=True, padx=(4, 6))
            self._query.trace_add("write", lambda *_: self._apply_filter())

    def _build_canvas(self) -> None:
        rows = max(1, (len(self._items) + 3) // 4)
        if rows <= 3:
            # 少ないときはスクロールバーを出さない（見た目のノイズを減らす）。
            self._canvas = None
            self._body = ttk.Frame(self.frame)
            self._body.pack(fill="both", expand=True)
            for column in range(4):
                self._body.grid_columnconfigure(column, weight=1)
            return
        height = min(320, max(140, rows * (self._thumb + 50)))
        wrap = ttk.Frame(self.frame)
        wrap.pack(fill="both", expand=True)
        canvas = tk.Canvas(
            wrap,
            height=height,
            highlightthickness=0,
            borderwidth=0,
        )
        self._canvas = canvas
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._body = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=self._body, anchor="nw")
        self._body.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(window, width=e.width),
        )
        for column in range(4):
            self._body.grid_columnconfigure(column, weight=1)

    def _build_tiles(self) -> None:
        for index, (value, label, icon) in enumerate(self._items):
            tile = tk.Frame(
                self._body,
                bd=0,
                highlightthickness=2,
                highlightbackground="#c8c8c8",
                padx=4,
                pady=4,
                cursor="hand2",
            )
            tile.grid(
                row=index // 4,
                column=index % 4,
                padx=4,
                pady=4,
                sticky="nsew",
            )
            widgets: list[Any] = [tile]
            png = dialog_gallery.thumbnail_png(icon, size=self._thumb) if icon else None
            if png is not None:
                image = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
                self._images.append(image)
                image_label = tk.Label(tile, image=image, bd=0)
                image_label.pack()
                widgets.append(image_label)
            else:
                placeholder = tk.Label(tile, text="（画像なし）", bd=0)
                placeholder.pack()
                widgets.append(placeholder)
            name_label = tk.Label(
                tile,
                text=label,
                wraplength=88,
                justify="center",
                bd=0,
            )
            name_label.pack(fill="x")
            widgets.append(name_label)
            mark = tk.Label(tile, text="", bd=0)
            mark.pack()
            widgets.append(mark)
            for widget in widgets:
                widget.bind(
                    "<Button-1>",
                    lambda _event, v=value: self._toggle(v),
                )
            self._tiles[value] = tile
            self._marks[value] = mark

    # -- 状態 -------------------------------------------------------------
    def _apply_initial(self, default: Any) -> None:
        if self._multi:
            if isinstance(default, str):
                chosen = (
                    []
                    if not default.strip()
                    else [part.strip() for part in default.split(",") if part.strip()]
                )
            elif isinstance(default, (list, tuple)):
                chosen = [str(value) for value in default]
            else:
                chosen = []
            if "*" in chosen:
                chosen = list(self._values)
            self._selected = {v for v in chosen if v in self._values}
        else:
            single = default
            if isinstance(single, (list, tuple)) and single:
                single = single[0]
            text = str(single) if single is not None else ""
            if text not in self._values and self._values:
                text = self._values[0]
            self._selected = {text} if text else set()

    def _toggle(self, value: str) -> None:
        if self._multi:
            if value in self._selected:
                self._selected.remove(value)
            else:
                self._selected.add(value)
        else:
            self._selected = {value}
        self._refresh()

    def _select_all(self) -> None:
        self._selected = set(self._values)
        self._refresh()

    def _clear_all(self) -> None:
        self._selected.clear()
        self._refresh()

    def _refresh(self) -> None:
        for value, tile in self._tiles.items():
            chosen = value in self._selected
            tile.configure(highlightbackground="#2a6fdb" if chosen else "#c8c8c8")
            mark = self._marks[value]
            mark.configure(
                text=("●" if chosen and not self._multi else "✓" if chosen else ""),
                fg="#2a6fdb" if chosen else "#808080",
            )
        if self._multi:
            self._count.configure(text=f"{len(self._selected)} / {len(self._items)} 件")
        else:
            self._count.configure(text="")
        self._on_change()

    def _apply_filter(self) -> None:
        query = self._query.get().strip().casefold()
        visible = 0
        for value, label, _icon in self._items:
            hit = not query or query in value.casefold() or query in label.casefold()
            tile = self._tiles[value]
            if hit:
                tile.grid()
                visible += 1
            else:
                tile.grid_remove()
        if self._canvas is None:
            return
        try:
            self._canvas.update_idletasks()
            self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        except tk.TclError:
            pass

    def value(self) -> str | list[str]:
        if self._multi:
            return [value for value in self._values if value in self._selected]
        for value in self._values:
            if value in self._selected:
                return value
        return ""

    def valid(self) -> bool:
        if self._multi:
            return bool(self._selected)
        return bool(self.value())


class _IntLimitValue:
    """`int_limit` widget の値。チェック時は None（上限なし）。"""

    def __init__(
        self,
        check: tk.BooleanVar,
        entry: tk.StringVar,
        minimum: int,
        maximum: int,
        allow_unlimited: bool,
    ) -> None:
        self._check = check
        self._entry = entry
        self._minimum = minimum
        self._maximum = maximum
        self._allow_unlimited = allow_unlimited

    def get(self) -> str | None:
        if self._allow_unlimited and bool(self._check.get()):
            return None
        return self._entry.get()

    def valid(self) -> bool:
        if self._allow_unlimited and bool(self._check.get()):
            return True
        text = str(self._entry.get()).strip()
        if not text:
            return False
        try:
            number = int(text)
        except ValueError:
            return False
        return self._minimum <= number <= self._maximum


class PokeConDialogue:
    def __init__(
        self,
        parent: Any,
        title: str,
        message: int | str | list,
        mode: int = 0,
        desc: str | None = None,
    ) -> None:
        """
        pokecon用ダイアログ生成関数(注意:mode=0と1でmessageの取り扱いが大きく異なる。)
        mode | int: 0のときEntryのみ、1のとき9種類のwidgetに対応
        title | str: タイトル
        message | mode=0の場合 : int/str/list: Entryのラベル、mode=1の場合 : list[widget, widget, ...]: widgetごとの設定をリスト化したもの
        widget | list : widgetごとの設定(ウィジェットの種類によってリストの中身は異なる。以下を参照。)
        checkbox/entry/colorentryの場合 : [type, subtitle, init]
        combobox/radiobutton/spinboxの場合 : [type, subtitle, selectlist, init] (例) ["Combo", "Combo(例)", ["hello", "world"], "hello"]、["RADIO", "Radio(例)", ["dog", "cat"],"dog"]、["Spin", "Spin(例)", list(map(str, range(10))), "3"]
        scaleの場合 : [type, subtitle, min, max, init, digit] (例) ["Scale", "scale(例)", 0, 100, 50.1, 2]
        choiceの場合 : [type, subtitle, items, default, options]（items は (値, 表示名, アイコンの実パス)、options は {"multi": bool, "thumb": int}）
        int_limitの場合 : [type, subtitle, init, options]（options は {"min": int, "max": int, "allow_unlimited": bool, "unlimited": bool}）
        type | str: widgetの種類(check/combo/entry/colorentry/radio/spin/scale/choice/int_limitのいずれか。大文字小文字は問わない)
        subtitle | str : widgetのタイトル
        init | checkboxの場合bool,scaleの場合int/float,その他str : 初期値
        selectlist | list : 項目のリスト
        min/max | int/float : scaleの最小値と最大値
        digit | int : 有効桁数
        return : なし
        """
        self._ls: list[Any] | None = None
        self.isOK: bool | None = None

        self.message_dialogue = parent
        self.message_dialogue.title(title)
        self.message_dialogue.attributes("-topmost", True)
        self.message_dialogue.protocol("WM_DELETE_WINDOW", self.close_window)

        self.main_frame = tk.Frame(self.message_dialogue)
        self.inputs = ttk.Frame(self.main_frame)

        self.title_label = ttk.Label(self.main_frame, text=title, anchor="center")
        self.title_label.grid(
            column=0, columnspan=2, ipadx="10", ipady="10", row=0, sticky="nsew"
        )
        desc_text = "" if desc is None else str(desc)
        self.desc_label: ttk.Label | None = None
        if desc_text:
            self.desc_label = ttk.Label(
                self.main_frame,
                text=desc_text,
                anchor="center",
                justify="left",
                wraplength=420,
            )
            self.desc_label.grid(
                column=0, columnspan=2, padx="10", pady=(0, 6), row=1, sticky="nsew"
            )
            inputs_row = 2
            result_row = 3
        else:
            inputs_row = 1
            result_row = 2

        self.dialogue_ls: dict[Any, Any] = {}
        # winfo_width()/height() は最初の描画前だと 1 を返すため、
        # update_idletasks() でジオメトリを確定させてから読む。
        self.message_dialogue.update_idletasks()
        master = self.message_dialogue.master
        x = master.winfo_x()
        w = master.winfo_width()
        y = master.winfo_y()
        h = master.winfo_height()
        w_ = self.message_dialogue.winfo_width()
        h_ = self.message_dialogue.winfo_height()
        self.message_dialogue.geometry(
            f"+{int(x + w / 2 - w_ / 2)}+{int(y + h / 2 - h_ / 2)}"
        )

        if mode == 0:
            self.mode0(message)
        else:
            # mode=1 の約束は「設定のリスト」。それ以外は呼び出し側の誤りで
            #   あり、従来は mode1 内の len() で TypeError になっていた。
            #   ここでは型だけ整え、実行時の挙動は変えない。
            self.mode1(cast("list", message))

        self.inputs.grid(
            column=0,
            columnspan=2,
            ipadx="10",
            ipady="10",
            row=inputs_row,
            sticky="nsew",
        )
        self.inputs.grid_anchor("center")
        self.result = ttk.Frame(self.main_frame)
        self.OK = ttk.Button(self.result, command=self.ok_command)
        self.OK.configure(text="OK")
        self.OK.grid(column=0, row=1)
        self.Cancel = ttk.Button(self.result, command=self.cancel_command)
        self.Cancel.configure(text="Cancel")
        self.Cancel.grid(column=1, row=1, sticky="ew")
        self.result.grid(column=0, columnspan=2, pady=5, row=result_row, sticky="ew")
        self.result.grid_anchor("center")
        self._refresh_ok()
        self.main_frame.pack()
        self.message_dialogue.master.wait_window(self.message_dialogue)

    def _refresh_ok(self) -> None:
        """choice widget が0件のとき OK を押せないようにする。"""
        button = getattr(self, "OK", None)
        if button is None:
            return
        valid = True
        for value in self.dialogue_ls.values():
            check = getattr(value, "valid", None)
            if callable(check):
                try:
                    if not check():
                        valid = False
                        break
                except Exception:
                    valid = False
                    break
        button.configure(state="normal" if valid else "disabled")

    def mode0(self, message: list | str | int) -> None:
        if type(message) is not list:
            message = [message]
        n = len(message)

        for i in range(n):
            key = message[i]
            if key in self.dialogue_ls:
                # キーがラベル文字列そのものなので、同じラベルを2つ渡すと
                # 後勝ちで上書きされ widget 数と戻り値の数が食い違っていた。
                raise ValueError(f"Duplicated label in dialogue message: {key!r}")
            self.dialogue_ls[key] = tk.StringVar()
            label = ttk.Label(self.inputs, text=key)
            entry = ttk.Entry(self.inputs, textvariable=self.dialogue_ls[key])
            label.grid(column=0, row=i, sticky="nsew", padx=3, pady=3)
            entry.grid(column=1, row=i, sticky="nsew", padx=3, pady=3)

    #: mode=1 で受け付ける widget 種別と、必要な要素数（先頭の種別名を含む）。
    _WIDGET_SPECS = {
        "check": 3,
        "entry": 3,
        "colorentry": 3,
        "combo": 4,
        "radio": 4,
        "spin": 4,
        "scale": 6,
        "choice": 3,
        "int_limit": 3,
        "next": 1,
    }

    @classmethod
    def _checkWidgetSpecs(cls, dialogue_list: list) -> None:
        """widget の設定リストを検証する。誤りは作る前に断る。

        未知の種別は従来どちらにも当たらず、その欄だけ黙って消えていた。
        設定の数と戻り値の数が食い違い、利用者は「入力したのに空」と
        なる。要素不足も同じ結果になるため、ここで名前を挙げて止める。
        """
        for index, spec in enumerate(dialogue_list):
            if not isinstance(spec, (list, tuple)) or not spec:
                raise ValueError(f"{index + 1}番目の widget 設定が空です: {spec!r}")
            kind = str(spec[0]).casefold()
            need = cls._WIDGET_SPECS.get(kind)
            if need is None:
                allowed = " / ".join(sorted(cls._WIDGET_SPECS))
                raise ValueError(
                    f"未知の widget 種別です: {spec[0]!r}（使えるのは {allowed}）"
                )
            if len(spec) < need:
                raise ValueError(f"{kind} には {need} 要素が必要です: {spec!r}")

    # -- mode1 種別ごとのビルダー（テーブル駆動） ------------------------------

    def _build_int_limit(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        init = str(spec[2]) if len(spec) > 2 else ""
        options = spec[3] if len(spec) > 3 and isinstance(spec[3], dict) else {}
        minimum = int(options.get("min", 0))
        maximum = int(options.get("max", 999999))
        allow_unlimited = bool(options.get("allow_unlimited", False))
        unlimited = bool(options.get("unlimited", False)) and allow_unlimited
        limit_row = ttk.Frame(parent)
        limit_row.pack(fill="x", padx=3, pady=3)
        check_var = tk.BooleanVar(value=unlimited)
        entry_var = tk.StringVar(value=init)
        spin = ttk.Spinbox(
            limit_row,
            from_=minimum,
            to=maximum,
            textvariable=entry_var,
            width=12,
        )

        def refresh_int(
            *_args: object,
            spin: Any = spin,
            check_var: tk.BooleanVar = check_var,
            allow: bool = allow_unlimited,
        ) -> None:
            spin.configure(state="disabled" if allow and check_var.get() else "normal")
            self._refresh_ok()

        if allow_unlimited:
            ttk.Checkbutton(
                limit_row,
                text="上限なし",
                variable=check_var,
                command=refresh_int,
            ).grid(column=0, row=0, sticky="w", padx=(0, 8))
        spin.grid(column=1, row=0, sticky="w")
        entry_var.trace_add("write", refresh_int)
        refresh_int()
        return _IntLimitValue(check_var, entry_var, minimum, maximum, allow_unlimited)

    def _build_choice(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        items = spec[2] if len(spec) > 2 else []
        default = spec[3] if len(spec) > 3 else None
        options = spec[4] if len(spec) > 4 and isinstance(spec[4], dict) else {}
        grid = _ChoiceGrid(
            parent,
            list(items),
            default,
            multi=bool(options.get("multi", False)),
            thumb=int(options.get("thumb", 40)),
            on_change=self._refresh_ok,
        )
        grid.frame.pack(fill="both", expand=True)
        return _ChoiceValue(grid)

    def _build_check(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        var = tk.BooleanVar(value=spec[2])
        ttk.Checkbutton(parent, variable=var).grid(
            column=0, row=0, sticky="nsew", padx=3, pady=3
        )
        return var

    def _build_combo(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        var = tk.StringVar(value=spec[3])
        ttk.Combobox(parent, values=spec[2], textvariable=var).grid(
            column=0, row=0, sticky="nsew", padx=3, pady=3
        )
        return var

    def _build_entry(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        var = tk.StringVar(value=spec[2])
        ttk.Entry(parent, textvariable=var).grid(
            column=0, row=0, sticky="nsew", padx=3, pady=3
        )
        return var

    def _build_colorentry(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        variable = tk.StringVar(value=spec[2])
        row = tk.Frame(parent)
        sample = tk.Label(row, width=4, relief="sunken", borderwidth=1)
        widget = ttk.Entry(row, textvariable=variable)

        def update_color(
            *_args: object,
            value: tk.StringVar = variable,
            swatch: tk.Label = sample,
        ) -> None:
            text = value.get().strip().lower()
            if text.startswith("#"):
                text = text[1:]
            elif text.startswith("0x"):
                text = text[2:]
            valid = len(text) == 6 and all(ch in "0123456789abcdef" for ch in text)
            swatch.configure(background=f"#{text}" if valid else "#d9d9d9")

        variable.trace_add("write", update_color)
        update_color()
        sample.grid(column=0, row=0, sticky="nsew", padx=(3, 6), pady=3)
        widget.grid(column=1, row=0, sticky="nsew", padx=(0, 3), pady=3)
        row.grid(column=0, row=0, sticky="nsew")
        row.grid_columnconfigure(1, weight=1)
        return variable

    def _build_radio(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        var = tk.StringVar(value=spec[3])
        for j, text0 in enumerate(spec[2]):
            ttk.Radiobutton(parent, text=text0, variable=var, value=text0).grid(
                column=j, row=0, sticky="nsew", padx=3, pady=3
            )
        return var

    def _build_scale(
        self, parent: ttk.LabelFrame, spec: list[Any], ctx: dict[str, Any]
    ) -> Any:
        if len(spec) < 6:
            raise ValueError(
                f"'scale' requires 6 elements "
                f"[type, key, from, to, value, digit], "
                f"but got {len(spec)}: {spec}"
            )
        idx = ctx["index"]
        digits = spec[5]
        ctx["scale_indices"].append(idx)
        ctx["scale_digits"].append(digits)
        var: tk.Variable
        if digits != 0:
            var = tk.DoubleVar(value=spec[4])
            lbl_text = "%s" % round(float(var.get()), digits)
        else:
            var = tk.IntVar(value=spec[4])
            lbl_text = "%s" % var.get()
        lbl = tk.Label(parent, width=10, text=lbl_text)
        ctx["scale_labels"].append(lbl)
        scale = ttk.Scale(
            parent,
            from_=spec[2],
            to=spec[3],
            variable=var,
            command=ctx["on_scale_change"],
        )
        lbl.grid(column=0, row=0, sticky="nsew", padx=3, pady=3)
        scale.grid(column=1, row=0, sticky="nsew", padx=3, pady=3)
        return var

    def _build_spin(
        self, parent: ttk.LabelFrame, spec: list[Any], _ctx: dict[str, Any]
    ) -> Any:
        var = tk.StringVar(value=spec[3])
        ttk.Spinbox(parent, values=spec[2], textvariable=var).grid(
            column=0, row=0, sticky="nsew", padx=3, pady=3
        )
        return var

    _MODE1_BUILDERS: dict[
        str, Callable[[PokeConDialogue, ttk.LabelFrame, list[Any], dict[str, Any]], Any]
    ] = {
        "int_limit": _build_int_limit,
        "choice": _build_choice,
        "check": _build_check,
        "combo": _build_combo,
        "entry": _build_entry,
        "colorentry": _build_colorentry,
        "radio": _build_radio,
        "scale": _build_scale,
        "spin": _build_spin,
    }

    def mode1(self, dialogue_list: list) -> None:
        self._checkWidgetSpecs(dialogue_list)
        scale_labels: list[Any] = []
        scale_indices: list[int] = []
        scale_digits: list[int] = []

        def change_scale_value(_event: object = None) -> None:
            for i, (index, fmt) in enumerate(zip(scale_indices, scale_digits)):
                key = dialogue_list[index][1]
                if fmt != 0:
                    val = round(self.dialogue_ls[key].get(), fmt)
                    scale_labels[i]["text"] = "%s" % val
                    self.dialogue_ls[key].set(val)
                else:
                    scale_labels[i]["text"] = "%s" % self.dialogue_ls[key].get()

        ctx: dict[str, Any] = {
            "scale_labels": scale_labels,
            "scale_indices": scale_indices,
            "scale_digits": scale_digits,
            "on_scale_change": change_scale_value,
        }
        col = 0
        row = 0
        for i, spec in enumerate(dialogue_list):
            kind = str(spec[0]).casefold()
            if kind == "next":
                # ext 互換の複数列レイアウト切替。戻り値（dialogue_ls）には含めない。
                col += 1
                row = 0
                continue
            lf = ttk.LabelFrame(self.inputs, text=spec[1])
            builder = self._MODE1_BUILDERS.get(kind)
            if builder is not None:
                ctx["index"] = i
                self.dialogue_ls[spec[1]] = builder(self, lf, spec, ctx)
            lf.grid(column=col, row=row, sticky="nsew", padx=3, pady=3)
            if kind == "scale":
                lf.grid_columnconfigure(0, weight=1)
                lf.grid_columnconfigure(1, weight=3)
            else:
                lf.grid_columnconfigure(0, weight=1)
            row += 1

    def ret_value(self, need: type) -> list | dict | None:
        """入力結果を返す。Cancel / ウィンドウを閉じた場合は None。

        以前は Cancel 時に False を返していたため、呼び出し側が dict を前提に
        .get() すると AttributeError になっていた。None を返すことで
        `if result is None:` の素直な分岐で扱えるようにした。
        """
        if not self.isOK:
            return None

        if need is dict:
            return {k: v.get() for k, v in self.dialogue_ls.items()}
        if need is list:
            return self._ls

        # self._logger は存在しない（__init__ で作っていない）。ここが
        # AttributeError になると、本来は警告を出して続行する経路が
        # build() の except で拾われ、RuntimeError: dialogue failed へ
        # 化けていた。引数の指定ミスがコマンド全体の異常終了になる。
        logger.warning(f"Wrong arg: {need}. Returns list instead.")
        return self._ls

    def close_window(self) -> None:
        self.message_dialogue.destroy()
        self.isOK = False

    def ok_command(self) -> None:
        for value in self.dialogue_ls.values():
            check = getattr(value, "valid", None)
            if callable(check) and not check():
                return
        self._ls = [v.get() for k, v in self.dialogue_ls.items()]
        self.message_dialogue.destroy()
        self.isOK = True

    def cancel_command(self) -> None:
        self.message_dialogue.destroy()
        self.isOK = False
