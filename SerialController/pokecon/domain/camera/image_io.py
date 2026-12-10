"""Non-ASCII-safe OpenCV image I/O and capture screenshot saving."""

from __future__ import annotations

import datetime
import os
from typing import Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.camera.capture_config import CAPTURE_DIR, CAPTURE_SIZE


def imread(filename: str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """日本語を含むパスからも読める cv2.imread の代替。

    cv2.imread は Windows で非 ASCII のパスを開けず、実在する画像でも
    None を返す（このリポジトリのワークスペース名が日本語だと必ずなる）。
    np.fromfile でバイト列を読んでから imdecode する。読めなければ None。
    """
    try:
        buf: Any = np.fromfile(filename, dtype=np.uint8)
        if not isinstance(buf, np.ndarray) or buf.size == 0:
            return None
        decoded: Any = cv2.imdecode(buf, flags)
        return decoded if isinstance(decoded, np.ndarray) else None
    except Exception as e:
        logger.error(f"Image Read Error: {filename}: {e}")
        return None


def imwrite(filename: str, img: np.ndarray, params: Any = None) -> bool:
    """日本語を含むパスへも書き込める cv2.imwrite の代替."""
    try:
        ext = os.path.splitext(filename)[1]
        result, encoded = cv2.imencode(ext, img, params if params else [])
        if not result:
            logger.error(f"Image encode failed: {filename}")
            return False

        with open(filename, mode="w+b") as f:
            encoded.tofile(f)
        return True
    except Exception as e:
        logger.error(f"Image Write Error: {e}")
        return False


def _get_save_filespec(filename: str) -> str:
    """保存パスを取得する。絶対パスならそのまま返す。"""
    if os.path.isabs(filename):
        return filename
    return os.path.join(CAPTURE_DIR, filename)


def _build_filename(filename: str | None) -> str:
    """保存名を決める。未指定なら日時、拡張子が無ければ .png を補う。"""
    if not filename:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        return f"{stamp}.png"
    if os.path.splitext(filename)[1]:
        return filename
    return f"{filename}.png"


def _crop_image(image: np.ndarray, crop: Any, crop_ax: list | None) -> np.ndarray:
    """crop 指定に従って切り出す。crop=1 は座標指定、crop=2 は幅高さ指定。"""
    if crop is None:
        return image

    ax = crop_ax if crop_ax else [0, 0, CAPTURE_SIZE[0], CAPTURE_SIZE[1]]
    if crop in (1, "1"):
        # 範囲外の要求は numpy が黙って切り詰める。挙動は変えず、記録だけ
        # 残す（テンプレートマッチや Blockly がその挙動に依存していないかを、
        # 実際のログから後で判断できるようにする）。
        try:
            x0, y0, x1, y1 = int(ax[0]), int(ax[1]), int(ax[2]), int(ax[3])
            if x0 < 0 or y0 < 0 or x1 > image.shape[1] or y1 > image.shape[0]:
                logger.warning(
                    "crop が画像の範囲外です: ax={} image={}x{}",
                    [x0, y0, x1, y1],
                    image.shape[1],
                    image.shape[0],
                )
        except (IndexError, TypeError, ValueError):
            logger.debug("crop の範囲検査を省きました", exc_info=True)
        # ax = [x1, y1, x2, y2]
        return image[ax[1] : ax[3], ax[0] : ax[2]]
    if crop in (2, "2"):
        # ax = [x, y, w, h]
        return image[ax[1] : ax[1] + ax[3], ax[0] : ax[0] + ax[2]]
    return image


def save_capture(
    image: np.ndarray | None,
    filename: str | None = None,
    crop: Any = None,
    crop_ax: list | None = None,
) -> bool:
    """フレームをファイルへ保存する。成否を返す。"""
    if image is None:
        logger.error("Capture Failed: no frame")
        return False

    image = _crop_image(image, crop, crop_ax)
    save_path = _get_save_filespec(_build_filename(filename))

    save_dir = os.path.dirname(save_path)
    if save_dir:
        os.makedirs(save_dir, exist_ok=True)

    try:
        if not imwrite(save_path, image):
            logger.error(f"Capture Failed: {save_path}")
            return False
    except cv2.error as e:
        logger.error(f"Capture Failed: {e}")
        return False

    logger.info(f"Capture succeeded: {save_path}")
    return True


# ---------------------------------------------------------------------------
