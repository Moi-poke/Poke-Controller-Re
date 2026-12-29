#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Switch 2 ホーム画面カーソル検出器（pokecon.domain.switch_home）の単体テスト."""

from __future__ import annotations

import cv2
import numpy as np
from pokecon.domain import switch_home as sh


def _make_home_frame(
    width: int = 1280,
    height: int = 720,
    bg_bgr: tuple[int, int, int] = (28, 28, 28),
    pill_bgr: tuple[int, int, int] = (46, 46, 46),
) -> np.ndarray:
    """3 行すべての要素を備えた合成 Switch 2 ホーム画面を生成する."""
    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[:, :] = bg_bgr

    # 下部ピルバー背景
    cv2.rectangle(
        frame,
        (int(width * 0.17), int(height * 0.705)),
        (int(width * 0.83), int(height * 0.842)),
        pill_bgr,
        -1,
    )
    # 中段ゲームアイコン 4 枚（彩度の高い塗りつぶし）
    colors = (
        (200, 120, 40),
        (50, 200, 80),
        (40, 80, 220),
        (190, 60, 200),
    )
    for cx, col in zip(sh.GAME_SLOT_CX, colors, strict=True):
        x1 = int(width * (cx - 0.098))
        x2 = int(width * (cx + 0.098))
        y1 = int(height * 0.278)
        y2 = int(height * 0.631)
        cv2.rectangle(frame, (x1, y1), (x2, y2), col, -1)
    # 上段ユーザーアイコン 2 人（真上に通知バッジを配置）
    for idx in range(2):
        cx = int(width * (sh.USER_ROW_X0 + idx * sh.USER_ROW_PITCH))
        cy = int(height * sh.USER_ROW_CY)
        cv2.circle(frame, (cx, cy), int(width * 0.022), (80, 200, 120), -1)
    # 通知バッジ（user 0 の真上）
    cv2.circle(
        frame,
        (int(width * sh.USER_ROW_X0), int(height * 0.045)),
        max(3, int(width * 0.008)),
        (60, 220, 80),
        -1,
    )
    return frame


def _draw_neon_circle(
    frame: np.ndarray,
    cx_rel: float,
    cy_rel: float,
    r_w_rel: float,
    color_bgr: tuple[int, int, int] = (255, 220, 60),
    thickness: int = 5,
) -> None:
    """16:9 基準の円（4:3 スクイーズ時は楕円）にネオン枠を描画する."""
    h, w = frame.shape[:2]
    cx = int(round(cx_rel * w))
    cy = int(round(cy_rel * h))
    rx = int(round(r_w_rel * w))
    ry = int(round(r_w_rel * (16.0 / 9.0) * h))
    cv2.ellipse(frame, (cx, cy), (rx, ry), 0.0, 0.0, 360.0, color_bgr, thickness)


def test_detects_all_ten_bottom_bar_icons_across_neon_colors() -> None:
    """Given 下段 10 アイコンに異なるネオン色の枠を描画したホーム画面
    When detect_home_cursor を呼ぶ
    Then すべての添字・識別名が一致し、信頼度が 0.8 を超える."""
    colors = (
        (255, 230, 80),
        (230, 90, 255),
        (250, 250, 250),
    )
    for idx in range(len(sh.BOTTOM_BAR_CX)):
        frame = _make_home_frame()
        _draw_neon_circle(
            frame,
            sh.BOTTOM_BAR_CX[idx],
            sh.BOTTOM_BAR_CY,
            sh.BOTTOM_BAR_RING_R,
            color_bgr=colors[idx % len(colors)],
        )
        cur = sh.detect_home_cursor(frame)
        assert cur.row == "bottom"
        assert cur.index == idx
        assert cur.name == sh.BOTTOM_BAR_NAMES[idx]
        assert cur.confidence > 0.8
        assert sh.bottom_bar_focus_idx(frame) == idx


def test_detects_game_slots_including_scrolled_offset() -> None:
    """Given 中段ゲーム枠が標準位置およびスクロールでずれた位置にあるホーム画面
    When detect_home_cursor を呼ぶ
    Then 標準位置は scrolled=False、横ずれ時は scrolled=True かつ中心 X が一致する."""
    for idx, cx in enumerate(sh.GAME_SLOT_CX):
        frame = _make_home_frame()
        h, w = frame.shape[:2]
        x1 = int(w * (cx - 0.100))
        x2 = int(w * (cx + 0.100))
        y1 = int(h * 0.264)
        y2 = int(h * 0.645)
        cv2.rectangle(frame, (x1, y1), (x2, y2), (240, 220, 70), 6)
        cur = sh.detect_home_cursor(frame)
        assert cur.row == "game"
        assert cur.index == idx
        assert not cur.scrolled
        assert cur.center_x is not None
        assert abs(cur.center_x - cx) < 0.01

    # 横スクロールで slot 0 と slot 1 の中間付近にずれたケース
    shifted_cx = 0.241
    frame_s = _make_home_frame()
    h, w = frame_s.shape[:2]
    cv2.rectangle(
        frame_s,
        (int(w * (shifted_cx - 0.100)), int(h * 0.264)),
        (int(w * (shifted_cx + 0.100)), int(h * 0.645)),
        (255, 160, 240),
        6,
    )
    cur_s = sh.detect_home_cursor(frame_s)
    assert cur_s.row == "game"
    assert cur_s.scrolled
    assert cur_s.center_x is not None
    assert abs(cur_s.center_x - shifted_cx) < 0.01


def test_detects_user_row_ignoring_top_notification_badge() -> None:
    """Given 通知バッジ付きのユーザー行（0..2）
    When detect_home_cursor を呼ぶ
    Then バッジに誤反応せず、フォーカス中のユーザー添字だけを返す."""
    for idx in range(3):
        frame = _make_home_frame()
        _draw_neon_circle(
            frame,
            sh.USER_ROW_X0 + idx * sh.USER_ROW_PITCH,
            sh.USER_ROW_CY,
            sh.USER_ROW_RING_R,
            color_bgr=(255, 220, 80),
        )
        cur = sh.detect_home_cursor(frame)
        assert cur.row == "user"
        assert cur.index == idx
        assert cur.name == f"user_{idx}"
        assert cur.confidence > 0.8


def test_handles_squeezed_4x3_capture_resolution() -> None:
    """Given 4:3 に横圧縮された 640x480 ホーム画面
    When detect_home_cursor を呼ぶ
    Then 楕円写像により下段・上段・中段すべてを正しく検出する."""
    frame_b = _make_home_frame(640, 480)
    _draw_neon_circle(
        frame_b,
        sh.BOTTOM_BAR_CX[8],
        sh.BOTTOM_BAR_CY,
        sh.BOTTOM_BAR_RING_R,
        thickness=4,
    )
    cur_b = sh.detect_home_cursor(frame_b)
    assert (cur_b.row, cur_b.index) == ("bottom", 8)

    frame_u = _make_home_frame(640, 480)
    _draw_neon_circle(
        frame_u,
        sh.USER_ROW_X0 + sh.USER_ROW_PITCH,
        sh.USER_ROW_CY,
        sh.USER_ROW_RING_R,
        thickness=4,
    )
    cur_u = sh.detect_home_cursor(frame_u)
    assert (cur_u.row, cur_u.index) == ("user", 1)


def test_returns_none_for_unfocused_or_non_home_frames() -> None:
    """Given フォーカス枠なしのホーム画面および非ホーム画面（黒・日付編集・小サイズ）
    When detect_home_cursor を呼ぶ
    Then 誤検出せず row='none', index=-1 を返す."""
    unfocused = _make_home_frame()
    assert sh.is_switch_home(unfocused)
    assert not sh.detect_home_cursor(unfocused).found

    black = np.zeros((720, 1280, 3), dtype=np.uint8)
    assert not sh.is_switch_home(black)
    assert not sh.detect_home_cursor(black).found

    date_edit = np.full((720, 1280, 3), 30, dtype=np.uint8)
    cv2.rectangle(
        date_edit,
        (int(1280 * 0.74), int(720 * 0.42)),
        (int(1280 * 0.95), int(720 * 0.55)),
        (210, 190, 20),
        -1,
    )
    assert not sh.is_switch_home(date_edit)
    assert not sh.detect_home_cursor(date_edit).found

    tiny = np.zeros((20, 20, 3), dtype=np.uint8)
    assert not sh.detect_home_cursor(tiny).found


def test_detect_game_focus_works_on_light_theme_background() -> None:
    """Given 明るい白背景テーマの中段ゲーム枠（check_home=False）
    When detect_game_focus を呼ぶ
    Then 動的な背景色サンプリングにより背景差からゲーム枠を検出する."""
    frame = _make_home_frame(bg_bgr=(238, 238, 238), pill_bgr=(220, 220, 220))
    h, w = frame.shape[:2]
    cx = sh.GAME_SLOT_CX[2]
    cv2.rectangle(
        frame,
        (int(w * (cx - 0.100)), int(h * 0.264)),
        (int(w * (cx + 0.100)), int(h * 0.645)),
        (220, 120, 20),
        6,
    )
    cur = sh.detect_game_focus(frame)
    assert cur is not None
    assert (cur.row, cur.index) == ("game", 2)


def test_detects_game_more_circle_button_and_rejects_unfocused() -> None:
    """Given 右端が丸アイコン「もっとみる」になった合成ホーム画面
    When フォーカスリング有無で detect_home_cursor を呼ぶ
    Then フォーカス時のみ row='game', index=4, name='more' を返す."""
    frame = _make_home_frame()
    # 右端 slot3 のゲーム矩形を背景で消して「もっとみる」丸アイコンに置き換える
    h, w = frame.shape[:2]
    cv2.rectangle(
        frame,
        (int(w * 0.71), int(h * 0.27)),
        (int(w * 0.93), int(h * 0.64)),
        (28, 28, 28),
        -1,
    )
    cv2.circle(
        frame,
        (int(round(sh.GAME_MORE_CX * w)), int(round(sh.GAME_MORE_CY * h))),
        int(round(0.060 * w)),
        (68, 68, 68),
        -1,
    )
    assert not sh.detect_home_cursor(frame).found

    _draw_neon_circle(
        frame,
        sh.GAME_MORE_CX,
        sh.GAME_MORE_CY,
        sh.GAME_MORE_RING_R,
        color_bgr=(255, 220, 120),
        thickness=5,
    )
    cur = sh.detect_home_cursor(frame)
    assert (cur.row, cur.index, cur.name) == ("game", sh.GAME_MORE_INDEX, "more")
    assert cur.confidence > 0.8


def test_light_theme_home_cursor_and_more_detection() -> None:
    """Given ライトテーマ（白背景）の合成ホーム画面
    When is_switch_home / detect_home_cursor を呼ぶ
    Then テーマ自動認識して下段・中段・上段・もっとみるをすべて正しく検出する."""
    # 下段
    fb = _make_home_frame(bg_bgr=(233, 233, 233), pill_bgr=(242, 242, 242))
    _draw_neon_circle(
        fb,
        sh.BOTTOM_BAR_CX[8],
        sh.BOTTOM_BAR_CY,
        sh.BOTTOM_BAR_RING_R,
        color_bgr=(250, 140, 180),
    )
    assert sh.detect_ui_theme(fb) == "light"
    assert sh.is_switch_home(fb)
    cb = sh.detect_home_cursor(fb)
    assert (cb.row, cb.index, cb.name) == ("bottom", 8, "settings")

    # 中段ゲーム枠（ライトテーマでは背景との平均差が 38〜47 前後）
    fg = _make_home_frame(bg_bgr=(233, 233, 233), pill_bgr=(242, 242, 242))
    h, w = fg.shape[:2]
    cx = sh.GAME_SLOT_CX[1]
    cv2.rectangle(
        fg,
        (int(w * (cx - 0.100)), int(h * 0.268)),
        (int(w * (cx + 0.100)), int(h * 0.642)),
        (250, 120, 80),
        6,
    )
    cg = sh.detect_home_cursor(fg)
    assert (cg.row, cg.index) == ("game", 1)

    # もっとみる丸アイコン
    fm = _make_home_frame(bg_bgr=(233, 233, 233), pill_bgr=(242, 242, 242))
    cv2.rectangle(
        fm,
        (int(w * 0.71), int(h * 0.27)),
        (int(w * 0.93), int(h * 0.64)),
        (233, 233, 233),
        -1,
    )
    cv2.circle(
        fm,
        (int(round(sh.GAME_MORE_CX * w)), int(round(sh.GAME_MORE_CY * h))),
        int(round(0.060 * w)),
        (248, 248, 248),
        -1,
    )
    _draw_neon_circle(
        fm,
        sh.GAME_MORE_CX,
        sh.GAME_MORE_CY,
        sh.GAME_MORE_RING_R,
        color_bgr=(250, 130, 100),
        thickness=5,
    )
    cm = sh.detect_home_cursor(fm)
    assert (cm.row, cm.index, cm.name) == ("game", sh.GAME_MORE_INDEX, "more")


def test_home_cursor_dataclass_found_property() -> None:
    """Given HomeCursor の found プロパティ
    When 有効座標と NONE_CURSOR を比較する
    Then 有効座標のみ True を返す."""
    assert not sh.NONE_CURSOR.found
    assert sh.HomeCursor(row="bottom", index=8, score=200.0, confidence=0.95).found
