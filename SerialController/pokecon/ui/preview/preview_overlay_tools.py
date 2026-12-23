"""Coordinate mapping, range screenshot, eyedropper, ImgRect, and status badge mixin."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import cv2
from loguru import logger
from pokecon.domain.coordinates import CoordinateMapper, fit_rect
from pokecon.domain.preview_renderer import (
    TK_COLORREF,
    BadgeState,
    ImgRectState,
    OverlayRectItem,
    OverlayTextItem,
    RectState,
    colorref_from_name,
)


class PreviewOverlayToolsMixin:
    """Mixin providing coordinate mapping, range SS, eyedropper, ImgRect, and badge tools."""

    if TYPE_CHECKING:
        camera: Any
        master: Any
        _viewport: tuple[int, int]
        _guide: RectState
        _img_rect: ImgRectState
        _badge: BadgeState
        _extra_rects: dict[str, OverlayRectItem]
        _extra_rect_timers: dict[str, str]
        _extra_rects_tuple: tuple[OverlayRectItem, ...]
        _extra_texts: dict[str, OverlayTextItem]
        _extra_text_timers: dict[str, str]
        _extra_texts_tuple: tuple[OverlayTextItem, ...]
        _select_after_id: str | None
        _rect_after_id: str | None
        ss: Any
        min_x: int
        min_y: int
        max_x: int
        max_y: int

        def _badge_state(self) -> BadgeState: ...
        def BindLeftClick(self) -> None: ...
        def BindRightClick(self) -> None: ...
        def UnbindLeftClick(self) -> None: ...
        def UnbindRightClick(self) -> None: ...
        def after(self, ms: int, func: Any = None, *args: Any) -> str: ...
        def after_cancel(self, id: str) -> None: ...

    def _mapper(self, frame: Any = None) -> CoordinateMapper:
        """キャプチャ座標と表示座標の変換層を組み立てる。

        ``frame`` は、これから添字で切り出すフレームそのもの。渡された
        ときは必ずその形から capture_size を取る。カメラに要求した大きさを
        引き算すると、要求と実際が食い違うフレームを掴んだときに範囲内に
        収まったまま別の画素を返してしまい、どこにも例外が出ない。

        ``frame`` が無いのは、その呼び出し側がフレームを一切扱わない
        ときだけ（枠を描くだけの経路）。配列に手を伸ばさないので、
        切り出す先が無いと分かるこの場合は camera の申告した名目サイズで
        よい。未接続カメラが 0 を申告してきても、その結果は読み込みも
        保存も起きない座標に落ちるだけ。

        表示側の大きさは ``self._viewport`` へ ``fit_rect`` を通したものを使う。
        受け皿は映像を枠に収めて余白付きで中央に置くので、変換側も同じ配置を
        知らないと余白のぶんだけクリック位置がずれる。映像そのものの矩形
        （余白は含めない）が display_size、余白の位置が display_origin になる。
        描画側と同じ計算を 1 箇所で共有するのが目的。
        """
        capture_size = (
            self.camera.capture_size
            if frame is None
            else (int(frame.shape[1]), int(frame.shape[0]))
        )
        origin_x, origin_y, width, height = fit_rect(capture_size, self._viewport)
        return CoordinateMapper(
            capture_size=capture_size,
            display_size=(width, height),
            display_origin=(origin_x, origin_y),
        )

    def _eventToCapture(self, event: Any) -> tuple[int, int]:
        """マウスイベントの座標をキャプチャ座標へ直す。

        すべての入力がここを入口にして、以後はキャプチャ座標だけで扱う。
        倍率と余白はビューポートから毎回求める（リサイズ直後でもずれない）。
        変換を 1 箇所に閉じ込めて、入力ごとに別の計算を持たないようにする。

        クランプはしない（変換だけを 1 箇所へ閉じ込める）。余白のクリックを
        映像の端に丸めるのは呼び出し側の責務で、範囲キャプチャの押下
        （StartRangeSS）も自分で丸める。押下と変換は同じフレームを前提に
        する（範囲キャプチャは押下時に固定した self.ss を基準に丸める）。四隅や中心だけを見る経路の丸め先は
        ``mouseCtrlLeftPress`` の責務。
        """
        return self._mapper().to_capture(event.x, event.y)

    # ------------------------------------------------------------------
    # 範囲スクリーンショット (Ctrl+Shift+ドラッグ)
    # ------------------------------------------------------------------
    def StartRangeSS(self, event: Any) -> None:
        """範囲選択を開始する。選択枠は最初からキャプチャ座標で持つ。"""
        # 選択中フレームを保持するのでコピーを受け取る
        self.ss = self.camera.readFrame(copy=True)
        if self.master.is_use_left_stick_mouse.get():
            self.UnbindLeftClick()
        if self.master.is_use_right_stick_mouse.get():
            self.UnbindRightClick()

        # 選択するのは 1 つの枠で、切り出すのも描画するのも同じフレーム上の
        # 座標なので、入口で一度変換して以降は持ち回すだけにする。
        # 変換は _eventToCapture の 1 箇所に閉じ込めたまま、押下だけを
        # クランプする。余白（letterbox/pillarbox）で押すと範囲外のキャプチャ
        # 座標になり、numpy は範囲外を黙って切るため「選んでいない領域」が
        # 保存される。丸め先は MotionRangeSS と同じ選択中フレーム。
        if self.ss is None:
            # 押下時にフレームが無い（カメラ未接続・読み取り失敗）。座標を
            # 作っても切り出す先が無いので、選択そのものを始めない。
            print("カメラが開いていません（範囲キャプチャはできません）")
            return
        capture_x, capture_y = self._eventToCapture(event)
        _mapper = self._mapper(self.ss)
        capture_width, capture_height = _mapper.capture_size
        self.min_x = min(capture_width, max(0, capture_x))
        self.min_y = min(capture_height, max(0, capture_y))
        # クリックだけで離したときに前回の max が残らないよう、ここで揃える。
        self.max_x, self.max_y = self.min_x, self.min_y
        self._guide = RectState(
            x0=self.min_x,
            y0=self.min_y,
            x1=self.min_x + 1,
            y1=self.min_y + 1,
            visible=True,
        )

        logger.info(
            "Mouse down: Show ({}, {}) / Capture ({}, {})".format(
                event.x,
                event.y,
                self.min_x,
                self.min_y,
            )
        )

        if self.master.is_use_left_stick_mouse.get():
            self.BindLeftClick()
        if self.master.is_use_right_stick_mouse.get():
            self.BindRightClick()

    def MotionRangeSS(self, event: Any) -> None:
        """ドラッグ中の選択枠を追従させる。"""
        # クランプの基準は表示サイズではなくキャプチャ側の大きさにする。
        # Motion はウィジェット箱の外まで届くので、表示サイズで縛ると余白や
        # 原点のぶんだけ位置がずれた座標になる。選択中フレームの形から取る
        # ので、カメラの要求サイズとの食い違いの影響も受けない。
        mapper = self._mapper(self.ss)
        capture_x, capture_y = mapper.to_capture(event.x, event.y)
        capture_width, capture_height = mapper.capture_size
        self.max_x = min(capture_width, max(0, capture_x))
        self.max_y = min(capture_height, max(0, capture_y))
        # 端は包含端で持ち、renderer 側で GDI の +1 補正をする。
        self._guide = replace(self._guide, x1=self.max_x + 1, y1=self.max_y + 1)

    def ReleaseRangeSS(self, event: Any) -> None:
        """選択範囲を切り出して保存する。min/max はすでにキャプチャ座標。"""
        logger.info(
            "Mouse up: Show ({}, {}) / Capture ({}, {})".format(
                event.x,
                event.y,
                self.max_x,
                self.max_y,
            )
        )
        if self.min_x > self.max_x:
            self.min_x, self.max_x = self.max_x, self.min_x
        if self.min_y > self.max_y:
            self.min_y, self.max_y = self.max_y, self.min_y

        # ここで二度と変換しない。StartRangeSS / MotionRangeSS が
        # キャプチャ座標で持ち回しているので、二度目の変換は縮尺を
        # 二重に掛けることになる（余白のある表示では 2 回分ずれる）。
        crop_x0, crop_y0 = self.min_x, self.min_y
        crop_x1, crop_y1 = self.max_x, self.max_y
        # loguru はファイル（と stderr）へしか出ず、ログ欄（sys.stdout 経由）には
        # 出さない。saveCapture の戻り値を捨てると、押した本人には「何も起きな
        # かった」と「保存された」の区別がつかないので、成否を 1 行だけ出す。
        if crop_x1 - crop_x0 < 1 or crop_y1 - crop_y0 < 1:
            # 面積 0 の選択は切り出す意味が無い。そのまま渡すと numpy が空を
            # 返して imwrite が失敗し、「保存に失敗」とだけ出て理由が分からない。
            print("範囲が小さすぎます（ドラッグで範囲を選んでください）")
        else:
            saved = self.camera.saveCapture(
                crop=1,
                crop_ax=[crop_x0, crop_y0, crop_x1, crop_y1],
            )
            if saved:
                saved_to = getattr(self.camera, "capture_dir", "Captures")
                print(
                    f"範囲キャプチャを保存しました: ({crop_x0}, {crop_y0})-"
                    f"({crop_x1}, {crop_y1}) → {saved_to}"
                )
            else:
                print("範囲キャプチャに失敗しました（詳細はログファイル）")

        # after には呼び出し可能オブジェクトを渡す（直接呼ぶと即時実行になる）
        # 予約 ID は控えておく。終了時に残っていると破棄途中の Frame を
        # 触るため、stopCapture で取り消す。
        try:
            if self._select_after_id is not None:
                self.after_cancel(self._select_after_id)
        except Exception:
            pass
        try:
            self._select_after_id = self.after(250, self._clearGuide)
        except Exception:
            self._select_after_id = None

        if self.master.is_use_left_stick_mouse.get():
            self.BindLeftClick()
        if self.master.is_use_right_stick_mouse.get():
            self.BindRightClick()

    def _clearGuide(self) -> None:
        """範囲選択枠を消す。"""
        self._guide = RectState()

    # ------------------------------------------------------------------
    # 色取得 (Ctrl+左クリック)
    # ------------------------------------------------------------------
    def mouseCtrlLeftPress(self, event: Any) -> None:
        """クリック位置の座標と色を表示する。"""
        frame = self.camera.readFrame()
        if frame is None:
            logger.warning("no frame available")
            return
        if self.master.is_use_left_stick_mouse.get():
            self.UnbindLeftClick()

        # 1画素の色を見るためだけに 1280x720 全体を BGR→RGB, RGB→HSV と
        # 2回変換すると約5.5MB を走査することになり、クリックのたびに
        # 数十ms 止まる。先に座標を求め、その 1x1 だけを変換する。
        # 変換層は切り出すフレームそのものから組むので、倍率（表示面 ÷
        # フレーム幅）と上限（フレーム幅 − 1）が別の大きさに由来する
        # ことが起こらない。
        px, py = self._mapper(frame).to_capture(event.x, event.y, clamp=True)
        pixel = frame[py : py + 1, px : px + 1]
        rgb = cv2.cvtColor(pixel, cv2.COLOR_BGR2RGB)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        r, g, b = rgb[0, 0]
        h, s, v = hsv[0, 0]
        logger.info(
            "Mouse down: Show ({}, {}) / Capture ({}, {})".format(
                event.x, event.y, px, py
            )
        )
        logger.info(f"Color [R: {r}, G: {g}, B: {b}] / HSV [H: {h}, S: {s}, V: {v}]")

    def mouseCtrlLeftRelease(self, event: Any) -> None:
        """左スティック操作のバインドを戻す。"""
        if self.master.is_use_left_stick_mouse.get():
            self.BindLeftClick()

    def ImgRect(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        outline: str,
        tag: str = "",
        ms: int = 2000,
    ) -> None:
        """キャプチャ座標で指定された矩形をそのまま描く。

        tag は後方互換のため受け取るが、枠は1組だけを使い回すので
        参照しない。消去の予約も after_cancel で前回分を取り消してから
        入れ直すため、予約が積み上がることはない。

        外面だけ capture 座標を 1.0 拡がっている（従来の 4.5px 白い枠）。
        内面は補正なし。1つにまとめると白い枠が黙って消える。

        受け皿はキャプチャ解像度のバックバッファへ描くので、ここでの
        座標変換は不要になった。表示座標へ直すと、表示される枠が検出された
        画素の 2 倍（または 1/2 倍）の位置にずれてしまう。
        """
        # 認識矩形は float で届く。オーバーレイは整数しか持てないため、
        # 外面は 1px 拡げた値まで含めてここで画素番号に落とす。
        self._img_rect = ImgRectState(
            outer=RectState(
                x0=round(x1 - 1.0),
                y0=round(y1 - 1.0),
                x1=round(x2 + 1.0),
                y1=round(y2 + 1.0),
            ),
            inner=RectState(x0=round(x1), y0=round(y1), x1=round(x2), y1=round(y2)),
            visible=True,
            # 未知の名前は白に落とす。Tk なら unknown color name で例外に
            # なっていたが、この経路は CaptureAreaProxy が debug で握り
            # 潰すので、枠が出ないより白で描くほうが取りこぼしが無い。
            color=colorref_from_name(outline, TK_COLORREF["white"]),
        )
        if self._rect_after_id is not None:
            self.after_cancel(self._rect_after_id)
        self._rect_after_id = self.after(ms, self.deleteImageRect)

    def deleteImageRect(self, tag: str = "") -> None:
        """ImgRect で描いた枠を隠す（状態は残すので同じ枠を使い回せる）。"""
        self._rect_after_id = None
        self._img_rect = replace(self._img_rect, visible=False)

    # ------------------------------------------------------------------
    # タグ付き矩形・テキストオーバーレイ / ポップアップ画像（ext 互換）
    # ------------------------------------------------------------------
    def _extra_rects_state(self) -> tuple[OverlayRectItem, ...]:
        cached = getattr(self, "_extra_rects_tuple", None)
        if cached is None:
            cached = self._extra_rects_tuple = ()
        return cached

    def _extra_texts_state(self) -> tuple[OverlayTextItem, ...]:
        cached = getattr(self, "_extra_texts_tuple", None)
        if cached is None:
            cached = self._extra_texts_tuple = ()
        return cached

    def _ensure_extra_overlay_stores(self) -> None:
        if not hasattr(self, "_extra_rects"):
            self._extra_rects = {}
        if not hasattr(self, "_extra_rect_timers"):
            self._extra_rect_timers = {}
        if not hasattr(self, "_extra_rects_tuple"):
            self._extra_rects_tuple = ()
        if not hasattr(self, "_extra_texts"):
            self._extra_texts = {}
        if not hasattr(self, "_extra_text_timers"):
            self._extra_text_timers = {}
        if not hasattr(self, "_extra_texts_tuple"):
            self._extra_texts_tuple = ()

    def _sync_extra_rects_tuple(self) -> None:
        self._extra_rects_tuple = tuple(self._extra_rects.values())

    def _sync_extra_texts_tuple(self) -> None:
        self._extra_texts_tuple = tuple(self._extra_texts.values())

    def displayRectangle(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        tag: str = "",
        ms: int = 2000,
        color: str = "blue",
        outer_color: str = "white",
    ) -> None:
        """タグ付きの任意矩形をプレビューへ表示する（ms<=0 で常駐）。"""
        self._ensure_extra_overlay_stores()
        key = str(tag) if tag else f"rect_{id(self)}_{len(self._extra_rects)}"
        prev_timer = self._extra_rect_timers.pop(key, None)
        if prev_timer is not None:
            try:
                self.after_cancel(prev_timer)
            except Exception:
                pass
        self._extra_rects[key] = OverlayRectItem(
            tag=key,
            outer=RectState(
                x0=round(x1 - 1.0),
                y0=round(y1 - 1.0),
                x1=round(x2 + 1.0),
                y1=round(y2 + 1.0),
                visible=True,
            ),
            inner=RectState(
                x0=round(x1),
                y0=round(y1),
                x1=round(x2),
                y1=round(y2),
                visible=True,
            ),
            color=colorref_from_name(color, TK_COLORREF["blue"]),
            outer_color=colorref_from_name(outer_color, TK_COLORREF["white"]),
        )
        self._sync_extra_rects_tuple()
        if int(ms) > 0:
            self._extra_rect_timers[key] = self.after(
                int(ms), lambda k=key: self.deleteRectangle(k)
            )

    def deleteRectangle(self, tag: str | None = None) -> None:
        """タグ指定の矩形（None/空で全矩形）を消す。"""
        self._ensure_extra_overlay_stores()
        if not tag:
            for timer_id in list(self._extra_rect_timers.values()):
                try:
                    self.after_cancel(timer_id)
                except Exception:
                    pass
            self._extra_rect_timers.clear()
            if self._extra_rects:
                self._extra_rects.clear()
                self._sync_extra_rects_tuple()
            return
        key = str(tag)
        prev_timer = self._extra_rect_timers.pop(key, None)
        if prev_timer is not None:
            try:
                self.after_cancel(prev_timer)
            except Exception:
                pass
        if key in self._extra_rects:
            del self._extra_rects[key]
            self._sync_extra_rects_tuple()

    def displayText(
        self,
        x: float,
        y: float,
        text: str,
        *,
        tag: str = "",
        ms: int = 2000,
        font: str = "",
        fontsize: int = 20,
        color: str = "black",
    ) -> None:
        """タグ付きの任意テキストをプレビューへ表示する（ms<=0 で常駐）。"""
        self._ensure_extra_overlay_stores()
        key = str(tag) if tag else f"text_{id(self)}_{len(self._extra_texts)}"
        prev_timer = self._extra_text_timers.pop(key, None)
        if prev_timer is not None:
            try:
                self.after_cancel(prev_timer)
            except Exception:
                pass
        self._extra_texts[key] = OverlayTextItem(
            tag=key,
            x=round(x),
            y=round(y),
            text=str(text),
            font=str(font or ""),
            fontsize=max(8, int(fontsize)),
            color=colorref_from_name(color, TK_COLORREF["black"]),
        )
        self._sync_extra_texts_tuple()
        if int(ms) > 0:
            self._extra_text_timers[key] = self.after(
                int(ms), lambda k=key: self.deleteText(k)
            )

    def deleteText(self, tag: str | None = None) -> None:
        """タグ指定のテキスト（None/空で全テキスト）を消す。"""
        self._ensure_extra_overlay_stores()
        if not tag:
            for timer_id in list(self._extra_text_timers.values()):
                try:
                    self.after_cancel(timer_id)
                except Exception:
                    pass
            self._extra_text_timers.clear()
            if self._extra_texts:
                self._extra_texts.clear()
                self._sync_extra_texts_tuple()
            return
        key = str(tag)
        prev_timer = self._extra_text_timers.pop(key, None)
        if prev_timer is not None:
            try:
                self.after_cancel(prev_timer)
            except Exception:
                pass
        if key in self._extra_texts:
            del self._extra_texts[key]
            self._sync_extra_texts_tuple()

    def popupImage(self, image_bgr: Any, title: str = "image") -> Any:
        """BGR 画像を別ウィンドウで表示する（GUI スレッド専用）。"""
        import tkinter as tk

        from PIL import Image, ImageTk

        parent: Any = getattr(self, "master", None) or self
        top = tk.Toplevel(parent)
        top.title(str(title or "image"))
        rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
        photo = ImageTk.PhotoImage(image=Image.fromarray(rgb))
        label = tk.Label(top, image=photo)
        label._pokecon_photo = photo  # type: ignore[attr-defined]
        label.pack()
        return top

    # ------------------------------------------------------------------
    # 左上の状態バッジ
    # ------------------------------------------------------------------
    def setBadge(
        self,
        text: str,
        background: int,
        foreground: int = 0x00FFFFFF,
    ) -> None:
        """プレビュー左上に描く状態バッジを差し替える。

        「何をいつ入れるか」は呼び出し側の責務で、このメソッドは渡された文字列と
        色を renderer へ渡すだけ。色は Win32 ``COLORREF`` (0x00BBGGRR) で、
        Tk の色名ではない。

        **内容が同じなら何もしない。** ``_drawFrame`` はオーバーレイの変化を
        各成分の同一性 (``is``) で判定するので、同じ内容の BadgeState を作り
        直すと「変化した」と読まれ、静止している窓が毎フレーム recompose される。
        状態ポーラが同じ状態を返し続けるのは正常なので、ここで新しい
        インスタンスを作ってはならない。
        """
        current = self._badge_state()
        if (
            current.text == text
            and current.background == background
            and current.foreground == foreground
        ):
            return
        self._badge = BadgeState(
            text=text,
            background=background,
            foreground=foreground,
            # 空文字は「何も言わない」。描かせないので visible は False に
            # なる。文字だけ持った空のバッジは、測定結果が 0 で箱だけが
            # 描かれる壊れた表示になる。
            visible=bool(text),
        )

    def clearBadge(self) -> None:
        """バッジを消す。既に非表示なら何もしない（非表示も一種の状態）。"""
        if not self._badge_state().visible:
            return
        self._badge = BadgeState()
