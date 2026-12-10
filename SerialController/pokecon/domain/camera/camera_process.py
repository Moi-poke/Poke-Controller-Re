"""Multiprocessing + shared-memory camera worker and CameraQueue."""

from __future__ import annotations

import multiprocessing
import os
import time
import traceback
from multiprocessing import Value, shared_memory
from multiprocessing.sharedctypes import Synchronized
from typing import Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.camera.capture_config import (
    CAPTURE_DIR,
    CAPTURE_SIZE,
    FACE_COUNT,
    PROCESS_JOIN_TIMEOUT,
    READ_FAILURE_FLOOR_S,
    SHARED_MEMORY_NAME,
    _configure_capture,
    frame_shape,
)
from pokecon.domain.camera.image_io import save_capture


class CameraController:
    """別プロセスで動くキャプチャワーカー。共有メモリへ最新フレームを書く。

    共有メモリは FACE_COUNT 面ぶん確保してある。ワーカーは「いま公開して
    いない面」へ書き込んでから公開面の番号(face)を差し替える方式（多面
    バッファ）。読み手は face が指す面を読むだけでよく、Lock もコピーも
    要らない。書き込み中の面を読むことが無いので絵が混ざる(tearing)
    ことも起きない。毎フレーム 2.7MB を copy する案は 30fps で 80MB/s の
    複製になるため採らなかった。
    """

    def __init__(
        self,
        stop_event: Any,
        camera_process_status: Synchronized,
        fps: Synchronized,
        face: Synchronized,
        shm_name: str,
        shape: tuple,
        cameraId: int = 0,
        capture_size: tuple = CAPTURE_SIZE,
        seq: Synchronized | None = None,
    ) -> None:
        self.camera: cv2.VideoCapture | None = None
        self.cameraId = cameraId
        self.fps = fps
        self.capture_size = capture_size
        self.stop_event = stop_event
        self.camera_process_status = camera_process_status
        self.face = face
        # 単調増加の世代番号。face は 0..2 を回るため cache の鍵に使えない。
        # 公開のたびに進め、消費者は (seq, 条件) で使い回す。
        self.seq = seq
        self.shape = shape

        self.shared_memory = shared_memory.SharedMemory(name=shm_name)
        # (FACE_COUNT, h, w, 3) の1本の配列として持つ。面は images[i]。
        self.images: np.ndarray | None = np.ndarray(
            (FACE_COUNT, *shape), dtype=np.uint8, buffer=self.shared_memory.buf
        )

    def run(self) -> None:
        """開く → 回す → 必ず片付ける。"""
        try:
            self.openCamera()
            self.processCamera()
        finally:
            self.closeCamera()
            self.closeSharedMemory()

    def openCamera(self) -> None:
        try:
            if self.camera is not None and self.camera.isOpened():
                logger.debug("Camera is already opened")
                return
        except Exception:
            # 既存ハンドルが壊れていても子プロセスを落とさない。
            logger.error(f"Camera ID {self.cameraId} cannot open.")
            logger.error(traceback.format_exc())
            # 壊れたハンドルを残すと次の open も同じ例外で失敗し続ける。
            broken, self.camera = self.camera, None
            if broken is not None:
                try:
                    broken.release()
                except Exception:
                    logger.error(traceback.format_exc())
            self.camera_process_status.value = False
            return

        self.camera = None
        try:
            if os.name == "nt":
                self.camera = cv2.VideoCapture(self.cameraId, cv2.CAP_DSHOW)
            else:
                self.camera = cv2.VideoCapture(self.cameraId)

            if not self.camera.isOpened():
                logger.error(f"Camera ID {self.cameraId} cannot open.")
                self.camera_process_status.value = False
                return

            _configure_capture(self.camera, self.capture_size, self.fps.value)
        except Exception:
            # 子プロセスを落とさず、失敗は status=False とログで伝える。
            logger.error(f"Camera ID {self.cameraId} cannot open.")
            logger.error(traceback.format_exc())
            camera, self.camera = self.camera, None
            if camera is not None:
                try:
                    camera.release()
                except Exception:
                    logger.error(traceback.format_exc())
            self.camera_process_status.value = False
            return

        logger.debug(f"Camera ID {self.cameraId} opened successfully.")
        self.camera_process_status.value = True

    def _fit(self, frame: np.ndarray) -> np.ndarray:
        """共有メモリの形に合わせる。合わないと代入時に ValueError で即死する。"""
        if frame.shape == self.shape:
            return frame
        return cv2.resize(
            frame, (self.shape[1], self.shape[0]), interpolation=cv2.INTER_AREA
        )

    def processCamera(self) -> None:
        """停止要求は Event で受ける。

        time.sleep は停止フラグを見ないため、停止の反映が最大 interval
        ぶん遅れていた（fps=5 なら 200ms）。Event.wait なら待機中でも
        set() で即座に抜けられ、join のタイムアウトに掛かりにくい。
        """
        while not self.stop_event.is_set():
            started = time.perf_counter()
            succeeded = False

            try:
                if self.camera is None or not self.camera.isOpened():
                    break
                ret, frame = self.camera.read()
                if ret and frame is not None and self.images is not None:
                    # 公開中でない面へ書いてから公開を切り替える。
                    # 読み手は公開面しか見ないので重なりようがない。
                    nxt = (int(self.face.value) + 1) % FACE_COUNT
                    self.images[nxt] = self._fit(frame)
                    self.face.value = nxt
                    if self.seq is not None:
                        self.seq.value += 1
                    succeeded = True
            except Exception:
                logger.error("Camera Process Error")
                logger.error(traceback.format_exc())
                break

            fps = self.fps.value
            interval = 1.0 / fps if fps > 0 else 0.0
            rest = interval - (time.perf_counter() - started)
            # 取得失敗が続くと rest が 0 以下で空転するため floor を置く。
            if not succeeded and rest < READ_FAILURE_FLOOR_S:
                rest = READ_FAILURE_FLOOR_S
            if rest > 0 and self.stop_event.wait(rest):
                break

    def closeCamera(self) -> None:
        self.stop_event.set()
        self.camera_process_status.value = False
        if self.camera is not None:
            self.camera.release()
            self.camera = None

    def closeSharedMemory(self) -> None:
        """buf を参照する ndarray を先に手放す。残すと close() で BufferError。"""
        self.images = None
        try:
            self.shared_memory.close()
        except BufferError:
            logger.warning("shared memory still exported; close skipped")


def _camera_worker(
    stop_event: Any,
    camera_process_status: Synchronized,
    fps: Synchronized,
    face: Synchronized,
    shm_name: str,
    shape: tuple,
    cameraId: int,
    capture_size: tuple,
    seq: Synchronized | None = None,
) -> None:
    """子プロセスの入口。Process(target=クラス) だと生成＝実行で分かりにくい。"""
    CameraController(
        stop_event,
        camera_process_status,
        fps,
        face,
        shm_name,
        shape,
        cameraId,
        capture_size,
        seq,
    ).run()


class CameraQueue:
    """CameraController を別プロセスで回し、共有メモリ経由で受け取る。"""

    def __init__(
        self,
        fps: int,
        cameraId: int,
        capture_size: tuple = CAPTURE_SIZE,
        shm_name: str = SHARED_MEMORY_NAME,
    ):
        logger.debug("CameraQueue initializing")
        self.cameraId = cameraId
        self.capture_size = capture_size
        self.shape = frame_shape(capture_size)
        self._fps = int(fps)
        self.capture_dir = CAPTURE_DIR
        # 並列起動時に衝突しないよう、共有メモリ名は呼び出し側から変えられる
        self.shm_name = shm_name or SHARED_MEMORY_NAME
        self.camera_process: multiprocessing.Process | None = None
        self.shm: shared_memory.SharedMemory | None = None
        self.images: np.ndarray | None = None

        self.init_shared_memory()
        self.openCamera(self.cameraId)

    def init_shared_memory(self) -> None:
        # dtype を変えても壊れないよう nbytes から求める。FACE_COUNT 面ぶん確保する
        size = int(np.zeros((FACE_COUNT, *self.shape), dtype=np.uint8).nbytes)
        try:
            self.shm = shared_memory.SharedMemory(
                create=True, size=size, name=self.shm_name
            )
        except FileExistsError:
            # 前回の異常終了で残っている場合は掴み直して作り直す
            stale = shared_memory.SharedMemory(name=self.shm_name)
            stale.close()
            stale.unlink()
            self.shm = shared_memory.SharedMemory(
                create=True, size=size, name=self.shm_name
            )

        self.images = np.ndarray(
            (FACE_COUNT, *self.shape), dtype=np.uint8, buffer=self.shm.buf
        )

        self.fps: Synchronized = Value("i", self._fps)
        # いま読んでよい面の番号。ワーカーが書き終えてから差し替える
        self.face: Synchronized = Value("i", 0)
        # 単調増加の世代番号。face は環状のため cache の鍵は seq を使う。
        self.seq: Synchronized = Value("Q", 0)
        self.stop_event = multiprocessing.Event()
        self.camera_process_status: Synchronized = Value("b", False)

    @property
    def finish_flag(self) -> bool:
        """旧APIとの互換。停止要求の有無を返す。"""
        return self.stop_event.is_set()

    def openCamera(self, camera_id: int) -> None:
        """ワーカープロセスを作り直して起動する（旧APIに合わせた名前）。

        旧プロセスの Event を clear で使い回さない。新世代の Event を
        作り直す。作り直さないと、終了待ちの旧プロセスが蘇って新旧
        2 プロセスが1つの共有メモリへ書く。
        """
        self.cameraId = camera_id
        self._stop_process()
        self.stop_event = multiprocessing.Event()
        # 旧版から引き継いだ個体には seq が無いことがある。無ければ作る。
        seq = getattr(self, "seq", None)
        if seq is None:
            seq = Value("Q", 0)
            self.seq = seq

        self.camera_process = multiprocessing.Process(
            target=_camera_worker,
            args=(
                self.stop_event,
                self.camera_process_status,
                self.fps,
                self.face,
                self.shm_name,
                self.shape,
                self.cameraId,
                self.capture_size,
                self.seq,
            ),
            name="CameraController",
            daemon=True,
        )
        self.startCamera()

    def startCamera(self) -> None:
        if self.camera_process is None:
            logger.error("Camera Process is not initialized")
            return
        if self.camera_process.is_alive():
            return
        self.camera_process.start()
        logger.debug("Camera process started")

    def isOpened(self) -> bool:
        return bool(self.camera_process_status.value)

    def setFps(self, fps: int) -> None:
        self.fps.value = int(fps)

    def readFrame(self, copy: bool = False) -> np.ndarray | None:
        """公開中の面（最新フレーム）を返す。

        ワーカーは公開面以外へ書いてから face を差し替えるので、ここで
        返したビューが書き換えられることはない（FACE_COUNT 面あるので
        FACE_COUNT-1 フレームぶんの猶予がある）。Lock もコピーも不要。
        フレームを長く持ち回る・書き換えるなら copy=True を指定する。

        初フレーム前の契約（権威ある定義）:
          Camera（スレッド版）はまだ1枚も来ていなければ None を返す。
          CameraQueue（プロセス版）は共有メモリの初期値である黒画像
          （zeros, black）を返す。shm 未作成時のみ None を返す。
        呼び出し側は両方を扱うこと。意味を変えず文書だけに留める。
        """
        if self.shm is None or self.images is None:
            return None
        frame = self.images[int(self.face.value)]
        return frame.copy() if copy else frame

    def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray | None, int]:
        """公開中の面と世代番号を返す。cache の鍵用。"""
        seq_obj = getattr(self, "seq", None)
        seq_val = int(seq_obj.value) if seq_obj is not None else 0
        if self.shm is None or self.images is None:
            return None, seq_val
        frame = self.images[int(self.face.value)]
        return (frame.copy() if copy else frame, seq_val)

    def frame_seq(self) -> int:
        """現在の世代番号。face（環状）ではなく seq（単調増加）を返す。"""
        seq_obj = getattr(self, "seq", None)
        return int(seq_obj.value) if seq_obj is not None else 0

    def saveCapture(
        self,
        filename: str | None = None,
        crop: Any = None,
        crop_ax: list | None = None,
        img: np.ndarray | None = None,
    ) -> bool:
        image = img if img is not None else self.readFrame(copy=True)
        return save_capture(image, filename, crop, crop_ax)

    def _stop_process(self) -> None:
        if self.camera_process is None:
            return
        if self.camera_process.is_alive():
            self.stop_event.set()
            self.camera_process.join(timeout=PROCESS_JOIN_TIMEOUT)
            if self.camera_process.is_alive():
                logger.warning("Camera process did not stop. terminating.")
                self.camera_process.terminate()
                # terminate 後の join を省くと資源を掴んだまま残ることがある
                self.camera_process.join(timeout=PROCESS_JOIN_TIMEOUT)
        self.camera_process = None

    def destroy(self) -> None:
        self._stop_process()

        # 解放済みメモリを指したままのビューを残すとクラッシュする
        self.images = None
        if self.shm is not None:
            try:
                self.shm.close()
            except BufferError:
                logger.warning("shared memory still exported; close skipped")
            try:
                self.shm.unlink()
            except FileNotFoundError:
                pass
            self.shm = None
        logger.debug("Camera destroyed")


if __name__ == "__main__":
    import argparse

    # freeze_support() は「実行の入口となるモジュール」で呼ぶもの。
    # import されただけの Camera.py のトップレベルで呼ぶのは誤り。
    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(description="カメラの動作確認")
    parser.add_argument("--id", type=int, default=0, help="カメラID")
    parser.add_argument("--fps", type=int, default=60, help="取得FPS")
    args = parser.parse_args()

    from pokecon.domain.camera.camera_thread import Camera

    cam = Camera(args.fps)
    if cam.openCamera(args.id):
        try:
            time.sleep(1.0)
            cam.saveCapture("test")
        finally:
            cam.destroy()
