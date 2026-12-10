"""Lock-protected latest-frame mailbox shared between camera thread and consumers."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
from loguru import logger


@dataclass(frozen=True, slots=True, eq=False)
class FrameSnapshot:
    """1 世代分の公開状態。mailbox の lock を掴んだまま撮る。

    frame と seq、両スタンプを1つの immutable に束ねることで、消費者が
    フレームと別世代のスタンプを対にする事故を型で防ぐ。

    eq=False は必須。ndarray を包む dataclass 既定の __eq__ はタプル比較を
    して bool() を呼ぶため、要素数2つ以上の配列だと ValueError になる。
    """

    frame: np.ndarray | None
    seq: int
    t_capture_ns: int
    t_ready_ns: int


class LatestFrame:
    """最新の1枚だけを保持する箱。

    queue.Queue(maxsize=1) を継承して get/put の意味を変える実装だったが、
    標準の契約（block / timeout）を無視することになり誤用を招くのでやめた。
    用途が「最新1枚の上書き」だけなら Lock + 変数1つで十分かつ速い。

    seq は単調増加の世代番号。put でも clear でも進む。消費者
    （_prepareSrc / _drawFrame / wait 系）は (seq, 条件) を鍵に
    結果を使い回し、同じ seq では再計算しない。clear をまたいで
    当ててはならないため、clear でも seq を進めて無効化する。

    公開状態は FrameSnapshot 1個で持ち、差し替えのたびに作り直す。
    get / get_with_seq / get_with_timing が同じ 1 個を参照するので、
    読み取り口彼此が食い違うことがない。

    公開のたびに購読者（``subscribe``）を呼ぶ。プレビューの描画スレッドは
    これで「新しい1枚が来た瞬間」に起きる。時刻で刻むのではなく公開で
    刻むことで、60fps の取込と 60fps の表示の位相がずれても空振り・
    取りこぼしが出ない（core/preview_pump.py）。
    """

    def __init__(self) -> None:
        # Condition は put の差し替えと購読者の起床を同じ錠で扱う。
        # ``wait_for_change`` はこの錠の上で待つ。
        self._cond = threading.Condition()
        self._snapshot: FrameSnapshot = FrameSnapshot(None, 0, 0, 0)
        self._listeners: list[Any] = []

    @property
    def seq(self) -> int:
        """現在の世代番号。put / clear で単調に増える。"""
        with self._cond:
            return self._snapshot.seq

    def subscribe(self, callback: Any) -> None:
        """公開のたびに呼ぶ関数を登録する（描画スレッドの起床用）。

        呼び出しは錠の外で行う。購読者が自分の錠を取るので、ここで
        持ったまま呼ぶとロック順が絡む。二重登録はしない。
        """
        with self._cond:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def unsubscribe(self, callback: Any) -> None:
        with self._cond:
            try:
                self._listeners.remove(callback)
            except ValueError:
                return

    def _notify_listeners(self) -> None:
        # 錠の外から呼ぶ前提。登録中の一覧を複製してから回す。
        with self._cond:
            listeners = tuple(self._listeners)
        for callback in listeners:
            try:
                callback()
            except Exception as exc:
                logger.debug(f"LatestFrame の購読者で例外: {exc}")

    def wait_for_change(self, after_seq: int, timeout: float) -> int:
        """``after_seq`` と違う世代になるか timeout まで待ち、現在の seq を返す。"""
        with self._cond:
            self._cond.wait_for(
                lambda: self._snapshot.seq != after_seq,
                timeout if timeout > 0 else None,
            )
            return self._snapshot.seq

    def put(self, frame: np.ndarray | None, t_capture_ns: int) -> None:
        """最新フレームを差し替える。None では上書きしない。

        t_capture_ns は取得スレッドが read() から戻った直後に測った
        瞬間（perf_counter_ns の整数 ns）。公開より前なので呼び出し側の
        責任で渡す。t_ready_ns は公開の瞬間をここで測る（lock 内）ので、
        「読めた瞬間」ではなく「読めた状態になった瞬間」を表す。
        """
        if frame is None:
            return
        with self._cond:
            # 参照の差し替えだけ。既に公開済みの配列へ書き込まない。
            self._snapshot = FrameSnapshot(
                frame,
                self._snapshot.seq + 1,
                t_capture_ns,
                time.perf_counter_ns(),
            )
            # wait_for_change で待っている描画スレッドを起こす。購読者
            # （LatestFrame.subscribe）とは別経路で、こちらはこの錠の上。
            self._cond.notify_all()
        self._notify_listeners()

    def get(self) -> np.ndarray | None:
        """最新フレームを返す。まだ1枚も来ていなければ None。"""
        with self._cond:
            return self._snapshot.frame

    def get_with_seq(self) -> tuple[np.ndarray | None, int]:
        """最新フレームと世代番号を原子的に返す。cache の鍵用。"""
        with self._cond:
            snapshot = self._snapshot
            return snapshot.frame, snapshot.seq

    def get_with_timing(self) -> FrameSnapshot:
        """最新フレーム・世代番号・両スタンプを原子的に返す。

        1 回の lock 取得で全部を読むので、フレームだけ新しい／スタンプ
        だけ古いという取り違えが起きない。
        """
        with self._cond:
            return self._snapshot

    def clear(self) -> None:
        """中身を捨て、seq を進めて既存 cache を無効化する。

        スタンプは 0 のままにする。0 は「時刻の記録が無い」の印で、
        ここで測ると clear 後の 0 を実測値と区別できなくなる。
        """
        with self._cond:
            self._snapshot = FrameSnapshot(None, self._snapshot.seq + 1, 0, 0)
            self._cond.notify_all()
        self._notify_listeners()


# 旧名との互換（外部から CustomQueue を import している箇所があるため）
CustomQueue = LatestFrame
