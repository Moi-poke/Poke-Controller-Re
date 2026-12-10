"""bounded_queue.py - 満杯時に最古の要素を捨てる有界スレッドセーフキュー。

UI 層（LogPane）に置かれていた DropOldestQueue を domain 層へ移設し、
SerialMonitor や bcon ダイアログ等が LogPane へ逆依存せずに使えるようにする。
"""

from __future__ import annotations

import queue
import threading
from typing import Any

DEFAULT_QUEUE_MAX = 4000


class DropOldestQueue(queue.Queue[Any]):
    """満杯なら古い方を捨てて入れ替えるキュー。

    書き手（ワーカー）を待たせず、溢れた件数は take_dropped() で回収できる。
    """

    def __init__(self, maxsize: int = DEFAULT_QUEUE_MAX) -> None:
        super().__init__(maxsize=maxsize)
        self._dropped = 0
        self._drop_lock = threading.Lock()

    def put(self, item: Any, block: bool = True, timeout: float | None = None) -> None:
        """満杯なら最古の1件を捨ててから入れる。書き手は待たせない。"""
        while True:
            try:
                # put_nowait / get_nowait は内部で self.put / self.get を
                # 呼ぶ実装のため、基底を block=False で直に呼ぶ。
                super().put(item, block=False)
                return
            except queue.Full:
                try:
                    super().get(block=False)
                except queue.Empty:
                    continue
                with self._drop_lock:
                    self._dropped += 1

    def take_dropped(self) -> int:
        """前回の呼び出し以降に捨てた件数を返して 0 に戻す。"""
        with self._drop_lock:
            dropped, self._dropped = self._dropped, 0
        return dropped
