#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Switch 2 ホーム画面のカーソル位置（上段ユーザー・中段ゲーム・下段システム）検出器.

ゲームアイコン内部のマスクや特定色の決め打ちに頼らず、各 UI 要素の
**外周リング／上下細帯** と背景色の差・標準偏差を見ることで、以下を両立する:
  - ネオンカラー枠の時間変化（シアン・ピンク・白ハイライト等）に影響されない
  - ゲームアイコンの色・柄・アニメに一切影響されない
  - 中段ゲーム行は X 方向 1D スキャンにより横スクロール後も正確な矩形を取得できる
  - 上段ユーザー行は最大 8 人分の円周リングをスキャン（真上の通知バッジを除外）
  - 下段ピルバーは 10 アイコンすべての円周リングをスキャン（中央値ベースで通知ドット耐性）
  - ダークテーマ／ライトテーマの両方で背景色を動的にサンプリングする
  - 1280x720・1920x1080・640x360 および 4:3 スクイーズ画像（640x480）に対応する

GUI・シリアル・runtime 層に依存しない純粋モジュール（OpenCV + NumPy のみ）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np

HomeRow = Literal["user", "game", "bottom", "none"]
UiTheme = Literal["dark", "light"]

#: 下部ピルバー 10 アイコンの識別名（Switch 2 OS 23.x 準拠、添字 0..9）。
BOTTOM_BAR_NAMES: tuple[str, ...] = (
    "online",
    "game_chat",
    "news",
    "eshop",
    "album",
    "gameshare",
    "controllers",
    "virtual_game_card",
    "settings",
    "sleep",
)

#: 下部ピルバー 10 アイコンの正規化中心 X 座標（1280x720 実測値）。
#: 0 番（Online）と 1 番（ゲームチャット）の間だけわずかに広い（Δ=0.0723 vs 0.0637）。
BOTTOM_BAR_CX: tuple[float, ...] = (
    0.2086,
    0.2809,
    0.3445,
    0.4082,
    0.4715,
    0.5352,
    0.5988,
    0.6617,
    0.7258,
    0.7898,
)
BOTTOM_BAR_CY = 0.7769
BOTTOM_BAR_RING_R = 0.0310

#: 上段ユーザーアイコン（最大 8 人）の正規化中心・ピッチ・リング半径（1280x720 実測値）。
USER_ROW_MAX_SLOTS = 8
USER_ROW_X0 = 0.0620
USER_ROW_PITCH = 0.0580
USER_ROW_CY = 0.1050
USER_ROW_RING_R = 0.0268

#: 中段ゲームリスト標準 4 スロットの正規化中心 X 座標（左端／右端スナップ時）。
GAME_SLOT_CX: tuple[float, ...] = (0.1816, 0.3934, 0.6050, 0.8160)
GAME_SLOT_PITCH = 0.2116
GAME_SCROLLED_TOL = 0.030

#: 中段右端「もっとみる」丸アイコン（1280x720 実測値）。
GAME_MORE_INDEX = 4
GAME_MORE_CX = 0.8223
GAME_MORE_CY = 0.4549
GAME_MORE_RING_R = 0.0665

# 円周サンプリング用角度テーブル（起動時に 1 回だけ生成）。
_FULL_ANGLES = np.linspace(0.0, 2.0 * np.pi, 72, endpoint=False, dtype=np.float32)
# ユーザーアイコン真上の緑色通知数バッジ（sin < -0.70）を除外する。
_USER_ANGLES = _FULL_ANGLES[np.sin(_FULL_ANGLES) > -0.70]
# 下部ピルバー 0 番右上の水色通知ドット付近（右上 45 度付近）は中央値・分位で耐性を持たせる。
_BOTTOM_ANGLES = _FULL_ANGLES


@dataclass(frozen=True, slots=True)
class HomeCursor:
    """Switch 2 ホーム画面のカーソル検出結果."""

    row: HomeRow
    index: int
    score: float
    confidence: float
    bbox: tuple[int, int, int, int] | None = None
    center_x: float | None = None
    scrolled: bool = False
    name: str = ""

    @property
    def found(self) -> bool:
        """いずれかの行でカーソルを検出できたかどうか."""
        return self.row != "none" and self.index >= 0


NONE_CURSOR = HomeCursor(row="none", index=-1, score=0.0, confidence=0.0)


def _roi(frame: np.ndarray, x1: float, y1: float, x2: float, y2: float) -> np.ndarray:
    """相対座標 [0, 1] で部分画像を切り出す."""
    h, w = frame.shape[:2]
    ix1 = max(0, min(w - 1, int(w * x1)))
    iy1 = max(0, min(h - 1, int(h * y1)))
    ix2 = max(ix1 + 1, min(w, int(w * x2)))
    iy2 = max(iy1 + 1, min(h, int(h * y2)))
    return frame[iy1:iy2, ix1:ix2]


def _sample_bg_bgr(frame: np.ndarray) -> np.ndarray:
    """ホーム画面上部中央の空き余白から背景色（BGR 中央値）を高速に取得する."""
    patch = _roi(frame, 0.35, 0.04, 0.65, 0.16)[::8, ::8].reshape(-1, 3)
    return np.median(patch, axis=0).astype(np.float32)


def _sample_pill_bg_bgr(frame: np.ndarray) -> np.ndarray:
    """下部ピルバーの上端余白（アイコン外）からピル背景色（BGR 中央値）を取得する."""
    strip = _roi(frame, 0.24, 0.706, 0.76, 0.718)[::2, ::8].reshape(-1, 3)
    return np.median(strip, axis=0).astype(np.float32)


def _ring_samples(
    frame: np.ndarray,
    cx_rel: float,
    cy_rel: float,
    r_w_rel: float,
    angles: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """16:9 基準の円周リング座標をフレーム実サイズへ写像して画素列を返す.

    `ry = r_w_rel * (16/9) * h` とすることで、16:9 全解像度だけでなく
    4:3 に横圧縮されたキャプチャ（640x480 等）でも楕円がリングに一致する。
    """
    h, w = frame.shape[:2]
    cx = cx_rel * w
    cy = cy_rel * h
    rx = r_w_rel * w
    ry = r_w_rel * (16.0 / 9.0) * h
    xs = np.clip(np.rint(cx + rx * np.cos(angles)).astype(np.int32), 0, w - 1)
    ys = np.clip(np.rint(cy + ry * np.sin(angles)).astype(np.int32), 0, h - 1)
    return frame[ys, xs].astype(np.float32), xs, ys


def _compute_confidence(best: float, second: float, threshold: float) -> float:
    """最良スコアと次点スコア・閾値から信頼度 [0.0, 1.0] を算出する."""
    if best <= threshold:
        return 0.0
    abs_term = min(1.0, (best - threshold) / max(1.0, threshold * 2.0))
    margin_term = min(1.0, max(0.0, best - second) / max(1.0, best * 0.6))
    return round(float(0.45 * abs_term + 0.55 * margin_term), 3)


def detect_ui_theme(frame: np.ndarray, *, bg: np.ndarray | None = None) -> UiTheme:
    """ホーム／システム画面の空き余白輝度からテーマ（dark / light）を自動判定する."""
    if bg is None:
        bg = _sample_bg_bgr(frame)
    # ダークは BGR ≈ 27〜30、ライトは ≈ 233 のため中央 128 に十分な余裕がある
    luma = 0.114 * float(bg[0]) + 0.587 * float(bg[1]) + 0.299 * float(bg[2])
    return "light" if luma >= 128.0 else "dark"


def is_date_edit_screen(frame: np.ndarray) -> bool:
    """「現在の日付と時刻」編集画面を右側のアクセント色（シアン／青）OK ボタンで判定する."""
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
    # ダークは縦線が背景より明るく、ライトは暗いので絶対差で検出する
    return float((np.abs(gray - med) > 8.0).mean(axis=0).max()) > 0.85


def is_switch_home(frame: np.ndarray) -> bool:
    """Switch 2 ホーム画面を下部ピルバーの明暗構造で判定する（ダーク／ライト両対応）."""
    if frame is None or frame.ndim != 3 or frame.shape[0] < 60 or frame.shape[1] < 80:
        return False
    if is_date_edit_screen(frame):
        return False
    hdr_gray = cv2.cvtColor(
        _roi(frame, 0.25, 0.02, 0.75, 0.18)[::4, ::4], cv2.COLOR_BGR2GRAY
    )
    hdr_mean = float(hdr_gray.mean())
    is_light = hdr_mean >= 180.0
    is_dark = hdr_mean <= 45.0
    if not (is_dark or is_light):
        return False
    if _has_settings_sidebar_divider(frame):
        return False
    pill_gray = cv2.cvtColor(
        _roi(frame, 0.20, 0.71, 0.80, 0.83)[::4, ::8], cv2.COLOR_BGR2GRAY
    ).astype(np.float32)
    below_gray = cv2.cvtColor(
        _roi(frame, 0.20, 0.85, 0.80, 0.90)[::2, ::8], cv2.COLOR_BGR2GRAY
    ).astype(np.float32)
    below_med = float(np.median(below_gray))
    pill_diff = float(np.median(pill_gray)) - below_med
    if is_dark and (below_med >= 40.0 or not (8.0 < pill_diff < 35.0)):
        return False
    if is_light and (below_med <= 180.0 or not (5.0 < pill_diff < 35.0)):
        return False
    below_std = float(below_gray.std())
    if below_std >= 35.0:
        return False
    games_sat = float(
        cv2.cvtColor(_roi(frame, 0.08, 0.24, 0.92, 0.60)[::4, ::4], cv2.COLOR_BGR2HSV)[
            :, :, 1
        ].mean()
    )
    return games_sat > 55.0


def mypage_focused(frame: np.ndarray) -> bool:
    """ホーム画面左上ユーザーアイコン（「〜のマイページ」）にフォーカスがあるか判定する."""
    lbl = _roi(frame, 0.02, 0.165, 0.20, 0.215).astype(np.int16)
    b, g, r = lbl[:, :, 0], lbl[:, :, 1], lbl[:, :, 2]
    return float(((b > 130) & (g > 140) & (r < 120)).mean()) > 0.025


def detect_user_focus(
    frame: np.ndarray,
    *,
    max_users: int = USER_ROW_MAX_SLOTS,
    threshold: float = 35.0,
    bg: np.ndarray | None = None,
) -> HomeCursor | None:
    """上段（ユーザーアカウント行）の外周ネオンリングを検出する.

    通知数バッジが重なりやすい真上アークを除外して円周サンプリングを行う。
    """
    if bg is None:
        bg = _sample_bg_bgr(frame)
    scores: list[float] = []
    bboxes: list[tuple[int, int, int, int]] = []
    centers: list[float] = []
    # リングの厚み変化・アニメーション初期に備え 2 半径の最大値ではなく平均寄りを使う
    radii = (USER_ROW_RING_R - 0.0010, USER_ROW_RING_R + 0.0010)
    for i in range(max(1, min(USER_ROW_MAX_SLOTS, max_users))):
        cx_rel = USER_ROW_X0 + i * USER_ROW_PITCH
        if cx_rel + 0.030 > 0.65:
            break
        ring_vals: list[float] = []
        all_xs: list[np.ndarray] = []
        all_ys: list[np.ndarray] = []
        for r_rel in radii:
            pts, xs, ys = _ring_samples(frame, cx_rel, USER_ROW_CY, r_rel, _USER_ANGLES)
            d = np.linalg.norm(pts - bg, axis=1)
            # 1 点だけのノイズに負けないよう 25 パーセンタイル〜平均の重み付き指標を使用
            ring_vals.append(float(0.6 * np.mean(d) + 0.4 * np.percentile(d, 35)))
            all_xs.append(xs)
            all_ys.append(ys)
        scores.append(max(ring_vals))
        xs_c = np.concatenate(all_xs)
        ys_c = np.concatenate(all_ys)
        bboxes.append(
            (int(xs_c.min()), int(ys_c.min()), int(xs_c.max()), int(ys_c.max()))
        )
        centers.append(cx_rel)

    if not scores:
        return None
    order = np.argsort(scores)[::-1]
    best_i = int(order[0])
    best_score = float(scores[best_i])
    second_score = float(scores[int(order[1])]) if len(order) > 1 else 0.0
    if best_score < threshold:
        return None
    return HomeCursor(
        row="user",
        index=best_i,
        score=round(best_score, 2),
        confidence=_compute_confidence(best_score, second_score, threshold),
        bbox=bboxes[best_i],
        center_x=round(centers[best_i], 4),
        scrolled=False,
        name=f"user_{best_i}",
    )


def _detect_game_more_focus(
    frame: np.ndarray,
    bg: np.ndarray,
    *,
    threshold: float | None = None,
) -> HomeCursor | None:
    """中段右端の丸アイコン「もっとみる」の外周ネオンリングを検出する（両テーマ対応）.

    四角いゲームアイコンを誤認しないよう、外接正方形の 4 隅が背景色と一致し、
    かつ真円リング（`r=0.0665`）全体に強い反応がある場合のみ採用する。
    """
    h, w = frame.shape[:2]
    theme = detect_ui_theme(frame, bg=bg)
    eff_threshold = (
        threshold if threshold is not None else (40.0 if theme == "light" else 90.0)
    )
    # 4 隅（円の外側）が背景のままなら丸ボタン領域（四角いゲーム枠は 180〜370）
    corner_max = 0.0
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            px = int((GAME_MORE_CX + sx * 0.066) * w)
            py = int((GAME_MORE_CY + sy * 0.066 * (16.0 / 9.0)) * h)
            x1, x2 = max(0, px - 5), min(w, px + 5)
            y1, y2 = max(0, py - 5), min(h, py + 5)
            if x2 <= x1 or y2 <= y1:
                continue
            patch = frame[y1:y2, x1:x2].astype(np.float32)
            diff = float(np.linalg.norm(patch - bg, axis=2).mean())
            if diff > corner_max:
                corner_max = diff
    if corner_max > 25.0:
        return None

    pts, xs, ys = _ring_samples(
        frame, GAME_MORE_CX, GAME_MORE_CY, GAME_MORE_RING_R, _FULL_ANGLES
    )
    d = np.linalg.norm(pts - bg, axis=1)
    score = float(0.6 * np.median(d) + 0.4 * np.percentile(d, 25))
    if score < eff_threshold:
        return None
    return HomeCursor(
        row="game",
        index=GAME_MORE_INDEX,
        score=round(score, 2),
        confidence=_compute_confidence(score, 0.0, eff_threshold),
        bbox=(int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())),
        center_x=GAME_MORE_CX,
        scrolled=False,
        name="more",
    )


def detect_game_focus(
    frame: np.ndarray,
    *,
    threshold: float | None = None,
    bg: np.ndarray | None = None,
) -> HomeCursor | None:
    """中段（ゲームリスト行）のフォーカス枠を X 方向 1D スキャンで検出する（両テーマ対応）.

    非フォーカス時はアイコン直上（`y=0.264..0.276`）と直下（`y=0.634..0.646`）が
    背景そのものになる性質を使う。横スクロールでアイコン位置がずれても
    そのまま正確な矩形・中心 X と最寄りスロット番号を返す。
    右端の丸アイコン「もっとみる」も合わせて検出する（`index=4, name="more"`）。
    """
    h, w = frame.shape[:2]
    if bg is None:
        bg = _sample_bg_bgr(frame)
    theme = detect_ui_theme(frame, bg=bg)
    eff_threshold = (
        threshold if threshold is not None else (28.0 if theme == "light" else 55.0)
    )
    mask_th = 18.0 if theme == "light" else max(28.0, eff_threshold * 0.55)

    top_strip = _roi(frame, 0.0, 0.264, 1.0, 0.276).astype(np.float32)
    bot_strip = _roi(frame, 0.0, 0.634, 1.0, 0.646).astype(np.float32)
    dt = np.linalg.norm(top_strip - bg, axis=2).mean(axis=0)
    db = np.linalg.norm(bot_strip - bg, axis=2).mean(axis=0)
    both = np.minimum(dt, db)

    min_w = max(8, int(w * 0.065))
    mask = both > mask_th
    edges = np.diff(mask.astype(np.int8), prepend=0, append=0)
    candidates: list[tuple[float, int, int]] = []
    for s, e in zip(
        np.flatnonzero(edges == 1), np.flatnonzero(edges == -1), strict=True
    ):
        if int(e - s) >= min_w:
            sc = float(both[s:e].mean())
            candidates.append((sc, int(s), int(e)))

    if not candidates:
        return _detect_game_more_focus(frame, bg)
    candidates.sort(key=lambda t: t[0], reverse=True)
    best_score, x0, x1 = candidates[0]
    second_score = candidates[1][0] if len(candidates) > 1 else 0.0
    if best_score < eff_threshold:
        return _detect_game_more_focus(frame, bg)

    cx_rel = (x0 + x1) / 2.0 / w
    dists = [abs(cx_rel - slot_cx) for slot_cx in GAME_SLOT_CX]
    slot_idx = int(np.argmin(dists))
    scrolled = dists[slot_idx] > GAME_SCROLLED_TOL
    y0 = max(0, int(h * 0.262))
    y1 = min(h - 1, int(h * 0.648))
    return HomeCursor(
        row="game",
        index=slot_idx,
        score=round(best_score, 2),
        confidence=_compute_confidence(best_score, second_score, eff_threshold),
        bbox=(x0, y0, x1, y1),
        center_x=round(cx_rel, 4),
        scrolled=scrolled,
        name=f"game_{slot_idx}",
    )


def detect_bottom_focus(
    frame: np.ndarray,
    *,
    threshold: float = 40.0,
    pill_bg: np.ndarray | None = None,
) -> HomeCursor | None:
    """下段ピルバー 10 アイコンの外周ネオンリングを検出する.

    0 番アイコン右上の水色通知ドット 1 点に引っ張られないよう、
    円周上の距離分布の **中央値と平均の合成指標** を用いる。
    """
    if pill_bg is None:
        pill_bg = _sample_pill_bg_bgr(frame)
    scores: list[float] = []
    bboxes: list[tuple[int, int, int, int]] = []
    for cx_rel in BOTTOM_BAR_CX:
        pts, xs, ys = _ring_samples(
            frame, cx_rel, BOTTOM_BAR_CY, BOTTOM_BAR_RING_R, _BOTTOM_ANGLES
        )
        d = np.linalg.norm(pts - pill_bg, axis=1)
        # 通知ドット（円周の数%）を無視するため中央値寄りに評価
        score = float(0.65 * np.median(d) + 0.35 * np.percentile(d, 75))
        scores.append(score)
        bboxes.append((int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())))

    order = np.argsort(scores)[::-1]
    best_i = int(order[0])
    best_score = float(scores[best_i])
    second_score = float(scores[int(order[1])]) if len(order) > 1 else 0.0
    if best_score < threshold:
        return None
    return HomeCursor(
        row="bottom",
        index=best_i,
        score=round(best_score, 2),
        confidence=_compute_confidence(best_score, second_score, threshold),
        bbox=bboxes[best_i],
        center_x=round(BOTTOM_BAR_CX[best_i], 4),
        scrolled=False,
        name=BOTTOM_BAR_NAMES[best_i],
    )


def bottom_bar_focus_idx(frame: np.ndarray) -> int:
    """ホーム下部バー 10 アイコンのうちフォーカス中の添字 (0..9) を返す.

    添字 8 が「設定（歯車）」、フォーカスなしは -1。
    """
    cur = detect_bottom_focus(frame)
    return cur.index if cur is not None else -1


def detect_home_cursor(
    frame: np.ndarray,
    *,
    check_home: bool = True,
    max_users: int = USER_ROW_MAX_SLOTS,
) -> HomeCursor:
    """ホーム画面の 3 行（user / game / bottom）を評価しカーソル位置を返す.

    遷移アニメーション中やホーム以外の画面では `HomeCursor(row="none", index=-1, ...)` を返す。
    """
    if frame is None or frame.ndim != 3 or frame.shape[0] < 60 or frame.shape[1] < 80:
        return NONE_CURSOR
    if check_home and not is_switch_home(frame):
        return NONE_CURSOR

    bg = _sample_bg_bgr(frame)
    pill_bg = _sample_pill_bg_bgr(frame)
    candidates: list[HomeCursor] = []
    for cur in (
        detect_user_focus(frame, max_users=max_users, bg=bg),
        detect_game_focus(frame, bg=bg),
        detect_bottom_focus(frame, pill_bg=pill_bg),
    ):
        if cur is not None:
            candidates.append(cur)

    if not candidates:
        return NONE_CURSOR
    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates[0]


def draw_home_cursor_overlay(frame: np.ndarray, cursor: HomeCursor) -> np.ndarray:
    """デバッグ・検証用に検出結果の枠とラベルを描画したコピーを返す."""
    out = frame.copy()
    if cursor.bbox is not None:
        x1, y1, x2, y2 = cursor.bbox
        color = (
            (0, 255, 255)
            if cursor.row == "game"
            else (255, 200, 0)
            if cursor.row == "bottom"
            else (0, 255, 128)
        )
        cv2.rectangle(out, (x1, y1), (x2, y2), color, 3)
        label = (
            f"{cursor.row}[{cursor.index}] {cursor.name} "
            f"s={cursor.score:.0f} c={cursor.confidence:.2f}"
        )
        if cursor.scrolled:
            label += " (scrolled)"
        ty = max(24, y1 - 10)
        cv2.putText(out, label, (x1, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 4)
        cv2.putText(out, label, (x1, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
    else:
        cv2.putText(
            out, "none", (16, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2
        )
    return out


__all__ = [
    "BOTTOM_BAR_CX",
    "BOTTOM_BAR_CY",
    "BOTTOM_BAR_NAMES",
    "BOTTOM_BAR_RING_R",
    "GAME_MORE_CX",
    "GAME_MORE_CY",
    "GAME_MORE_INDEX",
    "GAME_MORE_RING_R",
    "GAME_SLOT_CX",
    "GAME_SLOT_PITCH",
    "NONE_CURSOR",
    "USER_ROW_CY",
    "USER_ROW_MAX_SLOTS",
    "USER_ROW_PITCH",
    "USER_ROW_RING_R",
    "USER_ROW_X0",
    "HomeCursor",
    "HomeRow",
    "UiTheme",
    "bottom_bar_focus_idx",
    "detect_bottom_focus",
    "detect_game_focus",
    "detect_home_cursor",
    "detect_ui_theme",
    "detect_user_focus",
    "draw_home_cursor_overlay",
    "is_switch_home",
    "mypage_focused",
]
