#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""layout_panel.py - ウィンドウレイアウトの適用と状態バッジ配信を担う独立 UI パネル。

複数台を 1 画面に並べるため、「どの部品を出すか」を設定 1 つで切り替える。
どれを出すかは domain.display_mode.layout_plan が返した表だけを見る。
Window 本体は import しない（循環防止）。
"""

from __future__ import annotations

import time
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from pokecon.domain.display_mode import LAYOUTS, layout_plan, normalize_profile_color
from pokecon.domain.pane_arrangement import arrangement_tree, normalize_arrangement
from pokecon.domain.status_view import BADGE_COLORS, status_view
from pokecon.ui.app_context import CommandStateSnapshot
from pokecon.ui.transport_names import display_name as transport_display_name
from pokecon.ui.widgets.tooltip import Tooltip

STATUS_ITEMS: tuple[tuple[str, str], ...] = (
    ("state", "実行状態"),
    ("target", "送信先"),
    ("input", "手動入力"),
    ("bcon", "Pico↔Switch"),
    ("camera", "カメラ"),
    ("fps", "表示 fps"),
)
_DEFAULT_STATUS_ITEMS = "state,target,input,bcon,camera"
_STATUS_FLAG_WIRED = 0x20
_COMPACT_CHIP_WIDTH = 12
_CHIP_PAD_X = (4, 2)


class LayoutPanel:
    """レイアウト適用・実行バー・ステータスバーの独立コンポジション用パネル。"""

    def __init__(
        self,
        *,
        root_provider: Callable[[], Any] = lambda: None,
        frame_provider: Callable[[], Any] = lambda: None,
        camera_lf_provider: Callable[[], Any] = lambda: None,
        preview_area_provider: Callable[[], Any] = lambda: None,
        preview_provider: Callable[[], Any] = lambda: None,
        tabs_scroll_provider: Callable[[], Any] = lambda: None,
        log_area_provider: Callable[[], Any] = lambda: None,
        pane_arranger_provider: Callable[[], Any] = lambda: None,
        serial_provider: Callable[[], Any] = lambda: None,
        runner_provider: Callable[[], Any] = lambda: None,
        settings_provider: Callable[[], Any] = lambda: None,
        profile_getter: Callable[[], str] = lambda: "",
        running_command_getter: Callable[[], str] = lambda: "",
        paused_getter: Callable[[], bool] = lambda: False,
        show_mode_getter: Callable[[], str] = lambda: "fit",
        show_size_getter: Callable[[], str] = lambda: "640x360",
        transport_name_getter: Callable[[], str] = lambda: "",
        selected_command_getter: Callable[[], str] = lambda: "",
        start_button_provider: Callable[[], Any] = lambda: None,
        pause_button_provider: Callable[[], Any] = lambda: None,
        on_stop_play: Callable[[], Any] = lambda: None,
        on_open_command_palette: Callable[[], Any] = lambda: None,
        on_apply_preview_layout: Callable[[], Any] = lambda: None,
        on_apply_content_minsize: Callable[[], Any] = lambda: None,
        on_set_log_pin_tab_mode: Callable[[bool], Any] = lambda _enabled: None,
        on_setting_changed: Callable[[], Any] = lambda: None,
        header_provider: Callable[[], Any] = lambda: None,
        theme_manager_provider: Callable[[], Any] = lambda: None,
    ) -> None:
        self._root_provider = root_provider
        self._frame_provider = frame_provider
        self._camera_lf_provider = camera_lf_provider
        self._preview_area_provider = preview_area_provider
        self._preview_provider = preview_provider
        self._tabs_scroll_provider = tabs_scroll_provider
        self._log_area_provider = log_area_provider
        self._pane_arranger_provider = pane_arranger_provider
        self._serial_provider = serial_provider
        self._runner_provider = runner_provider
        self._settings_provider = settings_provider
        self._profile_getter = profile_getter
        self._running_command_getter = running_command_getter
        self._paused_getter = paused_getter
        self._show_mode_getter = show_mode_getter
        self._show_size_getter = show_size_getter
        self._transport_name_getter = transport_name_getter
        self._selected_command_getter = selected_command_getter
        self._start_button_provider = start_button_provider
        self._pause_button_provider = pause_button_provider
        self._on_stop_play = on_stop_play
        self._on_open_command_palette = on_open_command_palette
        self._on_apply_preview_layout = on_apply_preview_layout
        self._on_apply_content_minsize = on_apply_content_minsize
        self._on_set_log_pin_tab_mode = on_set_log_pin_tab_mode
        self._on_setting_changed = on_setting_changed
        self._header_provider = header_provider
        self._theme_manager_provider = theme_manager_provider

        self.layout_mode: Any = None
        self.profile_color: Any = None
        self.arrangement: Any = None
        self.show_tabs_pane: Any = None
        self.show_log_pane: Any = None

        self.profile_band: Any = None
        self.compact_bar: Any = None
        self.compact_chip: Any = None
        self.compact_profile_label: Any = None
        self.compact_status: Any = None
        self._compact_status_label: Any = None
        self.compact_pause: Any = None
        self.compact_stop: Any = None
        self.compact_start: Any = None

        self.status_bar: Any = None
        self.status_state: Any = None
        self.status_device: Any = None
        self.status_input: Any = None
        self.status_bcon: Any = None
        self.status_camera: Any = None
        self.status_fps: Any = None
        self._status_vars: dict[str, Any] = {}
        self.status_item_vars: dict[str, Any] = {}
        self._status_labels: dict[str, Any] = {}
        self._status_seps: dict[str, Any] = {}
        self._status_hidden: set[str] = set()
        self._status_items_loaded = False

        self._hidden_camera_controls: list[Any] = []
        self._exec_bar_minimal = False
        self._effective_arrangement = ""
        self._tabs_right_fallback = False
        self._tabs_right_log_locked = False
        self._tabs_right_pin_open = False
        self._tabs_right_sash_pane: Any = None
        self._auto_layout_state: bool | None = None

        self._last_status_state: str | None = None
        self._last_status_device: str | None = None
        self._last_status_bcon: str | None = None
        self._last_status_fps: str | None = None
        self._last_compact_status: str | None = None
        self._last_compact_start_state: str | None = None
        self._last_compact_stop_state: str | None = None
        self._last_profile_text: str | None = None
        self._last_profile_visible: bool | None = None
        self._last_preview_badge: tuple[int, bool, str, str] | None = None
        self._clean_shell = False
        self._on_clean_status_cb: Callable[..., Any] | None = None
        self._on_clean_layout_cb: Callable[[str], Any] | None = None
        self._on_clean_profile_color_cb: Callable[[str], Any] | None = None

    def init_vars(
        self,
        *,
        layout_mode: Any,
        profile_color: Any,
        arrangement: Any,
        show_tabs_pane: Any,
        show_log_pane: Any,
    ) -> None:
        """Window 側の Tk 変数束（設定値と結び付く）を受け取る。"""
        self.layout_mode = layout_mode
        self.profile_color = profile_color
        self.arrangement = arrangement
        self.show_tabs_pane = show_tabs_pane
        self.show_log_pane = show_log_pane

    def build(self) -> None:
        """レイアウト切替の対象になる部品（色帯・実行バー・状態バー）を組む。"""
        root = self._root_provider()
        self.profile_band = tk.Frame(root, height=6)
        self.profile_band.pack_propagate(False)

        parent = self._preview_area_provider() or self._camera_lf_provider()
        self.compact_bar = ttk.Frame(parent)

        self.compact_chip = tk.Frame(self.compact_bar, width=_COMPACT_CHIP_WIDTH)
        self.compact_chip.pack_propagate(False)
        self.compact_chip.pack(side="left", fill="y", padx=_CHIP_PAD_X)

        self.compact_profile_label = ttk.Label(self.compact_bar, text="")
        self.compact_profile_label.pack(side="left")

        self.compact_status = tk.StringVar(value="")
        self._compact_status_label = ttk.Label(
            self.compact_bar, textvariable=self.compact_status
        )
        self._compact_status_label.pack(side="left", padx=(6, 0))

        self.compact_pause = ttk.Button(
            self.compact_bar,
            text="一時停止",
            command=lambda: self._invoke_button(self._pause_button_provider()),
        )
        self.compact_pause.pack(side="right", padx=(2, 0))
        self.compact_stop = ttk.Button(
            self.compact_bar,
            text="停止",
            command=self._on_stop_play,
        )
        self.compact_stop.pack(side="right", padx=(2, 0))
        self.compact_start = ttk.Button(
            self.compact_bar,
            text="開始",
            command=lambda: self._invoke_button(self._start_button_provider()),
        )
        self.compact_start.pack(side="right", padx=(2, 0))
        self._tooltips = [
            Tooltip(self.compact_start, "コマンドを開始 / 停止 (F6 / Esc)"),
            Tooltip(self.compact_pause, "コマンドを一時停止 / 再開 (F7)"),
        ]
        ttk.Button(
            self.compact_bar, text="選択...", command=self._on_open_command_palette
        ).pack(side="right", padx=2)

        self.status_bar = ttk.Frame(root, style="Status.TFrame", padding=(8, 2))
        self.status_divider = tk.Frame(root, height=1, bd=0, highlightthickness=0)
        self.status_state = tk.StringVar(value="")
        self.status_device = tk.StringVar(value="送信先: 未接続")
        self.status_input = tk.StringVar(value="手動入力: 停止（入力なし）")
        self.status_bcon = tk.StringVar(value="Pico↔Switch: 不明")
        if self.status_camera is None:
            self.status_camera = tk.StringVar(value="")
        self.status_fps = tk.StringVar(value="")
        self._status_vars = {
            "state": self.status_state,
            "target": self.status_device,
            "input": self.status_input,
            "bcon": self.status_bcon,
            "camera": self.status_camera,
            "fps": self.status_fps,
        }
        default_items = set(_DEFAULT_STATUS_ITEMS.split(","))
        self.status_item_vars = {
            key: tk.BooleanVar(value=key in default_items) for key, _ in STATUS_ITEMS
        }
        self._status_labels = {}
        self._status_seps = {}
        self._status_hidden = set()
        for key, _label in STATUS_ITEMS:
            self._status_labels[key] = ttk.Label(
                self.status_bar,
                textvariable=self._status_vars[key],
                style="Status.TLabel",
            )
            self._status_seps[key] = ttk.Separator(self.status_bar, orient="vertical")
        self._status_items_loaded = False
        self._repack_status_items()
        self.apply_theme_colors()

        try:
            root.bind("<Configure>", self._on_root_configure, add="+")
        except tk.TclError:
            pass

    @staticmethod
    def _invoke_button(btn: Any) -> None:
        if btn is not None:
            btn.invoke()

    def _dpi_factor(self) -> float:
        try:
            return max(
                1.0, round(float(self._root_provider().winfo_fpixels("1i"))) / 96.0
            )
        except (AttributeError, tk.TclError, ValueError):
            return 1.0

    def _logical_width(self) -> float:
        root = self._root_provider()
        if root is None:
            return 0.0
        width = float(root.winfo_width())
        factor = self._dpi_factor()
        return width / factor if factor > 0 else 0.0

    def _tabs_right_fallback_needed(self) -> bool:
        if self.arrangement is None or str(self.arrangement.get()) != "tabs_right":
            self._tabs_right_fallback = False
            return False
        width = self._logical_width()
        if width <= 0:
            return self._tabs_right_fallback
        state: bool | None = self._tabs_right_fallback
        if state is None:
            state = width < 800
        elif state and width >= 840:
            state = False
        elif not state and width < 800:
            state = True
        self._tabs_right_fallback = state
        return bool(state)

    def _on_root_configure(self, event: Any = None) -> None:
        root = self._root_provider()
        if event is not None and getattr(event, "widget", None) is not root:
            return
        if self.arrangement is None or str(self.arrangement.get()) != "tabs_right":
            return
        state = self._tabs_right_fallback_needed()
        if state != self._auto_layout_state:
            self._auto_layout_state = state
            if root is not None:
                root.after_idle(self.apply_layout)

    def _repack_status_items(self) -> None:
        for widget in self._status_labels.values():
            widget.pack_forget()
        for sep in self._status_seps.values():
            sep.pack_forget()
        first = True
        for key, _label in STATUS_ITEMS:
            try:
                if not self.status_item_vars[key].get():
                    continue
            except Exception:
                continue
            if key in self._status_hidden:
                continue
            if not first:
                try:
                    self._status_seps[key].pack(side="left", fill="y", padx=8)
                except Exception:
                    pass
            try:
                self._status_labels[key].pack(side="left")
            except Exception:
                pass
            first = False

    def _sync_status_items(self) -> None:
        if self._status_items_loaded:
            return
        settings = self._settings_provider()
        text = ""
        try:
            text = str(settings.status_items.get()) if settings is not None else ""
        except Exception:
            text = ""
        if not text:
            text = _DEFAULT_STATUS_ITEMS
        enabled = {part.strip() for part in text.split(",") if part.strip()}
        for key, _label in STATUS_ITEMS:
            try:
                self.status_item_vars[key].set(key in enabled)
            except Exception:
                pass
        self._status_items_loaded = True
        self._repack_status_items()

    def applyStatusItem(self, key: str) -> None:
        """状態バーの表示項目を切り替えて保存する。"""
        if key not in self.status_item_vars:
            return
        enabled = [
            name for name, _label in STATUS_ITEMS if self.status_item_vars[name].get()
        ]
        settings = self._settings_provider()
        if settings is not None:
            try:
                settings.status_items.set(",".join(enabled))
            except Exception:
                pass
        self._repack_status_items()
        self._on_setting_changed()

    def applyLayout(self, layout: str) -> None:
        """レイアウトを選び、画面へ適用して保存する。"""
        if self.layout_mode is not None:
            self.layout_mode.set(layout if layout in LAYOUTS else LAYOUTS[0])
        self.apply_layout()
        self._on_apply_content_minsize()
        self._on_setting_changed()

    def _apply_layout(self) -> None:
        """既存呼び出し互換。"""
        self.apply_layout()

    def enable_clean_shell(
        self,
        *,
        on_status: Callable[..., Any] | None = None,
        on_layout: Callable[[str], Any] | None = None,
        on_profile_color: Callable[[str], Any] | None = None,
    ) -> None:
        """クリーンルーム UI シェル有効時に旧バー・旧バッジ描画を抑止する。"""
        self._clean_shell = True
        self._on_clean_status_cb = on_status
        self._on_clean_layout_cb = on_layout
        self._on_clean_profile_color_cb = on_profile_color

    def apply_layout(self) -> None:
        """現在のレイアウトに合わせて、部品の出し入れとプレビューを直す。"""
        self._sync_status_items()
        if getattr(self, "_clean_shell", False):
            self._on_apply_preview_layout()
            layout_val = (
                str(self.layout_mode.get())
                if self.layout_mode is not None
                else "standard"
            )
            if self._on_clean_layout_cb is not None:
                self._on_clean_layout_cb(layout_val)
            color = str(self.profile_color.get()) if self.profile_color else ""
            if self._on_clean_profile_color_cb is not None:
                self._on_clean_profile_color_cb(color)
            self.publish_status()
            return
        plan = self._layout_plan()
        camera_lf = self._camera_lf_provider()
        frame_1 = self._frame_provider()
        root = self._root_provider()
        tabs_scroll = self._tabs_scroll_provider()
        arranger = self._pane_arranger_provider()

        if plan.show_camera_controls:
            for widget in self._hidden_camera_controls:
                widget.grid()
            self._hidden_camera_controls = []
        else:
            hidden = list(self._hidden_camera_controls)
            for widget in self._camera_control_widgets():
                widget.grid_remove()
                hidden.append(widget)
            self._hidden_camera_controls = hidden
        if camera_lf is not None:
            camera_lf.config(text="カメラ" if plan.show_camera_controls else "")

        if plan.show_status_bar:
            self.status_divider.pack(side="bottom", fill="x", before=frame_1)
            self.status_bar.pack(side="bottom", fill="x", before=self.status_divider)
        else:
            self.status_bar.pack_forget()
            self.status_divider.pack_forget()

        if getattr(self, "_clean_shell", False):
            return
        header = self._header_provider()
        if header is not None:
            layout_val = str(self.layout_mode.get()) if self.layout_mode else "standard"
            header.set_compact(layout_val == "compact")
            if layout_val == "standard":
                header.pack(side="top", fill="x", before=frame_1)
            else:
                header.pack_forget()

        arrangement_val = str(self.arrangement.get()) if self.arrangement else ""
        show_exec_bar = bool(plan.show_compact_bar) or (
            plan.show_tabs and arrangement_val == "tabs_right"
        )
        self._exec_bar_minimal = show_exec_bar and not plan.show_compact_bar
        if show_exec_bar:
            self.compact_bar.grid(column=0, row=1, sticky="ew")
        else:
            self.compact_bar.grid_remove()

        self._on_apply_preview_layout()

        requested = arrangement_val
        effective = requested
        auto_hide_log = False
        if requested == "tabs_right" and self._tabs_right_fallback_needed():
            effective = "log_right"
            auto_hide_log = True
        self._effective_arrangement = effective
        self._on_set_log_pin_tab_mode(effective == "tabs_right")
        if tabs_scroll is not None:
            if effective == "tabs_right":
                factor = self._dpi_factor()
                tabs_scroll.configure(width=round(415 * max(factor, 1.0)))
            else:
                tabs_scroll.configure(width=0)
        tree = arrangement_tree(
            effective,
            show_tabs=plan.show_tabs
            and bool(self.show_tabs_pane.get() if self.show_tabs_pane else True),
            show_log=plan.show_log
            and bool(self.show_log_pane.get() if self.show_log_pane else True)
            and not auto_hide_log,
            stretch=bool(plan.preview.stretch),
        )
        if arranger is not None:
            arranger.apply(tree)
            if effective == "tabs_right":
                try:
                    total_w = int(frame_1.winfo_width())
                except (AttributeError, tk.TclError):
                    total_w = 0
                factor = self._dpi_factor()
                target = round(415 * max(factor, 1.0)) + 10
                if total_w > target * 2:
                    ratio = (total_w - target) / total_w
                    arranger.sash_ratios["H[V[preview,log],tabs]"] = [ratio]
                arranger.restore_sashes()
                if root is not None:
                    root.after_idle(self._apply_tabs_right_split)
                    root.after(120, self._apply_tabs_right_split)

        color = str(self.profile_color.get()) if self.profile_color else ""
        self._apply_profile_color_widgets(color)
        self.publish_status()

    def applyArrangement(self, arrangement: str) -> None:
        if self.arrangement is not None:
            self.arrangement.set(normalize_arrangement(arrangement))
        self._relayout_and_save()

    def setPaneVisible(self, name: str, visible: bool) -> None:
        var = {"tabs": self.show_tabs_pane, "log": self.show_log_pane}.get(name)
        if var is None:
            return
        var.set(bool(visible))
        self._relayout_and_save()

    def resetPaneSashes(self) -> None:
        arranger = self._pane_arranger_provider()
        if arranger is not None:
            arranger.reset_sashes()
        self._on_setting_changed()

    def _relayout_and_save(self) -> None:
        self.apply_layout()
        self._on_apply_content_minsize()
        self._on_setting_changed()

    def _apply_tabs_right_split(self) -> None:
        if self._effective_arrangement != "tabs_right":
            return
        if self._tabs_right_log_locked:
            return
        arranger = self._pane_arranger_provider()
        log_area = self._log_area_provider()
        camera_lf = self._camera_lf_provider()
        preview = self._preview_provider()
        if arranger is None or log_area is None or preview is None or camera_lf is None:
            return
        pane = arranger.pane_for("V[preview,log]")
        if pane is None or len(pane.panes()) < 2:
            return
        if not log_area.winfo_ismapped():
            return
        total = int(pane.winfo_height())
        if total <= 1:
            return
        if self._tabs_right_sash_pane is not pane:
            try:
                pane.bind("<ButtonRelease-1>", self._on_tabs_right_sash_drag, add="+")
                self._tabs_right_sash_pane = pane
            except tk.TclError:
                pass
        chrome = max(0, camera_lf.winfo_height() - preview.winfo_height())
        bar = (
            self.compact_bar.winfo_height() if self.compact_bar.winfo_ismapped() else 0
        )
        factor = self._dpi_factor()
        log_min = round((250 if self._tabs_right_pin_open else 148) * max(factor, 1.0))
        width = max(1, preview.winfo_width())
        video_h = min(width * 9 / 16, total - chrome - bar - log_min)
        video_h = max(80, video_h)
        desired_log = max(log_min, total - (chrome + video_h + bar))
        pane.sashpos(0, max(1, round(total - desired_log)))

    def _on_tabs_right_sash_drag(self, _event: Any = None) -> None:
        self._tabs_right_log_locked = True

    def on_log_pin_visibility(self, opened: bool) -> None:
        if self._effective_arrangement != "tabs_right":
            return
        self._tabs_right_pin_open = bool(opened)
        root = self._root_provider()
        if root is not None:
            root.after_idle(self._apply_tabs_right_split)
            root.after(100, self._apply_tabs_right_split)

    def _layout_plan(self) -> Any:
        return layout_plan(
            str(self.layout_mode.get()) if self.layout_mode else "standard",
            str(self._show_mode_getter()),
            str(self._show_size_getter()),
        )

    def _camera_control_widgets(self) -> list[Any]:
        camera_lf = self._camera_lf_provider()
        if camera_lf is None:
            return []
        keep = {id(self._preview_provider()), id(self.compact_bar)}
        return [w for w in camera_lf.grid_slaves() if id(w) not in keep]

    # ------------------------------------------------------------------
    # 状態表示の配信（C901 解消のため責務別に分割）
    # ------------------------------------------------------------------

    def publish_status(self) -> None:
        """実行状態の 1 行を、状態バー・コンパクトバー・プレビューバッジへ配る。"""
        serial = self._serial_provider()
        if serial is None:
            return
        connection = serial.connection_snapshot()
        runner = self._runner_provider()
        state = {
            "running_command": str(self._running_command_getter()),
            "paused": bool(self._paused_getter()),
            "stop_waited_ms": int(getattr(runner, "stop_waited", 0)),
            "connection": connection,
        }
        profile = str(self._profile_getter())
        view = status_view(profile=profile, **state)
        bar_view = status_view(profile="", **state)

        self._update_status_bar(serial, connection, bar_view.text)
        self._update_compact_bar(bar_view, profile)
        self._update_preview_badge(view)
        if getattr(self, "_clean_shell", False):
            if self._on_clean_status_cb is not None:
                cmd_state = self._command_state_snapshot()
                self._on_clean_status_cb(
                    bar_view=bar_view,
                    connection=connection,
                    cmd_state=cmd_state,
                    device_text=self._format_device_text(connection),
                    selected_command=str(self._selected_command_getter() or ""),
                )
            preview = self._preview_provider()
            if preview is not None and self._last_preview_badge != (
                id(preview),
                False,
                "",
                "",
            ):
                self._last_preview_badge = (id(preview), False, "", "")
                try:
                    preview.clearBadge()
                except Exception:
                    pass
            return
        header = self._header_provider()
        if header is not None:
            start_btn = self._start_button_provider()
            cmd_state = self._command_state_snapshot()
            raw_start_state = (
                str(start_btn["state"]) if start_btn is not None else "normal"
            )
            start_enabled = raw_start_state != "disabled"
            header.update_status(
                kind=bar_view.kind,
                text=bar_view.text,
                is_busy=cmd_state.is_busy,
                is_paused=cmd_state.is_paused,
                start_enabled=start_enabled,
            )

    def _publish_status(self) -> None:
        """既存呼び出し互換。"""
        self.publish_status()

    def _update_status_bar(self, serial: Any, connection: Any, state_text: str) -> None:
        if self.status_state is None:
            return
        if self._last_status_state != state_text:
            self._last_status_state = state_text
            self.status_state.set(state_text)

        device_text = self._format_device_text(connection)
        if self._last_status_device != device_text:
            self._last_status_device = device_text
            if self.status_device is not None:
                self.status_device.set(device_text)

        if self.status_bcon is not None:
            bcon_text = self._format_bcon_text(connection)
            if self._last_status_bcon != bcon_text:
                self._last_status_bcon = bcon_text
                self.status_bcon.set(bcon_text)

        self._update_hidden_status_items(serial, connection)

    @staticmethod
    def _format_device_text(connection: Any) -> str:
        if connection.phase == "failed":
            return "送信先: 接続失敗"
        if connection.phase == "opening":
            return "送信先: 接続処理中"
        if connection.port_name and connection.opened:
            transport = connection.transport_name
            name = transport_display_name(transport) if transport else "不明"
            return f"送信先: {connection.port_name} / {name}"
        return "送信先: 未接続"

    @staticmethod
    def _format_bcon_text(connection: Any) -> str:
        if not connection.opened or connection.status is None:
            return "Pico↔Switch: 不明"
        flags = int(connection.status[0])
        mode = "有線" if flags & _STATUS_FLAG_WIRED else "無線"
        stale = (
            connection.status_received_at is not None
            and time.monotonic() - connection.status_received_at > 3.0
        )
        return f"Pico↔Switch: {mode}" + ("（更新停止）" if stale else "")

    def _update_hidden_status_items(self, serial: Any, connection: Any) -> None:
        hidden: set[str] = set()
        transport = connection.transport_name or self._read_transport_name()
        uses_bcon = getattr(serial, "uses_bcon", None)
        if transport and callable(uses_bcon) and not uses_bcon(transport):
            hidden.add("bcon")
        if not connection.opened or connection.phase != "ready":
            hidden.add("input")
        if self.status_fps is not None and not str(self.status_fps.get()).strip():
            hidden.add("fps")
        if hidden != self._status_hidden:
            self._status_hidden = hidden
            self._repack_status_items()

    def _read_transport_name(self) -> str:
        try:
            return str(self._transport_name_getter())
        except tk.TclError:
            return ""

    def _update_compact_bar(self, bar_view: Any, profile: str) -> None:
        if self.compact_status is not None:
            if bar_view.kind in {"running", "paused", "stopping"}:
                exec_text = bar_view.text
            else:
                name = str(self._selected_command_getter() or "")
                exec_text = "待機中" + (f" · {name}" if name else "")
            if self._last_compact_status != exec_text:
                self._last_compact_status = exec_text
                self.compact_status.set(exec_text)
            start_btn = self._start_button_provider()
            pause_btn = self._pause_button_provider()
            self._mirror_button(self.compact_pause, pause_btn)
            cmd_state = self._command_state_snapshot()
            running = cmd_state.is_busy
            raw_start_state = (
                str(start_btn["state"]) if start_btn is not None else "normal"
            )
            start_state = "disabled" if running else raw_start_state
            if self._last_compact_start_state != start_state:
                self._last_compact_start_state = start_state
                if self.compact_start is not None:
                    self.compact_start.configure(text="開始", state=start_state)
            stop_state = "normal" if running else "disabled"
            if self._last_compact_stop_state != stop_state:
                self._last_compact_stop_state = stop_state
                if self.compact_stop is not None:
                    self.compact_stop.configure(state=stop_state)

        profile_label = self.compact_profile_label
        if profile_label is not None:
            if self._last_profile_text != profile:
                self._last_profile_text = profile
                profile_label.config(text=profile)
            show_profile = bool(profile and not self._exec_bar_minimal)
            if self._last_profile_visible != show_profile:
                self._last_profile_visible = show_profile
                if show_profile:
                    profile_label.pack(side="left", before=self._compact_status_label)
                else:
                    profile_label.pack_forget()

    def _update_preview_badge(self, view: Any) -> None:
        if getattr(self, "_clean_shell", False):
            return
        preview = self._preview_provider()
        if preview is None:
            return
        if self._layout_plan().show_badge:
            badge_key = (id(preview), True, view.text, BADGE_COLORS[view.kind])
            if self._last_preview_badge != badge_key:
                self._last_preview_badge = badge_key
                preview.setBadge(view.text, BADGE_COLORS[view.kind])
        else:
            badge_key = (id(preview), False, "", "")
            if self._last_preview_badge != badge_key:
                self._last_preview_badge = badge_key
                preview.clearBadge()

    def _command_state_snapshot(self) -> CommandStateSnapshot:
        runner = self._runner_provider()
        is_busy_fn = getattr(runner, "is_busy", None)
        command_name = str(self._running_command_getter() or "")
        is_busy = bool(is_busy_fn()) if callable(is_busy_fn) else bool(command_name)
        return CommandStateSnapshot(
            is_busy=is_busy,
            is_paused=bool(self._paused_getter()),
            command_name=command_name,
            stop_waited=int(getattr(runner, "stop_waited", 0) or 0),
        )

    def publishVideoStats(self, shown_fps: float) -> None:
        if self.status_fps is not None:
            fps_text = f"表示 {shown_fps:.1f} fps"
            if self._last_status_fps != fps_text:
                self._last_status_fps = fps_text
                self.status_fps.set(fps_text)
            if (
                not getattr(self, "_clean_shell", False)
                and "fps" in self._status_hidden
            ):
                self._status_hidden.discard("fps")
                self._repack_status_items()

    @staticmethod
    def _mirror_button(target: Any, source: Any) -> None:
        if target is None or source is None:
            return
        for option in ("text", "state"):
            try:
                val = source[option]
                try:
                    cur = target[option]
                except KeyError:
                    cur = None
                if cur is None or str(cur) != str(val):
                    target[option] = val
            except Exception:
                pass

    def applyProfileColor(self, color: str) -> None:
        value = normalize_profile_color(color)
        if self.profile_color is not None:
            self.profile_color.set(value)
        self._apply_profile_color_widgets(value)
        self._on_setting_changed()

    def apply_theme_colors(self) -> None:
        """非 ttk 部品（区切り線など）へ現在テーマの色を反映する。"""
        tm = self._theme_manager_provider()
        if tm is None:
            return
        p = tm.palette
        divider = getattr(self, "status_divider", None)
        if divider is not None:
            try:
                divider.configure(background=p["border"])
            except tk.TclError:
                pass

    def _apply_profile_color_widgets(self, color: str) -> None:
        frame_1 = self._frame_provider()
        if getattr(self, "_clean_shell", False):
            if self._on_clean_profile_color_cb is not None:
                self._on_clean_profile_color_cb(color)
            return
        header = self._header_provider()
        if header is not None:
            header.set_profile(str(self._profile_getter()), color)
        layout_val = str(self.layout_mode.get()) if self.layout_mode else "standard"
        band = self.profile_band
        if band is not None:
            if color and not (header is not None and layout_val == "standard"):
                band.config(background=color)
                band.pack(side="top", fill="x", before=frame_1)
            else:
                band.pack_forget()

        chip = self.compact_chip
        if chip is not None:
            if color and not self._exec_bar_minimal:
                chip.config(background=color)
                label = self.compact_profile_label
                anchor = label if label.winfo_manager() else self._compact_status_label
                chip.pack(side="left", fill="y", padx=_CHIP_PAD_X, before=anchor)
            else:
                chip.pack_forget()
