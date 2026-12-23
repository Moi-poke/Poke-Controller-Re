"""Core CaptureArea preview widget: lifecycle, frame pump, rendering, and stats."""

from __future__ import annotations

import math
import os
import sys
import time
import tkinter as tk
from typing import Any, Final

import cv2
import numpy as np
from loguru import logger
from pokecon.domain import preview_filter as _pf
from pokecon.domain.Camera import CAPTURE_SIZE, imread
from pokecon.domain.preview_phase import PhaseLock
from pokecon.domain.preview_pump import (
    PreviewPump,
    format_draw_stats,
    update_draw_ema,
)
from pokecon.domain.preview_renderer import (
    BadgeState,
    ImgRectState,
    OverlayRectItem,
    OverlayState,
    OverlayTextItem,
    RectState,
    RenderResult,
    StickState,
    VideoRenderer,
)
from pokecon.paths import BASE_DIR
from pokecon.ui import preview_clock
from pokecon.ui.preview.preview_overlay_tools import PreviewOverlayToolsMixin
from pokecon.ui.preview.preview_stick_controller import (
    PreviewStickControllerMixin,
)
from pokecon.ui.preview.preview_surface_factory import (
    _build_named_surface as _default_build_named_surface,
    _create_preview_surface as _default_create_preview_surface,
    _facade_attr,
    _photo_surface as _default_photo_surface,
    _validated_preview_fps,
)
from pokecon.ui.preview.serial_sender_guard import _StickRecorder, isTakeLog

DISABLED_IMAGE_PATH = os.path.normpath(
    os.path.join(BASE_DIR, "..", "Images", "disabled.png")
)
_PUMP_SWITCH_INTERVAL_S: Final[float] = 0.001
IDLE_INTERVAL_MS = 200
DISCARD_COUNTER = "frames_discarded_dimension_mismatch"
_DIMENSION_MISMATCH = "dimension_mismatch"


class CaptureArea(PreviewStickControllerMixin, PreviewOverlayToolsMixin, tk.Frame):
    """カメラ映像を表示し、マウスでスティック操作を行うウィジェット.

    映像は子窓（Windows は Tk の Frame の中に作る HWND、それ以外は Tk の窓）
    が持ち、スティック・範囲枠・認識枠は同じ面の renderer が描く。既定の
    renderer は GPU（``core/sdl_surface.py``）で、GDI / PhotoImage も同じ
    契約で差し替えられる。Tk の Canvas 項目は廃止した（設計 0節・8節）。
    子窓は親の絵より常に上に合成されて Canvas を透かせず、``coords()`` は
    移動させる項目の古い箱を背景色で塗り直すので映像を消してしまう。
    """

    def __init__(
        self,
        camera: Any,
        fps: Any,
        is_show: Any,
        ser: Any,
        master: Any = None,
        show_width: int = 640,
        show_height: int = 360,
        take_stick_log: bool | None = None,
        renderer: str = "auto",
    ) -> None:
        super().__init__(
            master,
            borderwidth=0,
            highlightthickness=0,
            cursor="tcross",
            width=show_width,
            height=show_height,
        )
        self.master: Any = master
        self.camera = camera
        self.ser = ser
        # Misc.keys() と衝突するため keys という属性は置かない。
        # 旧版にあった self.keys = None は誰も読まない死に代入であり、
        # tkinter の keys() を隠してしまうため削除した。
        self.is_show_var = is_show

        self.radius = 60  # 描画するスティック円の半径（表示座標）
        # 上記をキャプチャ座標に直した半径。押下ごとにビューポートから求め直す
        # ので、これは初期値にすぎない。オーバーレイはキャプチャ座標で持つため、
        # 変換前の半径を渡すと画面の縮尺ぶんだけ小さい円になる。
        self._stick_radius = self.radius
        self.show_width = int(show_width)
        self.show_height = int(show_height)
        self.show_size = (self.show_width, self.show_height)
        # 実際に受け皿へ渡した表示面（ビューポート）。Tk が要求サイズどおりに
        # 割り当てるとは限らないので、座標変換の基準はこちらが正であり、
        # show_size は「要求した大きさ」であって「描いている大きさ」ではない。
        self._viewport: tuple[int, int] = self.show_size

        self.lx_init, self.ly_init = 0, 0
        self.rx_init, self.ry_init = 0, 0
        self.min_x, self.min_y = 0, 0
        self.max_x, self.max_y = 0, 0
        self.ss: np.ndarray | None = None

        self._langle: float | None = None
        self._lmag: float | None = None
        self._rangle: float | None = None
        self._rmag: float | None = None
        self._select_after_id: str | None = None

        # 呼び出し側（Window）が settings.ini の値を渡す。未指定なら
        # 従来どおりモジュール定数 isTakeLog を見る。
        take_log = isTakeLog if take_stick_log is None else bool(take_stick_log)
        self._lrec = _StickRecorder("L") if take_log else None
        self._rrec = _StickRecorder("R") if take_log else None

        self._configured_fps = _validated_preview_fps(fps)
        self.next_frames = 1000.0 / self._configured_fps
        self._preview_clock: preview_clock.PreviewClock | None = None
        # GdiSurface のときだけ作る（__init__ の終わり。面の attach 後）。
        # photo 面は Tk のウィジェットへ描くので、描画は Tk スレッドのまま。
        self._pump: PreviewPump | None = None
        # 描画中だけ下げた sys.setswitchinterval の元の値（None は未変更）。
        self._saved_switch_interval: float | None = None
        # 直前に描画スレッドへ知らせたオーバーレイ。同一なら起こさない。
        self._last_published_overlay: OverlayState | None = None
        # 取込と表示の位相が重なって取りこぼすのを防ぐ（core/preview_phase.py）
        self._phase_lock = PhaseLock(round(1e9 / self._configured_fps))
        self._realign_after_id: str | None = None
        # フレーム公開での描画（Tk スレッドの面だけ）。時計の tick は刻みを
        # 持つ役で残し、新しい1枚が来たら 1ms 以内に描く。
        self._last_draw_at = 0.0
        self._camera_observation: dict[str, int] = {
            "camera_read_count": 0,
            "camera_frame_present_count": 0,
            "camera_none_count": 0,
            "camera_read_error_count": 0,
            "camera_unique_sequence_count": 0,
            "camera_duplicate_sequence_count": 0,
            "camera_sequence_regression_count": 0,
            "camera_last_sequence": 0,
            "post_teardown_camera_read_count": 0,
            DISCARD_COUNTER: 0,
        }
        # 同じ detail のログは 1 度だけ出す。60fps で毎フレーム warn すると
        # ログが溶けて何も読めなくなる。継続した回数は上の計数が持つ。
        self._logged_render_failures: set[str] = set()
        self._preview_stop_requested = False

        self.bind("<Control-ButtonPress-1>", self.mouseCtrlLeftPress)
        self.bind("<Control-ButtonRelease-1>", self.mouseCtrlLeftRelease)
        self.bind("<Control-Shift-ButtonPress-1>", self.StartRangeSS)
        self.bind("<Control-Shift-Button1-Motion>", self.MotionRangeSS)
        self.bind("<Control-Shift-ButtonRelease-1>", self.ReleaseRangeSS)

        # 描画ループの制御用。stopCapture() で clock を確実に止める
        self._capturing = False
        # 表示実測（getStats で読むたびに区切り直す）
        self._stat_shown = 0
        self._stat_began_at: float | None = None
        # 描画本体の所要(ms)の指数移動平均と区間最大。平均は粛々と、
        # 最大はスタッター（瞬間的な落ち込み）の犯人探しに使う。
        self._stat_draw_ms = 0.0
        self._stat_draw_max_ms = 0.0

        # スティック送信の間引き用。最後に送った時刻
        self._last_sent = 0.0
        self._last_sent_mag = 0.0
        # Motion 処理の最終時刻（片側ごと）。洪水時はここで間引く
        self._motion_last: dict = {}

        # 画像認識の枠は1組だけ使って使い回す
        self._rect_after_id: str | None = None
        # 直近に描いた世代。同じ seq の再合成・再提示を省く。
        self._last_frame_seq: int | None = None
        # 停止画像で描いた最後の世代。カメラが止まると seq が動かないので、
        # 生フレームとは別の箱で重複判定する（_drawFrame 側）。
        self._last_disabled_seq: int | None = None

        # 描画の作業バッファ（毎フレームの確保を避ける）
        self._filter_enabled = False
        self._filter_lower = [0, 0, 0]
        self._filter_upper = [179, 255, 255]
        self._filter_mode = "gray_out"
        # 色補正（ガンマ等）の辞書と有効旗。None は中立（恒等変換）。
        self._correction: dict | None = None
        self._correction_active = False

        # オーバーレイは Tk の項目ではなくデータ。renderer が読むだけ。
        self._stick_left = StickState()
        self._stick_right = StickState()
        self._guide = RectState()
        self._img_rect = ImgRectState()
        self._extra_rects: dict[str, OverlayRectItem] = {}
        self._extra_rect_timers: dict[str, str] = {}
        self._extra_rects_tuple: tuple[OverlayRectItem, ...] = ()
        self._extra_texts: dict[str, OverlayTextItem] = {}
        self._extra_text_timers: dict[str, str] = {}
        self._extra_texts_tuple: tuple[OverlayTextItem, ...] = ()
        # 左上の状態バッジ。他の成分と同じ不変値で、setBadge が差し替える
        # だけ。初期値は非表示なので、状態を出さない面が黒い箱を描かない。
        self._badge = BadgeState()
        self._allocBuffers()

        # 映像面。子窓は Frame の HWND に作る（設計 6節）。Windows は
        # 親を動かすときに子を動かすが大きさは変えないので、<Configure> が
        # 無いと最初の geo 指定以降がそのままになる。
        self._surface: VideoRenderer = self._attach_preview_surface(renderer)
        # 描画を Tk のメインループから切り離す。GDI 面（Windows）は子窓へ
        # 直接描くので描画スレッドを使ってよい。photo 面は Tk のウィジェット
        # を触り、SDL 面は窓を作ったスレッド（Tk）に縛られるので、どちらも
        # cross_thread_render が False ＝ 従来どおり clock がメインで描く。
        if getattr(self._surface, "cross_thread_render", False):
            self._pump = PreviewPump(
                self.camera,
                # 属性を毎回引く（束縛済みメソッドを渡すと、あとから
                # _drawFrame を差し替える計測・検査が効かなくなる）。
                lambda: self._readLatest(),
                lambda frame, seq: self._drawFrame(frame, seq),
                self._configured_fps,
            )
        from pokecon.domain.preview_renderer import SelfTestResult

        # 「まだやっていない」。``None`` は既に「self_test を持たない面」の
        # 意味で使うので、未判定とは別の値にしておく。
        self.surface_selftest = SelfTestResult("pending", None, (0, 0, 0, 0))
        self._selftest_after_id: str | None = None
        self._schedule_selftest()
        self.bind("<Configure>", self._onConfigure)
        self.bind("<Destroy>", self._cancelSelftest, add="+")

    _SELFTEST_POLL_MS: Final[int] = 50
    _SELFTEST_TIMEOUT_S: Final[float] = 2.0

    def _attach_preview_surface(self, renderer: str) -> VideoRenderer:
        """面を組み立てて繋ぐ。繋げなければ残りの候補へ順に落ちる。"""
        _build_named_surface = _facade_attr(
            "_build_named_surface", _default_build_named_surface
        )
        _photo_surface = _facade_attr("_photo_surface", _default_photo_surface)
        from pokecon.ui.preview.preview_surface_factory import _surface_order

        # 初回作成は従来の factory を通り、attach 失敗時だけ下位候補を順に試す
        _create_preview_surface = _facade_attr(
            "_create_preview_surface", _default_create_preview_surface
        )
        candidates = _surface_order(renderer)
        first = _create_preview_surface(self, renderer)
        first.attach(int(self.winfo_id()), self.show_size)
        if getattr(first, "attached", True):
            return first

        tried_ids = {id(first)}
        first_name = type(first).__name__
        logger.warning(
            "プレビュー面 {} を接続できないため代替へ切り替えます", first_name
        )
        try:
            first.release()
        except Exception as error:
            logger.warning("未接続のプレビュー面を片付けられませんでした: {}", error)

        name_by_cls = {
            "SdlSurface": "sdl",
            "GdiSurface": "gdi",
            "PhotoImageSurface": "photo",
        }
        first_key = name_by_cls.get(first_name)
        if first_key in candidates:
            remaining = list(candidates[candidates.index(first_key) + 1 :])
        elif first_name == "GdiSurface":
            remaining = ["photo"]
        else:
            remaining = ["gdi", "photo"] if os.name == "nt" else ["photo"]
        for next_name in remaining:
            if next_name == "gdi" and os.name != "nt":
                continue
            fallback = _build_named_surface(self, next_name)
            if fallback is None or id(fallback) in tried_ids:
                continue
            tried_ids.add(id(fallback))
            fallback.attach(int(self.winfo_id()), self.show_size)
            if getattr(fallback, "attached", True):
                logger.info("プレビュー面を作成 surface={}", type(fallback).__name__)
                return fallback
            try:
                fallback.release()
            except Exception as error:
                logger.warning(
                    "未接続のプレビュー面を片付けられませんでした: {}", error
                )

        final_surface = _photo_surface(self)
        final_surface.attach(int(self.winfo_id()), self.show_size)
        logger.info("プレビュー面を作成 surface={}", type(final_surface).__name__)
        return final_surface

    def releaseActiveSticks(self) -> None:
        """押下中の仮想スティックをすべて解放する（外部パネル向け公開口）。"""
        if self._stick_left.active:
            self.mouseLeftRelease()
        if self._stick_right.active:
            self.mouseRightRelease()

    def _schedule_selftest(self) -> None:
        """自己検査を遅延実行する。

        ``wait_visibility()`` はイベントループを内側で回し続けるため、
        withdraw されたウィンドウや表示のないセッションで永久に止まる。
        代わりに ``after()`` でポーリングし、上限時間を過ぎたら
        ``not_mapped`` として記録する。
        """
        self._selftest_deadline = time.monotonic() + self._SELFTEST_TIMEOUT_S
        self._poll_selftest()

    def _poll_selftest(self) -> None:
        """自己検査を、判定が出るか期限が来るまで繰り返す。

        host の ``winfo_viewable()`` を見るのは足りない。pack による子のマップ
        は idle の処理で行われるので、host が viewable になった直後は Canvas が
        まだマップされていないことがある。その1 回を ``not_mapped`` で確定させ
        るのは、表示できている面を未マップと誤判定することになる。面自身の答え
        を見て、``not_mapped`` のうちは打ち切らずに待つ。

        ``not_run`` も判定ではない。面が構築時に持つ初期値であり、子窓や DC が
        まだ使えなかった1 回の試行がそのまま残るだけ。判定が出た ``self_test()``
        まで待ち、打ち切りは期限だけが担う。
        """
        if not hasattr(self, "_surface"):
            return
        result = self._run_selftest()
        if getattr(result, "outcome", None) not in ("not_mapped", "not_run"):
            return
        if time.monotonic() > self._selftest_deadline:
            return
        self._selftest_after_id = self.after(
            self._SELFTEST_POLL_MS, self._poll_selftest
        )

    def _run_selftest(self) -> Any:
        probe: Any = self._surface
        self.surface_selftest = (
            probe.self_test() if hasattr(probe, "self_test") else None
        )
        logger.info(
            "プレビュー面の自己検査 outcome={}",
            getattr(self.surface_selftest, "outcome", "not_supported"),
        )
        return self.surface_selftest

    def _refreshSelftestMirror(self) -> None:
        """面の自己検査結果をミラーへ反映する。

        ``_poll_selftest`` は最初の確定判定で打ち切るが、面は resize のたびに
        ``self_test()`` をやり直す。ミラーが打ち切り時点の値のまま面の答と
        ずれないよう、受け皿の resize 後に走らせて塞ぐ。判定が変わったとき
        だけ記録する（``<Configure>`` は嵐になりうる）。
        """
        probe: Any = self._surface
        if not hasattr(probe, "self_test"):
            return
        result = probe.self_test()
        if result == getattr(self, "surface_selftest", None):
            return
        self.surface_selftest = result
        logger.info(
            "プレビュー面の自己検査 outcome={}（リサイズ後に更新）",
            getattr(result, "outcome", "not_supported"),
        )

    def _cancelSelftest(self, event: Any) -> None:
        """予約済みの after を外す。破棄後に残ると background error になる。

        ``hasattr(self, "_surface")`` は破棄されたあとも True のままなので、
        それでは打ち切りにならない。after の ID を持っておき、破棄の時点で外す。
        """
        destroyed = getattr(event, "widget", None)
        # Tkinter は破棄中の widget を解決できなければパス文字列で渡す
        # （``Misc.__str__`` が返す ``_w`` と同じ形）。
        if destroyed is not self and destroyed != getattr(self, "_w", None):
            # 子（Canvas など）の破棄ではポーリングは続ける。停止は期限が
            # 来たときだけで、面の答では打ち切らない。
            return
        if self._selftest_after_id is None:
            return
        try:
            self.after_cancel(self._selftest_after_id)
        except tk.TclError:
            # 既に消化済み、または widget が既に消えている。
            pass
        self._selftest_after_id = None

    @property
    def overlay(self) -> OverlayState:
        """この瞬間のオーバーレイ。不変値なので描画が途中状態を見ない。"""
        return OverlayState(
            left_stick=self._stick_left,
            right_stick=self._stick_right,
            guide=self._guide,
            img_rect=self._img_rect,
            badge=self._badge_state(),
            extra_rects=self._extra_rects_state(),
            extra_texts=self._extra_texts_state(),
        )

    def _badge_state(self) -> BadgeState:
        """バッジの状態。__init__ が _badge を入れないインスタンスには既定を 1 個返す。

        ``__new__`` だけで組み立てる検査用のインスタンスのための経路で、
        実機では __init__ が必ず _badge を入れるのでここには来ない。

        **既定を読み出すたびに新しいインスタンスを返してはならない。**
        _drawFrame の「オーバーレイが変わったか」は各成分の同一性（``is``）で
        判定するので、毎回新しい BadgeState だと「ずっと変化した」と読まれ、
        静止したウィンドウが毎フレーム recompose される（そして recompose を
        持たない面では AttributeError になる）。一度作ったらインスタンスに
        残す。
        """
        badge = getattr(self, "_badge", None)
        if badge is None:
            badge = self._badge = BadgeState()
        return badge

    @property
    def surface(self) -> VideoRenderer:
        """描画面。終了処理から release() されるための公開口。"""
        return self._surface

    # ------------------------------------------------------------------
    # 映像描画
    # ------------------------------------------------------------------
    def _loadDisabledImage(self) -> np.ndarray:
        """カメラ停止中に出す画像（BGR）。読めなければ黒画像で代用する。

        大きさは CAPTURE_SIZE（キャプチャ解像度）に固定する。受け皿は 1:1 の
        フレームしか合成しないので、表示サイズで作ると dimension_mismatch で
        弾かれ、「カメラが止まった」絵が一度も画面に出ない。
        """
        width, height = CAPTURE_SIZE
        img = imread(DISABLED_IMAGE_PATH)
        if img is None:
            logger.warning(f"disabled image not found: {DISABLED_IMAGE_PATH}")
            return np.zeros((height, width, 3), np.uint8)
        return cv2.resize(img, CAPTURE_SIZE, interpolation=cv2.INTER_AREA)

    def _onConfigure(self, event: Any) -> None:
        """Frame の大きさの変化を受け皿と座標変換の基準へ伝える（設計 8節）。

        受け皿は渡された表示面へ映像を縦横比のまま収めて中央に置くので、
        表示サイズを下限にはしない。下限を設けると受け皿は Frame より大きい
        子窓に描くことになり、絵が枠からはみ出すうえクリック位置までずれる。
        """
        self._viewport = (int(event.width), int(event.height))
        self._surface.resize(self._viewport)
        # さっき描いた絵は古い配置の絵なので、同じ世代番号でも次の tick で
        # 描き直させる。カメラが止まっていると世代番号は動かないので、
        # ここを落とさないとリサイズ後だけ配置が古いまま止まる。
        self._last_frame_seq = None
        self._last_disabled_seq = None
        pump = getattr(self, "_pump", None)
        if pump is not None:
            # 新しい配置で 1 枚描き直させる（カメラが止まっていても効く）。
            pump.notify()
        if (
            getattr(getattr(self, "surface_selftest", None), "outcome", "")
            != "sentinel_matched"
        ):
            self._refreshSelftestMirror()

    def startCapture(self) -> None:
        """描画ループを開始する。"""
        if self._capturing:
            return
        self._capturing = True
        self._preview_stop_requested = False
        phase_lock = getattr(self, "_phase_lock", None)
        if phase_lock is not None:
            phase_lock.reset()
        pump = getattr(self, "_pump", None)
        if pump is not None:
            self._lower_switch_interval()
            pump.set_fps(self._configured_fps)
            pump.set_active(True)
            self._last_published_overlay = self.overlay
            if not pump.start():
                # 起動できなかったら従来の経路（clock がメインスレッドで描く）
                # へ戻す。pump を残すと _dispatch_tick が「描かない」側へ
                # 分かれたまま、絵が一度も出なくなる。
                self._pump = None
                logger.warning(
                    "プレビュー描画スレッドを開始できませんでした"
                    "（clock の描画経路で続けます）"
                )
        self._preview_clock = preview_clock.PreviewClock(
            self.winfo_toplevel(),
            self._dispatch_tick,
            self._configured_fps,
            IDLE_INTERVAL_MS,
        )
        self._preview_clock.start()
        if self._pump is None:
            # 新しい1枚は、時計が既に回している 1ms の見張りで描く。自前の
            # after(1) 連鎖を足すと、この Tk では 1ms タイマーが 3 本になった
            # 時点で数秒おきに数百 ms 止まる（実測: 3本で 3.5回/s・最大
            # 265ms の停止、2本なら 0 回）。
            self._preview_clock.set_poll_hook(self._draw_new_frame)

    def stopCapture(self) -> preview_clock.StopResult:
        """描画ループを止め、clock の停止結果を返す。

        描画スレッドが join できないときは PENDING を返す。呼び出し側
        （Window の終了階段）は STOPPED のときだけ映像面を解放するので、
        まだ動いているスレッドの下で GDI 資源を壊さない。
        """
        self._capturing = False
        self._preview_stop_requested = True
        clock = getattr(self, "_preview_clock", None)
        if clock is not None:
            try:
                clock.set_poll_hook(None)
            except Exception:
                pass
        for name in ("_rect_after_id", "_select_after_id", "_realign_after_id"):
            after_id = getattr(self, name, None)
            if after_id is not None:
                setattr(self, name, None)
                try:
                    self.after_cancel(after_id)
                except (tk.TclError, ValueError):
                    continue
        pump = getattr(self, "_pump", None)
        pump_stopped = True
        if pump is not None:
            pump_stopped = pump.stop()
            self._restore_switch_interval()
            if not pump_stopped:
                logger.error("プレビュー描画スレッドが停止しません")
        if self._preview_clock is None:
            return (
                preview_clock.StopResult.STOPPED
                if pump_stopped
                else preview_clock.StopResult.PENDING
            )
        result = self._preview_clock.stop()
        if result is preview_clock.StopResult.STOPPED:
            self._preview_clock = None
        if not pump_stopped:
            return preview_clock.StopResult.PENDING
        return result

    def _lower_switch_interval(self) -> None:
        """描画中だけ GIL の切り替え間隔を詰める（理由は定数の注記）。"""
        if self._saved_switch_interval is not None:
            return
        self._saved_switch_interval = sys.getswitchinterval()
        sys.setswitchinterval(_PUMP_SWITCH_INTERVAL_S)

    def _restore_switch_interval(self) -> None:
        saved = self._saved_switch_interval
        if saved is None:
            return
        self._saved_switch_interval = None
        sys.setswitchinterval(saved)

    def capture(self) -> None:
        """旧入口から1 tick だけ同期実行する。"""
        self._dispatch_tick()

    def _dispatch_tick(self) -> preview_clock.DispatchResult:
        """1 tick 分を処理し、次回の予約は行わない。

        描画スレッドがある（GDI 面）ときは、ここでは描かない。表示の有無を
        反映し、オーバーレイが変わったときだけ描画スレッドを起こす。実際の
        compose + present はフレーム公開で別スレッドが行うので、Tk が
        数十 ms 止まっても映像の fps は落ちない（core/preview_pump.py）。
        photo 面（描画スレッドなし）では従来どおりここで描く。
        """
        if not self._capturing or self._preview_stop_requested:
            return preview_clock.DispatchResult(schedule="idle")
        pump = getattr(self, "_pump", None)
        if pump is not None:
            return self._publish_preview_state(pump)
        started = time.perf_counter()
        showing = True
        try:
            showing = bool(self.is_show_var.get())
            if showing:
                frame, seq = self._readLatest()
                if self._drawFrame(frame, seq):
                    # 表示実測 fps はカメラフレームの提示数を測るもの。
                    # オーバーレイだけの再描画（recompose）が True を返しても
                    # tick 周波数で飽和するので、seq が変わったとき（または seq
                    # なしの従来経路）だけ数える。
                    if seq is None or seq != getattr(self, "_stat_counted_seq", None):
                        self._stat_shown += 1
                        self._stat_counted_seq = seq
                    if self._stat_began_at is None:
                        self._stat_began_at = started
                draw_ms = (time.perf_counter() - started) * 1000.0
                self._stat_draw_ms, self._stat_draw_max_ms = update_draw_ema(
                    self._stat_draw_ms, self._stat_draw_max_ms, draw_ms
                )
                if frame is not None and seq is not None:
                    self._trackPhase(seq)
            return preview_clock.DispatchResult(
                schedule="active" if showing else "idle"
            )
        except Exception as exc:
            logger.error(f"capture failed: {exc}")
            return preview_clock.DispatchResult(
                schedule="active" if showing else "idle"
            )

    def _publish_preview_state(self, pump: PreviewPump) -> preview_clock.DispatchResult:
        """描画スレッドがあるときの 1 tick。描画そのものは行わない。

        ここで読む Tk は ``is_show_var`` だけ。オーバーレイは不変値の
        組み立てで、各成分は差し替えでしか変わらないので、同一なら
        描画スレッドを起こさない（毎 tick 起こすと 60fps で無駄な起床が
        増える）。値が変わった次の起床で、フレームが来ていなくても
        recompose が走る。
        """
        showing = True
        try:
            showing = bool(self.is_show_var.get())
            pump.set_active(showing)
            if showing:
                overlay = self.overlay
                if overlay != self._last_published_overlay:
                    self._last_published_overlay = overlay
                    pump.notify()
        except Exception as exc:
            logger.error(f"capture failed: {exc}")
        return preview_clock.DispatchResult(schedule="active" if showing else "idle")

    def _draw_new_frame(self) -> bool:
        """新しい1枚があれば描く（表示 fps の上限は設定値のまま守る）。"""
        if not self._capturing or self._preview_stop_requested:
            return False
        frame_seq = getattr(self.camera, "frame_seq", None)
        if not callable(frame_seq):
            return False
        seq = int(frame_seq())
        if seq == self._last_frame_seq or not bool(self.is_show_var.get()):
            return False
        now = time.perf_counter()
        # 取込が設定 fps より速い面でも、描く枚数は設定 fps までに抑える。
        if now - self._last_draw_at < (self.next_frames / 1000.0) * 0.9:
            return False
        frame, read_seq = self._readLatest()
        if frame is None:
            return False
        started = time.perf_counter()
        if not self._drawFrame(frame, read_seq):
            return False
        draw_ms = (time.perf_counter() - started) * 1000.0
        self._stat_draw_ms, self._stat_draw_max_ms = update_draw_ema(
            self._stat_draw_ms, self._stat_draw_max_ms, draw_ms
        )
        self._last_draw_at = now
        # 表示実測は tick 側と同じ規則で数える（同じ世代は二度数えない）。
        if read_seq is None or read_seq != getattr(self, "_stat_counted_seq", None):
            self._stat_shown += 1
            self._stat_counted_seq = read_seq
            if self._stat_began_at is None:
                self._stat_began_at = now
        return True

    def _trackPhase(self, seq: int) -> None:
        """この tick の観測を位相合わせへ渡し、要れば据え直しを予約する。

        _readLatest が readFrameWithTiming で取得済みの公開時刻をそのまま使う
        ことで、LatestFrame の二度目のロック取得を避ける。キャッシュが無い経路
        （テスト等で readFrameWithTiming を直接呼ぶ場合）だけ従来どおり読む。
        """
        phase_lock = getattr(self, "_phase_lock", None)
        if phase_lock is None:
            return
        cached = getattr(self, "_last_read_timing", None)
        try:
            if cached is not None and cached[0] == seq:
                t_ready_ns = cached[1]
            else:
                reader = getattr(self.camera, "readFrameWithTiming", None)
                if not callable(reader):
                    return
                _frame, timed_seq, _t_capture_ns, t_ready_ns = reader()
                if int(timed_seq) != seq:
                    return
            clock_time = _facade_attr("time", time)
            delay_ns = phase_lock.observe(
                clock_time.perf_counter_ns(), seq, int(t_ready_ns)
            )
        except Exception as exc:
            logger.debug(f"位相合わせの観測を取れませんでした: {exc}")
            return
        if delay_ns is None or getattr(self, "_realign_after_id", None) is not None:
            return
        delay_ms = max(1, math.ceil(delay_ns / 1_000_000))
        self._realign_after_id = self.after(delay_ms, self._realignPreview)

    def _realignPreview(self) -> None:
        """予約した瞬間に 1 回描き、表示クロックをそこから刻み直す。"""
        self._realign_after_id = None
        clock = self._preview_clock
        if clock is None or not self._capturing or self._preview_stop_requested:
            return
        logger.debug("表示 tick の位相をカメラに合わせ直しました")
        clock.realign()

    def _allocBuffers(self) -> None:
        """描画の作業バッファと停止中画像を確保する（キャプチャ解像度で固定）。

        表示サイズではなく CAPTURE_SIZE で作る。``_convert`` は補正・抽出の結果を
        このバッファへ np.copyto する対象がキャプチャ解像度のフレームなので、
        表示サイズのバッファだと表示寸法が 1280x720 と違う場合に毎回例外になる。
        大きさが変わらないので setShowsize から再実行しなくてよい。
        """
        width, height = CAPTURE_SIZE
        self._filter_buf = np.empty((height, width, 3), np.uint8)
        self._correct_buf = np.empty((height, width, 3), np.uint8)
        self._disabled = self._loadDisabledImage()

    def setPreviewFilter(
        self,
        enabled: bool,
        lower: list[int],
        upper: list[int],
        mode: str,
        correction: dict | None = None,
    ) -> None:
        """表示専用フィルタ。認識・保存には影響しない。変更時はseq dedupを無効化する。

        correction は色補正5項目の辞書（None は中立）。補正は
        HSV抽出より先にかかる（OBSのフィルタチェーンと同列）。
        """
        lo, hi = _pf.validate_hsv(lower, upper)
        if str(mode) not in ("gray_out", "mask"):
            raise ValueError("modeは gray_out / mask で指定してください")
        self._filter_enabled = bool(enabled)
        self._filter_lower, self._filter_upper, self._filter_mode = lo, hi, str(mode)
        if correction is None:
            self._correction = None
            self._correction_active = False
        else:
            self._correction = _pf.validate_correction(correction)
            self._correction_active = not _pf.is_correction_neutral(self._correction)
        self._last_frame_seq = None

    def clearPreviewFilter(self) -> None:
        self._filter_enabled = False
        self._last_frame_seq = None

    def _readLatest(self) -> tuple[Any, int | None]:
        """最新フレームと世代番号を1回だけ読み、観測値を更新する。"""
        if self._preview_stop_requested:
            self._camera_observation["post_teardown_camera_read_count"] += 1
            return None, None

        self._camera_observation["camera_read_count"] += 1
        self._last_read_timing: tuple[int, int] | None = None
        frame: Any = None
        sequence: int | None = None
        primary_error = False
        fallback_error = False
        read_timing = getattr(self.camera, "readFrameWithTiming", None)
        read_seq = getattr(self.camera, "readFrameWithSeq", None)
        if callable(read_timing) and getattr(self, "_phase_lock", None) is not None:
            try:
                frame, sequence, _t_cap, t_ready_ns = read_timing()
                sequence = int(sequence)
                self._last_read_timing = (sequence, int(t_ready_ns))
            except Exception:
                primary_error = True
        elif callable(read_seq):
            try:
                frame, sequence = read_seq()
                sequence = int(sequence)
            except Exception:
                primary_error = True

        if (
            not (
                callable(read_timing) and getattr(self, "_phase_lock", None) is not None
            )
            and not callable(read_seq)
        ) or primary_error:
            try:
                frame = self.camera.readFrame()
            except Exception:
                fallback_error = True

        if primary_error or fallback_error:
            self._camera_observation["camera_read_error_count"] += 1

        if fallback_error:
            return None, None
        if sequence is None:
            sequence_getter = getattr(self.camera, "frame_seq", None)
            if callable(sequence_getter):
                try:
                    sequence = int(sequence_getter())
                except Exception:
                    sequence = None
        if frame is None:
            self._camera_observation["camera_none_count"] += 1
        else:
            self._camera_observation["camera_frame_present_count"] += 1

        if sequence is not None:
            last_sequence = int(self._camera_observation["camera_last_sequence"])
            if sequence == last_sequence:
                self._camera_observation["camera_duplicate_sequence_count"] += 1
            elif sequence < last_sequence:
                self._camera_observation["camera_sequence_regression_count"] += 1
            else:
                self._camera_observation["camera_unique_sequence_count"] += 1
            self._camera_observation["camera_last_sequence"] = max(
                last_sequence, sequence
            )
        return frame, sequence

    def _preview_evidence_snapshot(
        self,
    ) -> dict[str, int | str | bool | dict[str, int | str | bool]]:
        clock = self._preview_clock
        pump = getattr(self, "_pump", None)
        return {
            **self._camera_observation,
            "clock_health": dict(clock.health_snapshot()) if clock is not None else {},
            "pump_health": dict(pump.health_snapshot()) if pump is not None else {},
        }

    def _drawFrame(self, frame: Any, seq: int | None = None) -> bool:
        """BGR フレームを描画面へ合成してから提示する。

        返り値は 1 枚が実際に画面へ出たかどうか。描こうとした数では
        なく出た数を数えるので、合成も提示も落ちた tick は 0 になる。

        同じ (seq, overlay) では合成・提示を省く。5〜10fps の機器では描画 tick より
        frame が変わらないことが多く、無駄な変換が数倍に膨らむ。
        clear() で seq が進むため旧絵を使い回さない。frame が同じでも
        overlay が変わったとき（スティックの押下・解放など）は映像の複製から
        オーバーレイだけ描き直す。カメラバッファは再読しない。

        フィルタも補正も有効でなければ _convert を経由せず、受け取った
        frame をそのまま renderer へ渡す。毎フレームの確保がゼロになる
        経路で、設計の前提そのものでもある。
        """
        last_seq = getattr(self, "_last_frame_seq", None)
        same_frame = seq is not None and seq == last_seq

        if frame is None:
            # 停止画像はオーバーレイを描画しないので、seq のみで重複排除する。
            # ただし生フレームと同じ seq が来ても、画面上はまだ停止画像では
            # ない。停止画像専用の seq 記録で重複を判定し、カメラ停止の検知を
            # 逃がさない（stopCapture 後は tick 自体が回らないので無限再描画に
            # はならない）。
            last_disabled_seq = getattr(self, "_last_disabled_seq", None)
            if seq is not None and seq == last_disabled_seq:
                return False
            shown = self._showDisabled()
            if shown:
                if seq is not None:
                    self._last_disabled_seq = seq
                # カメラ停止の告警は tick 毎のログになるので、生フレームから
                # 停止画像へ移った瞬間に 1 回だけ出す。
                if not getattr(self, "_last_shown_disabled", False):
                    self._last_shown_disabled = True
                    logger.warning(
                        "カメラから frame を取得できないため停止画像を表示する seq={}",
                        seq,
                    )
            return shown

        overlay = self.overlay  # 1 回だけ読む（property は毎回新規 dataclass）
        # 差し替えられた各コンポーネントの同一性（is）で変更を検知する
        # （押下→解放で同値に戻るケースでも再描画契約を守るため）。
        last_overlay = getattr(self, "_last_overlay", None)
        same_overlay = (
            last_overlay is not None
            and overlay.left_stick is last_overlay.left_stick
            and overlay.right_stick is last_overlay.right_stick
            and overlay.guide is last_overlay.guide
            and overlay.img_rect is last_overlay.img_rect
            and overlay.badge is last_overlay.badge
        )
        if same_frame and same_overlay:
            return False
        if same_frame:
            # 新しいフレームは無いがオーバーレイだけ変わった → 映像の複製から
            # オーバーレイだけ描き直す（カメラバッファは再読しない）。
            composed = self._surface.recompose(overlay)
        else:
            composed = self._surface.compose(self._prepared(frame), overlay)
        # 合成が落ちても提示は呼ぶ。1 tick 1 回の提示という現状を保ち、
        # どちらの reason で落ちたかを両方観測できるようにする。
        presented = self._surface.present()
        shown = self._note_render(composed, presented)
        # 提示が成功を返しても合成が落ちていれば画出していない。出たときだけ
        # 进入済みにする。
        if shown:
            self._last_overlay = overlay
            self._last_shown_disabled = False
            if seq is not None:
                self._last_frame_seq = seq
        return shown

    def _prepared(self, frame: Any) -> Any:
        """表示する BGR フレーム。処理が要らなければ入力そのもの。"""
        if not self._filter_enabled and not self._correction_active:
            return frame
        return self._convert(frame)

    def _convert(self, frame: Any) -> np.ndarray:
        """補正と抽出を順に適用した BGR を作業バッファへ作る。

        縮小も BGR→RGB 変換もしない。縮小はカメラ側へ移り、色順は DIB が
        BGR をそのまま取るので不要になった。補正→抽出の順は従来どおり。
        """
        work = frame
        # 形が違うフレームは補正・抽出の作業バッファへ入らない（dst 書き込みが
        # 毎 tick 例外になり、包括 except がログを埋める）。判断は合成側の
        # dimension_mismatch に任せ、ここは素通しする。作業バッファは補正が
        # 無効な間は None なので、有無を先に見る。
        buf = self._correct_buf
        if buf is not None and frame.shape[:2] != buf.shape[:2]:
            return frame
        if self._correction_active:
            work = _pf.apply_correction(work, self._correction, dst=self._correct_buf)
        if self._filter_enabled:
            work = _pf.apply_filter(
                work,
                self._filter_lower,
                self._filter_upper,
                self._filter_mode,
                dst=self._filter_buf,
            )
        return work

    def _showDisabled(self) -> bool:
        """停止中の画像を描く。1 枚出せたかを返す。"""
        composed = self._surface.compose(self._disabled, OverlayState())
        presented = self._surface.present()
        return self._note_render(composed, presented)

    def _note_render(
        self, composed: RenderResult | None, presented: RenderResult | None
    ) -> bool:
        """合成・提示の落ちを数え、同じ reason のログは 1 度だけ出し、成否を返す。

        RenderResult を返さない合成・提示は成否の証拠が無いので成功とみなす。
        """
        # __new__ だけで組んだインスタンスは __init__ を経由しないので getattr で開く。
        logged: set[str] | None = getattr(self, "_logged_render_failures", None)
        if logged is None:
            logged = self._logged_render_failures = set()
        for stage, result in (("compose", composed), ("present", presented)):
            if result is None or result.ok:
                continue
            if stage == "compose" and result.detail == _DIMENSION_MISMATCH:
                self._camera_observation[DISCARD_COUNTER] = (
                    self._camera_observation.get(DISCARD_COUNTER, 0) + 1
                )
            if result.detail in logged:
                continue
            logged.add(result.detail)
            logger.warning(
                "プレビュー描画に失敗 stage={} detail={} {}={}",
                stage,
                result.detail,
                DISCARD_COUNTER,
                self._camera_observation.get(DISCARD_COUNTER, 0),
            )
        return all(result is None or result.ok for result in (composed, presented))

    def getStats(self) -> dict[str, float]:
        """表示実測を返す。呼ぶたびに区切り直す（期間fps方式）。

        戻り値は {"fps": 実際に描いた枚数/秒}。Camera.getStats と
        並べると「機器が遅いか描画が遅いか」が分かる。

        描画スレッドがあるときは、そのカウンタを読む。ここで Tk 側の
        ``_stat_shown`` を読むと常に 0 になる（描画は Tk スレッドでは
        起きない）。
        """
        pump = getattr(self, "_pump", None)
        if pump is not None:
            return pump.take_stats()
        now = time.perf_counter()
        shown, began_at = self._stat_shown, self._stat_began_at
        draw_ms, draw_max_ms = self._stat_draw_ms, self._stat_draw_max_ms
        self._stat_shown = 0
        self._stat_began_at = None
        self._stat_draw_max_ms = 0.0
        return format_draw_stats(shown, began_at, now, draw_ms, draw_max_ms)

    def setFps(self, fps: Any) -> None:
        """描画 FPS を変更し、clock がある場合は再アンカーする。"""
        fps_value = _validated_preview_fps(fps)
        if fps_value == self._configured_fps:
            return
        self._configured_fps = fps_value
        self.next_frames = 1000.0 / fps_value
        phase_lock = getattr(self, "_phase_lock", None)
        if phase_lock is not None:
            phase_lock.set_period(round(1e9 / fps_value))
        if self._preview_clock is not None:
            self._preview_clock.set_fps(fps_value)
        pump = getattr(self, "_pump", None)
        if pump is not None:
            pump.set_fps(fps_value)
        logger.info(f"FPS set to {fps_value} (interval {self.next_frames:.1f} ms)")

    def setShowsize(self, show_height: int, show_width: int) -> None:
        """要求する表示サイズを変更する。受け皿と座標変換の基準も追従させる
        （子窓そのものは作り直さない）。

        ``<Configure>`` が来れば受け皿への resize はそちらが担当するが、幾何
        マネージャが要求サイズどおりに割り当てないことがあるため、ここでも
        同じ値を入れておく。作業バッファはキャプチャ解像度で固定なので、
        作り直さない。
        """
        self.show_width = int(show_width)
        self.show_height = int(show_height)
        self.show_size = (self.show_width, self.show_height)
        self.config(width=self.show_width, height=self.show_height)
        # fit（stretch=nsew）時は要求最小サイズで実寸の受け皿を縮めない。
        actual_w = 0
        actual_h = 0
        sticky = ""
        if getattr(self, "tk", None) is not None:
            try:
                actual_w = int(self.winfo_width())
                actual_h = int(self.winfo_height())
                sticky = str(self.grid_info().get("sticky", ""))
            except (tk.TclError, AttributeError):
                actual_w = 0
                actual_h = 0
                sticky = ""
        if actual_w > 1 and actual_h > 1 and set(sticky) >= {"n", "s", "e", "w"}:
            self._viewport = (actual_w, actual_h)
        else:
            self._viewport = (self.show_width, self.show_height)
        self._surface.resize(self._viewport)
        pump = getattr(self, "_pump", None)
        if pump is not None:
            pump.notify()
        self._refreshSelftestMirror()
        logger.info(f"Show size set to {self.show_width} x {self.show_height}")

    def saveCapture(self) -> None:
        """現在のフレームを画像として保存する。"""
        self.camera.saveCapture()
