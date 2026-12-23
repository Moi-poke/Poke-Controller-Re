#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audio_panel.py - 音声枠の組み立てと音声操作を受け持つ独立 UI パネル。"""

from __future__ import annotations

import math
import threading
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from loguru import logger
from pokecon.domain.AudioCapture import audio_available, parse_display
from pokecon.ui.widgets.combo_fit import fit_combo_width
from pokecon.ui.widgets.tab_fit import TabFit
from pokecon.ui.widgets.tooltip import Tooltip

METER_INTERVAL_MS = 200
# 機器名は長い（'22: HDMI/Line In (2- Live Gamer EXTREME 3) [est. 12ms]'）。
# 全部入る幅にするとタブを押し広げるので上限で止め、伸びる列で見せる。
_DEVICE_FIT = {"min_chars": 16, "max_chars": 20}


def format_volume_label(value: Any) -> str:
    """音量表示を作る。線形の割合にdB換算を添える。

    スライダーは取込波形への線形倍率（1.0=等倍・約0dB）であり、
    知覚上の等間隔ではない。80%は約-1.9dBである。
    """
    try:
        ratio = max(0.0, min(float(value), 1.0))
    except (TypeError, ValueError):
        ratio = 0.0
    pct = int(round(ratio * 100.0))
    if ratio <= 0.0:
        return f"{pct}% (-∞ dB)"
    return f"{pct}% ({20.0 * math.log10(ratio):.1f} dB)"


class AudioPanel:
    """音声タブの独立コンポジション用パネル（PanelHostProxy 非依存）。"""

    def __init__(
        self,
        *,
        audio_service_provider: Callable[[], Any],
        settings_provider: Callable[[], Any],
        root_provider: Callable[[], Any] = lambda: None,
        camera_name_getter: Callable[[], str] = lambda: "",
        on_setting_changed: Callable[[], Any] = lambda: None,
        is_closing: Callable[[], bool] = lambda: False,
    ) -> None:
        self._audio_service_provider = audio_service_provider
        self._settings_provider = settings_provider
        self._root_provider = root_provider
        self._camera_name_getter = camera_name_getter
        self._on_setting_changed = on_setting_changed
        self._is_closing = is_closing

        self.tab_audio: Any = None
        self.audio_lf: Any = None
        self.audio_input_cb: Any = None
        self.audio_output_cb: Any = None
        self.audio_input_name: Any = None
        self.audio_output_name: Any = None
        self._audio_input_tip: Any = None
        self._audio_output_tip: Any = None
        self.audio_monitor: Any = None
        self.audio_volume: Any = None
        self.audio_level: Any = None
        self.audio_latency: Any = None
        self.audio_reload_button: Any = None
        self.audio_volume_scale: Any = None
        self.audio_volume_label: Any = None
        self._audio_tab_fit: TabFit | None = None
        self._audio_meter_after_id: Any = None
        self._probe_thread: threading.Thread | None = None
        self._probe_done: threading.Event | bool = False
        self._probe_after_id: Any = None
        self._last_audio_level: str | None = None
        self._meter_canvas: tk.Canvas | None = None
        self._meter_bars: list[int] = []
        self._meter_palette: dict[str, str] | None = None
        self._closed = False

    def build(
        self,
        tab_audio: Any,
        *,
        viewport: Any = None,
        min_height: int = 280,
    ) -> ttk.Frame:
        """音声タブの UI を組み立てる。"""
        self.tab_audio = tab_audio
        self.audio_lf = ttk.Frame(tab_audio, padding=(6, 4))
        self.audio_input_name = tk.StringVar()
        self.audio_output_name = tk.StringVar()
        self.audio_monitor = tk.BooleanVar()
        self.audio_volume = tk.DoubleVar()
        self.audio_level = tk.StringVar(value="--")
        self.audio_latency = tk.StringVar(value="推定 --")
        self.audio_lf.columnconfigure(0, weight=1)

        # 枠線の箱はやめ、項目名を入力欄の上へ置く。狭い幅でも機器名と
        # 再読み込みが切れないよう、1 列で並べる。
        in_head = ttk.Frame(self.audio_lf)
        in_head.grid(row=0, column=0, sticky="ew")
        in_head.columnconfigure(0, weight=1)
        ttk.Label(in_head, text="入力").grid(row=0, column=0, sticky="w")
        self.audio_reload_button = ttk.Button(
            in_head, text="再読み込み", command=self.reloadAudio
        )
        self.audio_reload_button.grid(row=0, column=1, sticky="e", padx=(6, 0))
        Tooltip(self.audio_reload_button, "音声デバイスを開き直す")
        self.audio_input_cb = ttk.Combobox(
            self.audio_lf,
            textvariable=self.audio_input_name,
            width=20,
            state="readonly",
        )
        self.audio_input_cb.grid(row=1, column=0, sticky="ew")
        self.audio_input_cb.bind(
            "<<ComboboxSelected>>", self._onAudioInputSelected, add=""
        )

        ttk.Label(self.audio_lf, text="出力").grid(
            row=2, column=0, sticky="w", pady=(6, 0)
        )
        self.audio_output_cb = ttk.Combobox(
            self.audio_lf,
            textvariable=self.audio_output_name,
            width=20,
            state="readonly",
        )
        self.audio_output_cb.grid(row=3, column=0, sticky="ew")
        self.audio_output_cb.bind(
            "<<ComboboxSelected>>", self._onAudioOutputSelected, add=""
        )
        monitor = ttk.Checkbutton(
            self.audio_lf,
            text="モニター（入力を出力へ流す）",
            variable=self.audio_monitor,
            command=self._onMonitorToggled,
        )
        monitor.grid(row=4, column=0, sticky="w", pady=(2, 0))
        Tooltip(monitor, "入力を出力へ流して耳で確認する")

        self._audio_input_tip = Tooltip(self.audio_input_cb, "")
        self._audio_output_tip = Tooltip(self.audio_output_cb, "")
        self.audio_input_name.trace_add(
            "write", lambda *_: self._refresh_audio_name_tooltips()
        )
        self.audio_output_name.trace_add(
            "write", lambda *_: self._refresh_audio_name_tooltips()
        )
        self._refresh_audio_name_tooltips()

        vol_head = ttk.Frame(self.audio_lf)
        vol_head.grid(row=5, column=0, sticky="ew", pady=(6, 0))
        vol_head.columnconfigure(0, weight=1)
        ttk.Label(vol_head, text="音量").grid(row=0, column=0, sticky="w")
        self.audio_volume_label = ttk.Label(vol_head, text="80%", width=15)
        self.audio_volume_label.grid(row=0, column=1, sticky="e")
        self.audio_volume_scale = ttk.Scale(
            self.audio_lf,
            from_=0.0,
            to=1.0,
            variable=self.audio_volume,
            command=lambda _value: self._update_volume_label(),
        )
        self.audio_volume_scale.grid(row=6, column=0, sticky="ew")
        self.audio_volume_scale.bind(
            "<ButtonRelease-1>", self._onVolumeReleased, add=""
        )

        ttk.Label(self.audio_lf, text="レベル").grid(
            row=7, column=0, sticky="w", pady=(6, 0)
        )
        measure = ttk.Frame(self.audio_lf)
        measure.grid(row=8, column=0, sticky="ew")
        measure.columnconfigure(0, weight=1)
        self._meter_canvas = tk.Canvas(
            measure,
            width=114,
            height=12,
            bd=0,
            highlightthickness=0,
            background="#E2E8F0",
        )
        self._meter_canvas.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self._meter_bars = []
        for idx in range(16):
            x0 = idx * 7 + 1
            bar_id = self._meter_canvas.create_rectangle(
                x0, 1, x0 + 5, 11, fill="#CBD5E1", outline=""
            )
            self._meter_bars.append(bar_id)
        ttk.Label(measure, textvariable=self.audio_level, width=5).grid(
            row=0, column=1, sticky="e"
        )
        ttk.Label(self.audio_lf, textvariable=self.audio_latency).grid(
            row=9, column=0, sticky="e", pady=(2, 0)
        )
        self._audio_tab_fit = TabFit(
            tab_audio, self.audio_lf, viewport, min_height=min_height
        )
        return self.audio_lf

    def apply_theme(self, palette: dict[str, str], _mode: str) -> None:
        """テーマパレットをレベルメーター Canvas へ反映する。"""
        self._meter_palette = palette
        canvas = self._meter_canvas
        if canvas is not None:
            try:
                canvas.configure(background=palette["meter_bg"])
                empty = palette["meter_empty"]
                for bar_id in self._meter_bars:
                    canvas.itemconfigure(bar_id, fill=empty)
            except tk.TclError:
                pass

    def _refreshAudioDevices(self) -> None:
        """入出力の候補を流し込む。速い列挙を即出しし、開ける物だけ裏で絞る。"""
        service = self._audio_service_provider()
        try:
            inputs = service.list_inputs()
        except Exception as e:
            logger.warning(f"音声入力の列挙に失敗しました: {e}")
            inputs = []
        try:
            outputs = service.list_outputs()
        except Exception as e:
            logger.warning(f"音声出力の列挙に失敗しました: {e}")
            outputs = []
        self.audio_input_cb["values"] = inputs
        fit_combo_width(self.audio_input_cb, **_DEVICE_FIT)
        self.audio_output_cb["values"] = outputs
        fit_combo_width(self.audio_output_cb, **_DEVICE_FIT)
        self._start_probe()

    def _start_probe(self) -> None:
        """開けるデバイスの絞り込みを裏で始める。多重起動しない。"""
        thread = self._probe_thread
        if thread is not None and thread.is_alive():
            return
        self._probe_done = threading.Event()
        service = self._audio_service_provider()

        def work() -> None:
            try:
                service.refresh_probe_cache()
            finally:
                done = self._probe_done
                if isinstance(done, threading.Event):
                    done.set()
                else:
                    self._probe_done = True

        self._probe_thread = threading.Thread(
            target=work, name="AudioProbe", daemon=True
        )
        self._probe_thread.start()
        self._poll_probe()

    def _poll_probe(self) -> None:
        """絞り込みの完了を GUI スレッドで待つ。終われば候補を置き換える。"""
        if self._closed or self._is_closing():
            return
        flag = self._probe_done
        done = flag.is_set() if isinstance(flag, threading.Event) else bool(flag)
        if done:
            self._finish_probe()
            return
        root = self._root_provider()
        if root is None:
            return
        try:
            if self._probe_after_id is not None:
                root.after_cancel(self._probe_after_id)
        except (tk.TclError, ValueError):
            pass
        self._probe_after_id = None
        try:
            self._probe_after_id = root.after(500, self._poll_probe)
        except tk.TclError:
            self._probe_after_id = None

    def _finish_probe(self) -> None:
        """絞り込み完了時の候補置き換え（GUIスレッド専用）。"""
        self._probe_after_id = None
        service = self._audio_service_provider()
        settings = self._settings_provider()
        try:
            inputs = service.cached_inputs()
            outputs = service.cached_outputs()
            if inputs:
                self.audio_input_cb["values"] = inputs
                fit_combo_width(self.audio_input_cb, **_DEVICE_FIT)
                self._restore_selection(
                    self.audio_input_cb,
                    self.audio_input_name,
                    settings.audio_input.get(),
                    inputs,
                )
            if outputs:
                self.audio_output_cb["values"] = outputs
                fit_combo_width(self.audio_output_cb, **_DEVICE_FIT)
                self._restore_selection(
                    self.audio_output_cb,
                    self.audio_output_name,
                    settings.audio_output.get(),
                    outputs,
                )
            self._update_latency_label()
        except tk.TclError:
            return

    @staticmethod
    def _restore_selection(
        combobox: Any, var: Any, spec: str, values: list[str]
    ) -> None:
        """絞り込み後も選んでいた物が残っていれば表示を寄せる。"""
        current = var.get()
        if current in values:
            return
        want = str(spec).strip()
        hit = ""
        for display in values:
            if display == want:
                hit = display
                break
            if want.isdigit() and parse_display(display) == int(want):
                hit = display
                break
        if not hit:
            return
        var.set(hit)
        try:
            combobox.set(hit)
        except tk.TclError:
            pass

    def start(self) -> None:
        """入力を開き、候補・メーターを回し始める。失敗はログだけ。"""
        self._closed = False
        self._refreshAudioDevices()
        service = self._audio_service_provider()
        settings = self._settings_provider()
        spec = settings.audio_input.get()
        auto = ""
        if not spec.strip():
            try:
                auto = service.auto_input(self._camera_name_getter())
            except Exception as e:
                logger.debug(f"取込口の自動選択に失敗しました: {e}")
            if auto:
                spec = auto
        opened = service.open(spec)
        if not opened:
            try:
                missing = not audio_available() and (
                    getattr(service.capture, "_factory", None) is None
                )
            except Exception:
                missing = False
            if missing:
                logger.debug("音声バックエンドがないため取込なしで起動します")
            else:
                print(f"音声入力を開けませんでした: {spec or '既定の入力'}")
        self.apply_settings(settings)
        if opened:
            self._ensure_monitor_running()
        if auto:
            self.audio_input_name.set(service.display_input(auto))
            self._update_latency_label()
        self._schedule_meter()

    def apply_settings(self, settings: Any) -> None:
        """設定値を画面へ流し込む（起動時と設定読込後のみ）。"""
        service = self._audio_service_provider()
        self.audio_input_name.set(service.display_input(settings.audio_input.get()))
        self.audio_output_name.set(service.display_output(settings.audio_output.get()))
        self.audio_monitor.set(settings.audio_monitor_enabled.get())
        self.audio_volume.set(settings.audio_monitor_volume.get())
        self._update_volume_label()
        self._update_latency_label()

    def collect_settings(self, settings: Any) -> None:
        """画面の現在値を設定オブジェクトへ書き戻す。"""
        if self.audio_input_name is None:
            return
        settings.audio_input.set(self._selected_index(self.audio_input_name.get()))
        settings.audio_output.set(self._selected_index(self.audio_output_name.get()))
        settings.audio_monitor_enabled.set(self.audio_monitor.get())
        settings.audio_monitor_volume.set(self.audio_volume.get())

    def _update_latency_label(self) -> None:
        """選択中ペアの推定遅延を表示する。不明は -- のまま。"""
        service = self._audio_service_provider()
        try:
            est_in, est_out = service.pair_est(
                self._selected_index(self.audio_input_name.get()),
                self._selected_index(self.audio_output_name.get()),
            )
        except Exception:
            return
        left = f"in {est_in:.0f}ms" if est_in >= 0 else "in --"
        right = f"out {est_out:.0f}ms" if est_out >= 0 else "out --"
        self.audio_latency.set(f"推定 {left}＋{right}")

    def _selected_index(self, display: str) -> str:
        """表示名（"番号: 名前"）から保存用の番号を取り出す。"""
        index = parse_display(display)
        return str(index) if index is not None else display

    def _refresh_audio_name_tooltips(self, _event: Any = None) -> None:
        """入力・出力の長い名前を、切らずに吹き出しで読めるようにする。"""
        try:
            self._audio_input_tip.text = str(self.audio_input_name.get())
            self._audio_output_tip.text = str(self.audio_output_name.get())
        except Exception:
            pass

    def _onAudioInputSelected(self, *event: Any) -> None:
        service = self._audio_service_provider()
        settings = self._settings_provider()
        display = self.audio_input_name.get()
        spec = self._selected_index(display)
        if service.reopen(spec):
            settings.audio_input.set(spec)
            self._update_latency_label()
            self._on_setting_changed()
            self._ensure_monitor_running()
        else:
            print(f"音声入力を開けませんでした: {display}")

    def _ensure_monitor_running(self) -> None:
        """ON表示のモニタが実際に鳴っているようにする。"""
        if not bool(self.audio_monitor.get()):
            return
        service = self._audio_service_provider()
        out = self.audio_output_name.get()
        spec = self._selected_index(out)
        try:
            vol = float(self.audio_volume.get())
        except (TypeError, ValueError):
            vol = 0.8
        if not service.set_monitor(True, spec, vol):
            self.audio_monitor.set(False)

    def _onAudioOutputSelected(self, *event: Any) -> None:
        """再生中に出力を変えたら新デバイスで開き直す（失敗時は元に戻す）。"""
        service = self._audio_service_provider()
        settings = self._settings_provider()
        out = self.audio_output_name.get()
        spec = self._selected_index(out)
        capture = getattr(service, "capture", None)
        if capture is None or not capture.isMonitorEnabled():
            settings.audio_output.set(spec)
            self._update_latency_label()
            self._on_setting_changed()
            return
        try:
            vol = float(self.audio_volume.get())
        except (TypeError, ValueError):
            vol = 0.8
        previous = settings.audio_output.get()
        if service.set_monitor(True, spec, vol):
            settings.audio_output.set(spec)
            settings.audio_monitor_volume.set(vol)
            self._update_latency_label()
            self._on_setting_changed()
        else:
            self.audio_output_name.set(service.display_output(previous))

    def _update_volume_label(self) -> None:
        """音量バーの表示（%＋dB）を変数の値に合わせる。"""
        try:
            text = format_volume_label(self.audio_volume.get())
        except Exception:
            return
        try:
            self.audio_volume_label.config(text=text)
        except (AttributeError, tk.TclError):
            pass

    def _onVolumeReleased(self, *event: Any) -> None:
        """音量バー確定時に保存する。開き直さないため途切れない。"""
        try:
            vol = max(0.0, min(float(self.audio_volume.get()), 1.0))
        except (TypeError, ValueError):
            return
        self._update_volume_label()
        self._settings_provider().audio_monitor_volume.set(vol)
        self._audio_service_provider().set_volume(vol)
        self._on_setting_changed()

    def _onMonitorToggled(self, *event: Any) -> None:
        service = self._audio_service_provider()
        settings = self._settings_provider()
        on = bool(self.audio_monitor.get())
        out = self.audio_output_name.get()
        vol = float(self.audio_volume.get())
        spec = self._selected_index(out)
        if service.set_monitor(on, spec, vol):
            settings.audio_monitor_enabled.set(on)
            settings.audio_output.set(spec)
            settings.audio_monitor_volume.set(vol)
            self._update_latency_label()
            self._on_setting_changed()
        else:
            self.audio_monitor.set(False)

    def _schedule_meter(self) -> None:
        self._stop_meter()
        root = self._root_provider()
        if root is None:
            return
        self._audio_meter_after_id = root.after(METER_INTERVAL_MS, self._update_meter)

    def _stop_meter(self) -> None:
        after_id = self._audio_meter_after_id
        if after_id is None:
            return
        root = self._root_provider()
        if root is not None:
            try:
                root.after_cancel(after_id)
            except (tk.TclError, ValueError):
                pass
        self._audio_meter_after_id = None

    def _stop_probe_poll(self) -> None:
        after_id = self._probe_after_id
        if after_id is None:
            return
        root = self._root_provider()
        if root is not None:
            try:
                root.after_cancel(after_id)
            except (tk.TclError, ValueError):
                pass
        self._probe_after_id = None

    def _update_meter(self) -> None:
        self._audio_meter_after_id = None
        if self._closed or self._is_closing():
            return
        try:
            capture = self._audio_service_provider().capture
            peak = float(capture.peak() if capture is not None else 0.0)
            text = f"{peak:.2f}"
            if text != self._last_audio_level:
                self._last_audio_level = text
                self.audio_level.set(text)
            canvas = self._meter_canvas
            if canvas is not None and self._meter_bars:
                p = self._meter_palette
                empty = p["meter_empty"] if p else "#CBD5E1"
                ok_c = p["success"] if p else "#15803D"
                warn_c = p["warn"] if p else "#B45309"
                err_c = p["danger"] if p else "#DC2626"
                lit = round(max(0.0, min(1.0, peak)) * len(self._meter_bars))
                for idx, bar_id in enumerate(self._meter_bars):
                    if idx < lit:
                        color = ok_c if idx < 10 else (warn_c if idx < 13 else err_c)
                    else:
                        color = empty
                    canvas.itemconfigure(bar_id, fill=color)
        except Exception as e:
            logger.debug(f"レベル表示を更新できません: {e}")
        finally:
            if not self._closed and not self._is_closing():
                root = self._root_provider()
                if root is not None:
                    try:
                        self._audio_meter_after_id = root.after(
                            METER_INTERVAL_MS, self._update_meter
                        )
                    except tk.TclError:
                        pass

    def close(self) -> None:
        """音声メーターとプローブ予約を止める。二重呼び出し安全。"""
        self._closed = True
        self._stop_probe_poll()
        self._stop_meter()

    def reloadAudio(self) -> None:
        """入力を開き直す。"""
        self._refreshAudioDevices()
        self._onAudioInputSelected()
