"""Thread-safe CaptureArea proxy, TTL-cached serial sender guard, and mouse stick command."""

from __future__ import annotations

import datetime
import os
import sys
import time
import traceback
from collections import deque
from collections.abc import Callable
from typing import Any

from Commands.PythonCommandBase import PythonCommand
from loguru import logger

isTakeLog = False
nowtime = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

STICK_LOG_INTERVAL = 0.05
STICK_SEND_INTERVAL = 0.05
STICK_SEND_MAG_STEP = 0.25
LOG_DIR = "log"

SER_OPENED_TTL_S = 0.5
_ser_opened_clock: Callable[[], float] = time.monotonic
_SER_OPENED_CACHE: dict[int, tuple[Any, bool, float]] = {}


class CaptureAreaProxy:
    """ワーカーから安全に呼べる CaptureArea の代理。

    tkinter はスレッドセーフでない。コマンドのワーカースレッドから
    Canvas（create_rectangle / coords / itemconfig / after）を直接
    呼ぶと、描画の競合や終了時の TclError になる。描画系だけは
    GUI スレッドへ after(0) で渡し、戻り値は待たない（非同期）。

    描画以外はそのまま委譲する（従来と同じ。新規に Tk を触る呼び出し
    を足すときは、ここへ marshaled 版を足すこと）。実物が要る場合
    （tk.Toplevel の親など）は .widget で取り出す。あくまで非常口で
    あり、取り出した先の操作は呼び出し側の責任になる。
    """

    def __init__(self, root: Any, target: Any, inbox: Any = None) -> None:
        self._proxy_root = root
        self._proxy_target = target
        self._proxy_inbox = inbox

    @property
    def widget(self) -> Any:
        """裏の実物。Tk を直接触る用途の非常口（呼び出し側の責任）。"""
        return self._proxy_target

    def _marshal(self, name: str, *args: Any, **kwargs: Any) -> None:
        target = self._proxy_target
        root = self._proxy_root
        if target is None or root is None:
            return

        def _job() -> None:
            self._call_guarded(target, name, args, kwargs)

        inbox = self._proxy_inbox
        if inbox is not None:
            # コマンドのワーカースレッドから呼ばれる。積むだけにして待たない
            # （after を裏から呼ぶと main の処理を待って止まる）。
            inbox.post(_job)
            return
        try:
            # inbox を持たない宿主（テストの偽物）。従来どおり after へ回す。
            root.after(0, _job)
        except Exception:
            # 終了後など after 自体が積めないときは捨てる。枠表示は
            # 無くても操作に影響しない。
            pass

    @staticmethod
    def _call_guarded(target: Any, name: str, args: Any, kwargs: Any) -> None:
        try:
            getattr(target, name)(*args, **kwargs)
        except Exception:
            logger.debug(f"CaptureAreaProxy.{name} failed: {traceback.format_exc()}")

    def ImgRect(self, *args: Any, **kwargs: Any) -> None:
        """枠の描画を GUI スレッドへ回す（非同期・戻り値なし）。"""
        self._marshal("ImgRect", *args, **kwargs)

    def deleteImageRect(self, *args: Any, **kwargs: Any) -> None:
        """枠の消去を GUI スレッドへ回す（非同期・戻り値なし）。"""
        self._marshal("deleteImageRect", *args, **kwargs)

    def displayRectangle(self, *args: Any, **kwargs: Any) -> None:
        """タグ付き矩形の描画を GUI スレッドへ回す（非同期・戻り値なし）。"""
        self._marshal("displayRectangle", *args, **kwargs)

    def deleteRectangle(self, *args: Any, **kwargs: Any) -> None:
        """タグ付き矩形の消去を GUI スレッドへ回す（非同期・戻り値なし）。"""
        self._marshal("deleteRectangle", *args, **kwargs)

    def displayText(self, *args: Any, **kwargs: Any) -> None:
        """タグ付きテキストの描画を GUI スレッドへ回す（非同期・戻り値なし）。"""
        self._marshal("displayText", *args, **kwargs)

    def deleteText(self, *args: Any, **kwargs: Any) -> None:
        """タグ付きテキストの消去を GUI スレッドへ回す（非同期・戻り値なし）。"""
        self._marshal("deleteText", *args, **kwargs)

    def popupImage(self, *args: Any, **kwargs: Any) -> None:
        """別窓での画像表示を GUI スレッドへ回す（非同期・戻り値なし）。"""
        self._marshal("popupImage", *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        if name.startswith(("_proxy_", "widget")):
            raise AttributeError(name)
        return getattr(self.__dict__["_proxy_target"], name)


def live_sender(ser: Any, *, _force_refresh: bool = False) -> Any:
    """送り先。未接続なら None を返す。

    操作画面（ControllerGUI）と映像画面（CaptureArea）の両方から使う。
    未接続のまま操作すると、None への呼び出しで AttributeError になる。
    開いているかを見てから触る。isOpened を持たない古い送り先は、
    従来どおり触る。

    isOpened の判定は SER_OPENED_TTL_S のあいだ使い回す。Motion の嵐
    （約125Hz）で毎回 RPC を呼ぶと Tk が固まるため。押し始めと離す
    ときは _force_refresh=True で必ず再照会すること。特に離す操作は
    真偽を間違えると中立が届かず倒したままになる。
    isOpened が投げたら閉じているものとして扱い、Tk へは逃がさない。
    """

    if ser is None:
        return None
    opened = getattr(ser, "isOpened", None)
    if not callable(opened):
        return ser
    # 照会の前後で時刻を2回読むと、差し替え時計の進み方で TTL がずれる。
    # 照会前の1回だけ読む（数msのずれは TTL 0.5s に埋もれる）。
    mod = sys.modules.get("pokecon.ui.GuiAssets")
    clock_fn = getattr(mod, "_ser_opened_clock", _ser_opened_clock)
    ttl_s = getattr(mod, "SER_OPENED_TTL_S", SER_OPENED_TTL_S)
    now = clock_fn()
    if not _force_refresh:
        hit = _SER_OPENED_CACHE.get(id(ser))
        if hit is not None and hit[0] is ser and now - hit[2] < ttl_s:
            return ser if hit[1] else None
    try:
        is_open = bool(opened())
    except Exception:
        is_open = False
    _SER_OPENED_CACHE[id(ser)] = (ser, is_open, now)
    return ser if is_open else None


class _StickRecorder:
    """スティック操作の軌跡を CSV に書き出す（isTakeLog が True のときだけ使う）."""

    def __init__(self, side: str) -> None:
        self.path = os.path.join(LOG_DIR, f"{nowtime}_{side}Stick.log")
        self.dq: deque = deque()
        self.calc_time: float | None = None

    def start(self) -> None:
        """押し始め。前回からの経過を1件だけ残してバッファを空にする。"""
        now = time.perf_counter()
        if self.calc_time is not None:
            self.dq.clear()
            self.dq.append([0, 0, now - self.calc_time])
        else:
            self.dq.clear()
        self.calc_time = now

    def add(self, angle: float, mag: float) -> bool:
        """一定時間経っていれば記録する。記録したら True を返す。"""
        now = time.perf_counter()
        if self.calc_time is None:
            self.calc_time = now
            return False
        if now - self.calc_time <= STICK_LOG_INTERVAL:
            return False
        self.dq.append([angle, mag, now - self.calc_time])
        self.calc_time = now
        return True

    def flush(self, angle: float | None, mag: float | None) -> None:
        """離した時点の値を足してファイルへ書き出す。

        押しただけで動かさずに離すと angle / mag が None のまま来る。
        そのまま書くと CSV に 'None,None,0.12' という行が混ざり、
        読み込む側が数値として解釈できずに落ちる。中立(0,0)として
        記録する（実際に倒していないので意味も合う）。
        """
        if self.calc_time is not None:
            elapsed = time.perf_counter() - self.calc_time
            self.dq.append([angle or 0.0, mag or 0.0, elapsed])
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                for row in self.dq:
                    print(",".join(map(str, row)), file=f)
        except OSError as e:
            logger.warning(f"stick log write failed: {e}")
        self.dq.clear()


class MouseStick(PythonCommand):
    """マウス操作をコマンド経由で扱うための最小実装."""

    NAME = "MOUSEスティック"

    def __init__(self) -> None:
        super().__init__()
        # マウス操作は人の手による操作として扱うため、送り主を
        # 「マウス」と名乗る。スティックの座標も同じ名乗りで送っているので、
        # ボタン側もここで揃えておく。
        self.input_source = "mouse"

    def do(self) -> None:
        pass

    def stick(self, buttons: Any, duration: float = 0.1, wait: float = 0.1) -> None:
        """指定時間だけ入力を保持する。"""
        self.keys.input(buttons, ifPrint=False)
        self.wait(duration)
        self.wait(wait)

    def stickEnd(self, buttons: Any) -> None:
        """入力を解除する。"""
        self.keys.inputEnd(buttons)
