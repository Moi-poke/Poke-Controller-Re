#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Switch 2 の「設定」「日付と時刻」「現在の日付と時刻」画面の純粋判定モジュール.

GUI・シリアル・runtime 層に依存しない（OpenCV + NumPy のみ）。
「日付と時刻」右側の日時文字列は、内蔵の 10 数字テンプレート（約 0.4 ms）を
優先的に使い、低信頼度時や自動取得 ON 時（左下白文字）のみ呼び出し元から
渡された OCR エンジンへフォールバックする。
"""

from __future__ import annotations

import base64
import re
import zlib
from datetime import datetime
from typing import Any, Literal

import cv2
import numpy as np

UiTheme = Literal["dark", "light"]

SWITCH_MIN_YEAR = 2000
SWITCH_MAX_YEAR = 2060

_DT_MENU_RE = re.compile(
    r"(\d{4})\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})\s*(\d{1,2})\s*:\s*(\d{2})"
)

# Switch 2 実機（1280x720 NV12）から抽出した 0-9 の 12x16 量子化テンプレート（zlib+base64, 1554 B相当）
_DIGIT_INDICES = (0, 1, 2, 3, 5, 6, 8, 9, 10, 11, 13, 14)
_DIGIT_TMPL_B64 = (
    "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"
)
_DIGIT_TMPL_CACHE: np.ndarray | None = None


def _is_valid_frame(frame: np.ndarray | None) -> bool:
    return (
        frame is not None
        and frame.ndim == 3
        and frame.shape[0] >= 60
        and frame.shape[1] >= 80
    )


def _roi(frame: np.ndarray, x1: float, y1: float, x2: float, y2: float) -> np.ndarray:
    """相対座標 [0, 1] で部分画像を切り出す."""
    h, w = frame.shape[:2]
    ix1 = max(0, min(w - 1, int(w * x1)))
    iy1 = max(0, min(h - 1, int(h * y1)))
    ix2 = max(ix1 + 1, min(w, int(w * x2)))
    iy2 = max(iy1 + 1, min(h, int(h * y2)))
    return frame[iy1:iy2, ix1:ix2]


def detect_page_theme(frame: np.ndarray) -> UiTheme:
    """設定／日付系画面のページ背景輝度からテーマ（dark / light）を自動判定する."""
    sub = _roi(frame, 0.02, 0.18, 0.07, 0.80)[::4, ::2]
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return "light" if float(np.median(gray)) >= 128.0 else "dark"


def _accent_frac(patch: np.ndarray) -> float:
    """Switch 2 UI のアクセント色（ダーク=シアン / ライト=青）画素の割合を返す."""
    p = patch.astype(np.int16)
    b, r = p[:, :, 0], p[:, :, 2]
    return float(((b > 130) & (b - r > 30)).mean())


def _accent_frac_nv12(patch: np.ndarray) -> float:
    """NV12（4:2:0 色差サブサンプリング）で滲んだ細いアクセント文字向けの緩やかな判定."""
    p = patch.astype(np.int16)
    b, r = p[:, :, 0], p[:, :, 2]
    return float(((b > 105) & (b - r > 25)).mean())


def _get_digit_templates() -> np.ndarray:
    """正規化済み 10x192 float32 数字テンプレート行列を初回のみ展開して返す."""
    global _DIGIT_TMPL_CACHE
    if _DIGIT_TMPL_CACHE is None:
        raw = zlib.decompress(base64.b64decode(_DIGIT_TMPL_B64))
        mat = np.frombuffer(raw, dtype=np.uint8).reshape(10, 192).astype(np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0.0] = 1.0
        _DIGIT_TMPL_CACHE = mat / norms
    return _DIGIT_TMPL_CACHE


def _pad_resize_glyph(
    patch: np.ndarray, target_w: int = 12, target_h: int = 16
) -> np.ndarray:
    """縦横比を保って中央配置した 12x16 正規化ベクトルを返す（細字 1 の誤認防止）."""
    ph, pw = patch.shape[:2]
    scale = min(target_w / max(1, pw), target_h / max(1, ph))
    nw = max(1, int(round(pw * scale)))
    nh = max(1, int(round(ph * scale)))
    rs = cv2.resize(patch, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((target_h, target_w), dtype=np.float32)
    y0 = (target_h - nh) // 2
    x0 = (target_w - nw) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = rs
    vec = canvas.ravel()
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 0.0 else vec


def _extract_15_glyphs(frame: np.ndarray, *, theme: UiTheme) -> list[np.ndarray] | None:
    """「日付と時刻」右側日時文字から 15 領域（YYYY/MM/DDHH:MM）を切り出す（両テーマ対応）."""
    roi = _roi(frame, 0.640, 0.510, 0.825, 0.555)
    if theme == "light":
        # ライトテーマは NV12 色差より輝度（bg - gray）がくっきり残る。
        # アンチエイリアス特性をダーク側テンプレートに合わせるためガンマ 0.60 を掛ける。
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float32)
        bg_g = float(np.median(gray))
        sig_raw = np.maximum(0.0, bg_g - gray)
        mx = float(sig_raw.max())
        if mx < 40.0:
            return None
        cyan = np.power(np.clip(sig_raw / mx, 0.0, 1.0), 0.60) * 255.0
    else:
        b = roi[:, :, 0].astype(np.float32)
        g = roi[:, :, 1].astype(np.float32)
        r = roi[:, :, 2].astype(np.float32)
        cyan = np.maximum(0.0, np.minimum(b, g) - r)
    if roi.shape[0] < 28:
        cyan = cv2.resize(
            cyan, (roi.shape[1] * 2, roi.shape[0] * 2), interpolation=cv2.INTER_LINEAR
        )
    peak = float(cyan.max())
    if peak < 40.0:
        return None
    mask = (cyan > max(38.0, 0.36 * peak)).astype(np.uint8)
    ys = np.flatnonzero(mask.sum(axis=1) > 0)
    if ys.size == 0:
        return None
    y0, y1 = int(ys[0]), int(ys[-1]) + 1
    cyan_t = cyan[y0:y1, :]
    mask_t = mask[y0:y1, :]
    col_sum = cyan_t.sum(axis=0)
    on = mask_t.sum(axis=0) > 0
    edges = np.diff(on.astype(np.int8), prepend=0, append=0)
    raw = [
        (int(s), int(e))
        for s, e in zip(
            np.flatnonzero(edges == 1), np.flatnonzero(edges == -1), strict=True
        )
        if e - s >= 2
    ]
    if not raw:
        return None
    # 斜体スラッシュと次文字が 1 px 接触した場合のみシアン谷で分割する
    expected_w = max(4.0, (y1 - y0) * 0.68)
    spans: list[tuple[int, int]] = []
    for s, e in raw:
        stack: list[tuple[int, int]] = [(s, e)]
        while stack:
            a, b_end = stack.pop(0)
            cw = b_end - a
            if cw > 1.45 * expected_w:
                lo = a + max(2, int(cw * 0.25))
                hi = b_end - max(2, int(cw * 0.25))
                if hi > lo:
                    cut = lo + int(np.argmin(col_sum[lo:hi]))
                    stack = [(a, cut), (cut + 1, b_end), *stack]
                    continue
            spans.append((a, b_end))
    out: list[np.ndarray] = []
    for a, b_end in spans:
        sub_m = mask_t[:, a:b_end]
        if int(sub_m.sum()) < 4:
            continue
        xs = np.flatnonzero(sub_m.sum(axis=0) > 0)
        if xs.size == 0:
            continue
        x0, x1 = a + int(xs[0]), a + int(xs[-1]) + 1
        out.append(_pad_resize_glyph(cyan_t[:, x0:x1]))
    return out


def is_date_edit(frame: np.ndarray) -> bool:
    """「現在の日付と時刻」編集画面を右側のアクセント色（シアン／青）OK ボタンで判定する."""
    if not _is_valid_frame(frame):
        return False
    ok_box = _roi(frame, 0.75, 0.435, 0.935, 0.535).astype(np.int16)
    b, r = ok_box[:, :, 0], ok_box[:, :, 2]
    return float(((b > 140) & (b - r > 40)).mean()) > 0.55


def _has_settings_sidebar_divider(frame: np.ndarray) -> bool:
    """設定画面の左右ペイン境界の縦線（x ≈ 0.313）を検出する（ダーク／ライト両対応）."""
    sub = _roi(frame, 0.29, 0.18, 0.35, 0.85)[::2, :]
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY).astype(np.float32)
    med = float(np.median(gray[::4, ::2]))
    if 52.0 < med < 180.0:
        return False
    # ホーム画面はゲームアイコンを縦断するため標準偏差が大きい（設定画面は < 12）
    if float(gray[::4, ::2].std()) > 20.0:
        return False
    return float((np.abs(gray - med) > 8.0).mean(axis=0).max()) > 0.85


def is_settings(frame: np.ndarray) -> bool:
    """設定の分割ペイン画面かどうかを判定する（ダーク／ライト両対応）."""
    if not _is_valid_frame(frame) or is_date_edit(frame):
        return False
    gmean = float(cv2.cvtColor(frame[::8, ::8], cv2.COLOR_BGR2GRAY).mean())
    top_l = float(
        cv2.cvtColor(
            _roi(frame, 0.0, 0.02, 0.30, 0.10)[::2, ::4], cv2.COLOR_BGR2GRAY
        ).mean()
    )
    is_dark = gmean <= 58.0 and top_l < 52.0
    is_light = gmean >= 190.0 and top_l > 180.0
    if not (is_dark or is_light):
        return False
    return _has_settings_sidebar_divider(frame)


def _has_system_right_pane_content(frame: np.ndarray) -> bool:
    """右ペイン下半分（y=0.55..0.88）に「本体」画面の項目群が描かれているか判定する.

    高速スクロール中に左ペインのフォーカス枠が y=0.80..0.88 を通過する際の早抜けを防ぐ。
    """
    rp = _roi(frame, 0.40, 0.55, 0.90, 0.88)
    return float(cv2.cvtColor(rp, cv2.COLOR_BGR2GRAY).std()) > 8.0


def is_settings_left_sys(frame: np.ndarray) -> bool:
    """設定画面で左ペイン最下段の「本体」が選択状態か判定する（両テーマ対応）."""
    if not is_settings(frame) or not _has_system_right_pane_content(frame):
        return False
    return _accent_frac(_roi(frame, 0.05, 0.77, 0.30, 0.89)) > 0.008


def is_settings_left_sys_box_lit(frame: np.ndarray) -> bool:
    """右ペイン描画を待たずに左ペイン最下段「本体」枠の点灯だけ判定する（S2 高速停止用）.

    静止画単発ではスクロール通過中の 1 フレームでも反応し得るため、
    呼び出し側（長押しループ）で連続フレーム一致と併用すること。
    """
    if not is_settings(frame):
        return False
    return _accent_frac(_roi(frame, 0.05, 0.80, 0.30, 0.88)) > 0.030


def is_settings_left_sys_focused(frame: np.ndarray) -> bool:
    """設定画面で左ペインの「本体」枠そのものにフォーカスがあるか判定する（両テーマ対応）."""
    if not is_settings(frame) or not _has_system_right_pane_content(frame):
        return False
    return _accent_frac(_roi(frame, 0.05, 0.80, 0.30, 0.88)) > 0.014


def is_settings_top(frame: np.ndarray) -> bool:
    """設定画面で左ペイン最上段の「機内モード」が選択状態か判定する（両テーマ対応）."""
    if not is_settings(frame) or is_settings_left_sys(frame):
        return False
    patch = _roi(frame, 0.05, 0.14, 0.30, 0.28)
    if detect_page_theme(frame) == "light":
        return _accent_frac(patch) > 0.008
    tl = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    return float((tl > 100).mean()) > 0.02


def is_dt_menu(frame: np.ndarray) -> bool:
    """「日付と時刻」サブメニュー（3 行、左サイドバーなし）を判定する（両テーマ対応）.

    自動取得 ON 時は 3 行目が暗くなる／色が変わるため、トグルピル（y=0.20..0.26）の
    アクセント色も検出範囲に含める。
    """
    if (
        not _is_valid_frame(frame)
        or is_date_edit(frame)
        or _has_settings_sidebar_divider(frame)
    ):
        return False
    gmean = float(cv2.cvtColor(frame[::8, ::8], cv2.COLOR_BGR2GRAY).mean())
    if not (gmean <= 55.0 or gmean >= 190.0):
        return False
    left_std = float(_roi(frame, 0.02, 0.18, 0.07, 0.80)[::4, ::2].std())
    if left_std > 12.0:
        return False
    return _accent_frac_nv12(_roi(frame, 0.65, 0.20, 0.93, 0.62)) > 0.003


def is_dt_menu_row3_focused(frame: np.ndarray) -> bool:
    """「日付と時刻」メニューで 3 行目「現在の日付と時刻」にフォーカスがあるか判定する.

    ダーク（28→58）とライト（233→247）の両方でフォーカス行の背景が明るくなるため、
    左空き余白の背景輝度との差分（> 8.0）で判定する。
    """
    if not _is_valid_frame(frame):
        return False
    bg_gray = float(
        np.median(
            cv2.cvtColor(
                _roi(frame, 0.02, 0.18, 0.07, 0.80), cv2.COLOR_BGR2GRAY
            ).astype(np.float32)
        )
    )
    r3_gray = float(
        cv2.cvtColor(_roi(frame, 0.35, 0.50, 0.62, 0.56), cv2.COLOR_BGR2GRAY).mean()
    )
    return (r3_gray - bg_gray) > 8.0


def is_auto_sync_on(frame: np.ndarray) -> bool:
    """「インターネットで時間をあわせる」トグルが ON か判定する（両テーマ対応）.

    OFF 時はピル内部がグレー（アクセント率 ~0）、ON 時はシアン（ダーク）／青（ライト）になる。
    """
    if not _is_valid_frame(frame):
        return False
    pill = _roi(frame, 0.76, 0.20, 0.83, 0.26)
    return _accent_frac_nv12(pill) > 0.10


def parse_dt_menu_text(lines: tuple[str, ...] | list[str]) -> datetime | None:
    """OCR 結果の行配列から `YYYY/MM/DD HH:MM` を抽出して datetime に変換する."""
    candidates = list(lines)
    if len(candidates) > 1:
        candidates.append("".join(candidates))
    for raw in candidates:
        m = _DT_MENU_RE.search(raw)
        if not m:
            continue
        year, month, day, hour, minute = (int(g) for g in m.groups())
        try:
            return datetime(year, month, day, hour, minute)
        except ValueError:
            continue
    return None


def read_dt_menu_datetime_fast(
    frame: np.ndarray,
    *,
    min_score: float | None = None,
    min_margin: float = 0.06,
) -> datetime | None:
    """埋め込み数字テンプレートで「日付と時刻」右側日時を高速読み取りする（約 0.4〜0.5 ms）.

    低信頼度・分離失敗・解像度差が大きい場合は None を返し、呼び出し元が OCR へフォールバックする。
    """
    if not _is_valid_frame(frame):
        return None
    theme = detect_page_theme(frame)
    eff_min_score = (
        min_score if min_score is not None else (0.78 if theme == "light" else 0.85)
    )
    glyphs = _extract_15_glyphs(frame, theme=theme)
    if glyphs is None or len(glyphs) != 15:
        return None
    tmpl = _get_digit_templates()
    mat = np.stack([glyphs[i] for i in _DIGIT_INDICES])
    scores = mat @ tmpl.T
    order = np.sort(scores, axis=1)
    if float(order[:, -1].min()) < eff_min_score:
        return None
    if float((order[:, -1] - order[:, -2]).min()) < min_margin:
        return None
    d = [int(v) for v in scores.argmax(axis=1)]
    year = d[0] * 1000 + d[1] * 100 + d[2] * 10 + d[3]
    month = d[4] * 10 + d[5]
    day = d[6] * 10 + d[7]
    hour = d[8] * 10 + d[9]
    minute = d[10] * 10 + d[11]
    if not (SWITCH_MIN_YEAR <= year <= SWITCH_MAX_YEAR):
        return None
    try:
        return datetime(year, month, day, hour, minute)
    except ValueError:
        return None


def read_dt_menu_datetime(
    frame: np.ndarray,
    ocr_engine: Any = None,
) -> datetime | None:
    """「日付と時刻」メニューから現在日時を読み取る（両テーマ高速テンプレ＋OCR フォールバック）.

    自動取得 OFF 時はダーク／ライトとも約 0.5 ms の内蔵テンプレート判定を試し、
    自動取得 ON 時（左下文字）・低信頼度時のみ渡された OCR エンジンを呼ぶ。
    """
    if not _is_valid_frame(frame):
        return None
    sync_on = is_auto_sync_on(frame)
    if not sync_on:
        fast_dt = read_dt_menu_datetime_fast(frame)
        if fast_dt is not None:
            return fast_dt
    if ocr_engine is None:
        return None
    roi = (
        _roi(frame, 0.14, 0.56, 0.54, 0.70)
        if sync_on
        else _roi(frame, 0.58, 0.46, 0.94, 0.60)
    )
    try:
        res = ocr_engine.recognize(roi)
    except Exception as exc:
        print(f"警告: OCR 実行に失敗しました ({exc})")
        return None
    if not getattr(res, "available", False):
        return None
    return parse_dt_menu_text(res.lines)


__all__ = [
    "SWITCH_MAX_YEAR",
    "SWITCH_MIN_YEAR",
    "UiTheme",
    "detect_page_theme",
    "is_auto_sync_on",
    "is_date_edit",
    "is_dt_menu",
    "is_dt_menu_row3_focused",
    "is_settings",
    "is_settings_left_sys",
    "is_settings_left_sys_box_lit",
    "is_settings_left_sys_focused",
    "is_settings_top",
    "parse_dt_menu_text",
    "read_dt_menu_datetime",
    "read_dt_menu_datetime_fast",
]
