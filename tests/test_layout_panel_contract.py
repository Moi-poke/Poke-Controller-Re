"""Contracts for ``ui/layout_panel.py`` against a real Tk tree shaped like Window.

The mixin decides which parts of the window are shown; the geometry managers
decide where the space goes. Those two halves only meet inside a live Tk tree,
so a test of ``layout_plan`` alone cannot see a hidden row that still claims
extra height, or a re-packed widget that silently moves to the end of its bar.
Both defects were found on the desktop (2026-10-03 layout probe) and are pinned
here with a real ``tk.Tk`` root.

The host builds the same grid that ``Window._build_ui`` and the panels build
(rows, spans, weights), and borrows the real ``CameraPanel`` preview
layout method, so the stretch weights under test are the shipped ones.
"""

from __future__ import annotations

import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Iterator
from typing import Any

import pytest
from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.ui.camera_panel import CameraPanel
from pokecon.ui.layout_panel import LayoutPanel
from pokecon.ui.pane_layout import PaneArranger
from pokecon.ui.scroll_host import ScrollHost

_PROFILE = "switch1"
_COLOR = "#1E88E5"


class _PreviewDouble(tk.Frame):
    """CaptureArea の代わり。要求サイズとバッジだけを受け取る。"""

    def __init__(self, master: Any) -> None:
        super().__init__(master, background="black")
        self.badge_text = ""

    def setShowsize(self, height: int, width: int) -> None:
        self.config(width=width, height=height)

    def setBadge(self, text: str, background: int) -> None:
        self.badge_text = text

    def clearBadge(self) -> None:
        self.badge_text = ""


class _Serial:
    opened = True

    def connection_snapshot(self) -> ConnectionSnapshot:
        return ConnectionSnapshot(
            phase="ready" if self.opened else "disconnected",
            opened=self.opened,
            port_name="COM9",
            transport_name="switch-bcon",
        )


class _Runner:
    stop_waited = 0


class _Host:
    """Window と同じ欄・仕切りで部品を並べた最小の宿主。"""

    _current_preview_layout = CameraPanel._current_preview_layout
    _apply_preview_layout = CameraPanel._apply_preview_layout

    def __init__(self, root: tk.Toplevel) -> None:
        self.root = root
        self.profile = _PROFILE
        self.serial = _Serial()
        self.runner = _Runner()
        self._running_command = ""
        self._paused = False
        self.layout_mode = tk.StringVar(master=root, value="standard")
        self._layout_mode_getter = self.layout_mode.get
        self.profile_color = tk.StringVar(master=root, value="")
        self.show_mode = tk.StringVar(master=root, value="fit")
        self.show_size = tk.StringVar(master=root, value="640x360")
        self.com_port_name = tk.StringVar(master=root, value="COM9")
        self.transport_name = tk.StringVar(master=root, value="switch-bcon")

        self.arrangement = tk.StringVar(master=root, value="log_right")
        self.show_tabs_pane = tk.BooleanVar(master=root, value=True)
        self.show_log_pane = tk.BooleanVar(master=root, value=True)

        self.frame_1 = ttk.Frame(root)
        self.camera_lf = ttk.Labelframe(self.frame_1, text="Camera")
        ttk.Label(self.camera_lf, text="Camera ID").grid(padx="5", sticky="ew")
        self.preview = _PreviewDouble(self.camera_lf)
        self.preview.grid(column=0, columnspan=7, row=2, padx="5", pady="5")
        self.tabs_scroll = ScrollHost(self.frame_1)
        self.setting_nb = ttk.Frame(self.tabs_scroll.inner, height=300, width=400)
        self.setting_nb.grid(row=0, column=0, sticky="nsew")
        self.tabs_scroll.inner.rowconfigure(0, weight=1)
        self.tabs_scroll.inner.columnconfigure(0, weight=1)
        self.log_area = ttk.Frame(self.frame_1)
        self.log_nb = ttk.Frame(self.log_area, width=300, height=200)
        self.log_nb.grid(column=0, row=0, sticky="nsew")
        self.log_bar = ttk.Frame(self.log_area, height=20)
        self.log_bar.grid(column=0, row=1, sticky="ew")
        self._pane_arranger = PaneArranger(
            self.frame_1,
            {"preview": self.camera_lf, "tabs": self.tabs_scroll, "log": self.log_area},
        )
        self.startButton = ttk.Button(self.frame_1, text="Start")
        self.pauseButton = ttk.Button(self.frame_1, text="Pause")

        self.layout_panel = LayoutPanel(
            root_provider=lambda: self.root,
            frame_provider=lambda: self.frame_1,
            camera_lf_provider=lambda: self.camera_lf,
            preview_area_provider=lambda: self.camera_lf,
            preview_provider=lambda: self.preview,
            tabs_scroll_provider=lambda: self.tabs_scroll,
            log_area_provider=lambda: self.log_area,
            pane_arranger_provider=lambda: self._pane_arranger,
            serial_provider=lambda: self.serial,
            runner_provider=lambda: self.runner,
            profile_getter=lambda: self.profile,
            running_command_getter=lambda: self._running_command,
            paused_getter=lambda: self._paused,
            show_mode_getter=lambda: str(self.show_mode.get()),
            show_size_getter=lambda: str(self.show_size.get()),
            transport_name_getter=lambda: str(self.transport_name.get()),
            start_button_provider=lambda: self.startButton,
            pause_button_provider=lambda: self.pauseButton,
            on_open_command_palette=self.openCommandPalette,
            on_apply_preview_layout=self._apply_preview_layout,
            on_apply_content_minsize=self._apply_content_minsize,
            on_setting_changed=self._on_setting_changed,
        )
        self.layout_panel.init_vars(
            layout_mode=self.layout_mode,
            profile_color=self.profile_color,
            arrangement=self.arrangement,
            show_tabs_pane=self.show_tabs_pane,
            show_log_pane=self.show_log_pane,
        )
        self.layout_panel.build()

        self.frame_1.pack(expand=True, fill="both", side="top")
        self.layout_panel.apply_layout()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        panel = self.__dict__.get("layout_panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(name)

    def openCommandPalette(self) -> None:
        pass

    def _on_setting_changed(self) -> None:
        pass

    def _apply_content_minsize(self) -> None:
        pass


@pytest.fixture
def host(tk_root: tk.Tk) -> Iterator[_Host]:
    # 窓はテストごとに新しい Toplevel。Window の root と同じく pack の親になる。
    window = tk.Toplevel(tk_root)
    window.geometry("960x600+0+0")
    try:
        yield _Host(window)
    finally:
        window.destroy()


def _settle(host: _Host) -> None:
    host.root.update_idletasks()
    host.root.update()


def test_compact_gives_the_whole_window_height_to_the_camera_frame(
    host: _Host,
) -> None:
    # Given: a 960x600 window in the standard layout.
    _settle(host)

    # When: the compact layout hides the tabs and the log.
    host.applyLayout("compact")
    _settle(host)

    # Then: タブ欄の行が重みを持ったままだと、隠した行が余りの高さを取り、
    #       プレビューの下に空白が残る。カメラ枠が frame_1 の高さをほぼ全部使う。
    frame_h = host.frame_1.winfo_height()
    camera_h = host.camera_lf.winfo_height()
    assert camera_h >= frame_h - 20, f"camera {camera_h}px of frame {frame_h}px"


def test_returning_to_standard_gives_the_tab_rows_their_height_back(
    host: _Host,
) -> None:
    # Given: a window tall enough to have spare height to share out (below the
    #        content request grid only shrinks, and the weights barely show),
    #        the standard layout's tab height, then the compact layout.
    host.root.geometry("960x1100+0+0")
    _settle(host)
    standard_tabs_h = host.setting_nb.winfo_height()
    host.applyLayout("compact")
    _settle(host)

    # When: the standard layout is applied again.
    host.applyLayout("standard")
    _settle(host)

    # Then: タブ欄が切替前と同じ高さに戻る（行の重みを戻し忘れると、
    #       カメラ行が余りを独占してタブ欄が縮む）。
    assert host.tabs_scroll.winfo_ismapped()
    assert host.setting_nb.winfo_height() == standard_tabs_h


def test_the_colour_chip_stays_left_of_the_profile_name_and_is_visible(
    host: _Host,
) -> None:
    # Given: the compact layout.
    host.applyLayout("compact")

    # When: a profile colour is applied after the bar was built.
    host.applyProfileColor(_COLOR)
    _settle(host)

    # Then: 色チップを pack し直すと左詰めの最後へ回り、状態文の後ろに
    #       細い線として出る。名前の左にあり、名前と同じくらいの高さを持つ。
    chip = host.compact_chip
    label = host.compact_profile_label
    assert chip.winfo_x() < label.winfo_x()
    assert chip.winfo_height() >= label.winfo_height() - 4


def test_the_compact_bar_names_the_profile_once(host: _Host) -> None:
    # Given: the compact layout with a named profile.
    host.applyLayout("compact")
    _settle(host)

    # Then: 名前はラベルが出している。状態文にも [名前] を付けると二重になる。
    #       プレビューのバッジは単独で見えるので、名前を付けたままにする。
    assert str(host.compact_profile_label.cget("text")) == _PROFILE
    assert f"[{_PROFILE}]" not in host.compact_status.get()
    assert host.preview.badge_text.startswith(f"[{_PROFILE}] ")


def test_an_unnamed_profile_still_gets_its_colour_chip_first(host: _Host) -> None:
    # Given: the compact layout for the unnamed (default) profile, so the
    #        profile name label is unpacked.
    host.profile = ""
    host.applyLayout("compact")
    _settle(host)

    # When: a profile colour is applied.
    host.applyProfileColor(_COLOR)
    _settle(host)

    # Then: 隠れた名前ラベルを基準に pack すると TclError になる。色チップは
    #       状態文の左に出る。
    assert host.compact_chip.winfo_ismapped()
    assert host.compact_chip.winfo_x() < host._compact_status_label.winfo_x()


def test_the_standard_layout_shows_a_status_bar_with_state_device_and_fps(
    host: _Host,
) -> None:
    # Given: the standard layout (applied at start-up).
    _settle(host)

    # When: the video stats arrive.
    host.publishVideoStats(44.9)
    _settle(host)

    # Then: 下端に 1 行。状態（名前はタイトルにあるので付けない）・接続先・
    #       表示 fps を出す。
    assert host.status_bar.winfo_ismapped()
    assert host.status_state.get() == "■ 停止中"
    assert host.status_device.get() == "送信先: COM9 / Pico 中継（USB）"
    assert host.status_fps.get() == "表示 44.9 fps"


def test_the_status_bar_stays_visible_when_the_window_is_too_small(
    host: _Host,
) -> None:
    # When: the window is far smaller than the content.
    host.root.geometry("300x200+0+0")
    _settle(host)

    # Then: 本体より先に詰められて消えない（スクロールで届かない場所に置かない）。
    #       押し出された部品は unmap されても前回の高さを返すので、表示中かも見る。
    bar_bottom = host.status_bar.winfo_y() + host.status_bar.winfo_height()
    assert host.status_bar.winfo_ismapped()
    assert host.status_bar.winfo_height() > 0
    assert bar_bottom <= host.root.winfo_height()


def test_compact_and_preview_layouts_hide_the_status_bar(host: _Host) -> None:
    for layout in ("compact", "preview"):
        # When: a multi-window layout is applied.
        host.applyLayout(layout)
        _settle(host)

        # Then: バーかバッジが同じ情報を出すので、二重に出さない。
        assert not host.status_bar.winfo_ismapped(), layout

    # When: back to standard.
    host.applyLayout("standard")
    _settle(host)

    # Then: 戻る。
    assert host.status_bar.winfo_ismapped()


def test_a_closed_port_reads_as_not_connected(host: _Host) -> None:
    # When: the port is closed.
    host.serial.opened = False
    host._publish_status()

    # Then: ポート名を出したままにしない（繋がっていると誤解する）。
    assert host.status_device.get() == "送信先: 未接続"


def test_rearranging_keeps_every_area_and_status_in_place(host: _Host) -> None:
    for arrangement in ("tabs_right", "log_bottom", "side", "stack", "log_right"):
        # When: the user picks another arrangement.
        host.applyArrangement(arrangement)
        _settle(host)

        # Then: 3 つの欄はどれも出たまま（並べ替えで消えない）。
        assert host.camera_lf.winfo_ismapped(), arrangement
        assert host.tabs_scroll.winfo_ismapped(), arrangement
        assert host.log_area.winfo_ismapped(), arrangement
    assert host.arrangement.get() == "log_right"


def test_collapsing_the_log_gives_its_width_to_the_rest(host: _Host) -> None:
    _settle(host)
    camera_w = host.camera_lf.winfo_width()

    # When: the log is collapsed.
    host.setPaneVisible("log", False)
    _settle(host)

    # Then: ログが消え、空いた幅をカメラ欄が使う。
    assert not host.log_area.winfo_ismapped()
    assert host.camera_lf.winfo_width() > camera_w

    # When: expanded again.
    host.setPaneVisible("log", True)
    _settle(host)
    assert host.log_area.winfo_ismapped()


def test_a_collapsed_pane_stays_collapsed_across_compact_and_back(host: _Host) -> None:
    # Given: the user collapsed the tabs.
    host.setPaneVisible("tabs", False)

    # When: compact, then standard again.
    host.applyLayout("compact")
    host.applyLayout("standard")
    _settle(host)

    # Then: 利用者が畳んだ欄は、レイアウトを往復しても畳んだまま。
    assert not host.tabs_scroll.winfo_ismapped()
    assert host.log_area.winfo_ismapped()


def test_log_bottom_fits_the_window_width_instead_of_scrolling_the_whole_window(
    host: _Host,
) -> None:
    # Given: the log_bottom arrangement in a window narrower than the content request.
    host.applyArrangement("log_bottom")
    host.root.geometry("500x800+0+0")
    _settle(host)

    # Then: 本体は窓の幅に収まる（窓全体を横にスクロールさせない）。ログは
    #       欄の幅で折り返し、プレビューは窓の幅を基準に中央へ置かれる。
    root_w = host.root.winfo_width()
    assert host.frame_1.winfo_width() <= root_w
    assert host.log_area.winfo_width() <= root_w
    assert host.camera_lf.winfo_width() <= root_w


def test_a_short_tabs_pane_scrolls_inside_itself(host: _Host) -> None:
    # Given: a window too short for the tabs area.
    host.root.geometry("960x360+0+0")
    _settle(host)

    # Then: スクロールは設定タブの欄の中だけに出る。本体は窓の高さに収まる。
    assert host.tabs_scroll.vbar.winfo_ismapped()
    assert host.frame_1.winfo_height() <= host.root.winfo_height()


def test_tabs_right_split_rounds_fractional_video_height_for_sashpos(
    host: _Host,
) -> None:
    """プレビュー幅が 16 の倍数でない場合でも tabs_right の上下仕切り計算が整数で設定されること。"""
    # Given: tabs_right 配置で、16 の倍数にならないプレビュー幅になる窓サイズ。
    host.applyArrangement("tabs_right")
    host.root.geometry("1003x760+0+0")
    _settle(host)

    # When/Then: _apply_tabs_right_split が浮動小数点を sashpos に渡して TclError を起こさない。
    host._apply_tabs_right_split()
    pane = host._pane_arranger.pane_for("V[preview,log]")
    assert pane is not None
    assert pane.sashpos(0) >= 1
