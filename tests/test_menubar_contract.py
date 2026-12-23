"""Contracts for the main menu bar, walked through a real Tk menu tree.

メニューは「見出し → 項目 → 呼ばれる処理」の 3 点が揃って初めて使える。
源の文字列検査では、項目が別の見出しへ紛れ込んだり、ショートカットと違う
入口を呼んだりしても気付けないので、実際に組み立てた tk.Menu を歩いて確かめる。
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Iterator
from typing import Any

import pytest
from pokecon.ui.Menubar import PokeController_Menubar

_TOP = ["ファイル(F)", "コマンド(C)", "表示(V)", "接続(N)", "ツール(T)", "ヘルプ(H)"]


class _App:
    """Menubar が触る app の口だけを持つ偽物。呼ばれた名前を記録する。"""

    def __init__(self, root: tk.Toplevel) -> None:
        self.root = root
        self.calls: list[str] = []
        self.layout_mode = tk.StringVar(master=root, value="standard")
        self.profile_color = tk.StringVar(master=root, value="")
        self.profile = ""
        self.app_version = "9.9.9"
        self.arrangement = tk.StringVar(master=root, value="log_right")
        self.show_tabs_pane = tk.BooleanVar(master=root, value=True)
        self.show_log_pane = tk.BooleanVar(master=root, value=True)
        self._compact_active = False
        self.args: list[tuple[str, tuple[Any, ...]]] = []

    def __getattr__(self, name: str) -> Any:
        # 入口の名前だけ記録する偽メソッド。存在しない属性で落とさない。
        if name.startswith("_"):
            raise AttributeError(name)

        def record(*args: Any, **_kwargs: Any) -> None:
            self.calls.append(name)
            self.args.append((name, args))

        return record


@pytest.fixture
def bar(tk_root: tk.Tk) -> Iterator[tuple[PokeController_Menubar, _App]]:
    window = tk.Toplevel(tk_root)
    app = _App(window)
    menubar = PokeController_Menubar(app)
    try:
        yield menubar, app
    finally:
        window.destroy()


def _entries(menu: tk.Menu) -> list[tuple[str, str]]:
    """(種類, ラベル) の並び。区切り線はラベル無しで残す。"""
    last = menu.index("end")
    if last is None:
        return []
    out = []
    for i in range(int(last) + 1):
        kind = str(menu.type(i))
        # 区切り線と切り取り線（tearoff）はラベルを持たない。
        no_label = kind in ("separator", "tearoff")
        label = "" if no_label else str(menu.entrycget(i, "label"))
        out.append((kind, label))
    return out


def _submenu(bar: tk.Menu, label: str) -> tk.Menu:
    for kind, text in _entries(bar):
        if kind == "cascade" and text == label:
            return bar.nametowidget(bar.entrycget(label, "menu"))
    raise AssertionError(f"見出し {label} が無い: {_entries(bar)}")


def _index(menu: tk.Menu, label: str) -> int:
    for i, (_kind, text) in enumerate(_entries(menu)):
        if text == label:
            return i
    raise AssertionError(f"項目 {label} が無い: {_entries(menu)}")


def test_the_menu_bar_uses_the_standard_desktop_headings_in_order(
    bar: tuple[PokeController_Menubar, _App],
) -> None:
    # Then: 「メニュー」1 つに全部を入れず、一般的な見出しを並べる。
    #       (F) などは Alt キーでの操作用（OBS など国内向け訳と同じ表記）。
    menubar, _app = bar
    assert [t for k, t in _entries(menubar) if k == "cascade"] == _TOP


@pytest.mark.parametrize(
    ("heading", "label", "accelerator"),
    [
        ("コマンド(C)", "開始", "F6"),
        ("コマンド(C)", "停止", "Esc"),
        ("コマンド(C)", "一時停止 / 再開", "F7"),
        ("コマンド(C)", "再読み込み", "F5"),
        ("コマンド(C)", "コマンドを選択...", "Ctrl+K"),
    ],
)
def test_shortcut_items_show_their_key(
    bar: tuple[PokeController_Menubar, _App],
    heading: str,
    label: str,
    accelerator: str,
) -> None:
    # Then: ショートカットはメニューの右に出す（覚えなくても見つかる）。
    menubar, _app = bar
    menu = _submenu(menubar, heading)
    assert menu.entrycget(_index(menu, label), "accelerator") == accelerator


def test_the_aspect_lock_is_one_check_item_that_shows_its_state(
    bar: tuple[PokeController_Menubar, _App],
) -> None:
    # Then: 「固定」「解除」の 2 項目では今どちらか分からない。チェック 1 つにする。
    menubar, _app = bar
    view = _submenu(menubar, "表示(V)")
    labels = [t for _k, t in _entries(view)]
    assert "固定を解除" not in labels
    assert view.type(_index(view, "16:9 に固定")) == "checkbutton"


def test_settings_and_help_items_live_under_tools_and_help(
    bar: tuple[PokeController_Menubar, _App],
) -> None:
    # Then: 設定系はツール、案内系はヘルプ。コマンドの下に混ぜない。
    menubar, _app = bar
    tools = [t for _k, t in _entries(_submenu(menubar, "ツール(T)"))]
    help_ = [t for _k, t in _entries(_submenu(menubar, "ヘルプ(H)"))]
    commands = [t for _k, t in _entries(_submenu(menubar, "コマンド(C)"))]
    for label in ("キーコンフィグ...", "入力ログの書式...", "Discord通知の設定..."):
        assert label in tools
        assert label not in commands
    for label in (
        "ショートカット一覧",
        "ドキュメント",
        "エラー報告をコピー...",
        "バージョン情報",
    ):
        assert label in help_
    # 中身と名前が食い違っていた項目は無くす（表示設定で戻せる）。
    every = [t for k, t in _entries(menubar) if k == "cascade"]
    for heading in every:
        assert "画面サイズのリセット" not in [
            t for _k, t in _entries(_submenu(menubar, heading))
        ]


def test_the_view_menu_keeps_display_and_window_size_items_only(
    bar: tuple[PokeController_Menubar, _App],
) -> None:
    # Given: the view menu.
    menubar, _app = bar
    view = _submenu(menubar, "表示(V)")
    labels = [t for _k, t in _entries(view)]

    # Then: 新シェルで機能しない旧レイアウト系項目は出さない。
    for removed in (
        "標準",
        "コンパクト（複数台向け）",
        "プレビューのみ",
        "タブを右（全高）",
        "ログを右",
        "ログを下",
        "設定タブ",
        "ログ",
        "常時表示する項目",
        "仕切りを既定の位置に戻す",
    ):
        assert removed not in labels

    # And: 表示設定とウィンドウサイズ／16:9 固定は残す。
    for kept in (
        "表示設定...",
        "ウィンドウ 1280x720",
        "ウィンドウ 1920x1080",
        "16:9 に固定",
    ):
        assert kept in labels


def test_open_key_config_reuses_existing_window_instead_of_duplicating(
    bar: tuple[PokeController_Menubar, _App],
) -> None:
    """キーコンフィグを続けて開いたとき、重複生成せず既存の窓を再利用すること。"""
    menubar, _app = bar
    try:
        menubar.OpenKeyConfig()
        first = menubar.key_config
        assert first is not None
        menubar.OpenKeyConfig()
        assert menubar.key_config is first
    finally:
        menubar.closingKeyConfig()


def test_window_size_and_aspect_lock_are_guarded_in_compact_mode(
    bar: tuple[PokeController_Menubar, _App],
) -> None:
    # Given: コンパクト表示中のアプリ
    menubar, app = bar
    app._compact_active = True
    before_geo = app.root.geometry()

    # When: サイズ変更と 16:9 固定を試す
    menubar.applyWindowSize(1920, 1080)
    menubar.aspect_locked.set(True)
    menubar.lockAspect(True)

    # Then: コンパクト寸法を保ち、16:9 固定チェックも戻される
    assert app.root.geometry() == before_geo
    assert menubar.aspect_locked.get() is False


def test_shortcuts_include_compact_mode_toggle() -> None:
    from pokecon.ui.Menubar import SHORTCUTS

    assert ("Ctrl+Shift+M", "コンパクト表示を切り替え") in SHORTCUTS
