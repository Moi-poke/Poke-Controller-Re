"""Camera constants, device configuration, and readback dataclasses."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import cv2
from loguru import logger
from pokecon import paths

# ---------------------------------------------------------------------------

# アプリの場所。このファイルの位置から決める（起動場所に依存しない）。
# WindowUtils.APP_DIR と同じ場所を __file__ から求める（core からは import 禁止のため）。
# cwd 相対にしない。別場所から起動しても同じ Captures を指す。
BASE_DIR = paths.BASE_DIR
CAPTURE_DIR = os.path.normpath(os.path.join(BASE_DIR, "Captures"))
CAPTURE_SIZE = (1280, 720)
SHARED_MEMORY_NAME = "camera_image"

THREAD_JOIN_TIMEOUT = 0.5  # GUI を止めずに待てる上限(秒)
THREAD_RELEASE_TIMEOUT = 5.0  # 裏で取得スレッドの終了を待つ上限(秒)
#: 解放を待つ合計の上限(秒)。1 回の join で諦めるとデバイスが開いたまま残り、
#: 次の openCamera も失敗する（利用者からは「開き直せない」としか見えない）。
RELEASE_RETRY_TOTAL_S = 20.0
PROCESS_JOIN_TIMEOUT = 3.0

# 取得失敗が続くときの待ちの下限(秒)。fps=0 では interval が 0 になり、
# ret==False 経路の wait(0.0) が空転して CPU を食い潰すため floor を置く。
READ_FAILURE_FLOOR_S = 0.005

# 共有メモリの面数。ワーカーは未使用面へ書いてから face を差し替える。
# N 面あれば読み手は N-1 フレームぶん安全に参照できる（3 で十分）。
FACE_COUNT = 3


def frame_shape(capture_size: tuple = CAPTURE_SIZE) -> tuple:
    """(w, h) から numpy の (h, w, 3) を作る。共有メモリのサイズ計算に使う。"""
    return (int(capture_size[1]), int(capture_size[0]), 3)


@dataclass(frozen=True, slots=True)
class CaptureDeviceReadback:
    """要求した設定と、デバイスが実際に許可した設定の対。

    MJPG を指定しても set() は効かずに False を返すだけで、YUY2 のまま
    実測 5〜10fps で頭打ちになることがある。実測値だけを残すと要求と
    取り違えられるため、要求側と実測側を別フィールドで持つ。不一致3本は
    既存の warning と同じ式から作り、データとログが二度物語にならない
    ようにする。
    """

    requested_width: int
    requested_height: int
    requested_fps: int
    actual_width: int
    actual_height: int
    actual_fps: float
    fourcc: str
    fourcc_readable: bool
    size_not_applied: bool
    fourcc_not_mjpg: bool
    fps_not_applied: bool


def _configure_capture(
    camera: Any, capture_size: tuple, fps: int = 0
) -> CaptureDeviceReadback:
    """解像度・FOURCC・FPS を設定し、実際に効いたか読み戻して確認する。

    FOURCC を指定しないと CAP_DSHOW の既定は YUY2（非圧縮）になる。
    1280x720 では USB2.0 の帯域を使い切るため、指定 fps に関係なく
    実測 5〜10fps で頭打ちになるキャプチャボードが多い。MJPG を
    「最初に」指定するのが要点で、後から変えると解像度が既定へ戻る
    ドライバがある。

    読み戻しの結果は CaptureDeviceReadback として返す。ログだけでは履歴
    に残らないため、警告を見逃した呼び出し側にも後から渡せるようにする。
    """
    requested_w = int(capture_size[0])
    requested_h = int(capture_size[1])
    requested_fps = int(fps) if int(fps) > 0 else 0

    # VideoWriter_fourcc は実行時に存在するが、opencv のスタブに無い。
    camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))  # type: ignore[attr-defined]
    camera.set(cv2.CAP_PROP_FRAME_WIDTH, capture_size[0])
    camera.set(cv2.CAP_PROP_FRAME_HEIGHT, capture_size[1])
    if fps and int(fps) > 0:
        camera.set(cv2.CAP_PROP_FPS, float(fps))
    camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # 遅延を溜めない

    # set() は効かなくても False を返すだけで例外にならない。
    # 「指定したのに効いていない」を見えるようにするため読み戻す。
    actual_w = int(camera.get(cv2.CAP_PROP_FRAME_WIDTH))
    actual_h = int(camera.get(cv2.CAP_PROP_FRAME_HEIGHT))
    actual_fps = float(camera.get(cv2.CAP_PROP_FPS))
    code = int(camera.get(cv2.CAP_PROP_FOURCC))
    # FOURCC はリトルエンディアンの4バイト。0 や負値、印字できない
    # バイトは「読めない」なので、復号した文字列をそのまま公開しない。
    # 4つのNUL文字は "MJPG" と違うので、MJPG への拒絶ではなく「読めなかった」
    # と誤読される。読めたかどうかで両者を区別する。
    raw = tuple((code >> (8 * i)) & 0xFF for i in range(4))
    fourcc_readable = code > 0 and all(0x20 <= byte <= 0x7E for byte in raw)
    fourcc = "".join(chr(byte) for byte in raw) if fourcc_readable else "unreadable"

    readback = CaptureDeviceReadback(
        requested_width=requested_w,
        requested_height=requested_h,
        requested_fps=requested_fps,
        actual_width=actual_w,
        actual_height=actual_h,
        actual_fps=actual_fps,
        fourcc=fourcc,
        fourcc_readable=fourcc_readable,
        # 以下3本は既存 warning と同一の式。別実装にしない。
        size_not_applied=(actual_w, actual_h) != (requested_w, requested_h),
        fourcc_not_mjpg=fourcc != "MJPG",
        fps_not_applied=(
            requested_fps > 0 and 0 < actual_fps and actual_fps + 1.0 < requested_fps
        ),
    )

    logger.debug(
        f"Capture: {readback.actual_width}x{readback.actual_height} "
        f"{readback.fourcc} {readback.actual_fps:.1f}fps"
    )
    if readback.size_not_applied:
        logger.warning(
            f"Capture size {readback.requested_width}x{readback.requested_height} "
            f"not applied (actual {readback.actual_width}x{readback.actual_height})"
        )
    if readback.fourcc_not_mjpg:
        logger.warning(
            f"MJPG not applied (actual {readback.fourcc!r}). "
            "帯域が不足し fps が頭打ちになる可能性がある"
        )
    if readback.fps_not_applied:
        logger.warning(
            f"FPS {readback.requested_fps} not applied "
            f"(actual {readback.actual_fps:.1f})"
        )
    return readback


# ---------------------------------------------------------------------------
