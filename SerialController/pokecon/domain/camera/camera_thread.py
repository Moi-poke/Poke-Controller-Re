"""Threaded cv2.VideoCapture camera implementation."""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from typing import Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.camera.capture_config import (
    CAPTURE_DIR,
    CAPTURE_SIZE,
    READ_FAILURE_FLOOR_S,
    RELEASE_RETRY_TOTAL_S,
    THREAD_JOIN_TIMEOUT,
    THREAD_RELEASE_TIMEOUT,
    CaptureDeviceReadback,
    _configure_capture,
)
from pokecon.domain.camera.frame_mailbox import LatestFrame
from pokecon.domain.camera.image_io import save_capture


class Camera:
    """cv2.VideoCapture を別スレッドで回し、最新フレームを供給する。"""

    def __init__(self, fps: int = 60, capture_size: tuple = CAPTURE_SIZE) -> None:
        self.camera: cv2.VideoCapture | None = None
        self.fps = int(fps)
        self.capture_size = capture_size
        self.capture_dir = CAPTURE_DIR
        self.frame_queue: LatestFrame = LatestFrame()
        #: 要求と違う解像度で届いていないかを、最初の 3 枚で 1 回だけ見る。
        #: _capture_readback はドライバが要求値をそのまま返すことがあるため、
        #: 実際に届いたフレームで見る。知らせ先はログと GUI の 1 行だけで、
        #: 読者の居ない状態は持たない。
        self._size_probe_left = 3
        #: 裏で解放待ちをしているか / 断念したか。断念は開き直しの失敗原因に
        #: なるので、openCamera で利用者へ 1 度知らせる。
        self.release_pending = False
        self.release_failed = False

        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        # 世代番号。open/destroy ごとに進み、旧スレッドの蘇生を防ぐ。
        # 共有 Event の clear 使い回しをやめ、世代ごとに Event を作り直す。
        self._generation = 0
        self._lock = threading.Lock()
        self._stat_lock = threading.Lock()
        self._error: str | None = None
        # 直近の openCamera が実測した設定。開くまでは None のまま。
        self._capture_readback: CaptureDeviceReadback | None = None
        # 供給実測（getStats で読むたびに区切り直す）。
        self._stat_puts = 0
        self._stat_began_at: float | None = None
        self._stat_avg_ms = 0.0

    # -- 開閉 ---------------------------------------------------------------

    def openCamera(self, cameraId: int) -> bool:
        """カメラを開いて取得スレッドを起動する。成否を返す。

        前回の解放が裏で続いている間は開かない。同じデバイスを二重に
        開くと、失敗したり古い設定のまま掴んだりするため。
        """
        if self.release_pending:
            self._report_release_pending()
            return False
        if self.release_failed:
            # 前回の解放を断念している。開けない原因がこれだと分かるようにする
            # （一度知らせたら消す。毎回は出さない）。
            self.release_failed = False
            message = (
                "前回のカメラ解放に失敗しています。"
                "USB キャプチャを挿し直してから開き直してください"
            )
            logger.warning(message)
            print(message)
        try:
            if self.isOpened():
                logger.debug("Camera is already opened")
                if not self.destroy():
                    # 解放待ち（または解放失敗）のまま二重オープンへ進まない。
                    self._report_release_pending()
                    return False
        except Exception:
            # 既存ハンドルが壊れていると isOpened() も destroy() も投げる。
            # ここで漏らすと Tk コールバックまで例外が抜けるため bool 契約へ倒す。
            logger.error(f"Camera ID {cameraId} cannot open.")
            logger.error(traceback.format_exc())
            # 壊れたハンドルを残すと次の open も同じ例外で失敗し続ける。
            broken, self.camera = self.camera, None
            if broken is not None:
                try:
                    broken.release()
                except Exception:
                    logger.error(traceback.format_exc())
            return False

        # 旧スレッドの Event を clear で蘇らせない。新世代の Event を作る。
        # 世代の更新と clear を同じ錠で行う。旧スレッドの put 判定と公開の
        # 間に clear が割り込むと、消したはずのフレームが残るため。
        # 錠順は Camera._lock -> LatestFrame._lock（逆順の取得は無い）。
        with self._lock:
            self._generation += 1
            self._stop_event = threading.Event()
            self._error = None
            self.frame_queue.clear()

        camera: Any = None
        try:
            if os.name == "nt":
                logger.debug("NT OS")
                camera = cv2.VideoCapture(cameraId, cv2.CAP_DSHOW)
            else:
                logger.debug("Not NT OS")
                camera = cv2.VideoCapture(cameraId)

            if not camera.isOpened():
                logger.error(f"Camera ID {cameraId} cannot open.")
                camera.release()
                return False

            # 開き直したら検査をやり直す（2 台目、解像度を変えての再接続がある）。
            self._size_probe_left = 3
            # 実測値を設定後に残す。警告を見逃した側にも後から渡せる。
            cfg_fn = getattr(
                sys.modules.get("pokecon.domain.Camera"),
                "_configure_capture",
                _configure_capture,
            )
            self._capture_readback = cfg_fn(
                camera, self.capture_size, self.fps
            )
        except Exception:
            # バックエンド例外は呼び出し元（Tk コールバック）へ漏らさない。
            # 失敗は bool とログだけで伝えるという公開契約を守る。
            logger.error(f"Camera ID {cameraId} cannot open.")
            logger.error(traceback.format_exc())
            if camera is not None:
                try:
                    camera.release()
                except Exception:
                    logger.error(traceback.format_exc())
            return False

        with self._lock:
            self.camera = camera

        logger.debug(f"Camera ID {cameraId} opened successfully.")
        self._start_thread()
        return True

    def isOpened(self) -> bool:
        camera = self.camera  # 参照を確保してから判定（destroy との競合対策）
        if camera is None:
            return False
        return bool(camera.isOpened())

    def isRunning(self) -> bool:
        """取得スレッドが生きているか。映像が固まった時の切り分け用。"""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def getError(self) -> str | None:
        """取得スレッドが異常終了した理由。正常なら None。"""
        return self._error

    def getCaptureDeviceReadback(self) -> CaptureDeviceReadback | None:
        """直近の成功した openCamera が実測した設定。開く前は None。

        ドライバが黙って MJPG を拒んだとき、警告を見逃しても実測値を
        後から確認できる。0 で埋めた記録を返すと「0x0 で 0fps のデバイス」
        と読めてしまうので、開く前には None のままにする。
        """
        return self._capture_readback

    def getStats(self) -> dict[str, float]:
        """供給実測を返す。呼ぶたびに区切り直す（期間fps方式）。

        戻り値は {"fps": 実際にputした枚数/秒, "avg_ms": read所要の
        移動平均(ms)}。まだ1枚も来ていない・区間が短すぎる場合は 0。
        表示側の実測と並べると「機器が遅いか描画が遅いか」が分かる。

        telemetry 用の参考値であり、厳密な同期はしない。取得スレッドの
        書き込みと GUI スレッドの読み・リセットの競合に備え、lock で
        保護する（欠けても表示が揺れるだけだが、0 除算や負値は避ける）。
        """
        now = time.perf_counter()
        with self._stat_lock:
            puts, began_at, avg_ms = (
                self._stat_puts,
                self._stat_began_at,
                self._stat_avg_ms,
            )
            self._stat_puts = 0
            self._stat_began_at = None
        if began_at is None or puts <= 0:
            return {"fps": 0.0, "avg_ms": round(avg_ms, 1)}
        elapsed = now - began_at
        if elapsed < 1e-6:
            return {"fps": 0.0, "avg_ms": round(avg_ms, 1)}
        return {"fps": round(puts / elapsed, 1), "avg_ms": round(avg_ms, 1)}

    def destroy(self) -> bool:
        """取得スレッドを止めてからカメラを解放する。

        read() はカメラ1周期＋ドライバ待ちのぶんブロックするため、
        ここで長く待つと「閉じるボタンが効かない」ように見える。
        待つのは THREAD_JOIN_TIMEOUT までとし、間に合わなければ解放を
        別スレッドへ委ねて呼び出し元（GUI スレッド）は即座に返す。
        戻り値は「その場で解放しきれたか」。裏で解放待ちが続いている場合も
        False を返す。

        解放待ちが上限を超えたら、断念したことを状態に残して利用者へ 1 行
        出す（黙って諦めると「開き直せない」だけが残って原因が分からない）。
        """
        if self.release_pending:
            # 前回の解放がまだ裏で続いている（取得スレッドの停止待ち）。
            logger.debug("解放待ちの最中に destroy が呼ばれました")
        was_pending = self.release_pending
        self._stop_event.set()
        # 世代を進めて旧スレッドの蘇生を防ぐ（次 open が新 Event を作る）。
        # _update の put 判定と同じ錠で進め、判定と公開の間に割り込まれない
        # ようにする。
        with self._lock:
            self._generation += 1

        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=THREAD_JOIN_TIMEOUT)
            if thread.is_alive():
                logger.warning(
                    f"Camera thread did not stop within {THREAD_JOIN_TIMEOUT}s. "
                    "Releasing the device in background."
                )
                self._release_later(thread)
                return False

        released = self._release()
        return released and not was_pending

    def _release_later(self, thread: threading.Thread) -> None:
        """取得スレッドの終了を待ってから解放する見張りを裏で走らせる。

        read() の最中に release() すると cv2 が落ちうるので、待たずに
        解放してはいけない。かといって GUI スレッドで待つと固まるので、
        「待つ役」だけを別スレッドへ切り出す。

        camera が None でも thread の join は行う。join せずに返すと
        渡されたスレッドが放置され、次 open の世代と混ざる。
        """
        with self._lock:
            camera, self.camera = self.camera, None
            self.release_pending = True

        def waiter() -> None:
            # 1 回で諦めず、合計の上限まで分割して待つ（遅れて止まるスレッドを
            # 取りこぼすと、デバイスが開いたまま次回の open が失敗する）。
            deadline = time.perf_counter() + RELEASE_RETRY_TOTAL_S
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0.0:
                    break
                thread.join(timeout=min(THREAD_RELEASE_TIMEOUT, remaining))
                if not thread.is_alive():
                    break
            if thread.is_alive():
                # 待つのを止めたので「解放待ち」ではなくなる。
                self.release_failed = True
                logger.error(
                    "Camera thread did not stop within "
                    f"{RELEASE_RETRY_TOTAL_S}s. Skip releasing the device."
                )
                # 利用者の次の行動（挿し直し）が変わるので GUI にも出す。
                self._report_release_failed()
                self.release_pending = False
                return
            if camera is not None:
                try:
                    camera.release()
                except Exception:
                    # デバイスが抜けた等で release が投げても待ち役を落とさない。
                    # 失敗を残さないと、次の open が原因不明の失敗に見える。
                    self.release_failed = True
                    logger.error("Camera release failed after thread stopped.")
                    logger.error(traceback.format_exc())
                    self._report_release_failed()
                else:
                    logger.debug("Camera destroyed (deferred)")
            self.release_pending = False

        threading.Thread(target=waiter, name="CameraReleaser", daemon=True).start()

    def _release(self) -> bool:
        """デバイスを解放する。取得スレッドが止まっていることが前提。

        戻り値は「その場で解放しきれたか」。release() が投げても destroy の
        bool 契約を守るため、失敗は release_failed に残して False を返す。
        """
        with self._lock:
            camera, self.camera = self.camera, None
        if camera is None:
            return True
        try:
            camera.release()
        except Exception:
            self.release_failed = True
            logger.error("Camera release failed.")
            logger.error(traceback.format_exc())
            self._report_release_failed()
            return False
        logger.debug("Camera destroyed")
        return True

    def _report_release_pending(self) -> None:
        """解放待ちで開き直せないことを利用者へ伝える。"""
        message = "前回のカメラ解放待ちです。少し待ってから開き直してください"
        logger.warning(message)
        print(message)

    def _report_release_failed(self) -> None:
        """解放失敗を利用者へ伝える（GUI は LogPane 経由で print を拾う）。"""
        print(
            "カメラの解放に失敗しました。"
            "USB キャプチャを挿し直してから開き直してください"
        )

    # -- フレーム -----------------------------------------------------------

    def readFrame(self, copy: bool = False) -> np.ndarray | None:
        """最新フレームを返す。書き換えるなら copy=True を指定する。"""
        frame = self.frame_queue.get()
        if frame is None:
            return None
        return frame.copy() if copy else frame

    def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray | None, int]:
        """最新フレームと世代番号を原子的に返す。cache の鍵用。"""
        frame, seq = self.frame_queue.get_with_seq()
        if frame is None:
            return None, seq
        return (frame.copy() if copy else frame, seq)

    def readFrameWithTiming(
        self, copy: bool = False
    ) -> tuple[np.ndarray | None, int, int, int]:
        """最新フレーム・世代番号・取得/公開スタンプを原子的に返す。

        readFrameWithSeq は凍結面なので 2 値のまま据え置く。時刻が要る
        呼び出しだけがこの別名を使う。copy=True でもスタンプは
        コピー元の公開時刻のままで、測り直さない。
        """
        snapshot = self.frame_queue.get_with_timing()
        frame = snapshot.frame
        return (
            frame.copy() if copy and frame is not None else frame,
            snapshot.seq,
            snapshot.t_capture_ns,
            snapshot.t_ready_ns,
        )

    def frame_seq(self) -> int:
        """現在の世代番号。LatestFrame.seq の読み替え。"""
        return int(self.frame_queue.seq)

    def wait_for_frame(self, after_seq: int, timeout: float) -> int:
        """``after_seq`` と違う世代が公開されるまで待つ（描画スレッド用）。

        新しい1枚の公開で起きる。時刻で刻む描画だと取込と表示の位相が
        ずれたぶんだけ空振り・飛ばしになるが、公開で起きればその差が
        無い（core/preview_pump.py）。戻り値は待った後の世代番号。
        """
        return int(self.frame_queue.wait_for_change(after_seq, timeout))

    def subscribe_frames(self, callback: Any) -> None:
        """フレーム公開の購読。描画スレッドの起床に使う。"""
        self.frame_queue.subscribe(callback)

    def unsubscribe_frames(self, callback: Any) -> None:
        self.frame_queue.unsubscribe(callback)

    def saveCapture(
        self,
        filename: str | None = None,
        crop: Any = None,
        crop_ax: list | None = None,
        img: np.ndarray | None = None,
    ) -> bool:
        image = img if img is not None else self.readFrame(copy=True)
        return save_capture(image, filename, crop, crop_ax)

    def setFps(self, fps: int) -> None:
        """取得FPSを変更する。取得スレッドは次の周期から新しい間隔で回る。"""
        self.fps = int(fps)
        logger.info(f"Camera fps set to {self.fps}")

    # -- 取得スレッド -------------------------------------------------------

    def _start_thread(self) -> None:
        # 起動時の Event・世代・カメラを捕まえて渡す。self 経由で毎回
        # 読み直すと、次 open の新デバイスを旧スレッドが読んでしまう。
        with self._lock:
            stop_event = self._stop_event
            generation = self._generation
            camera = self.camera
        self._thread = threading.Thread(
            target=self._update,
            args=(stop_event, generation, camera),
            name="CameraThread",
            daemon=True,
        )
        self._thread.start()
        logger.debug("Camera thread started")

    def _update(
        self,
        stop_event: threading.Event | None = None,
        generation: int | None = None,
        camera: Any | None = None,
    ) -> None:
        """最新フレームを取り続ける。失敗フレームは捨てる。

        read() 自体がカメラの周期までブロックするため、経過時間を
        差し引くだけの待ちは「カメラfps > 指定fps」のときしか効かない。
        read の所要時間の移動平均を持ち、平均が interval より短いとき
        （＝カメラのほうが速いとき）だけ待つ。取りこぼしは件数を数えて
        logger.debug に出し、見えるようにする。

        世代が違う（旧スレッド）なら即座に抜ける。共有 Event の clear
        使い回しでは旧ループが蘇るため、起動時の Event・世代・カメラ
        だけを見て、self の現在値には触らない。
        """
        if stop_event is None:
            stop_event = self._stop_event
        if generation is None:
            generation = self._generation
        if camera is None:
            camera = self.camera
        read_avg = 0.0  # read() 所要時間の指数移動平均(秒)
        slow = 0  # 想定(interval)の2倍以上かかった回数
        frames = 0
        due: float | None = None  # 次の取込の期限（積み上げ式）

        clock = getattr(sys.modules.get("pokecon.domain.Camera"), "time", time)
        while not stop_event.is_set():
            # 旧世代は即座に抜ける（次 open の新デバイスを読まない）。
            if generation != self._generation:
                break
            started = clock.perf_counter()
            # setFps() で変更された値を毎周期反映する
            interval = 1.0 / self.fps if self.fps > 0 else 0.0

            if camera is None:
                break

            # release() との競合を狭めるため、read の直前にもう一度見る
            if stop_event.is_set():
                break

            try:
                ret, frame = camera.read()
            except Exception:
                # 黙って抜けると「映像が固まっただけ」に見えて原因に辿り着けない
                self._error = "Camera Read Error"
                logger.error(self._error)
                logger.error(traceback.format_exc())
                stop_event.set()
                break

            # 要求と違う解像度で届いていないかを最初の数枚で見る。1 枚だけ
            # 違う大きさを返すデバイスがあるので、3 枚そろってから判定する。
            # 合わないフレームは合成側が dimension_mismatch で捨てるため、
            # 何も知らせないと「開けたのに映らない」だけが残る。
            # 旧世代のスレッドが新しいカウンタを減らさないよう、世代も見る。
            if (
                self._size_probe_left > 0
                and frame is not None
                and generation == self._generation
            ):
                self._size_probe_left -= 1
                if self._size_probe_left == 0:
                    got = (int(frame.shape[1]), int(frame.shape[0]))
                    if got != tuple(self.capture_size):
                        logger.warning(
                            "キャプチャ解像度が要求と違います: "
                            f"要求={tuple(self.capture_size)} 実際={got}"
                        )
                        # print は LogPane の待ち行列経由なので裏からでも安全。
                        print(
                            f"カメラが {self.capture_size[0]}x"
                            f"{self.capture_size[1]} で映像を出していません"
                            f"（実際: {got[0]}x{got[1]}）。"
                            "キャプチャボードの出力解像度を確認してください。"
                        )

            # 取得の瞬間。公開より前なので、ここで測って put へ渡す。
            # 将来 resize をこのスレッドへ移しても、read 直後のこの値が
            # そのまま「撮った瞬間」のままになる。
            t_capture_ns = clock.perf_counter_ns()

            read_time = clock.perf_counter() - started
            if read_avg <= 0.0:
                read_avg = read_time
            else:
                read_avg = read_avg * 0.9 + read_time * 0.1

            frames += 1
            if interval > 0.0 and read_time > interval * 2.0:
                slow += 1
            if frames >= 300:
                if slow:
                    logger.debug(
                        f"Camera read: avg {read_avg * 1000:.1f} ms, "
                        f"slow {slow}/{frames} frames "
                        f"(interval {interval * 1000:.1f} ms)"
                    )
                frames, slow = 0, 0

            if not ret or frame is None:
                # 取得失敗。最新フレームを None で上書きはしない。
                # fps=0 では interval が 0 になり wait(0.0) で空転する
                # ため floor を置く（連続失敗時の CPU 100% 化防止）。
                floor = (
                    interval
                    if interval > READ_FAILURE_FLOOR_S
                    else READ_FAILURE_FLOOR_S
                )
                due = None  # 復帰後に溜まった期限ぶん連射しない
                if stop_event.wait(floor):
                    break
                continue

            # read() から戻った時点で世代・停止が変わっていないかを、公開と
            # 同じ錠の中で確認する。destroy 後の旧 read が新世代のフレームを
            # 上書きするのを防ぐ最後の関門。
            with self._lock:
                # read() 中に停止が立つことがある（テストの最終フレームも同じ）。
                # 世代が同じなら今のセッションのフレームなので公開する。
                # 混ぜてはいけないのは「別世代」のフレームだけ。
                if generation != self._generation:
                    break
                self.frame_queue.put(frame, t_capture_ns)
            with self._stat_lock:
                if self._stat_began_at is None:
                    self._stat_began_at = started
                self._stat_puts += 1
                self._stat_avg_ms = read_avg * 1000.0

            # read がカメラ周期ぶん待っている場合、その上さらに待つと
            # 取りこぼす。カメラのほうが速いときだけ差分を待つ。
            # 期限は「前回の期限 + interval」で積み上げる。「今回の開始 +
            # interval」だと待機の寝過ごし（Windows で 1ms 前後）が毎周期
            # 足され、fps=60 が 57fps 程度に落ちていた（実測 2026-10-04）。
            if read_avg < interval:
                due = started + interval if due is None else due + interval
                now = clock.perf_counter()
                # 大きく遅れたら基準を取り直す。追いつこうと連射しない。
                if due < now - interval:
                    due = now
                rest = due - now
                if rest > 0 and stop_event.wait(rest):
                    break
            else:
                due = None

        logger.debug("Camera thread stopped")

    # -- 旧APIとの互換 ------------------------------------------------------

    def camera_thread_start(self) -> None:
        if not self.isOpened():
            logger.error("Camera is not opened")
            return
        if self.isRunning():
            return
        # 共有 Event の clear 使い回しをやめ、新世代で開始する。
        with self._lock:
            self._generation += 1
            self._stop_event = threading.Event()
            self._error = None
        self._start_thread()

    def camera_thread_stop(self) -> None:
        self.destroy()


# ---------------------------------------------------------------------------
# プロセス版（共有メモリ経由）
