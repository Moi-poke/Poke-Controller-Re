#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""camera_panel.py - カメラ枠の組み立てとカメラ操作を受け持つ独立パネル."""

from __future__ import annotations

import base64
import os
import re
import threading
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain.Camera import Camera
from pokecon.domain.camera.device_service import (
    enumerate_camera_devices,
    resolve_camera_selection,
)
from pokecon.domain.display_mode import (
    DEFAULT_LAYOUT,
    DEFAULT_SHOW_MODE,
    DEFAULT_SHOW_SIZE,
    SHOW_MODES,
    SHOW_SIZES,
    layout_plan,
)
from pokecon.domain.dshow_devices import list_video_input_devices
from pokecon.ui import WindowUtils
from pokecon.ui.GuiAssets import CaptureArea
from pokecon.ui.preview.filter_dialog import open_filter_dialog
from pokecon.ui.widgets.combo_fit import fit_combo_width
from pokecon.ui.widgets.tab_fit import TabFit
from pokecon.ui.widgets.tooltip import Tooltip

# openCamera() が錠を待つ上限。裏の CameraOpener が握ったままなのは、
# 開けない機器への cv2.VideoCapture() が driver の中で止まっている場合。
# 無限に待つと GUI スレッドが駐車して起動時フリーズに見えるため上限を置く。
# 実測の正規 open は約 3 秒なので余裕を持たせている。
_CAMERA_OPEN_LOCK_TIMEOUT_S = 10.0


class CameraLabelframe(ttk.Labelframe):
    """カメラ枠。マウスでのスティック操作フラグを持つ。

    GuiAssets の CaptureArea が master 経由でこの2つを読む。
    動的に足すと型に見えなくなるため、型として宣言する。
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.is_use_left_stick_mouse = tk.BooleanVar()
        self.is_use_right_stick_mouse = tk.BooleanVar()


def _load_icon(master: Any, path: str) -> tk.PhotoImage:
    """アイコン画像を読む。中身は Python で読み、Tk には data で渡す。

    file= で渡すと Tk が自分でファイルを開く。テストの出力取り込み
    （pytest の fd 差し替え）と重なると、まれに空の TclError で失敗した。
    """
    with open(path, "rb") as fh:
        data = base64.b64encode(fh.read())
    return tk.PhotoImage(master=master, data=data)


def _camera_title(label: str) -> str:
    """状態表示に出すカメラ名。末尾の識別子（' [fbad85]'）は省く。"""
    return re.sub(r"\s*\[[^\]]*\]$", "", label).strip()


class CameraPanel:
    """カメラ・プレビュー・フィルタの独立コンポジション用パネル。"""

    def __init__(
        self,
        *,
        root_provider: Callable[[], Any] = lambda: None,
        frame_provider: Callable[[], Any] = lambda: None,
        preview_area_provider: Callable[[], Any] = lambda: None,
        settings_provider: Callable[[], Any] = lambda: None,
        serial_provider: Callable[[], Any] = lambda: None,
        inbox_provider: Callable[[], Any] = lambda: None,
        setting_nb_provider: Callable[[], Any] = lambda: None,
        tab_audio_provider: Callable[[], Any] = lambda: None,
        tabs_scroll_provider: Callable[[], Any] = lambda: None,
        layout_mode_getter: Callable[[], str] = lambda: DEFAULT_LAYOUT,
        os_name: str = "Windows",
        is_closing: Callable[[], bool] = lambda: False,
        status_camera_setter: Callable[[str], Any] = lambda _text: None,
        on_setting_changed: Callable[[], Any] = lambda: None,
        on_apply_profile_color: Callable[[str], Any] = lambda _color: None,
        on_apply_layout: Callable[[], Any] = lambda: None,
        on_apply_content_minsize: Callable[[], Any] = lambda: None,
        on_select_device_tab: Callable[[], Any] | None = None,
    ) -> None:
        self._root_provider = root_provider
        self._frame_provider = frame_provider
        self._preview_area_provider = preview_area_provider
        self._settings_provider = settings_provider
        self._serial_provider = serial_provider
        self._inbox_provider = inbox_provider
        self._setting_nb_provider = setting_nb_provider
        self._tab_audio_provider = tab_audio_provider
        self._tabs_scroll_provider = tabs_scroll_provider
        self._layout_mode_getter = layout_mode_getter
        self.os_name = os_name
        self._is_closing_cb = is_closing
        self._status_camera_setter = status_camera_setter
        self._on_setting_changed_cb = on_setting_changed
        self._on_apply_profile_color_cb = on_apply_profile_color
        self._on_apply_layout_cb = on_apply_layout
        self._on_apply_content_minsize_cb = on_apply_content_minsize
        self._on_select_device_tab_cb = on_select_device_tab
        self._theme_palette: dict[str, str] | None = None

        self.camera: Camera | None = None
        self.camera_dic: dict[int, str] | None = None
        self.camera_keys: dict[int, str] = {}
        self.camera_key: Any = None
        self._camera_labels: list[str] = []
        self._camera_name_tooltip: Any = None
        self.preview: Any = None
        self.camera_lf: Any = None
        self.camera_id_label: Any = None
        self.camera_entry: Any = None
        self.camera_id: Any = None
        self.reloadButton: Any = None
        self.is_show_realtime: Any = None
        self.is_show_realtime_view: Any = None
        self.cb_show_realtime: Any = None
        self.capture_f: Any = None
        self.camera_toolbar: Any = None
        self.camera_notice: Any = None
        self.camera_notice_label: Any = None
        self.camera_notice_button: Any = None
        self.camera_empty: Any = None
        self.camera_empty_title: Any = None
        self.camera_empty_hint: Any = None
        self.camera_empty_button: Any = None
        self.tab_camera: Any = None
        self.camera_tab_frame: Any = None
        self.captureButton: Any = None
        self.open_folder_img: Any = None
        self.OpencaptureButton: Any = None
        self.fps: Any = None
        self.show_size: Any = None
        self.show_mode: Any = None
        self.filt_enabled: Any = None
        self.filt_indicator: Any = None
        self.filt_check: Any = None
        self.filt_setting_button: Any = None
        self.renderer: Any = None
        self._filt_params: dict[str, Any] = {
            "gamma": 1.0,
            "contrast": 0.0,
            "brightness": 0,
            "saturation": 1.0,
            "hue_shift": 0,
            "lower": [0, 0, 0],
            "upper": [179, 255, 255],
            "mode": "gray_out",
        }
        self._camera_open_lock = threading.Lock()
        self._camera_open_seq = 0
        self._camera_disabled = False
        self._camera_failed = False
        self._camera_entry_bound = False
        self.camera_name_l: Any = None
        self.camera_name_fromDLL: Any = None
        self.Camera_Name: Any = None
        self._camera_tab_fit: Any = None
        self._tooltips: list[Tooltip] = []
        self._clean_chrome = False
        self._on_clean_filter_changed: Callable[[bool], Any] | None = None
        self._on_clean_preview_changed: Callable[[bool], Any] | None = None

    @property
    def root(self) -> Any:
        return self._root_provider()

    @property
    def frame_1(self) -> Any:
        return self._frame_provider()

    @property
    def preview_area(self) -> Any:
        return self._preview_area_provider()

    @property
    def settings(self) -> Any:
        return self._settings_provider()

    @property
    def serial(self) -> Any:
        return self._serial_provider()

    @property
    def inbox(self) -> Any:
        return self._inbox_provider()

    @property
    def setting_nb(self) -> Any:
        return self._setting_nb_provider()

    @property
    def tab_audio(self) -> Any:
        return self._tab_audio_provider()

    def _on_setting_changed(self, *event: Any) -> None:
        self._on_setting_changed_cb()

    def applyProfileColor(self, color: str) -> None:
        self._on_apply_profile_color_cb(color)

    def _apply_layout(self) -> None:
        self._on_apply_layout_cb()

    def _apply_content_minsize(self) -> None:
        self._on_apply_content_minsize_cb()

    def build_frame(self, parent: Any = None) -> None:
        """カメラ枠を組み立ててツールチップを付与する。"""
        self._build_camera_frame(parent)
        self._attach_tooltips(
            (
                (
                    self.cb_show_realtime,
                    "切るとプレビューの更新を止める（カメラの取り込みは続く）",
                ),
                (self.captureButton, "今の画面を画像で保存する"),
                (self.OpencaptureButton, "キャプチャの保存先を開く"),
            )
        )

    def build_tab(
        self,
        setting_nb: Any = None,
        before_tab: Any = None,
        *,
        viewport: Any = None,
        parent: Any = None,
    ) -> None:
        """カメラタブを組み立ててツールチップを付与する。"""
        self._build_camera_tab(setting_nb, before_tab, viewport=viewport, parent=parent)
        self._attach_tooltips(
            (
                (self.reloadButton, "カメラの接続をやり直す"),
                (self.filt_check, "プレビューの見た目にだけフィルタをかける"),
                (self.filt_setting_button, "色補正・色抽出の設定を開く"),
            )
        )

    def _attach_tooltips(self, items: tuple[tuple[Any, str], ...]) -> None:
        for widget, text in items:
            if widget is not None:
                self._tooltips.append(Tooltip(widget, text))

    def apply_settings(self, settings: Any) -> None:
        """設定ファイルの値をカメラ・プレビュー・フィルタ各変数へ流し込む。"""
        self.is_show_realtime.set(settings.is_show_realtime.get())
        self.fps.set(str(settings.fps.get()))
        self.show_size.set(settings.show_size.get())
        self.show_mode.set(settings.show_mode.get())
        self.renderer.set(settings.renderer.get())
        self.camera_id.set(settings.camera_id.get())
        self.camera_key.set(settings.camera_key.get())
        self.camera_lf.is_use_left_stick_mouse.set(
            settings.is_use_left_stick_mouse.get()
        )
        self.camera_lf.is_use_right_stick_mouse.set(
            settings.is_use_right_stick_mouse.get()
        )
        self._applyFilterSettings()

    def collect_settings(self, settings: Any) -> None:
        """カメラ・プレビュー・フィルタ各変数を設定オブジェクトへ書き戻す。"""
        settings.is_show_realtime.set(self.is_show_realtime.get())
        settings.is_use_left_stick_mouse.set(
            self.camera_lf.is_use_left_stick_mouse.get()
        )
        settings.is_use_right_stick_mouse.set(
            self.camera_lf.is_use_right_stick_mouse.get()
        )
        settings.fps.set(self._current_fps())
        settings.show_size.set(self.show_size.get())
        settings.show_mode.set(self.show_mode.get())
        settings.renderer.set(self.renderer.get())
        settings.camera_id.set(self._cameraIdOrNone() or 0)
        settings.camera_key.set(self.camera_key.get())
        filt = self._filt_params
        settings.filt_gamma.set(float(filt["gamma"]))
        settings.filt_contrast.set(float(filt["contrast"]))
        settings.filt_brightness.set(int(filt["brightness"]))
        settings.filt_saturation.set(float(filt["saturation"]))
        settings.filt_hue_shift.set(int(filt["hue_shift"]))
        settings.filt_lower_h.set(int(filt["lower"][0]))
        settings.filt_lower_s.set(int(filt["lower"][1]))
        settings.filt_lower_v.set(int(filt["lower"][2]))
        settings.filt_upper_h.set(int(filt["upper"][0]))
        settings.filt_upper_s.set(int(filt["upper"][1]))
        settings.filt_upper_v.set(int(filt["upper"][2]))
        settings.filt_mode.set(str(filt["mode"]))

    def close(self) -> None:
        """開いているカメラを破棄する。"""
        if self.camera is not None:
            self.camera.destroy()

    def _build_camera_frame(self, parent: Any = None) -> None:
        if parent is None:
            parent = self.preview_area
        if not isinstance(parent, tk.Misc):
            parent = self.frame_1
        self.camera_lf = CameraLabelframe(parent)
        self.camera_lf.grid(row=0, column=0, sticky="nsew")

        # プレビューの上は、見ながら何度も使う操作だけにする（プレビュー表示の
        # 入/切・キャプチャ・保存先）。カメラの選択と表示フィルタは滅多に
        # 触らないのでカメラタブ（_build_camera_tab）へ置く。1 行に全部並べると
        # 窓が狭いときにカメラ名が潰れて読めなかった。
        self.camera_toolbar = ttk.Frame(self.camera_lf)
        self.camera_toolbar.grid(
            column=0, columnspan=9, row=0, padx="5", pady=(0, 2), sticky="ew"
        )

        # プレビュー描画の入/切（切ると描画の負荷が無くなる。取り込みは続く）。
        self.is_show_realtime = tk.BooleanVar()
        # 表示専用のミラー。カメラ無効中はオフに見せ、保存値は変えない。
        self.is_show_realtime_view = tk.BooleanVar(value=False)
        self.is_show_realtime.trace_add("write", lambda *_a: self._sync_preview_view())
        self.cb_show_realtime = ttk.Checkbutton(self.camera_toolbar)
        self.cb_show_realtime.config(
            text="プレビュー表示",
            variable=self.is_show_realtime_view,
            command=self._on_preview_toggled,
        )
        self.cb_show_realtime.pack(side="left")
        self.filt_indicator = ttk.Label(
            self.camera_toolbar, text="", foreground="#A0001C"
        )
        self.filt_indicator.pack(side="left", padx=(8, 0))

        # カメラを開けないときだけ出す知らせと、選び直す場所への近道。
        # ツールバーの中に置くので、コンパクト表示でツールバーごと隠れる。
        self.camera_notice = ttk.Frame(self.camera_toolbar)
        self.camera_notice_label = ttk.Label(
            self.camera_notice, text="", foreground="#b3261e"
        )
        self.camera_notice_label.pack(side="left")
        self.camera_notice_button = ttk.Button(
            self.camera_notice, text="機器タブを開く", command=self.selectCameraTab
        )
        self.camera_notice_button.pack(side="left", padx=(6, 0))

        # 表示専用フィルタ ON 警告バナー（紫）。画像処理には影響しないことを
        # 常に視認させ、1 クリックで解除できるようにする。
        self.filt_banner = tk.Frame(
            self.camera_lf,
            bd=0,
            highlightthickness=1,
            background="#F3E8FF",
            highlightbackground="#7C3AED",
            highlightcolor="#7C3AED",
        )
        self.filt_banner_label = tk.Label(
            self.filt_banner,
            text="⚠ 表示専用フィルタ ON（画像認識の入力には影響しません）",
            background="#F3E8FF",
            foreground="#5B21B6",
            padx=8,
            pady=3,
        )
        self.filt_banner_label.pack(side="left", fill="x", expand=True)
        self.filt_banner_off_btn = ttk.Button(
            self.filt_banner,
            text="解除",
            style="FilterActive.TButton",
            command=self._disable_preview_filter,
        )
        self.filt_banner_off_btn.pack(side="right", padx=(6, 6), pady=2)

        # -- キャプチャ操作（右端）
        self.capture_f = ttk.Frame(self.camera_toolbar)
        self.captureButton = ttk.Button(self.capture_f)
        self.captureButton.config(text="キャプチャ", command=self.saveCapture)
        self.captureButton.pack(side="left")

        self.open_folder_img = _load_icon(
            self.camera_lf, WindowUtils.OPEN_DIR_ICON_PATH
        )
        self.OpencaptureButton = ttk.Button(self.capture_f)
        self.OpencaptureButton.config(
            image=self.open_folder_img, command=self.OpenCaptureDir
        )
        self.OpencaptureButton.pack(side="left")
        self.capture_f.pack(side="right")

        # 表示専用フィルタ（パラメータはiniへ保存、ON/OFFはセッションのみ）。
        # 起動時は常にOFF（不意の加工表示を避ける）。
        # 組立時点では settings がまだ無い（Window が _build_ui の後で
        # loadSettings する）ため、ここでは中立値で置く。設定ファイルの
        # 値は _apply_settings_to_widgets 経由の _applyFilterSettings で
        # 流し込む（他の tk 変数と同じ手順）。
        self._filt_params = {
            "gamma": 1.0,
            "contrast": 0.0,
            "brightness": 0,
            "saturation": 1.0,
            "hue_shift": 0,
            "lower": [0, 0, 0],
            "upper": [179, 255, 255],
            "mode": "gray_out",
        }
        self.filt_enabled = tk.BooleanVar(value=False)

        # カメラの選択の値。選ぶ部品はカメラタブに置く（_build_camera_tab）。
        self.camera_name_fromDLL = tk.StringVar()
        self.camera_id = tk.IntVar()
        self.camera_key = tk.StringVar()

        # FPS と描画方式の値。選ぶ画面は表示設定ダイアログ、反映は
        # applyDisplaySettings 経由の applyFps / applyRenderer。
        self.fps = tk.StringVar()
        self.renderer = tk.StringVar()

        # プレビューの表示モードと固定サイズ。選ぶ画面は Menubar の
        # 表示設定ダイアログ（カメラ欄にはコンボを置かない）。ここには
        # 値だけ持ち、決めるのはダイアログ、反映は applyDisplaySettings。
        self.show_mode = tk.StringVar()
        self.show_size = tk.StringVar()

        # カメラが無効なとき、黒いプレビューだけを残さず理由と入口を出す。
        self.camera_empty = ttk.Frame(self.camera_lf)
        self.camera_empty_title = ttk.Label(self.camera_empty, text="")
        self.camera_empty_title.pack()
        self.camera_empty_hint = ttk.Label(
            self.camera_empty, text="", foreground="#6B6B6B"
        )
        self.camera_empty_button = ttk.Button(
            self.camera_empty, text="", command=self.selectCameraTab
        )
        self.camera_empty_button.pack(pady=(6, 0))
        self.camera_empty_retry_button = ttk.Button(
            self.camera_empty, text="再接続", command=self.reloadCameraFromTab
        )

        self.camera_lf.config(height=200, text="カメラ", width=200)
        # 置き場所は仕切り（ui/pane_layout.py）が決める。ここでは grid しない。

    def _build_camera_tab(
        self,
        setting_nb: Any = None,
        before_tab: Any = None,
        *,
        viewport: Any = None,
        parent: Any = None,
    ) -> None:
        """カメラ設定欄。parent を渡すと既存タブ（機器）内へ埋め込む。"""
        nb = setting_nb if setting_nb is not None else self.setting_nb
        anchor = before_tab if before_tab is not None else self.tab_audio
        if parent is not None:
            self.tab_camera = ttk.Frame(parent)
            self.tab_camera.pack(side="top", fill="x")
        else:
            self.tab_camera = ttk.Frame(nb)
            nb.insert(anchor, self.tab_camera, text="カメラ")
        frame = ttk.Frame(self.tab_camera, padding=(6, 4))
        self.camera_tab_frame = frame
        frame.columnconfigure(0, weight=1)

        # 枠線の箱はやめ、項目名を入力欄の上へ置く（狭い幅でも切れない）。
        head = ttk.Frame(frame)
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        self.camera_name_l = ttk.Label(head, text="使用するカメラ")
        self.camera_name_l.grid(row=0, column=0, sticky="w")
        self.reloadButton = ttk.Button(head)
        self.reloadButton.config(text="再読み込み", command=self.reloadCameraFromTab)
        self.reloadButton.grid(row=0, column=1, sticky="e", padx=(6, 0))

        # 表示名は「番号: 機器名 [識別子]」（WindowUtils.cameraLabel）。
        self.Camera_Name = ttk.Combobox(frame, width=16)
        self.Camera_Name.config(state="readonly", textvariable=self.camera_name_fromDLL)
        self.Camera_Name.grid(row=1, column=0, sticky="ew")
        self.Camera_Name.bind("<<ComboboxSelected>>", self.set_cameraid, add="")
        # ラベルは幅の上限で切るため、長い名前では末尾の識別子（key）が
        # 見切れる。ホバーで切らない全文（識別子つき）を出す。
        self._camera_name_tooltip = Tooltip(self.Camera_Name, "")
        self.Camera_Name.bind(
            "<<ComboboxSelected>>", self._refresh_camera_name_tooltip, add="+"
        )

        # Camera ID。カメラ名を取れない環境（Linux 等）でだけ使う。
        # 出し入れは _setup_camera_name が決める。
        self.camera_id_label = ttk.Label(frame, text="カメラ ID")
        self.camera_id_label.grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.camera_entry = ttk.Entry(frame)
        self.camera_entry.config(state="normal", textvariable=self.camera_id, width=6)
        self.camera_entry.grid(row=3, column=0, sticky="w")

        ttk.Label(frame, text="表示フィルタ").grid(
            row=4, column=0, sticky="w", pady=(6, 0)
        )
        filt_row = ttk.Frame(frame)
        filt_row.grid(row=5, column=0, sticky="w")
        self.filt_check = ttk.Checkbutton(filt_row)
        self.filt_check.config(
            text="使う",
            variable=self.filt_enabled,
            command=self.applyPreviewFilter,
        )
        self.filt_check.pack(side="left")
        self.filt_setting_button = ttk.Button(filt_row)
        self.filt_setting_button.config(text="調整...", command=self.openFilterDialog)
        self.filt_setting_button.pack(side="left", padx=(8, 0))
        self._camera_tab_fit = TabFit(
            self.tab_camera,
            frame,
            viewport if viewport is not None else self._tabs_scroll_provider(),
            min_height=0 if parent is not None else 280,
        )

    def selectCameraTab(self) -> None:
        """機器タブ（またはカメラタブ）を開く（カメラを開けないときの近道）。"""
        if self._on_select_device_tab_cb is not None:
            try:
                self._on_select_device_tab_cb()
                return
            except (tk.TclError, AttributeError):
                pass
        try:
            self.setting_nb.select(self.tab_camera)
        except (tk.TclError, AttributeError):
            pass

    def _disable_preview_filter(self) -> None:
        """バナーから表示専用フィルタをワンクリックで解除する。"""
        if self.filt_enabled is not None:
            self.filt_enabled.set(False)
        self.applyPreviewFilter()

    def apply_theme(self, palette: dict[str, str], _mode: str) -> None:
        """テーマパレットをカメラ枠の非 ttk 部品へ反映する。"""
        self._theme_palette = palette
        banner = getattr(self, "filt_banner", None)
        if banner is not None:
            try:
                banner.configure(
                    background=palette["filter_bg"],
                    highlightbackground=palette["filter"],
                    highlightcolor=palette["filter"],
                )
                self.filt_banner_label.configure(
                    background=palette["filter_bg"],
                    foreground=palette["filter_fg"],
                )
            except tk.TclError:
                pass
        indicator = getattr(self, "filt_indicator", None)
        if indicator is not None:
            try:
                indicator.configure(foreground=palette["filter"])
            except tk.TclError:
                pass
        notice = getattr(self, "camera_notice_label", None)
        if notice is not None:
            try:
                notice.configure(foreground=palette["danger"])
            except tk.TclError:
                pass
        hint = getattr(self, "camera_empty_hint", None)
        if hint is not None:
            try:
                hint.configure(foreground=palette["text_secondary"])
            except tk.TclError:
                pass
        preview = getattr(self, "preview", None)
        if preview is not None and not callable(preview):
            try:
                preview.configure(bg=palette["preview_backdrop"])
            except tk.TclError:
                pass

    def reloadCameraFromTab(self) -> None:
        """カメラタブの再読み込み。一覧を取り直してから開き直す。

        列挙は起動時に1回だけだったため、後から挿したカメラが一覧へ
        出ず、再読み込みを押しても古い一覧のままだった。ここで
        「一覧の取り直し」と「開き直し」の両方を行う。
        一覧を取れない環境（Linux 等）や列挙の失敗でも、今の設定で
        開き直せるようにする。
        """
        try:
            self.locateCameraCmbbox()
        except Exception as e:
            logger.warning(f"カメラ一覧の取り直しで例外: {e}")
        self.openCamera()

    def enable_clean_chrome(
        self,
        *,
        on_filter_changed: Callable[[bool], Any] | None = None,
        on_preview_changed: Callable[[bool], Any] | None = None,
    ) -> None:
        """クリーンルーム PreviewCard 内へ埋め込む際に重複枠と旧バーを隠す。"""
        self._clean_chrome = True
        self._on_clean_filter_changed = on_filter_changed
        self._on_clean_preview_changed = on_preview_changed
        try:
            self.camera_lf.configure(
                text="", borderwidth=0, padding=0, style="CleanPreview.TLabelframe"
            )
            self.camera_lf.rowconfigure(0, weight=0, minsize=0)
            self.camera_lf.rowconfigure(1, weight=0, minsize=0)
            self.camera_lf.rowconfigure(2, weight=1)
            self.camera_lf.columnconfigure(0, weight=1)
            self.camera_toolbar.grid_remove()
            self.filt_banner.grid_remove()
        except (tk.TclError, AttributeError):
            pass

    def _sync_preview_view(self) -> None:
        """チェック表示だけを、カメラ無効状態に合わせて切り替える。"""
        view = getattr(self, "is_show_realtime_view", None)
        actual = getattr(self, "is_show_realtime", None)
        if view is None or actual is None:
            return
        try:
            val = (
                False
                if getattr(self, "_camera_disabled", False)
                else bool(actual.get())
            )
            view.set(val)
            if self._on_clean_preview_changed is not None:
                self._on_clean_preview_changed(val)
        except tk.TclError:
            pass

    def _on_preview_toggled(self) -> None:
        actual = getattr(self, "is_show_realtime", None)
        view = getattr(self, "is_show_realtime_view", None)
        if actual is not None and view is not None:
            actual.set(bool(view.get()))
        self._apply_camera_empty_state()
        self._on_setting_changed()

    def _apply_camera_empty_state(self) -> None:
        """プレビューを隠す理由ごとに、中央の案内を切り替える。"""
        preview = getattr(self, "preview", None)
        if callable(preview):
            preview = None
        empty = getattr(self, "camera_empty", None)
        if empty is None or callable(empty):
            return
        disabled = bool(getattr(self, "_camera_disabled", False))
        failed = bool(getattr(self, "_camera_failed", False))
        self._sync_preview_view()
        preview_off = not bool(self.is_show_realtime.get())
        try:
            if disabled or failed or preview_off:
                if disabled:
                    title, hint, color = (
                        "カメラ: 無効",
                        "機器タブで選び直してください",
                        "#64748B",
                    )
                    command = self.selectCameraTab
                    button = "機器タブで選び直す"
                    show_retry = False
                elif failed:
                    err_color = (
                        self._theme_palette["danger"]
                        if self._theme_palette
                        else "#DC2626"
                    )
                    title, hint, color = (
                        "カメラ: 開けません",
                        "機器タブで選び直すか、再接続してください",
                        err_color,
                    )
                    command = self.selectCameraTab
                    button = "機器タブで選び直す"
                    show_retry = True
                else:
                    title, hint, color = (
                        "プレビュー: オフ",
                        "プレビュー表示をオンにします",
                        "#64748B",
                    )
                    command = self._show_preview_from_empty
                    button = "プレビューを表示"
                    show_retry = False
                self.camera_empty_title.config(text=title, foreground=color)
                self.camera_empty_hint.config(text=hint)
                self.camera_empty_button.config(text=button, command=command)
                retry_btn = getattr(self, "camera_empty_retry_button", None)
                if retry_btn is not None:
                    if show_retry:
                        retry_btn.pack(pady=(4, 0))
                    else:
                        retry_btn.pack_forget()
                if preview is not None:
                    preview.grid_remove()
                empty.grid(
                    row=2,
                    column=0,
                    columnspan=9,
                    sticky="nsew",
                    padx=5,
                    pady=5,
                )
                empty.lift()
            else:
                empty.grid_remove()
                if preview is not None:
                    preview.grid()
        except tk.TclError:
            pass
        capture = getattr(self, "captureButton", None)
        if capture is not None and not callable(capture):
            try:
                capture.config(state="disabled" if disabled or failed else "normal")
            except tk.TclError:
                pass
        toggle = getattr(self, "cb_show_realtime", None)
        if toggle is not None and not callable(toggle):
            try:
                toggle.config(state="disabled" if disabled else "normal")
            except tk.TclError:
                pass

    def _show_preview_from_empty(self) -> None:
        self.is_show_realtime.set(True)
        try:
            self.is_show_realtime_view.set(True)
        except tk.TclError:
            pass
        self._apply_camera_empty_state()
        self._on_setting_changed()

    def _show_camera_state(
        self, ok: bool, cam_id: int, *, disabled: bool = False
    ) -> None:
        """カメラの状態をプレビューの上の知らせと状態表示へ出す。

        開けないときはプレビューが止まった絵のままになり、理由が分からない。
        プレビューの上に理由と、選び直す場所（カメラタブ）への近道を出す。
        """
        notice = getattr(self, "camera_notice", None)
        status = getattr(self, "status_camera", None)
        self._camera_disabled = bool(disabled)
        self._camera_failed = bool(not ok and not disabled)
        self._apply_camera_empty_state()
        if ok or disabled:
            if notice is not None:
                notice.pack_forget()
            if disabled:
                text = "カメラ: 無効"
            else:
                # 組み立て前（部品の無い呼び出し）でも落とさない。
                label_var = getattr(self, "camera_name_fromDLL", None)
                name = _camera_title(label_var.get()) if label_var is not None else ""
                text = f"カメラ: {name or f'ID {cam_id}'}"
        else:
            if notice is not None:
                self.camera_notice_label.config(
                    text=f"⚠ カメラ（ID {cam_id}）を開けません"
                )
                notice.pack(side="left", padx=(12, 0))
            text = "カメラ: 開けません"
        self._status_camera_setter(text)
        if status is not None:
            status.set(text)

    def _setup_camera_name(self) -> None:
        """OS ごとにカメラ名コンボボックスの扱いを切り替える。

        旧コードは if / elif が両方 != "Linux" で、elif が到達不能だった。
        """
        if self.os_name == "Linux":
            self.camera_name_fromDLL.set(
                "Linux environment. So that cannot show Camera name."
            )
            self.Camera_Name.config(state="disable")
            # 旧コードはここで __init__ ごと return していたためカメラもシリアルも
            # 初期化されず起動不能だった。カメラ ID を手入力すれば使えるので続行する。
            # ただし手入力を適用する口が無く、打っても反映されなかった。
            # Enter とフォーカス移動で適用する。打鍵ごとに適用すると、
            # 「12」と打ちたいのに「1」の時点で開きに行ってしまう。
            self._bindCameraEntry()
            return

        if self.os_name not in ("Windows", "Darwin"):
            self.camera_name_fromDLL.set(
                "Unknown environment. Cannot show Camera name."
            )
            self.Camera_Name.config(state="disable")
            self._bindCameraEntry()
            return

        try:
            self.locateCameraCmbbox()
            # 一覧の表示名に番号が入っているので、ID 欄は二重表示になる。
            self.camera_id_label.grid_remove()
            self.camera_entry.grid_remove()
        except Exception as e:
            logger.error(f"An error occurred: {e}")
            message = (
                "An error occurred when displaying the camera name in the Win/Mac "
                "environment."
            )
            self.camera_name_fromDLL.set(message)
            logger.warning(message)
            self.Camera_Name.config(state="disable")

    def _bindCameraEntry(self) -> None:
        """Camera ID を手入力で適用できるようにする。

        カメラ名の一覧を出せない環境（Linux / 未知の OS）では、ID を
        直接打つ以外に選ぶ手段が無い。Entry は state="normal" のままで
        打てるが、適用する契機がどこにも無かったため打っても何も
        起きなかった。

        適用の契機は Enter とフォーカス移動にする。打鍵ごとに開きに
        行くと、「12」と打ちたいのに「1」の時点で別のカメラを掴む。
        """
        self.camera_entry.bind("<Return>", self._onCameraEntryApplied, add="+")
        self.camera_entry.bind("<FocusOut>", self._onCameraEntryApplied, add="+")

    def _onCameraEntryApplied(self, *event: Any) -> None:
        """入力された Camera ID を実際に開いて設定へ残す。

        空や数値以外なら何もしない。打ちかけでフォーカスが外れた
        だけの場合に、0 番のカメラを開きに行かないようにするため。
        """
        cam_id = self._cameraIdOrNone()
        if cam_id is None:
            return
        if self.openCamera():
            self._on_setting_changed()

    def _current_fps(self) -> int:
        try:
            fps = int(self.fps.get())
        except (TypeError, ValueError):
            fps = 60
        if fps not in WindowUtils.FPS_VALUES:
            fps = 60
        self.fps.set(str(fps))
        return fps

    def _current_renderer(self) -> str:
        """描画方式を候補表の値で返す。表に無ければ既定（auto）へ戻す。"""
        renderer = self.renderer.get()
        if renderer not in WindowUtils.RENDERER_VALUES:
            renderer = "auto"
        self.renderer.set(renderer)
        return renderer

    def _cameraIdOrNone(self) -> int | None:
        """Camera ID を通常の int で返す。空や不正なら None を返す。

        IntVar は中身が空文字や非数値のとき get() が TclError を投げる。
        Entry を空にした状態で設定を変えると、そこから先の処理が
        まとめて落ちる。呼ぶ側が毎回 try で囲むのではなく、取り出す
        場所を1つにしてそこで守る。
        """
        try:
            return int(self.camera_id.get())
        except (tk.TclError, ValueError):
            return None

    def _start_camera(self) -> None:
        """カメラ枠を作り、デバイス開きは裏で始める（起動を止めない）。

        開く前の readFrame は None を返し、プレビューは無効絵のまま
        待つ。開けたら描画ループが自動で拾う。失敗は GUI スレッドへ
        戻して知らせる（ワーカーから widget は触らない）。
        """
        self.camera = Camera(self._current_fps())
        try:
            cam_id = self.camera_id.get()
        except (tk.TclError, ValueError):
            return
        if self.camera_dic is not None and self.camera_dic.get(cam_id) == "Disable":
            self.camera.destroy()
            print("カメラを無効にしました")
            logger.info("Camera is disabled")
            self._show_camera_state(False, cam_id, disabled=True)
            return
        self._camera_open_seq = int(getattr(self, "_camera_open_seq", 0)) + 1
        thread = threading.Thread(
            target=self._open_camera_bg,
            args=(cam_id, self._camera_open_seq),
            name="CameraOpener",
            daemon=True,
        )
        thread.start()

    def _open_camera_bg(self, cam_id: int, seq: int) -> None:
        """裏で開く。結果は GUI スレッドへ戻す。"""
        camera = self.camera
        if camera is None:
            return
        try:
            with self._camera_open_lock:
                ok = camera.openCamera(cam_id)
        except Exception as e:
            logger.warning(f"カメラを開く裏処理で例外: {e}")
            ok = False
        self._hand_off_open_result(camera, cam_id, seq, ok)

    def _hand_off_open_result(
        self, camera: Any, cam_id: int, seq: int, ok: bool
    ) -> None:
        """開結果を GUI スレッドへ渡す。積むだけで待たない。

        inbox へ積み、GUI 側の周期が取り出す。裏から after を呼ぶと main の
        処理を待って裏スレッドが止まり、終了時の join と噛み合うと固まる。
        古い結果は _on_camera_opened が seq で捨てるので、遅れても正しさは
        保たれる。
        """
        # GUI がまだ生きているかを裏から判断しない。積むだけにして、取り出しは
        # GUI 側の周期（inbox の drain）に任せる。期限切れで開いたばかりの
        # カメラを捨てる判断は要らなくなった（_on_camera_opened が seq で古い
        # 結果を捨てるため、遅れても正しさは保たれる）。
        from pokecon.domain.ui_inbox import post_to_gui

        # 実行されずに捨てられたら、その場で閉じる（開き途中のカメラを漏らさない）。
        post_to_gui(
            self,
            self._on_camera_opened,
            cam_id,
            seq,
            camera,
            ok,
            on_drop=camera.destroy,
        )

    def _on_camera_opened(self, cam_id: int, seq: int, camera: Any, ok: bool) -> None:
        """裏開きの結果受け（GUI スレッド）。古ければ捨てる。"""
        if self._is_closing_cb():
            try:
                camera.destroy()
            except Exception:
                pass
            return
        if (
            seq != int(getattr(self, "_camera_open_seq", 0))
            or camera is not self.camera
        ):
            # 取り直し済み。別物のまま開いていたら閉じる。
            # 同一物は取り直し側が所有しているため触らない。
            if camera is not self.camera and ok:
                try:
                    camera.destroy()
                except Exception:
                    pass
            return
        try:
            current = self.camera_id.get()
        except (tk.TclError, ValueError):
            return
        if current != cam_id:
            return
        self._show_camera_state(ok, cam_id)
        if not ok:
            message = f"Camera ID {cam_id} cannot open."
            print(message)
            logger.error(message)

    def _build_preview(self) -> None:
        # プレビューの要求サイズは core.display_mode に任せる。show_size を
        # 直接解釈しない（fit では使わない値になるため）。レイアウトが
        # コンパクト / プレビューのときはそちらの要求が勝つ（layout_plan）。
        layout = self._current_preview_layout()
        width, height = layout.request_size
        self.preview = CaptureArea(
            self.camera,
            self._current_fps(),
            self.is_show_realtime,
            self.serial.sender,
            self.camera_lf,
            width,
            height,
            self.settings.is_take_stick_log.get(),
            renderer=self.settings.renderer.get(),
        )
        self.preview.config(cursor="crosshair", bg="#1E242E")
        self.preview.grid(
            column=0,
            columnspan=9,
            row=2,
            padx=0 if getattr(self, "_clean_chrome", False) else 5,
            pady=0 if getattr(self, "_clean_chrome", False) else 5,
            sticky=tk.NSEW,
        )

        # 復元したチェック状態を実際のマウス操作へ反映する。設定を読んだ
        # だけではバインドされないため、起動直後は「チェックが入っている
        # のにマウスで動かせない」状態になっていた。
        self.preview.ApplyLStickMouse()
        self.preview.ApplyRStickMouse()

        # 作った直後に配置を確定する（モードが fit ならここから伸びる）。
        self._apply_preview_layout()
        self._apply_camera_empty_state()

    def _acquire_open_lock(self) -> bool:
        """カメラ open の錠を有限待ちで取る。取れなければ False。

        裏の CameraOpener が握ったまま返さないのは、開けない機器への
        cv2.VideoCapture() が driver の中で止まっている場合。この meth は
        GUI スレッドから呼ばれるため無限待ちは駐車＝フリーズに見える。
        取れなくても裏は続行し、終われば受け渡し箱へ渡した結果は seq 世代で
        捨てられるので、ここで断るのは安全。
        """
        if self._camera_open_lock.acquire(timeout=_CAMERA_OPEN_LOCK_TIMEOUT_S):
            return True
        message = (
            "カメラを開く処理が使用中です。別の open が終わるまで待ってから "
            "Reload をもう一度押してください"
        )
        print(message)
        logger.warning(message)
        return False

    def openCamera(self) -> bool:
        """選択中のカメラへ切り替え、成功時だけ True を返す。

        表（Reload 等）からの同期実行。裏の初回開きと錠で直列化し、
        番号を進めて裏の古い結果を捨てる。
        """
        if self.camera is None:
            return False
        try:
            cam_id = self.camera_id.get()
        except (tk.TclError, ValueError):
            return False
        if self.camera_dic is not None and self.camera_dic.get(cam_id) == "Disable":
            if not self._acquire_open_lock():
                return False
            try:
                self.camera.destroy()
            finally:
                self._camera_open_lock.release()
            print("カメラを無効にしました")
            logger.info("Camera is disabled")
            self._show_camera_state(False, cam_id, disabled=True)
            return True
        self._camera_open_seq = int(getattr(self, "_camera_open_seq", 0)) + 1
        if not self._acquire_open_lock():
            return False
        try:
            opened = self.camera.openCamera(cam_id)
        finally:
            self._camera_open_lock.release()
        self._show_camera_state(bool(opened), cam_id)
        if opened:
            return True
        message = f"Camera ID {cam_id} cannot open."
        print(message)
        logger.error(message)
        return False

    def assignCamera(self, event: Any = None) -> None:
        """入力途中のIDで表示名だけ追随させる。切替と保存は行わない。"""
        try:
            cam_id = int(self.camera_entry.get().strip())
        except (TypeError, ValueError, tk.TclError):
            return
        if self.camera_dic is not None and cam_id in self.camera_dic:
            self.Camera_Name.current(cam_id)
            self._refresh_camera_name_tooltip()

    def _rollback_camera_selection(self, previous: int) -> None:
        self.camera_id.set(previous)
        self.camera_key.set(self.camera_keys.get(previous, ""))
        self.assignCamera()
        self.openCamera()

    def applyCameraId(self, event: Any = None) -> str:
        """Return/FocusOutでIDを検証し、切替成功時だけ保存する。"""
        previous = self.settings.camera_id.get()
        try:
            cam_id = int(self.camera_entry.get().strip())
        except (TypeError, ValueError, tk.TclError):
            print("Camera IDが不正です。元の値へ戻します")
            self.camera_id.set(previous)
            self.assignCamera()
            return "break"
        if cam_id < 0 or (
            self.camera_dic is not None and cam_id not in self.camera_dic
        ):
            print("Camera IDが範囲外です。元の値へ戻します")
            self.camera_id.set(previous)
            self.assignCamera()
            return "break"
        self.camera_id.set(cam_id)
        self.camera_key.set(self.camera_keys.get(cam_id, ""))
        self.assignCamera()
        if self.openCamera():
            self._on_setting_changed()
            return "break"
        self._rollback_camera_selection(previous)
        return "break"

    def locateCameraCmbbox(self) -> None:
        """接続されているカメラを列挙してコンボボックスへ入れる。

        同型のキャプチャボードを複数挿すと Name が完全に一致するため、
        名前だけでは選んだ台が分からない。表示は必ず先頭に番号を付け、
        Windows では DevicePath から作った短い識別子も添える。
        """
        devices = enumerate_camera_devices(
            self.os_name,
            device_key_fn=WindowUtils.deviceKey,
            dshow_list_fn=list_video_input_devices,
        )
        if devices is None:
            return

        saved_key = self.camera_key.get()
        selection = resolve_camera_selection(
            devices,
            saved_key=saved_key,
            current_id=self.camera_id.get(),
        )
        self.camera_dic = selection.camera_dic
        self.camera_keys = selection.camera_keys

        # 表示名は必ず一意にする。番号が入るので同名でも取り違えない
        self._camera_labels = [
            WindowUtils.cameraLabel(i, name, self.camera_keys[i])
            for i, name in self.camera_dic.items()
        ]
        self.Camera_Name["values"] = self._camera_labels
        fit_combo_width(self.Camera_Name, min_chars=16, max_chars=32)
        logger.debug(f"Camera list: {self._camera_labels}")

        if len(devices) == 0:
            print("No camera devices can be found.")
            logger.warning("No camera devices can be found.")

        if selection.out_of_range:
            print("Inappropriate camera ID! -> set to 0")
            logger.warning("Inappropriate camera ID! -> set to 0")

        matched = selection.matched_id
        self.camera_id.set(matched)
        # 識別子で見つからず番号へ戻したときは、保存済みの識別子を消さない。
        # 一時的に抜けているだけのカメラが戻ったとき、次の起動・再読み込みで
        # 同じ個体を選び直せるようにするため（別のボードの key で上書きしない）。
        if selection.matched_by_key or not saved_key:
            self.camera_key.set(self.camera_keys.get(matched, ""))
        elif saved_key:
            message = (
                f"保存したカメラ（識別子 {saved_key}）が見つかりません。"
                "カメラタブで選び直してください"
            )
            print(message)
            logger.warning(message)
        if not getattr(self, "_camera_entry_bound", False):
            self.camera_entry.bind("<KeyRelease>", self.assignCamera)
            self.camera_entry.bind("<Return>", self.applyCameraId)
            self.camera_entry.bind("<FocusOut>", self.applyCameraId)
            self._camera_entry_bound = True
        self.Camera_Name.current(matched)
        self._refresh_camera_name_tooltip()

    def _refresh_camera_name_tooltip(self, event: Any = None) -> None:
        """カメラ名の吹き出しを、今の切らない全文（識別子つき）へ合わせる。

        コンボの幅は上限で切るため、長い名前では末尾の [key] が
        見切れる。同名ボードの取り違えを避けるため、ホバーで全文を読める
        ようにする（ラベル自体は変えない）。
        """
        tooltip = getattr(self, "_camera_name_tooltip", None)
        if tooltip is None:
            return
        try:
            tooltip.text = str(self.Camera_Name.get())
        except Exception:
            pass

    def set_cameraid(self, event: Any = None) -> None:
        """カメラ名の選択を検証し、成功した場合だけ設定へ保存する。"""
        if self.camera_dic is None:
            return
        index = self.Camera_Name.current()
        if index < 0 or index not in self.camera_dic:
            message = "カメラの選択が不正です。現在のカメラを使い続けます"
            print(message)
            logger.warning(message)
            return
        previous = self.settings.camera_id.get()
        self.camera_id.set(index)
        self.camera_key.set(self.camera_keys.get(index, ""))
        self._refresh_camera_name_tooltip()
        if self.openCamera():
            self._on_setting_changed()
            return
        self._rollback_camera_selection(previous)

    def saveCapture(self) -> None:
        """画面の1枚を保存し、結果をログ欄へ知らせる。

        押した本人に成否が伝わらないと「効いていない」と区別が付かない。
        loguru は stderr へ書くのでログ欄には出ない。ここは print を使う
        （sys.stdout が LogPane 経由でログ欄へ流れている）。
        """
        if self.camera is None or not self.camera.isOpened():
            print("キャプチャできません: カメラが開いていません")
            return
        if self.camera.saveCapture():
            saved_to = getattr(self.camera, "capture_dir", "Captures")
            print(f"キャプチャを保存しました: {saved_to}")
        else:
            print("キャプチャに失敗しました（詳細はターミナルのログ）")

    # ------------------------------------------------------------------
    # 各種設定の変更
    # ------------------------------------------------------------------

    def applyFps(self, event: Any = None) -> None:
        fps = self._current_fps()
        print(f"changed FPS to: {fps} [fps]")
        if self.preview is not None:
            self.preview.setFps(fps)
        if self.camera is not None:
            self.camera.setFps(fps)
        self._on_setting_changed()

    def applyRenderer(self, event: Any = None) -> None:
        """描画方式の選択を保存し、次回起動から効くことをログ欄へ知らせる。

        面は起動時に1回だけ作られる（差し替える口が無い）ので、反映は
        再起動に任せる。選択のたびにダイアログは出さない：tkmsg は同期で、
        開いた瞬間 GUI スレッドが止まる。sys.stdout は LogPane が拾って
        いるので、案内は print だけで足りる。
        """
        renderer = self._current_renderer()
        self.settings.renderer.set(renderer)
        print(f"描画方式を {renderer} に変更しました（再起動後に反映されます）")
        self._on_setting_changed()

    def applyDisplaySettings(
        self,
        mode: str,
        size: str,
        color: str | None = None,
        fps: str | None = None,
        renderer: str | None = None,
    ) -> None:
        """表示モードと固定サイズを検証してプレビューへ反映し、保存する。

        確認ダイアログは出さない。拡大縮小は即時で、選び直せば元へ戻るため
        「取り消す」手順が要らない。tkmsg は同期なので、選ぶたびに出すと
        GUI スレッドがそこで止まる（描画まで止まる）。

        Menubar の表示設定ダイアログから呼ばれる。値の補正はここで一度だけ
        行う。color / fps / renderer を省いた呼び出しではそれらを変えない。
        FPS と描画方式は値が変わったときだけ従来の applyFps / applyRenderer
        を通す（変わらないのに「再起動後に反映」と案内しない）。
        """
        if fps is not None and str(fps) != str(self.fps.get()):
            self.fps.set(str(fps))
            self.applyFps()
        if renderer is not None and renderer != self.renderer.get():
            self.renderer.set(renderer)
            self.applyRenderer()
        self.show_mode.set(mode if mode in SHOW_MODES else DEFAULT_SHOW_MODE)
        self.show_size.set(size if size in SHOW_SIZES else DEFAULT_SHOW_SIZE)
        if color is not None:
            # 色だけ先に反映する。applyProfileColor の中で帯と色チップが
            # 更新され、そのまま保存まで済みます（保存の入口は 1 つに保つ）。
            self.applyProfileColor(color)
        # fit / 固定で仕切りの取り分も変わるので、配置ごと組み直す。
        self._apply_layout()
        self._apply_content_minsize()
        self._on_setting_changed()

    def _current_preview_layout(self) -> Any:
        """今のレイアウト・表示モードで、プレビューへ要求する配置を返す。

        判断は core.display_mode.layout_plan（1 箇所）。ここが show_mode を
        解釈し直すと、コンパクト時の要求と食い違う。
        """
        return layout_plan(
            self._layout_mode_getter(), self.show_mode.get(), self.show_size.get()
        ).preview

    def _apply_preview_layout(self) -> None:
        """プレビューの要求サイズと伸び方を、現在のレイアウトに合わせて設定する。

        伸びない要求は要求サイズのまま上寄せ。伸ばす要求は枠いっぱいまで
        伸ばし、16:9 を保ったまま中央寄せさせる。カメラ枠の外側（仕切りの中で
        どれだけ取り分を持つか）は layout_panel._apply_layout が決める。
        """
        preview = self.preview
        if preview is None:
            return
        layout = self._current_preview_layout()
        width, height = layout.request_size
        if getattr(self, "_clean_chrome", False):
            # sticky を先に決めてから setShowsize し、fit 時の実寸受け皿を縮めない
            self.camera_lf.rowconfigure(2, weight=1)
            self.camera_lf.columnconfigure(0, weight=1)
            preview.grid_configure(
                column=0,
                columnspan=1,
                row=2,
                sticky="nsew" if layout.stretch else "",
                padx=0,
                pady=0,
            )
            preview.setShowsize(height, width)
            return
        preview.setShowsize(height, width)
        if layout.stretch:
            preview.grid_configure(sticky="nsew")
            self.camera_lf.rowconfigure(2, weight=1)
            self.camera_lf.columnconfigure(1, weight=1)
        else:
            preview.grid_configure(sticky="n")
            self.camera_lf.rowconfigure(2, weight=0)
            self.camera_lf.columnconfigure(1, weight=0)

    def _applyFilterSettings(self) -> None:
        """設定ファイルの表示フィルタ値をパネル側の辞書へ流し込む。

        Window._apply_settings_to_widgets から呼ぶ（他の tk 変数と
        同じ手順）。不正値は GuiSettings 生成時の complete_missing で
        既定へ戻っている前提だが、読む側でも型だけ整える。
        """
        self._filt_params = {
            "gamma": float(self.settings.filt_gamma.get()),
            "contrast": float(self.settings.filt_contrast.get()),
            "brightness": int(self.settings.filt_brightness.get()),
            "saturation": float(self.settings.filt_saturation.get()),
            "hue_shift": int(self.settings.filt_hue_shift.get()),
            "lower": [
                int(self.settings.filt_lower_h.get()),
                int(self.settings.filt_lower_s.get()),
                int(self.settings.filt_lower_v.get()),
            ],
            "upper": [
                int(self.settings.filt_upper_h.get()),
                int(self.settings.filt_upper_s.get()),
                int(self.settings.filt_upper_v.get()),
            ],
            "mode": str(self.settings.filt_mode.get()),
        }

    def applyPreviewFilter(self) -> None:
        """表示専用フィルタのON/OFFをプレビューへ反映する。"""
        enabled = bool(self.filt_enabled.get())
        indicator = getattr(self, "filt_indicator", None)
        if indicator is not None:
            try:
                indicator.config(text="フィルタ ON" if enabled else "")
            except (tk.TclError, AttributeError):
                pass
        banner = getattr(self, "filt_banner", None)
        if banner is not None and not getattr(self, "_clean_chrome", False):
            try:
                if enabled:
                    banner.grid(
                        row=1,
                        column=0,
                        columnspan=9,
                        sticky="ew",
                        padx=4,
                        pady=(0, 2),
                    )
                else:
                    banner.grid_remove()
            except (tk.TclError, AttributeError):
                pass
        cb = self._on_clean_filter_changed
        if cb is not None:
            cb(enabled)
        if self.preview is None:
            return
        if bool(self.filt_enabled.get()):
            params = self._filt_params
            self.preview.setPreviewFilter(
                True,
                list(params["lower"]),
                list(params["upper"]),
                str(params["mode"]),
                {
                    "gamma": float(params["gamma"]),
                    "contrast": float(params["contrast"]),
                    "brightness": int(params["brightness"]),
                    "saturation": float(params["saturation"]),
                    "hue_shift": int(params["hue_shift"]),
                },
            )
        else:
            self.preview.clearPreviewFilter()

    def openFilterDialog(self) -> None:
        """表示フィルタ設定ダイアログを開く。閉じても設定は保持される。"""
        open_filter_dialog(
            self.root,
            self._filt_params,
            filt_enabled=self.filt_enabled,
            on_apply=self.applyPreviewFilter,
            on_save=self._on_setting_changed,
        )

    def OpenCaptureDir(self) -> None:
        WindowUtils.openDirectory(
            os.path.join(WindowUtils.APP_DIR, "Captures"),
            self.os_name,
            create_if_missing=True,
        )
