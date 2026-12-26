#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vision_helpers.py - テンプレート照合・HSV 割合・最新フレーム PNG 取得の共有補助（GUI 非依存）。

旧 `blockly_match` / `blockly_color` / `blockly_capture` から
Blockly 非依存の共通基盤のみを切り出したモジュール。
"""

from __future__ import annotations

import base64
import binascii
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain import preview_filter

#: upload 画像の上限（localhost のため緩めの安全弁）。
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

#: `/frame` 連打時の PNG キャッシュ秒数（世代 seq があるカメラでは (seq, 時刻) を鍵にする）。
FRAME_CACHE_SEC = 0.2


@dataclass
class MatchResult:
    """テンプレート照合の結果。status は ok / failed。"""

    status: str
    message: str
    score: float = 0.0
    matched: bool = False
    count: int = 0
    rect: dict[str, int] = field(default_factory=dict)


def validate_template_name(name: str) -> str | None:
    """テンプレート相対パス名が不正なら理由、正常なら None を返す。"""
    if not name.strip():
        return "テンプレート名を書いてください"
    probe = name.replace("\\", "/")
    if probe.startswith("/") or (len(probe) > 1 and probe[1] == ":"):
        return "絶対パスは使えません（`Template/` からの相対で書いてください）"
    if ".." in PurePosixPath(probe).parts:
        return "`..` は使えません"
    if ":" in name:
        return "`:` は使えません"
    return None


def parse_threshold(value: object) -> float:
    """しきい値（0〜1 の有限数値）を検査する。おかしければ ValueError。"""
    try:
        threshold = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError("しきい値は0〜1の数値で書いてください") from None
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError("しきい値は0〜1の数値で書いてください")
    return threshold


def parse_crop(value: object, width: int, height: int) -> list[int] | None:
    """切出し範囲（実画像画素 `[x1, y1, x2, y2]`）を検査する。None は全体。"""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError("範囲は [x1, y1, x2, y2] で送ってください")
    try:
        x1, y1, x2, y2 = (int(v) for v in value)
    except (TypeError, ValueError):
        raise ValueError("範囲は [x1, y1, x2, y2] の整数で送ってください") from None
    if x1 < 0 or y1 < 0 or x2 > width or y2 > height or x1 >= x2 or y1 >= y2:
        raise ValueError(f"範囲が画像({width}x{height})の外を指しています")
    return [x1, y1, x2, y2]


def count_hits(
    res: np.ndarray, threshold: float, tw: int, th: int, max_count: int = 20
) -> int:
    """`findAllTemplates` と同一の重複除去で件数を数える。"""
    ys, xs = np.where(res >= threshold)
    if len(xs) == 0:
        return 0
    order = np.argsort(res[ys, xs])[::-1]
    near_x, near_y = max(1, tw // 2), max(1, th // 2)
    found: list[tuple[int, int]] = []
    for i in order:
        x, y = int(xs[i]), int(ys[i])
        if any(abs(x - px) < near_x and abs(y - py) < near_y for px, py in found):
            continue
        found.append((x, y))
        if len(found) >= max_count:
            break
    return len(found)


def decode_frame_png(png: bytes) -> np.ndarray:
    """PNG バイト列を BGR 画像にする。読めなければ ValueError。"""
    arr = np.frombuffer(png, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("画像を読み込めませんでした（取り直してください）")
    return img


def _decode_upload_raw(b64: str) -> bytes:
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("画像を読み込めませんでした（取り直してください）") from None
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("画像が大きすぎます（10MBまで）")
    return raw


def decode_upload_image(b64: str) -> bytes:
    """base64 の画像送付を PNG バイト列に戻す。おかしければ ValueError。"""
    raw = _decode_upload_raw(b64)
    decode_frame_png(raw)
    return raw


def decode_upload_array(b64: str) -> np.ndarray:
    """base64 送付を BGR 画像（ndarray）で返す。復号は 1 回だけ。"""
    return decode_frame_png(_decode_upload_raw(b64))


def match_template(
    app_dir: str | Path,
    frame_png: bytes | np.ndarray,
    template: str,
    threshold: object,
    use_gray: bool = True,
    crop: object = None,
    *,
    template_dir: str | Path | None = None,
) -> MatchResult:
    """1 枚の画像内でテンプレートの最大一致度を求める。検証に落ちたら failed で返す。"""
    name = str(template).strip()
    reason = validate_template_name(name)
    if reason is not None:
        return MatchResult(status="failed", message=f"照合できません: {reason}")
    try:
        limit = parse_threshold(threshold)
    except ValueError as e:
        return MatchResult(status="failed", message=f"照合できません: {e}")
    try:
        if isinstance(frame_png, np.ndarray):
            if frame_png.size == 0 or frame_png.ndim < 2:
                raise ValueError("画像を読み込めませんでした（取り直してください）")
            src_img = frame_png
        else:
            src_img = decode_frame_png(frame_png)
    except ValueError as e:
        return MatchResult(status="failed", message=f"照合できません: {e}")
    height0, width0 = int(src_img.shape[0]), int(src_img.shape[1])
    try:
        crop_list = parse_crop(crop, width0, height0)
    except ValueError as e:
        return MatchResult(status="failed", message=f"照合できません: {e}")
    if crop_list is not None:
        x1, y1, x2, y2 = crop_list
        src_img = src_img[y1:y2, x1:x2]
        dx, dy = x1, y1
    else:
        dx, dy = 0, 0

    from pokecon.domain.CommandVision import VisionMixin, _imread_or_raise

    flags = cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR
    try:
        src = cv2.cvtColor(src_img, cv2.COLOR_BGR2GRAY) if use_gray else src_img
        base = (
            Path(template_dir)
            if template_dir is not None
            else Path(app_dir) / "Template"
        )
        target = base / PurePosixPath(name.replace("\\", "/")).as_posix()
        try:
            resolved = target.resolve()
            resolved.relative_to(base.resolve())
        except (OSError, ValueError):
            return MatchResult(
                status="failed",
                message="照合できません: Template配下の外を指しています",
            )
        template_img = _imread_or_raise(str(resolved), flags)
        VisionMixin._checkTemplate(src, template_img, None)
    except (ValueError, FileNotFoundError, cv2.error) as e:
        logger.warning(f"テンプレ照合の準備に失敗: {e}")
        return MatchResult(status="failed", message=f"照合できません: {e}")

    res = cv2.matchTemplate(src, template_img, cv2.TM_CCOEFF_NORMED)
    res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    score = float(max_val)
    height, width = int(template_img.shape[0]), int(template_img.shape[1])
    rect = {
        "x": int(max_loc[0]) + dx,
        "y": int(max_loc[1]) + dy,
        "width": width,
        "height": height,
    }
    matched = score >= limit
    count = count_hits(res, limit, width, height)
    tail = "ヒット" if matched else "ミス"
    logger.info(
        f"テンプレ照合: {name} 一致度={score:.3f} しきい値={limit} → {tail} {count}件"
    )
    return MatchResult(
        status="ok",
        message=f"一致度 {score * 100:.1f}%（しきい値 {limit * 100:.1f}%）→ {tail} {count}件",
        score=score,
        matched=matched,
        count=count,
        rect=rect,
    )


def parse_hsv_pair(lower: object, upper: object) -> tuple[list[int], list[int]]:
    """下限・上限の HSV を検査し、正規化した 3 整数リストの組で返す。"""
    return preview_filter.validate_hsv(lower, upper)


def _src_from(frame_png: bytes | np.ndarray) -> np.ndarray:
    if isinstance(frame_png, np.ndarray):
        if frame_png.size == 0 or frame_png.ndim < 2:
            raise ValueError("画像を読み込めませんでした（取り直してください）")
        return frame_png
    return decode_frame_png(frame_png)


def _prepare_hsv_image(
    frame_png: bytes | np.ndarray,
    lower: object,
    upper: object,
    crop: object,
) -> tuple[np.ndarray, list[int], list[int], list[int] | None]:
    lower_list, upper_list = parse_hsv_pair(lower, upper)
    src = _src_from(frame_png)
    crop_list = parse_crop(crop, int(src.shape[1]), int(src.shape[0]))
    return src, lower_list, upper_list, crop_list


def ratio_on_png(
    frame_png: bytes | np.ndarray,
    lower: object,
    upper: object,
    crop: object,
) -> tuple[float, str | None]:
    """指定 HSV 範囲の割合 (0.0〜1.0) を求める。失敗時は (0.0, 理由)。"""
    try:
        src, lower_list, upper_list, crop_list = _prepare_hsv_image(
            frame_png, lower, upper, crop
        )
    except ValueError as e:
        return 0.0, str(e)
    return preview_filter.color_ratio(src, lower_list, upper_list, crop_list), None


def filter_png(
    frame_png: bytes | np.ndarray,
    lower: object,
    upper: object,
    mode: object,
    crop: object = None,
) -> tuple[bytes | None, float, str | None]:
    """加工プレビューを PNG バイト列で返す。失敗時は (None, 0.0, 理由)。"""
    m = str(mode)
    if m not in ("gray_out", "mask"):
        return None, 0.0, "modeは gray_out / mask で送ってください"
    try:
        src, lower_list, upper_list, crop_list = _prepare_hsv_image(
            frame_png, lower, upper, crop
        )
    except ValueError as e:
        return None, 0.0, str(e)
    target = (
        src
        if crop_list is None
        else src[crop_list[1] : crop_list[3], crop_list[0] : crop_list[2]]
    )
    ratio = preview_filter.color_ratio(target, lower_list, upper_list, None)
    try:
        filtered = preview_filter.apply_filter(target, lower_list, upper_list, m)
    except ValueError as e:
        return None, 0.0, str(e)
    ok, buf = cv2.imencode(".png", filtered)
    if not ok:
        return None, 0.0, "画像を符号化できませんでした"
    return bytes(buf), ratio, None


def build_get_frame(
    camera_getter: Callable[[], Any],
) -> Callable[[], bytes | None]:
    """最新フレーム 1 枚を PNG 化する関数を作る。撮れなければ None を返す。"""
    _lock = threading.Lock()
    _cached_png: bytes | None = None
    _cached_at: float = 0.0
    _cached_seq: int | None = None

    def get_frame() -> bytes | None:
        nonlocal _cached_png, _cached_at, _cached_seq
        now = time.monotonic()
        try:
            camera = camera_getter()
        except Exception:
            return None
        read = getattr(camera, "readFrame", None)
        read_seq = getattr(camera, "readFrameWithSeq", None)
        if not callable(read) and not callable(read_seq):
            return None
        seq: int | None = None
        has_seq = False
        frame: Any = None
        seq_getter = getattr(camera, "frame_seq", None)
        if callable(seq_getter):
            try:
                seq = int(seq_getter())
                has_seq = True
            except Exception:
                has_seq = False
        with _lock:
            if _cached_png is not None and (now - _cached_at) < FRAME_CACHE_SEC:
                if not has_seq or seq == _cached_seq:
                    return _cached_png
        if callable(read_seq):
            try:
                frame, seq_val = read_seq()
                try:
                    seq = int(seq_val)
                    has_seq = True
                except Exception:
                    pass
            except Exception:
                frame = None
        if frame is None:
            if not callable(read):
                return None
            try:
                frame = read(copy=True)
            except Exception:
                return None
        if frame is None or getattr(frame, "size", 0) == 0:
            return None
        try:
            ok, buf = cv2.imencode(".png", frame)
        except Exception:
            return None
        if not ok:
            return None
        png = bytes(buf)
        with _lock:
            _cached_png = png
            _cached_at = time.monotonic()
            _cached_seq = seq if has_seq else None
        return png

    return get_frame
