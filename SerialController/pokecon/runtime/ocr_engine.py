#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ocr_engine.py - 差し替え可能 OCR エンジンと既定 Windows 標準 OCR（GUI 非依存）。

Windows 標準 OCR（Windows.Media.Ocr）は専用単一ワーカースレッド（専用 asyncio ループ）で
呼び出し、Tkinter STA や呼び出し元スレッドとの COM アパートメント競合を避ける。
非 Windows / winrt-* 未導入 / 言語パック未導入時は例外を投げず unavailable を返す。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import queue
import sys
import threading
from dataclasses import dataclass, replace
from typing import Any, Protocol

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.scene_spec import MAX_OCR_PAD, MAX_OCR_SCALE, OcrPreprocessSpec


@dataclass(frozen=True, slots=True)
class OcrResult:
    """OCR 実行結果。"""

    text: str
    lines: tuple[str, ...] = ()
    engine: str = "unavailable"
    available: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "text": self.text,
            "lines": list(self.lines),
            "engine": self.engine,
            "available": self.available,
        }
        if self.error:
            out["error"] = self.error
        return out


class OcrEngine(Protocol):
    """差し替え可能 OCR エンジン契約。"""

    name: str

    def recognize(
        self,
        bgr_image: np.ndarray,
        *,
        opts: OcrPreprocessSpec | None = None,
    ) -> OcrResult: ...


def _border_pad_color(bgr_image: np.ndarray) -> tuple[int, int, int]:
    """外周輝度の中央値から暗背景/明背景を判定し、コントラストを保つ余白色を返す。"""
    if bgr_image.size == 0:
        return (255, 255, 255)
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    if h <= 2 or w <= 2:
        return (255, 255, 255)
    border = np.concatenate([gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]])
    return (0, 0, 0) if float(np.median(border)) < 128.0 else (255, 255, 255)


def preprocess_for_ocr(
    bgr_image: np.ndarray,
    *,
    scale: float = 2.0,
    pad: int = 16,
    binarize: bool = False,
    invert: bool = False,
) -> np.ndarray:
    """ゲーム UI の小さい縁取り文字向けに拡大・背景適応余白・任意二値化を行う。"""
    if bgr_image.size == 0:
        return bgr_image
    img = bgr_image
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.ndim == 3 and img.shape[2] == 4:
        img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    eff_scale = min(MAX_OCR_SCALE, float(scale)) if scale > 0.0 else 1.0
    eff_pad = max(0, min(MAX_OCR_PAD, int(pad)))
    if eff_scale != 1.0:
        h, w = img.shape[:2]
        nw = max(1, int(round(w * eff_scale)))
        nh = max(1, int(round(h * eff_scale)))
        img = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_CUBIC)
    pad_color = (255, 255, 255)
    if binarize:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if invert:
            gray = cv2.bitwise_not(gray)
        _, thr = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        img = cv2.cvtColor(thr, cv2.COLOR_GRAY2BGR)
        pad_color = _border_pad_color(img)
    elif invert:
        img = cv2.bitwise_not(img)
        pad_color = _border_pad_color(img)
    else:
        pad_color = _border_pad_color(img)
    if eff_pad > 0:
        img = cv2.copyMakeBorder(
            img,
            eff_pad,
            eff_pad,
            eff_pad,
            eff_pad,
            cv2.BORDER_CONSTANT,
            value=pad_color,
        )
    return img


def normalize_ocr_text(text: str, *, strip_spaces: bool = True) -> str:
    """Windows OCR の日本語テキストに混入する不要な半角空白を除去する。"""
    cleaned = str(text or "").strip()
    if strip_spaces:
        cleaned = cleaned.replace(" ", "").replace("\u3000", "")
    return cleaned


class WindowsOcrEngine:
    """Windows.Media.Ocr を専用ワーカースレッドで実行する既定 OCR エンジン。"""

    name = "windows_ocr"

    def __init__(self, *, timeout_s: float = 10.0, max_queue: int = 8) -> None:
        self._timeout_s = float(timeout_s)
        self._lock = threading.Lock()
        self._jobs: queue.Queue[
            tuple[np.ndarray, OcrPreprocessSpec, concurrent.futures.Future[OcrResult]]
            | None
        ] = queue.Queue(maxsize=max(1, int(max_queue)))
        self._thread: threading.Thread | None = None

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._worker_main,
                name="pokecon-windows-ocr",
                daemon=True,
            )
            self._thread.start()

    def _worker_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        engines: dict[str, Any] = {}
        try:
            while True:
                item = self._jobs.get()
                if item is None:
                    break
                img, opts, fut = item
                if fut.done() or fut.cancelled():
                    continue
                try:
                    res = loop.run_until_complete(
                        asyncio.wait_for(
                            self._recognize_async(img, opts, engines),
                            timeout=self._timeout_s,
                        )
                    )
                    if not fut.done():
                        try:
                            fut.set_result(res)
                        except concurrent.futures.InvalidStateError:
                            pass
                except Exception as exc:
                    logger.debug(f"windows_ocr: 認識失敗: {exc}")
                    if not fut.done():
                        try:
                            fut.set_result(
                                OcrResult(
                                    text="",
                                    lines=(),
                                    engine="unavailable",
                                    available=False,
                                    error=f"Windows OCR 実行に失敗しました: {exc}",
                                )
                            )
                        except concurrent.futures.InvalidStateError:
                            pass
        finally:
            loop.close()

    async def _run_winrt_once(
        self,
        bgr_image: np.ndarray,
        opts: OcrPreprocessSpec,
        engine: Any,
        *,
        SoftwareBitmap: Any,
        BitmapPixelFormat: Any,
        BitmapAlphaMode: Any,
        DataWriter: Any,
    ) -> OcrResult:
        prep = preprocess_for_ocr(
            bgr_image,
            scale=opts.scale,
            pad=opts.pad,
            binarize=opts.binarize,
            invert=opts.invert,
        )
        if prep.size == 0:
            return OcrResult(text="", lines=(), engine=self.name, available=True)
        bgra = cv2.cvtColor(prep, cv2.COLOR_BGR2BGRA)
        h, w = bgra.shape[:2]
        writer = DataWriter()
        bitmap = None
        try:
            writer.write_bytes(bgra.tobytes())
            bitmap = SoftwareBitmap(
                BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.IGNORE
            )
            bitmap.copy_from_buffer(writer.detach_buffer())
            result = await engine.recognize_async(bitmap)
        finally:
            if bitmap is not None and hasattr(bitmap, "close"):
                try:
                    bitmap.close()
                except Exception:
                    pass
            if hasattr(writer, "close"):
                try:
                    writer.close()
                except Exception:
                    pass
        lines_list = [
            normalize_ocr_text(str(ln.text), strip_spaces=opts.strip_spaces)
            for ln in getattr(result, "lines", ())
        ]
        joined = normalize_ocr_text(
            str(getattr(result, "text", "") or ""),
            strip_spaces=opts.strip_spaces,
        )
        return OcrResult(
            text=joined,
            lines=tuple(ln for ln in lines_list if ln),
            engine=self.name,
            available=True,
        )

    async def _recognize_async(
        self,
        bgr_image: np.ndarray,
        opts: OcrPreprocessSpec,
        engines: dict[str, Any],
    ) -> OcrResult:
        if sys.platform != "win32":
            return OcrResult(
                text="",
                engine="unavailable",
                available=False,
                error="Windows 標準 OCR は Windows 環境でのみ利用できます",
            )
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.graphics.imaging import (
                BitmapAlphaMode,
                BitmapPixelFormat,
                SoftwareBitmap,
            )
            from winrt.windows.media.ocr import OcrEngine as WinRtOcrEngine
            from winrt.windows.storage.streams import DataWriter
        except ImportError:
            return OcrResult(
                text="",
                engine="unavailable",
                available=False,
                error="winrt-* パッケージが未導入です（uv sync --frozen を実行してください）",
            )

        lang_tag = opts.lang or "ja"
        engine = engines.get(lang_tag)
        if engine is None:
            try:
                engine = WinRtOcrEngine.try_create_from_language(Language(lang_tag))
            except Exception:
                engine = None
            if engine is None:
                engine = WinRtOcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                return OcrResult(
                    text="",
                    engine="unavailable",
                    available=False,
                    error=f"Windows OCR 言語パック（{lang_tag}）が見つかりません。Windows 設定から言語パックを追加してください。",
                )
            engines[lang_tag] = engine

        first = await self._run_winrt_once(
            bgr_image,
            opts,
            engine,
            SoftwareBitmap=SoftwareBitmap,
            BitmapPixelFormat=BitmapPixelFormat,
            BitmapAlphaMode=BitmapAlphaMode,
            DataWriter=DataWriter,
        )
        # 空文字かつ非二値化時のみ binarize / binarize_inv で極性フォールバックする
        if first.text or not opts.fallback_polarity or opts.binarize:
            return first
        for inv in (False, True):
            alt_opts = replace(opts, binarize=True, invert=inv)
            alt = await self._run_winrt_once(
                bgr_image,
                alt_opts,
                engine,
                SoftwareBitmap=SoftwareBitmap,
                BitmapPixelFormat=BitmapPixelFormat,
                BitmapAlphaMode=BitmapAlphaMode,
                DataWriter=DataWriter,
            )
            if alt.text:
                return alt
        return first

    def recognize(
        self,
        bgr_image: np.ndarray,
        *,
        opts: OcrPreprocessSpec | None = None,
    ) -> OcrResult:
        eff_opts = opts or OcrPreprocessSpec()
        if sys.platform != "win32":
            return OcrResult(
                text="",
                engine="unavailable",
                available=False,
                error="Windows 標準 OCR は Windows 環境でのみ利用できます",
            )
        if bgr_image is None or bgr_image.size == 0:
            return OcrResult(text="", lines=(), engine=self.name, available=True)
        self._ensure_worker()
        fut: concurrent.futures.Future[OcrResult] = concurrent.futures.Future()
        try:
            self._jobs.put_nowait((bgr_image.copy(), eff_opts, fut))
        except queue.Full:
            return OcrResult(
                text="",
                engine=self.name,
                available=False,
                error="Windows OCR キューが満杯です",
            )
        try:
            return fut.result(timeout=self._timeout_s)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            return OcrResult(
                text="",
                engine=self.name,
                available=False,
                error=f"Windows OCR がタイムアウトしました（{self._timeout_s:.1f}s）",
            )


class UnavailableOcrEngine:
    """非 Windows・テスト用のフォールバック OCR エンジン。"""

    name = "unavailable"

    def __init__(self, reason: str = "OCR エンジンが利用できません") -> None:
        self._reason = reason

    def recognize(
        self,
        bgr_image: np.ndarray,
        *,
        opts: OcrPreprocessSpec | None = None,
    ) -> OcrResult:
        return OcrResult(
            text="",
            lines=(),
            engine=self.name,
            available=False,
            error=self._reason,
        )


_OCR_REGISTRY: dict[str, OcrEngine] = {}
_DEFAULT_ENGINE_NAME: str = "windows_ocr"
_WINDOWS_SINGLETON: WindowsOcrEngine | None = None
_SINGLETON_LOCK = threading.Lock()


def register_ocr_engine(name: str, engine: OcrEngine, *, default: bool = False) -> None:
    """将来の OCR エンジン差し替え用レジストリ。"""
    global _DEFAULT_ENGINE_NAME
    key = str(name).strip().lower()
    _OCR_REGISTRY[key] = engine
    if default:
        _DEFAULT_ENGINE_NAME = key


def get_ocr_engine(name: str | None = None) -> OcrEngine:
    """指定名または既定の OCR エンジンを返す。"""
    global _WINDOWS_SINGLETON
    key = str(name or _DEFAULT_ENGINE_NAME).strip().lower()
    found = _OCR_REGISTRY.get(key)
    if found is not None:
        return found
    if key == "windows_ocr":
        with _SINGLETON_LOCK:
            if _WINDOWS_SINGLETON is None:
                _WINDOWS_SINGLETON = WindowsOcrEngine()
            return _WINDOWS_SINGLETON
    return UnavailableOcrEngine(f"未知の OCR エンジンです: {key}")
