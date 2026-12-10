"""BCON 設定 UI の共通コントローラ（セクション統合・RPC 実行・差分再描画）。"""

from __future__ import annotations

import logging
import queue
import time
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

from pokecon.domain.bcon_status import (
    CAPTURE_DEADLINE_MARGIN_S,
    COLOR_READ_FALLBACK_NOTE,
    STATUS_FLAG_WIRED,
    decode_player_save,
    format_status_block,
    pre_status_snapshot,
)
from pokecon.domain.connection_state import ConnectionSnapshot
from pokecon.domain.procon_color import describe_bcon_errcode, send_config_frame
from pokecon.domain.ui_inbox import post_latest_to_gui
from pokecon.ui.bcon.helpers import (
    BCON_FLUSH_MAX,
    COUNTERS_LOG_INTERVAL_S,
)
from pokecon.ui.bcon.sections import (
    color_section,
    danger_section,
    diag_section,
    keyboard_section,
    pairing_section,
    status_section,
)
from pokecon.ui.widgets.spacing import GAP_GROUP, GAP_ITEM, TAB_PAD_X, TAB_PAD_Y, px
from pokecon.ui.widgets.tooltip import Tooltip

_LOGGER = logging.getLogger("pokecon.ui.BconSetup")


class BconController:
    """BconSetup の中核コントローラ（6 機能セクションを束ね、差分再描画・RPC を担う）。"""

    # ライフサイクル層（BconSetup）が初期化する属性群の型宣言。
    window: Any
    _service: Any
    _command_busy: Callable[[], bool]
    _keyboard_enabled: Callable[[], bool]
    _kb_cancel: Any
    _kb_pending: Any
    _show_serial: Callable[[], None] | None
    _on_emulate_role: Callable[[int], None] | None
    _success_dispatch: Callable[[Callable[[], None]], None] | None
    _viewport: Any
    _snapshot: ConnectionSnapshot
    _unsupported: set[str]
    _color_loaded: bool
    inbox: Any
    _visible: bool
    _visibility_revision: int
    _poll_id: Any
    _embedded: bool
    _queue: Any
    _queue_dropped_total: int
    _busy: bool
    _closed: bool
    _poll_ticks: int
    _poll_drained_total: int
    _poll_last_drained: int
    _poll_last_ms: float
    _poll_max_ms: float
    _queue_max_qsize: int
    _counters_log_t: float
    _capture_saved_seen: bool
    _capture_deadline_id: Any
    _body: Any
    _col_ops: Any
    _col_info: Any
    _last_controls_key: Any
    _last_reason_key: Any
    _colors: list[Any]
    _color_entries: list[Any]
    _seconds_input: Any
    _kb_text: Any
    _kb_interval_input: Any
    _kb_focus_note: Any
    _kb_mode_note: Any
    _btn_connect: Any
    _btn_hunt: Any
    _btn_cap: Any
    _btn_beacon: Any
    _btn_reconnect: Any
    _btn_status: Any
    _btn_ping: Any
    _btn_winfo: Any
    _btn_w0: Any
    _btn_w1: Any
    _btn_e0: Any
    _btn_e1: Any
    _btn_e2: Any
    _btn_bootsel: Any
    _btn_keys: Any
    _btn_color: Any
    _btn_kb_send: Any
    _btn_kb_release: Any

    # -- UI 構築・レイアウト -----------------------------------------------

    def _build_ui(self, embedded: bool) -> None:
        """全セクションのウィジェットを構築し、初期レイアウトを整える。"""
        self._last_controls_key = None
        self._last_reason_key = None
        body = ttk.Frame(
            self.window,
            padding=(px(self.window, TAB_PAD_X), px(self.window, TAB_PAD_Y)),
        )
        self._body = body
        body.pack(fill=tk.BOTH, expand=True)
        col_ops = col_info = body
        self._col_ops = col_ops
        self._col_info = col_info
        if embedded:
            body.bind("<Configure>", lambda _e: self._reflow_columns(), add="+")
            self.window.bind("<Configure>", self._fit_viewport, add="+")
            self.window.bind("<Map>", self._fit_viewport, add="+")
            canvas = getattr(self._viewport, "canvas", None)
            if canvas is not None:
                canvas.bind("<Configure>", self._fit_viewport, add="+")
            self.window.after_idle(self._fit_viewport)

        self._build_main_group(col_ops)
        self._build_pair_group(col_ops)
        self._build_state_group(col_info)
        self._build_color_group(col_info)
        self._build_diag_group(col_info, embedded=embedded)
        self._build_keyboard_group(col_info)
        self._build_danger_group(col_info)
        self._bind_tooltips()

        if embedded:
            self._order_embedded_groups()
        self._reflow_columns()
        self._bind_release_focus()

    def _bind_tooltips(self) -> None:
        """各操作ボタンへ補足説明のツールチップを結ぶ。"""
        Tooltip(self._btn_connect, "Pico と接続し、Switch を操作できる状態にする。")
        Tooltip(
            self._btn_status,
            "Pico の状態と、接続中のコントローラ情報を表示する。",
        )
        Tooltip(self._btn_ping, "Pico との通信が通るか確認し、応答時間を表示する。")
        Tooltip(
            self._btn_cap,
            "指定した秒数だけ、実際のコントローラ操作を記録する。",
        )
        Tooltip(self._btn_beacon, "保存した操作を Pico から再生する。")
        Tooltip(self._btn_reconnect, "Switch との接続をやり直す。")
        Tooltip(
            self._btn_w1,
            "USB 接続に切り替える（Bluetooth は停止。約0.5秒後に再起動）。",
        )
        Tooltip(
            self._btn_w0,
            "Bluetooth 接続に切り替える（約0.5秒後に再起動）。",
        )
        Tooltip(
            self._btn_winfo,
            "いま USB 接続か Bluetooth 接続かを表示する。",
        )
        Tooltip(
            self._btn_e0,
            "Switch に Pro Controller として認識させる（再起動後に反映）。",
        )
        Tooltip(
            self._btn_e1,
            "Switch に Joy-Con (L) として認識させる（再起動後に反映）。",
        )
        Tooltip(
            self._btn_e2,
            "Switch に Joy-Con (R) として認識させる（再起動後に反映）。",
        )
        Tooltip(
            self._btn_bootsel,
            "ファームウェア書き込み用のモードで再起動する（COM ポートが外れる）。",
        )
        Tooltip(
            self._btn_keys,
            "無線モードで起動したときだけ、Classic リンク鍵と保存ホストを削除する。取込は残る。有線では実行できない。",
        )
        Tooltip(
            self._btn_color,
            "コントローラ本体の色を Pico に送る（プレイヤーLEDの色ではありません）。",
        )

    def _bind_release_focus(self) -> None:
        """操作部品をクリックした後、フォーカスをタブ／窓へ戻す。"""
        target = self.window

        def walk(widget: Any) -> list[Any]:
            found: list[Any] = []
            try:
                children = widget.winfo_children()
            except Exception:
                return found
            for child in children:
                found.append(child)
                found.extend(walk(child))
            return found

        def release(*_args: Any) -> None:
            try:
                target.focus_set()
            except Exception:
                pass

        for widget in walk(self._body):
            try:
                cls = widget.winfo_class()
            except Exception:
                continue
            if cls in (
                "TButton",
                "TCheckbutton",
                "TRadiobutton",
                "Button",
                "Checkbutton",
                "Radiobutton",
            ):
                widget.bind("<ButtonRelease-1>", release, add="+")
            elif cls in ("TCombobox", "Combobox"):
                widget.bind("<<ComboboxSelected>>", release, add="+")

    def _order_embedded_groups(self) -> None:
        """埋め込み 1 列の並びを固定する（状態→操作→折りたたみ）。"""
        groups = [
            getattr(self, "_grp_state", None),
            getattr(self, "_grp_main", None),
            getattr(self, "_grp_pair", None),
            getattr(self, "_grp_diag", None),
            getattr(self, "_grp_color", None),
            getattr(self, "_grp_keyboard", None),
            getattr(self, "_grp_danger", None),
        ]
        for group in groups:
            if group is not None:
                group.pack_forget()
        result = getattr(self, "_result", None)
        if result is not None:
            result.pack_forget()
        first = True
        for group in groups:
            if group is None:
                continue
            pad = 0 if first else px(self.window, GAP_GROUP)
            group.pack(fill=tk.X, pady=(pad, 0))
            first = False
            if group is getattr(self, "_grp_main", None) and result is not None:
                result.pack(fill=tk.X, pady=(px(self.window, GAP_ITEM), 0))

    def _available_width(self) -> int:
        """タブの実際に見えている幅（Notebook の内側の全タブ共通幅ではない）。"""
        viewport = getattr(self, "_viewport", None)
        try:
            canvas = getattr(viewport, "canvas", None)
            if canvas is not None:
                width = int(canvas.winfo_width())
                if width > 1:
                    vbar = getattr(viewport, "vbar", None)
                    if vbar is not None:
                        try:
                            width -= int(vbar.winfo_reqwidth())
                        except Exception:
                            pass
                    right = canvas.winfo_rootx() + width
                    avail = right - self.window.winfo_rootx() - 12
                    return max(160, min(width, avail))
        except (tk.TclError, AttributeError, TypeError):
            pass
        try:
            width = int(self.window.winfo_width())
            if width > 1:
                return max(160, width - 12)
        except (tk.TclError, AttributeError, TypeError):
            pass
        try:
            return max(160, int(self._body.winfo_width()))
        except (tk.TclError, AttributeError, TypeError):
            return 320

    def _fit_viewport(self, _event: Any = None) -> None:
        if getattr(self, "_closed", False):
            return
        self._reflow_columns()

    def _update_wrap(self, width: int) -> None:
        """1 列時のラベル折り返し幅。バー幅は常に引いた値を使う。"""
        column_w = max(160, width - px(self.window, TAB_PAD_X) * 2)
        for name in (
            "_result",
            "_summary",
            "_imu_label",
            "_vib_label",
            "_reason_label",
            "_kb_note",
            "_kb_focus_note",
            "_kb_mode_note",
        ):
            label = getattr(self, name, None)
            if label is None:
                continue
            try:
                current = int(float(label.cget("wraplength") or 0))
            except (tk.TclError, ValueError, TypeError):
                current = 0
            if abs(current - column_w) > 2:
                try:
                    label.configure(wraplength=column_w)
                except tk.TclError:
                    pass

    def _reflow_columns(self) -> None:
        """1 列レイアウトの折り返し幅を可視幅へ合わせる。"""
        self._update_wrap(self._available_width())

    # -- 共通表示ヘルパ・差分キャッシュ付き _set_busy -----------------------

    @staticmethod
    def _apply_text(widget: Any, text: str) -> None:
        if widget is None:
            return
        try:
            if str(widget.cget("text")) == text:
                return
        except Exception:
            pass
        try:
            widget.configure(text=text)
        except Exception:
            pass

    @staticmethod
    def _apply_state(widget: Any, state: str) -> None:
        try:
            if str(widget.cget("state")) == state:
                return
        except Exception:
            pass
        widget.configure(state=state)

    def _set_busy(self) -> None:
        snapshot = self._service.connection_snapshot()
        busy = bool(snapshot.operation) or self._command_busy()
        self._busy = busy
        ready = snapshot.opened and snapshot.phase == "ready" and not busy
        recovery = (
            snapshot.opened and snapshot.phase in {"ready", "failed"} and not busy
        )
        wired = bool(snapshot.status and (int(snapshot.status[0]) & STATUS_FLAG_WIRED))
        saved = len(snapshot.player_info) >= 2 and decode_player_save(
            snapshot.player_info[1]
        )
        kb_enabled = bool(self._keyboard_enabled())
        has_status = bool(snapshot.status)
        controls_key = (
            ready,
            recovery,
            wired,
            saved,
            kb_enabled,
            has_status,
            frozenset(self._unsupported),
        )
        if controls_key != self.__dict__.get("_last_controls_key"):
            self._last_controls_key = controls_key
            for name in (
                "_btn_cap",
                "_btn_reconnect",
                "_btn_status",
                "_btn_ping",
                "_btn_winfo",
                "_btn_w0",
                "_btn_w1",
                "_btn_e0",
                "_btn_e1",
                "_btn_e2",
                "_btn_bootsel",
                "_btn_keys",
                "_btn_color",
                "_btn_kb_send",
                "_btn_kb_release",
            ):
                self._apply_state(
                    getattr(self, name), tk.NORMAL if ready else tk.DISABLED
                )
            serial_btn = getattr(self, "_btn_serial", None)
            if serial_btn is not None:
                self._apply_state(serial_btn, tk.NORMAL if ready else tk.DISABLED)
            self._apply_state(
                self._btn_keys, tk.NORMAL if ready and not wired else tk.DISABLED
            )
            note = getattr(self, "_keys_note", None)
            if note is not None:
                try:
                    if wired:
                        note.grid()
                    else:
                        note.grid_remove()
                except tk.TclError:
                    pass
            self._apply_state(
                self._btn_beacon, tk.NORMAL if ready and saved else tk.DISABLED
            )
            self._apply_text(
                self._kb_focus_note,
                "キーボード操作が ON です。入力欄の外では打鍵がコントローラ操作にも送られます。"
                if kb_enabled
                else "",
            )
            self._apply_text(
                self._kb_mode_note,
                "無線モードでは Switch に届きません。"
                if has_status and not wired
                else "",
            )
            for widget in [
                self._seconds_input,
                self._kb_text,
                self._kb_interval_input,
                *self._color_entries,
            ]:
                self._apply_state(widget, tk.NORMAL if ready else tk.DISABLED)
            for widget in (self._btn_connect, self._btn_hunt):
                self._apply_state(widget, tk.NORMAL if recovery else tk.DISABLED)
            for widget in (
                getattr(self, "_btn_retry_quick", None),
                getattr(self, "_btn_hunt_quick", None),
            ):
                if widget is not None:
                    self._apply_state(widget, tk.NORMAL if recovery else tk.DISABLED)
            optional = {
                "状態確認中": (self._btn_status, self._btn_winfo),
                "疎通確認中": (self._btn_ping,),
                "BOOTSEL移行中": (self._btn_bootsel,),
                "無線切替中": (self._btn_w0,),
                "有線切替中": (self._btn_w1,),
                "種別切替中": (self._btn_e0, self._btn_e1, self._btn_e2),
                "Switch再接続要求中": (self._btn_reconnect,),
            }
            for action in self._unsupported:
                for widget in optional.get(action, ()):
                    self._apply_state(widget, tk.DISABLED)

        reason_key = (
            snapshot.opened,
            snapshot.phase,
            snapshot.operation,
            busy,
        )
        if reason_key != self.__dict__.get("_last_reason_key"):
            self._last_reason_key = reason_key
            self._update_reason(snapshot)

    def _open_serial(self) -> None:
        callback = getattr(self, "_show_serial", None)
        if callable(callback):
            callback()

    def _admit(self, *, recovery: bool = False) -> bool:
        if self._command_busy():
            self._queue.put(("log", "コマンドを停止してから変更してください。"))
            return False
        snapshot = self._service.connection_snapshot()
        if not snapshot.opened:
            self._queue.put(("log", "未接続です。シリアルタブで接続してください。"))
            return False
        if snapshot.operation:
            return False
        if snapshot.phase != "ready" and not (recovery and snapshot.phase == "failed"):
            self._queue.put(("log", "HELLO をやり直すか、速度を探してください。"))
            return False
        return True

    # -- RPC 実行・確認ダイアログ -------------------------------------------

    def _run(
        self,
        work: Callable[[Any], bool],
        label: str,
        *,
        restarts_device: bool = False,
        bootloader: bool = False,
    ) -> bool:
        if not self._admit():
            return False
        if self._service.run_bcon_operation(
            label, work, restarts_device=restarts_device, bootloader=bootloader
        ):
            self._set_busy()
            return True
        return False

    def _post_result(self, kind: str, value: Any) -> None:
        if not self._closed:
            self._queue.put((kind, value))

    def _operation_log(self, action: str | None = None) -> Callable[[str], None]:
        generation = self._service.connection_snapshot().generation

        def log(text: str) -> None:
            self._post_result("generation_log", (generation, text))
            if action and text.startswith("この通信方式は"):
                self._post_result("unsupported", (generation, action))

        return log

    def _config_result(
        self,
        transport: Any,
        what: str,
        pre_status: Any = None,
        *,
        log: Callable[[str], None] | None = None,
    ) -> bool:
        """STATUS の前後差分で拒否を判定し、粘着 errcode を失敗にしない。"""
        emit = log or self._operation_log()
        status = self._request_status(transport, emit)
        if status is None:
            return False
        errcode = int(status.get("errcode", 0)) & 0xFF
        unchanged = isinstance(pre_status, dict) and all(
            int(status.get(key, 0)) == int(pre_status.get(key, 0))
            for key in ("errcode", "err_drop", "err_crc")
        )
        if errcode == 0 or unchanged:
            sticky = "（直近errcodeは過去の記録です）" if errcode else ""
            emit(f"{what}を受け付けました。{sticky}{format_status_block(status)}")
            return True
        note = f"{what}は拒否されました（{describe_bcon_errcode(errcode)}）。"
        if int(status.get("flags", 0)) & STATUS_FLAG_WIRED and errcode in (0x10, 0x11):
            note += "先に「無線にする」で切り替え、再起動後にシリアルタブで接続してください。"
        emit(note + format_status_block(status))
        return False

    def _request_status(
        self, transport: Any, log: Callable[[str], None]
    ) -> dict[str, Any] | None:
        request = getattr(transport, "request_status", None)
        if not callable(request):
            log("この通信方式は状態確認に対応していません。")
            return None
        try:
            status = request(timeout=1.0)
        except Exception as exc:
            log(f"状態を取得できませんでした: {exc}")
            return None
        if not isinstance(status, dict):
            log("Pico から応答がありません。ポート・通信速度を確認してください。")
            return None
        try:
            for key in ("flags", "last_seq", "err_crc", "err_drop", "errcode"):
                int(status[key])
        except (KeyError, TypeError, ValueError):
            log("STATUS の応答形式が不正です。以前の状態は更新しません。")
            return None
        return status

    def _send_config(
        self, frame_type: int, payload: bytes, label: str, what: str
    ) -> None:
        log = self._operation_log()

        def work(transport: Any) -> bool:
            pre = pre_status_snapshot(transport)
            if not send_config_frame(transport, frame_type, payload):
                log("送信に失敗しました。")
                return False
            return self._config_result(transport, what, pre, log=log)

        self._run(work, label)

    def _confirmed_method(
        self,
        method_name: str,
        args: tuple[Any, ...],
        label: str,
        confirmation: str,
        *,
        restarts_device: bool = False,
        bootloader: bool = False,
        on_success: Callable[[], None] | None = None,
    ) -> None:
        if not self._admit():
            return
        if (
            danger_section.resolve_tkmsg().askquestion(
                "確認", confirmation, parent=self.window
            )
            != "yes"
        ):
            return
        log = self._operation_log(label)

        def work(transport: Any) -> bool:
            method = getattr(transport, method_name, None)
            if not callable(method):
                log("この通信方式はこの操作に対応していません。")
                return False
            ok = method(*args, timeout=1.0) is True
            if not ok:
                log("Pico から応答がありません。ポート・通信速度を確認してください。")
            elif on_success is not None:
                self._dispatch_success(on_success)
            return ok

        self._run(work, label, restarts_device=restarts_device, bootloader=bootloader)

    def _dispatch_success(self, callback: Callable[[], None]) -> None:
        dispatch = getattr(self, "_success_dispatch", None)
        if callable(dispatch):
            try:
                dispatch(callback)
                return
            except Exception:
                _LOGGER.exception("BCON操作の成功後処理を渡せませんでした")
        self._post_result("success", callback)

    # -- スナップショット購読・ポーリング・計測 -----------------------------

    def _receive_snapshot(self, _snapshot: ConnectionSnapshot) -> None:
        if self._visible and not self._closed:
            post_latest_to_gui(
                self,
                "connection",
                lambda: self._apply_snapshot(self._service.connection_snapshot()),
            )

    def _receive_log(self, generation: int, text: str) -> None:
        if self._visible and not self._closed:
            self._queue.put(("generation_log", (generation, text)))

    def _apply_snapshot(self, snapshot: ConnectionSnapshot) -> None:
        if not self._visible or self._closed:
            return
        if snapshot.generation != self._service.connection_snapshot().generation:
            return
        previous = self._snapshot
        if snapshot.generation != previous.generation or snapshot.phase in {
            "disconnected",
            "opening",
            "failed",
            "closing",
            "restarting",
            "bootloader",
        }:
            self._cancel_capture_deadline()
            self._capture_saved_seen = False
            self._unsupported.clear()
        self._snapshot = snapshot
        self._update_player_lamps(
            snapshot.player_info,
            known=bool(snapshot.opened and snapshot.player_info),
        )
        if (
            snapshot.player_info != previous.player_info
            and len(snapshot.player_info) >= 2
        ):
            self._note_player_save(snapshot.player_info[1])
        self._render_summary()
        self._set_busy()
        if (
            snapshot.phase == "ready"
            and not snapshot.operation
            and not self._color_loaded
        ):
            self._load_initial_color()

    def _ensure_counters(self) -> None:
        for name, fresh in (
            ("_poll_ticks", 0),
            ("_poll_drained_total", 0),
            ("_poll_last_drained", 0),
            ("_poll_last_ms", 0.0),
            ("_poll_max_ms", 0.0),
            ("_queue_max_qsize", 0),
            ("_queue_dropped_total", 0),
            ("_counters_log_t", 0.0),
        ):
            if not hasattr(self, name):
                setattr(self, name, fresh)

    def counters_snapshot(self) -> dict[str, Any]:
        """H1/H2 切り分け用の計測写し。呼ぶだけで線・画面に触れない。"""
        self._ensure_counters()
        return {
            "poll_ticks": int(self._poll_ticks),
            "poll_drained_total": int(self._poll_drained_total),
            "poll_last_drained": int(self._poll_last_drained),
            "poll_last_ms": float(self._poll_last_ms),
            "poll_max_ms": float(self._poll_max_ms),
            "queue_max_qsize": int(self._queue_max_qsize),
            "queue_dropped_total": int(self._queue_dropped_total),
        }

    def _maybe_log_counters(self) -> None:
        try:
            now = time.perf_counter()
            if now - float(self._counters_log_t) < COUNTERS_LOG_INTERVAL_S:
                return
            self._counters_log_t = now
            _LOGGER.debug(
                "bcon計測 tick=%d drain=%d/%d poll_ms=%.3f(max %.3f) qmax=%d",
                int(self._poll_ticks),
                int(self._poll_last_drained),
                int(self._poll_drained_total),
                float(self._poll_last_ms),
                float(self._poll_max_ms),
                int(self._queue_max_qsize),
            )
        except Exception:
            pass

    def _poll(self) -> None:
        self._poll_id = None
        if self._closed or not self._visible:
            return
        self.inbox.drain()
        start = time.perf_counter()
        self._ensure_counters()
        self._queue_max_qsize = max(self._queue_max_qsize, self._queue.qsize())
        current = self._service.connection_snapshot().generation
        drained = 0
        for _ in range(BCON_FLUSH_MAX):
            try:
                kind, value = self._queue.get_nowait()
            except queue.Empty:
                break
            drained += 1
            if kind == "generation_log":
                generation, text = value
                if generation == current:
                    self._append(text)
            elif kind == "unsupported":
                generation, action = value
                if generation == current:
                    self._unsupported.add(action)
            elif kind == "color_prefill":
                generation, draft, payload = value
                if (
                    generation == current
                    and tuple(var.get() for var in self._colors) == draft
                ):
                    if payload is None:
                        self._append(COLOR_READ_FALLBACK_NOTE)
                    else:
                        for index, var in enumerate(self._colors):
                            var.set(bytes(payload[index * 3 : index * 3 + 3]).hex())
                        self._refresh_color_preview()
            elif kind == "success":
                try:
                    value()
                except Exception:
                    _LOGGER.exception("BCON操作の成功後処理に失敗しました")
            elif kind == "log":
                self._append(str(value))
            elif kind == "capture_cancel":
                generation, revision = value
                if generation == current and revision == self._visibility_revision:
                    self._cancel_capture_deadline()
            elif kind == "capture_arm":
                generation, revision, seconds, sent_at = value
                if generation == current and revision == self._visibility_revision:
                    remaining = max(
                        0,
                        seconds
                        + CAPTURE_DEADLINE_MARGIN_S
                        - (time.monotonic() - sent_at),
                    )
                    self._cancel_capture_deadline()
                    self._capture_deadline_id = self.window.after(
                        int(remaining * 1000), self._on_capture_deadline
                    )
        dropped = self._queue.take_dropped()
        if dropped:
            self._queue_dropped_total += dropped
            self._append(f"... {dropped}行省略 ...")
        self._render_summary()
        self._set_busy()
        if self._embedded:
            self._reflow_columns()
        self._note_poll_tick(start, drained)
        self._poll_id = self.window.after(120, self._poll)

    def _note_poll_tick(self, tick_start: float, drained: int) -> None:
        try:
            elapsed_ms = (time.perf_counter() - tick_start) * 1000.0
            self._poll_ticks += 1
            self._poll_drained_total += drained
            self._poll_last_drained = drained
            self._poll_last_ms = elapsed_ms
            if elapsed_ms > self._poll_max_ms:
                self._poll_max_ms = elapsed_ms
        except Exception:
            pass
        self._maybe_log_counters()

    # -- 機能セクションへの委譲 ---------------------------------------------

    def _build_main_group(self, col_ops: Any) -> None:
        status_section.build_main_group(self, col_ops)

    def _build_state_group(self, col_info: Any) -> None:
        status_section.build_state_group(self, col_info)

    def _render_summary(self) -> None:
        status_section.render_summary(self)

    def _update_reason(self, snapshot: ConnectionSnapshot) -> None:
        status_section.update_reason(self, snapshot)

    def _update_player_lamps(self, payload: Any, *, known: bool = True) -> None:
        status_section.update_player_lamps(self, payload, known=known)

    def _note_player_imu_range(self, flags: Any) -> None:
        status_section.note_player_imu_range(self, flags)

    def _note_player_save(self, flags: Any) -> None:
        status_section.note_player_save(self, flags)

    def _build_pair_group(self, col_ops: Any) -> None:
        pairing_section.build_pair_group(self, col_ops)

    def _on_connect(self) -> None:
        pairing_section.on_connect(self)

    def _on_hunt(self) -> None:
        pairing_section.on_hunt(self)

    def _on_capture(self) -> None:
        pairing_section.on_capture(self)

    def _on_beacon(self) -> None:
        pairing_section.on_beacon(self)

    def _on_reconnect(self) -> None:
        pairing_section.on_reconnect(self)

    def _arm_capture_deadline(self, seconds: int) -> None:
        pairing_section.arm_capture_deadline(self, seconds)

    def _cancel_capture_deadline(self) -> None:
        pairing_section.cancel_capture_deadline(self)

    def _on_capture_deadline(self) -> None:
        pairing_section.on_capture_deadline(self)

    def _drain_stale_capture_entries(self) -> int:
        return int(pairing_section.drain_stale_capture_entries(self))

    def _teardown_capture(self) -> None:
        pairing_section.teardown_capture(self)

    def _build_color_group(self, col_info: Any) -> None:
        color_section.build_color_group(self, col_info)

    def _load_initial_color(self) -> None:
        color_section.load_initial_color(self)

    def _refresh_color_preview(self) -> None:
        color_section.refresh_color_preview(self)

    def _on_color(self) -> None:
        color_section.on_color(self)

    def _build_keyboard_group(self, col_info: Any) -> None:
        keyboard_section.build_keyboard_group(self, col_info)

    def _keyboard_sender(
        self, transport: Any, log: Callable[[str], None]
    ) -> Callable[[bytes], bool] | None:
        return keyboard_section.keyboard_sender(self, transport, log)

    def _on_keyboard_send(self) -> None:
        keyboard_section.on_keyboard_send(self)

    def _release_keyboard(self, transport: Any, interval_s: float | None = None) -> bool:
        if interval_s is None:
            return bool(keyboard_section.release_keyboard(self, transport))
        return bool(keyboard_section.release_keyboard(self, transport, interval_s))

    def _keyboard_interval_s(self) -> float | None:
        return keyboard_section.keyboard_interval_s(self)

    def _on_keyboard_release(self) -> None:
        keyboard_section.on_keyboard_release(self)

    def _build_diag_group(self, col_info: Any, *, embedded: bool) -> None:
        diag_section.build_diag_group(self, col_info, embedded=embedded)

    def _on_status(self) -> None:
        diag_section.on_status(self)

    def _on_ping(self) -> None:
        diag_section.on_ping(self)

    def _on_wired_show(self) -> None:
        diag_section.on_wired_show(self)

    def _on_wired_off(self) -> None:
        diag_section.on_wired_off(self)

    def _on_wired_on(self) -> None:
        diag_section.on_wired_on(self)

    def _on_emulate_set(self, role: int) -> None:
        diag_section.on_emulate_set(self, role)

    def _notify_emulate_role(self, role: int) -> None:
        diag_section.notify_emulate_role(self, role)

    def _append(self, text: str) -> None:
        diag_section.append_log(self, text)

    def _trim_log(self) -> None:
        diag_section.trim_log(self)

    def _build_danger_group(self, col_info: Any) -> None:
        danger_section.build_danger_group(self, col_info)

    def _on_bootsel(self) -> None:
        danger_section.on_bootsel(self)

    def _on_delete_keys(self) -> None:
        danger_section.on_delete_keys(self)
