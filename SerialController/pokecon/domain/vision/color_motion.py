"""Interframe motion diff, stability wait, and HSV color ratio checks."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np
from loguru import logger


class VisionColorMotionMixin:
    """Interframe diff, waitStable, getColorRatio, and isSimilarColor."""

    if TYPE_CHECKING:
        wait: Callable[[float], None]
        _deadline: Callable[[float], Callable[[], bool]]
        _runElapsed: Callable[[], float]

        def _readFrameOrRaise(self) -> np.ndarray: ...
        def _cropOrRaise(self, frame: np.ndarray, crop: Any) -> np.ndarray: ...
        def _prepareSrc(
            self, crop: Any = None, use_gray: bool = True, retain: bool = False
        ) -> np.ndarray: ...

    def getInterframeDiff(
        self,
        frame1: np.ndarray,
        frame2: np.ndarray,
        frame3: np.ndarray,
        threshold: float,
    ) -> np.ndarray:
        diff1 = cv2.absdiff(frame1, frame2)
        diff2 = cv2.absdiff(frame2, frame3)

        diff = cv2.bitwise_and(diff1, diff2)

        # binarize
        img_th = cv2.threshold(diff, threshold, 255, cv2.THRESH_BINARY)[1]

        # remove noise
        mask = cv2.medianBlur(img_th, 3)
        return mask

    # -- 待つ・探す（出現待ち / 停止待ち / 位置取得） -----------------------
    #
    # 期限は必ず _deadline() で測る。実時間の絶対期限にすると、一時停止
    # しているあいだも時計だけが進み、再開した直後に「時間切れ」と判定
    # されて1回も照合せずに False を返す。

    def waitStable(
        self,
        quiet=0.5,
        timeout=10.0,
        threshold=20,
        interval=0.1,
        crop=None,
        ratio=0.001,
    ) -> bool:
        """画面の動きが止まるまで待つ。止まれば True、時間切れは False。

        テンプレート画像を1枚も用意せずに使えるのが利点。安全側に倒して
        self.wait(3.0) と固定で置いてある箇所を実際の停止検知へ替えると、
        1周あたりの待ちが実測ぶんまで縮む。

        getInterframeDiff は3枚から「動いた画素」だけを残すので、残った
        画素の割合が ratio 未満の状態が quiet 秒続いたら停止とみなす。
        1画素でも残ったら動きとみなす作りにすると、キャプチャのノイズで
        永久に止まらない。
        """
        crop = crop or []

        def gray() -> np.ndarray:
            """現在のフレームを crop してグレースケールで返す。

            保持するため retain=True で copy を受け取る。scratch 本体を
            そのまま持つと次 poll で上書きされ、f1/f2/f3 が同一配列を
            指して差分が 0 になり続ける。
            """
            return self._prepareSrc(crop, True, retain=True)

        expired = self._deadline(timeout)
        f1, f2 = gray(), gray()
        quiet_from = None
        while True:
            self.wait(interval)
            f3 = gray()
            mask = self.getInterframeDiff(f1, f2, f3, threshold)
            moved = float(np.count_nonzero(mask)) / float(mask.size)
            if moved < ratio:
                if quiet_from is None:
                    # 静止し始めた時刻。実時間で持つと、一時停止していた
                    # あいだも「静止が続いた」ことになり、再開した瞬間に
                    # 停止とみなして早々に True を返す。
                    quiet_from = self._runElapsed()
                elif self._runElapsed() - quiet_from >= float(quiet):
                    return True
            else:
                quiet_from = None
            if expired():
                logger.debug(f"waitStable timeout: moved={moved:.4f}")
                return False
            f1, f2 = f2, f3

    def getColorRatio(self, crop, lower_hsv, upper_hsv) -> float:
        """指定領域で、その色が占める割合(0.0〜1.0)を返す。

        「画面が暗転した」「HPバーが赤い」「背景が白い（ロード中）」は、
        テンプレート画像を作るまでもない。HSV なら明るさの揺れに強く、
        グレースケールのテンプレートマッチより壊れにくい。

        色相は環状なので、赤のように 0 をまたぐ範囲は下限のほうが大きい
        値になる。その場合は2つに割って足す（そのまま inRange へ渡すと
        常に0件になり、「赤が無い」と誤判定する）。
        """
        crop = crop or []
        frame = self._cropOrRaise(self._readFrameOrRaise(), crop)

        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        lo = np.array(lower_hsv, dtype=np.uint8)
        hi = np.array(upper_hsv, dtype=np.uint8)
        if int(lo[0]) <= int(hi[0]):
            mask = cv2.inRange(hsv, lo, hi)
        else:
            lo1 = np.array([lo[0], lo[1], lo[2]], dtype=np.uint8)
            hi1 = np.array([179, hi[1], hi[2]], dtype=np.uint8)
            lo2 = np.array([0, lo[1], lo[2]], dtype=np.uint8)
            hi2 = np.array([hi[0], hi[1], hi[2]], dtype=np.uint8)
            mask = cv2.bitwise_or(
                cv2.inRange(hsv, lo1, hi1), cv2.inRange(hsv, lo2, hi2)
            )
        total = float(mask.shape[0] * mask.shape[1])
        return float(np.count_nonzero(mask)) / total

    def isSimilarColor(self, crop, lower_hsv, upper_hsv, ratio: float = 0.6) -> bool:
        """指定領域が、おおむねその色で占められているかを返す。"""
        return self.getColorRatio(crop, lower_hsv, upper_hsv) >= float(ratio)

    # -- Gemini Decision 1 による画面状態判定 ------------------------------

