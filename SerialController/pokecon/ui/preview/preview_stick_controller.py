"""Mouse virtual stick controller and input binding mixin for CaptureArea."""

from __future__ import annotations

import math
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from loguru import logger
from pokecon.domain.preview_renderer import StickState
from pokecon.ui.preview.serial_sender_guard import (
    STICK_SEND_INTERVAL,
    STICK_SEND_MAG_STEP,
    _StickRecorder,
    live_sender,
)

if TYPE_CHECKING:
    from pokecon.domain.coordinates import CoordinateMapper

MOTION_MIN_INTERVAL = 0.008


class PreviewStickControllerMixin:
    """Mixin providing mouse virtual stick tracking, throttling, and bindings."""

    if TYPE_CHECKING:
        ser: Any
        master: Any
        radius: int
        _stick_radius: float
        _motion_last: dict[str, float]
        _lrec: _StickRecorder | None
        _rrec: _StickRecorder | None
        _langle: float | None
        _lmag: float | None
        _rangle: float | None
        _rmag: float | None
        _stick_left: StickState
        _stick_right: StickState
        lx_init: int
        ly_init: int
        rx_init: int
        ry_init: int

        def _eventToCapture(self, event: Any) -> tuple[int, int]: ...
        def _mapper(self, frame: Any = None) -> CoordinateMapper: ...
        def config(self, *args: Any, **kwargs: Any) -> Any: ...
        def bind(self, *args: Any, **kwargs: Any) -> Any: ...
        def unbind(self, *args: Any, **kwargs: Any) -> Any: ...

    def _angleMag(self, event: Any, x_init: int, y_init: int) -> tuple[float, float]:
        """中心からの角度(度)と 0〜1 に丸めた倒し量を返す。

        ``x_init``/``y_init`` は押下位置のキャプチャ座標、``event`` も
        キャプチャ座標へ直してから差を取る。半径もキャプチャ座標に直した
        ``_stick_radius`` で割るので、「画面上で 60px 動かした」操作が
        そのまま最大倒しになる。片方だけ変換すると、画面を縮小していると
        きの操作だけ最大まで倒らなくなる。

        スカラー1個の計算に numpy を使うと ufunc のディスパッチが乗り
        math の5〜10倍遅い。ここはマウス Motion のたびに呼ばれるので
        math を使う（numpy は画像処理側だけで使う）。
        """
        cursor_x, cursor_y = self._eventToCapture(event)
        dx = cursor_x - x_init
        dy = y_init - cursor_y
        angle = math.degrees(math.atan2(dy, dx))
        mag = math.hypot(dx, dy) / self._stick_radius
        return angle, min(max(mag, 0.0), 1.0)

    def _sendStick(self, side: str, angle: float, mag: float) -> None:
        """片側のスティック値を送る。

        生の送信行を組み立てるのをやめ、送信側が持つ現在の姿勢へ
          差分だけを申告する形に変えた。

        なぜ変えるか:
          旧実装は行全体を組み立てていた。この行は先頭のボタンが固定値で、
          もう片方のスティックも中立で埋めていた。つまり自分が知らない項目まで
          自分の値で上書きしていた。結果、
            ・スクリプトが押していたボタンが外れる
            ・左を倒したまま右を倒せない
          という2つの不具合が出ていた。どちらも行全体を送ることが原因。

        差分の申告なら、触っていない項目（ボタン・十字キー・
          もう片方のスティック）は送信側の現在値のまま保たれる。
          これで上の2件が仕組み上起きなくなる。

        古い版への退避:
          送信側が古い版（差分の申告を受けられない）の場合は、従来どおり
          生の行を送る。移行の途中でも動き続けるようにするため。
           どの段階でも必ず動く形を保つ。
        """
        ser = live_sender(self.ser)
        if ser is None:
            return
        x, y = self._stickXY(angle, mag)

        # 送り主付きの操作口を通す。
        #   setStick / sendPosture は「誰の操作か」を送信側へ伝えるので、
        #   入力の優先付けを有効にしたとき、マウス操作を人の手入力として
        #   優先できる。applyStick を直接呼ぶと優先付けを素通りしていた。
        #   なお setStick 自体は常時受け付ける（連続値に所有権は無い）。
        #   旧来の送信経路の sendPosture は優先付けに従い、棄却時は送らない。
        #   常時送信経路では applyStick が最新の値置き場へ直行しているため、
        #   値は届く（sendPosture は常時送信経路では何もしない）。
        set_stick = getattr(ser, "setStick", None)
        send_posture = getattr(ser, "sendPosture", None)
        if callable(set_stick) and callable(send_posture):
            if set_stick(side, x, y, source="mouse"):
                send_posture(source="mouse")
            return
        # 姿勢 API 非対応の送信側へボタン固定の生行 "3 8 ..." は絶対に送らない
        # （他所有者のボタン落ち・片側スティック上書き事故を防ぐため）。
        logger.debug("姿勢 API 非対応のためマウススティック入力をスキップしました")

    def _stickXY(self, angle: float, mag: float) -> tuple[int, int]:
        """角度と倒し量を 0〜255 の座標へ直す。

        _stickHex と同じ計算をして、16進へ直す前の整数を返す。
          _stickHex は hex() で "0x80" の形にするが、姿勢へ渡すのは
          数値なので、共通部分だけをここへ出した。
        丸め方（int()）まで _stickHex と揃えること。round() に
          変えると1ずれる座標が出て、旧実装と送信行が一致しなくなる。
        """
        rad = math.radians(angle)
        x = int(128 + mag * 127.5 * math.cos(rad))
        y = int(128 - mag * 127.5 * math.sin(rad))
        return x, y

    def _stickHex(self, angle: float, mag: float) -> str:
        """角度と倒し量を、シリアルに流す x y の16進表記に変換する。

        旧送信側へ退避したときだけ使う。_stickXY と同じ値を返すこと。
        丸めがずれると送信行が変わるため、変えるときは両方を揃える。
        """
        x, y = self._stickXY(angle, mag)
        return f"{hex(x)} {hex(y)}"

    def _sendNeutralStick(self, side: str) -> None:
        """片側のスティックだけを中立へ戻して送る。

        旧実装は両方のスティックを中立に戻し、ボタンも初期値にする行を
          送っていた。これは左を離しただけなのに右まで戻し、
          押しているボタンも消していた。
        離した側だけを中立にすれば、もう片方は倒したまま残る。

        中立行はスティックだけの変化なので Sender の間引きに
          引っかかりうる。離した状態が届かないと倒したままになるため、
           呼び出し側で flushPending して必ず送り切る（従来どおり）。
        """
        # 離す操作は TTL を待たず必ず再照会する。古い「開」を信じて
        # 送ると閉じた回線へ投げ、古い「閉」を信じると中立が届かず
        # 倒したまま残る。離す頻度は低いので RPC 1回のコストは問題ない。
        ser = live_sender(self.ser, _force_refresh=True)
        if ser is None:
            return
        # 離す操作も送り主付きの操作口を通す（送り主はマウス）。
        set_stick = getattr(ser, "setStick", None)
        send_posture = getattr(ser, "sendPosture", None)
        if callable(set_stick) and callable(send_posture):
            if set_stick(side, 128, 128, source="mouse"):
                send_posture(source="mouse")
            return
        logger.debug("姿勢 API 非対応のためマウススティック中立復帰をスキップしました")

    def _armStick(self, side: str, x: int, y: int) -> None:
        """押下。外周円の中心は操作点に留め、ノブも同じ位置に置く。

        ``x``/``y`` はキャプチャ座標、``radius`` はその座標系に直した
        ``_stick_radius`` を使う。オーバーレイは全面キャプチャ座標で描かれる
        ので、ここを表示座標のままだと縮尺ぶんだけ円が小さく／ノブがずれる。
        """
        state = StickState(
            active=True,
            center_x=x,
            center_y=y,
            radius=self._stick_radius,
            knob_x=x,
            knob_y=y,
        )
        if side == "L":
            self._stick_left = state
        else:
            self._stick_right = state

    def _dragStick(
        self, side: str, event: Any, x_init: int, y_init: int, angle: float, mag: float
    ) -> None:
        """ノブを移動する。振り切っているときは外周円の外へ貼り付ける。

        外周円の中心は動かさない。押した位置がそのまま円の中心で、
        何回ドラッグしても動かない（設計 5節）。

        振り切りの位置は押下位置から d = radius + radius//11 の円周上。
        画面の y は下向きなので、sin だけ符号を反転する。GDI は整数しか
        取れないので round する（半径は最大 0.5px ずれるが、
        端数分は表現できない）。``x_init``/``y_init`` と半径はどちらも
        キャプチャ座標系なので、この計算は表示縮尺に依存しない。
        """
        if mag >= 1:
            d = self._stick_radius + self._stick_radius // 11
            rad = math.radians(angle)
            knob_x = round(x_init + d * math.cos(rad))
            knob_y = round(y_init - d * math.sin(rad))
        else:
            knob_x, knob_y = self._eventToCapture(event)
        if side == "L":
            current = self._stick_left
        else:
            current = self._stick_right
        state = replace(current, knob_x=knob_x, knob_y=knob_y)
        if side == "L":
            self._stick_left = state
        else:
            self._stick_right = state

    def _releaseStick(self, side: str) -> None:
        """離した。外周円とノブを消したのと同じ状態へ戻す。"""
        if side == "L":
            self._stick_left = StickState()
        else:
            self._stick_right = StickState()

    def _pressing(
        self,
        event: Any,
        side: str,
        x_init: int,
        y_init: int,
        prev_angle: float | None,
        prev_mag: float | None,
        rec: _StickRecorder | None,
    ) -> tuple[float | None, float | None]:
        """ドラッグ中の共通処理。今回の角度と倒し量を返す。

        送信の間引きは記録(rec)の有無と切り離す。旧実装は条件が逆で、
        ログ無効（既定 isTakeLog=False）のときに間引き無しで毎回送って
        いた。マウスの Motion は毎秒100回以上届くのに 9600bps では1行
        約19ms かかるため、通常運用でシリアルが詰まり操作が数百ms遅れて
        効く状態になっていた。
        """
        now = time.perf_counter()
        last = self._motion_last.get(side)
        if last is not None and now - last < MOTION_MIN_INTERVAL:
            return prev_angle, prev_mag
        self._motion_last[side] = now
        angle, mag = self._angleMag(event, x_init, y_init)

        if self._shouldSend(mag, prev_angle, prev_mag):
            self._sendStick(side, angle, mag)
        if rec is not None and prev_angle is not None and prev_mag is not None:
            rec.add(angle, mag)

        self._dragStick(side, event, x_init, y_init, angle, mag)
        return angle, mag

    def _shouldSend(
        self,
        mag: float,
        prev_angle: float | None,
        prev_mag: float | None,
    ) -> bool:
        """送ってよいかを判定する。間引きつつ、大きな変化は取りこぼさない。

        比較の相手は「直前のフレーム」ではなく「最後に実際に送った値」に
        する。直前フレームと比べると、中立ちょうどで手が微動したときに
        毎フレーム「中立へ戻った」と判定され、間引きが効かなくなる。

        一定間隔で間引くだけだと、振り切った瞬間や中立へ戻した瞬間が
        最大 STICK_SEND_INTERVAL ぶん遅れて効く。そこで値が大きく動いた
        ときだけ間隔を無視して即送る。

        この間引きは 1 行あたり約 19 ms を要する 9600 bps の legacy 経路
        のための措置である。live 経路は容量 1 の mailbox が最新値に畳むため、
        申告を間引いても中間座標が失われるだけで利点がない。実測では 20 Hz
        に制限されていた。したがって live 経路では毎フレーム申告する。
        """
        now = time.perf_counter()
        if self._liveStickPath():
            self._markSent(now, mag)
            return True
        if prev_angle is None or prev_mag is None:
            self._markSent(now, mag)
            return True

        last = self._last_sent_mag
        # 大きく動いた場合、振り切った場合、中立に戻した場合は即時送出する
        if abs(mag - last) >= STICK_SEND_MAG_STEP:
            self._markSent(now, mag)
            return True
        if mag >= 1.0 and last < 1.0:
            self._markSent(now, mag)
            return True
        if mag <= 0.0 and last > 0.0:
            self._markSent(now, mag)
            return True

        if now - self._last_sent < STICK_SEND_INTERVAL:
            return False
        self._markSent(now, mag)
        return True

    def _liveStickPath(self) -> bool:
        """現在の送信先が live 経路（間引きが不要な経路）かを返す。"""
        judge = getattr(self.ser, "_liveCapable", None)
        if not callable(judge):
            return False
        try:
            return bool(judge())
        except Exception:
            return False

    def _markSent(self, now: float, mag: float) -> None:
        """送出した時刻と倒し量を記録する。次回の判定に使用する。"""
        self._last_sent = now
        self._last_sent_mag = mag

    # ------------------------------------------------------------------
    # 左スティック (左ドラッグ)
    # ------------------------------------------------------------------
    def mouseLeftPress(self, event: Any, ser: Any = None) -> None:
        """左スティックの操作を開始する。"""
        # 押し始めに真値を1回だけ掴み、直後の Motion の嵐は TTL 内の
        # 使い回しで捌く。押す頻度は低いので RPC 1回は問題ない。
        live_sender(self.ser, _force_refresh=True)
        if self.master.is_use_right_stick_mouse.get():
            self.UnbindRightClick()
        self.config(cursor="dot")
        # 押下位置はキャプチャ座標で持ち続ける。Motion 側も同じ座標系で
        # 差を取るので、ここが表示座標のままだと誤差が縮尺ぶんだけ残る。
        # 表示上の半径もキャプチャ座標へ直し直して、この 1 回のドラッグのあいだ固定する。
        self.lx_init, self.ly_init = self._eventToCapture(event)
        self._stick_radius = self._mapper().length_to_capture(self.radius)
        self._armStick("L", self.lx_init, self.ly_init)
        self._langle = None
        self._lmag = None
        self._bindSafetyRelease()
        if self._lrec is not None:
            self._lrec.start()

    def mouseLeftPressing(self, event: Any, ser: Any = None, angle: float = 0) -> None:
        """左スティックを倒す。"""
        self._langle, self._lmag = self._pressing(
            event,
            "L",
            self.lx_init,
            self.ly_init,
            self._langle,
            self._lmag,
            self._lrec,
        )

    def mouseLeftRelease(self, ser: Any = None) -> None:
        """左スティックを離して中立へ戻す。"""
        self.config(cursor="tcross")
        self._sendNeutralStick("L")
        # 中立行は「スティックだけの変化」なので Sender の間引きに
        # 引っかかりうる。離した状態が届かないと倒したままになるため、
        # ここは必ず送り切る。
        flush = getattr(self.ser, "flushPending", None)
        if callable(flush):
            flush()
        self._releaseStick("L")
        self._unbindSafetyRelease()
        if self.master.is_use_right_stick_mouse.get():
            self.BindRightClick()
        if self._lrec is not None:
            self._lrec.flush(self._langle, self._lmag)

    # ------------------------------------------------------------------
    # 右スティック (右ドラッグ)
    # ------------------------------------------------------------------
    def mouseRightPress(self, event: Any, ser: Any = None) -> None:
        """右スティックの操作を開始する。"""
        # 左と同じく押し始めに真値を掴み、嵐は TTL で捌く。
        live_sender(self.ser, _force_refresh=True)
        if self.master.is_use_left_stick_mouse.get():
            self.UnbindLeftClick()
        self.config(cursor="dot")
        # 左と同じく、押下位置も半径もキャプチャ座標へ移してから固定する。
        self.rx_init, self.ry_init = self._eventToCapture(event)
        self._stick_radius = self._mapper().length_to_capture(self.radius)
        self._armStick("R", self.rx_init, self.ry_init)
        self._rangle = None
        self._rmag = None
        self._bindSafetyRelease()
        if self._rrec is not None:
            self._rrec.start()

    def mouseRightPressing(self, event: Any, ser: Any = None, angle: float = 0) -> None:
        """右スティックを倒す。"""
        self._rangle, self._rmag = self._pressing(
            event,
            "R",
            self.rx_init,
            self.ry_init,
            self._rangle,
            self._rmag,
            self._rrec,
        )

    def mouseRightRelease(self, ser: Any = None) -> None:
        """右スティックを離して中立へ戻す。"""
        self.config(cursor="tcross")
        self._sendNeutralStick("R")
        # 中立行は「スティックだけの変化」なので Sender の間引きに
        # 引っかかりうる。離した状態が届かないと倒したままになるため、
        # ここは必ず送り切る。
        flush = getattr(self.ser, "flushPending", None)
        if callable(flush):
            flush()
        self._releaseStick("R")
        self._unbindSafetyRelease()
        if self.master.is_use_left_stick_mouse.get():
            self.BindLeftClick()
        if self._rrec is not None:
            self._rrec.flush(self._rangle, self._rmag)

    def ApplyLStickMouse(self) -> None:
        """設定に合わせて左スティック操作の有効・無効を切り替える。"""
        if self.master.is_use_left_stick_mouse.get():
            self.BindLeftClick()
        else:
            self.UnbindLeftClick()

    def ApplyRStickMouse(self) -> None:
        """設定に合わせて右スティック操作の有効・無効を切り替える。"""
        if self.master.is_use_right_stick_mouse.get():
            self.BindRightClick()
        else:
            self.UnbindRightClick()

    def _releaseAllActiveSticks(self, _event: Any = None) -> None:
        """フォーカス喪失や最小化時にアクティブなマウススティックを安全に解放する。"""
        released = False
        if self._langle is not None or self._lmag is not None:
            self._sendNeutralStick("L")
            self._releaseStick("L")
            released = True
        if self._rangle is not None or self._rmag is not None:
            self._sendNeutralStick("R")
            self._releaseStick("R")
            released = True
        if released:
            flush = getattr(self.ser, "flushPending", None)
            if callable(flush):
                flush()
            self.config(cursor="tcross")
        self._unbindSafetyRelease()

    def _bindSafetyRelease(self) -> None:
        """ドラッグ中のフォーカス喪失・最小化でスティック倒れっぱなしを防ぐ。"""
        self.bind("<FocusOut>", self._releaseAllActiveSticks)
        self.bind("<Unmap>", self._releaseAllActiveSticks)

    def _unbindSafetyRelease(self) -> None:
        for seq in ("<FocusOut>", "<Unmap>"):
            self.unbind(seq)

    def BindLeftClick(self) -> None:
        """左ドラッグを左スティックに割り当てる。"""
        self.bind("<ButtonPress-1>", lambda ev: self.mouseLeftPress(ev, self.ser))
        self.bind("<Button1-Motion>", lambda ev: self.mouseLeftPressing(ev, self.ser))
        self.bind("<ButtonRelease-1>", lambda ev: self.mouseLeftRelease(self.ser))
        logger.debug("Bind left click")
        self._sync_surface_binds()

    def BindRightClick(self) -> None:
        """右ドラッグを右スティックに割り当てる。"""
        self.bind("<ButtonPress-3>", lambda ev: self.mouseRightPress(ev, self.ser))
        self.bind("<Button3-Motion>", lambda ev: self.mouseRightPressing(ev, self.ser))
        self.bind("<ButtonRelease-3>", lambda ev: self.mouseRightRelease(self.ser))
        logger.debug("Bind right click")
        self._sync_surface_binds()

    def UnbindLeftClick(self) -> None:
        """左ドラッグの割り当てを外す。"""
        for seq in ("<ButtonPress-1>", "<Button1-Motion>", "<ButtonRelease-1>"):
            self.unbind(seq)
        logger.debug("Unbind left click")
        self._sync_surface_binds()

    def UnbindRightClick(self) -> None:
        """右ドラッグの割り当てを外す。"""
        for seq in ("<ButtonPress-3>", "<Button3-Motion>", "<ButtonRelease-3>"):
            self.unbind(seq)
        logger.debug("Unbind right click")
        self._sync_surface_binds()

    def _sync_surface_binds(self) -> None:
        """束縛の増減を描画面へ伝える。

        photo 面は Frame を覆う Canvas がポインタ事象を受け止めるので、Frame の
        束縛を Canvas から転送している。転送表は attach 時点の束縛から作られ、
        スティック操作は attach の後に Bind*/Unbind* で増減するため、その都度
        追従させないとプレビュー上のドラッグが Frame へ届かない。GDI 面は子窓が
        入力を取らず Frame へ直接届くので sync_host_binds を持たず、何もしない。
        """
        sync = getattr(getattr(self, "_surface", None), "sync_host_binds", None)
        if callable(sync):
            sync()
