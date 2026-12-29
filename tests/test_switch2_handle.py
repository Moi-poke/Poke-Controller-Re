#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Switch2Handle（ImageProcPythonCommand.switch2）と switch2_settings の単体テスト."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
from Commands.PythonCommandBase import ImageProcPythonCommand
from pokecon.domain import switch2_settings as s2s
from pokecon.domain.switch_home import NONE_CURSOR
from pokecon.runtime.switch2_handle import Switch2Handle


def _make_fake_ocr(lines: tuple[str, ...], *, available: bool = True) -> Any:
    class _FakeOcr:
        def __init__(self) -> None:
            self.calls = 0

        def recognize(self, _img: np.ndarray) -> Any:
            self.calls += 1
            return SimpleNamespace(available=available, lines=lines)

    return _FakeOcr


def _make_date_edit_frame() -> np.ndarray:
    """右側にシアン色の OK ボタンを持つ「現在の日付と時刻」合成画面."""
    frame = np.full((720, 1280, 3), 30, dtype=np.uint8)
    cv2.rectangle(
        frame,
        (int(1280 * 0.74), int(720 * 0.42)),
        (int(1280 * 0.95), int(720 * 0.55)),
        (210, 190, 20),
        -1,
    )
    return frame


def _make_dt_menu_frame(
    *, auto_sync_on: bool = False, row3_focused: bool = False
) -> np.ndarray:
    """「日付と時刻」サブメニュー合成画面."""
    frame = np.full((720, 1280, 3), 28, dtype=np.uint8)
    if auto_sync_on:
        cv2.rectangle(
            frame,
            (int(1280 * 0.76), int(720 * 0.20)),
            (int(1280 * 0.83), int(720 * 0.26)),
            (200, 190, 40),
            -1,
        )
    else:
        cv2.rectangle(
            frame,
            (int(1280 * 0.66), int(720 * 0.51)),
            (int(1280 * 0.82), int(720 * 0.55)),
            (190, 185, 50),
            -1,
        )
    if row3_focused:
        cv2.rectangle(
            frame,
            (int(1280 * 0.34), int(720 * 0.49)),
            (int(1280 * 0.63), int(720 * 0.57)),
            (60, 60, 60),
            -1,
        )
    return frame


def test_none_frame_returns_safe_defaults_without_raising() -> None:
    """Given カメラが常に None を返す Switch2Handle
    When 全判定・読取メソッドを frame 省略で呼ぶ
    Then 例外を投げず False / None / NONE_CURSOR / -1 を返す."""
    handle = Switch2Handle(lambda: None)
    assert handle.is_home() is False
    assert handle.home_cursor() == NONE_CURSOR
    assert handle.bottom_bar_index() == -1
    assert handle.is_settings() is False
    assert handle.is_settings_left_sys() is False
    assert handle.is_settings_left_sys_focused() is False
    assert handle.is_settings_top() is False
    assert handle.is_dt_menu() is False
    assert handle.is_dt_menu_row3_focused() is False
    assert handle.is_auto_sync_on() is False
    assert handle.is_date_edit() is False
    assert handle.read_dt_menu_datetime_fast() is None
    assert handle.read_dt_menu_datetime() is None


def test_dt_menu_auto_sync_and_row3_focus_detection() -> None:
    """Given 自動取得 ON/OFF と 3 行目フォーカスの合成「日付と時刻」画面
    When Switch2Handle で判定する
    Then is_dt_menu / is_auto_sync_on / is_dt_menu_row3_focused が正しく一致する."""
    off_fr = _make_dt_menu_frame(auto_sync_on=False, row3_focused=False)
    on_fr = _make_dt_menu_frame(auto_sync_on=True, row3_focused=False)
    r3_fr = _make_dt_menu_frame(auto_sync_on=False, row3_focused=True)
    edit_fr = _make_date_edit_frame()

    h = Switch2Handle(lambda: off_fr)
    assert h.is_dt_menu() is True
    assert h.is_auto_sync_on() is False
    assert h.is_dt_menu_row3_focused() is False

    assert h.is_dt_menu(on_fr) is True
    assert h.is_auto_sync_on(on_fr) is True

    assert h.is_dt_menu(r3_fr) is True
    assert h.is_dt_menu_row3_focused(r3_fr) is True

    assert h.is_date_edit(edit_fr) is True
    assert h.is_dt_menu(edit_fr) is False


def test_parse_dt_menu_text_handles_single_and_multiline_results() -> None:
    """Given 単一行および改行分割された OCR 行配列
    When parse_dt_menu_text を呼ぶ
    Then 正しい datetime に変換され、不正日付は None を返す."""
    assert s2s.parse_dt_menu_text(("2027/01/31 16:38",)) == datetime(
        2027, 1, 31, 16, 38
    )
    assert s2s.parse_dt_menu_text(("2027/02/28", " 09:05")) == datetime(
        2027, 2, 28, 9, 5
    )
    assert s2s.parse_dt_menu_text(("2027/02/30 12:00",)) is None


def test_ocr_fallback_invoked_when_fast_template_returns_none() -> None:
    """Given 高速テンプレートで読み取れない合成「日付と時刻」画面
    When read_dt_menu_datetime を呼ぶ
    Then 遅延初期化した OCR ファクトリへフォールバックし日時を返す."""
    created: list[Any] = []

    def _factory() -> Any:
        inst = _make_fake_ocr(("2027/05/29 16:38",))()
        created.append(inst)
        return inst

    fr = _make_dt_menu_frame(auto_sync_on=True)
    h = Switch2Handle(lambda: fr, ocr_factory=_factory)
    assert h.read_dt_menu_datetime(use_ocr_fallback=False) is None
    assert len(created) == 0

    dt = h.read_dt_menu_datetime()
    assert dt == datetime(2027, 5, 29, 16, 38)
    assert len(created) == 1
    assert created[0].calls == 1


def test_image_proc_python_command_exposes_switch2_handle() -> None:
    """Given ImageProcPythonCommand のサブクラス
    When self.switch2 にアクセスする
    Then Switch2Handle が遅延生成され、同一インスタンスが返る."""

    class _DummyCmd(ImageProcPythonCommand):
        def do(self) -> None:
            pass

    cam = SimpleNamespace(readFrame=lambda: None)
    cmd = _DummyCmd(cam)
    sw = cmd.switch2
    assert isinstance(sw, Switch2Handle)
    assert cmd.switch2 is sw
    assert sw.is_home() is False


def test_light_theme_settings_dt_menu_and_date_edit() -> None:
    """Given ライトテーマ（白背景＋青アクセント）の合成設定・日付・編集画面
    When Switch2Handle で判定する
    Then detect_page_theme / is_settings / is_dt_menu / is_auto_sync_on / is_date_edit が一致する."""
    # 設定（左縦線あり、背景233）
    fr_set = np.full((720, 1280, 3), 233, dtype=np.uint8)
    cv2.line(
        fr_set,
        (int(1280 * 0.313), int(720 * 0.16)),
        (int(1280 * 0.313), int(720 * 0.88)),
        (200, 200, 200),
        3,
    )
    cv2.rectangle(
        fr_set,
        (int(1280 * 0.06), int(720 * 0.80)),
        (int(1280 * 0.29), int(720 * 0.87)),
        (240, 140, 60),
        4,
    )
    # 右ペイン下半分に「本体」の項目が存在すること（スクロール途中との区別）
    for ry in (0.60, 0.68, 0.76, 0.82):
        cv2.rectangle(
            fr_set,
            (int(1280 * 0.42), int(720 * ry)),
            (int(1280 * 0.88), int(720 * (ry + 0.03))),
            (170, 170, 170),
            -1,
        )
    h = Switch2Handle(lambda: fr_set)
    assert s2s.detect_page_theme(fr_set) == "light"
    assert h.is_settings() is True
    assert h.is_settings_left_sys() is True
    assert h.is_settings_left_sys_focused() is True
    assert h.is_dt_menu() is False

    # スクロール途中（右ペインが空）では早抜けしないこと
    fr_scroll = fr_set.copy()
    fr_scroll[
        int(720 * 0.55) : int(720 * 0.88), int(1280 * 0.40) : int(1280 * 0.90)
    ] = 233
    assert h.is_settings_left_sys(fr_scroll) is False
    assert h.is_settings_left_sys_focused(fr_scroll) is False

    # 日付と時刻（自動取得 ON + 3行目フォーカス）
    fr_dt = np.full((720, 1280, 3), 233, dtype=np.uint8)
    cv2.rectangle(
        fr_dt,
        (int(1280 * 0.76), int(720 * 0.20)),
        (int(1280 * 0.83), int(720 * 0.26)),
        (220, 140, 40),
        -1,
    )
    cv2.rectangle(
        fr_dt,
        (int(1280 * 0.34), int(720 * 0.49)),
        (int(1280 * 0.63), int(720 * 0.57)),
        (248, 248, 248),
        -1,
    )
    assert h.is_dt_menu(fr_dt) is True
    assert h.is_auto_sync_on(fr_dt) is True
    assert h.is_dt_menu_row3_focused(fr_dt) is True

    # 編集画面（青 OK ボタン）
    fr_edit = np.full((720, 1280, 3), 233, dtype=np.uint8)
    cv2.rectangle(
        fr_edit,
        (int(1280 * 0.74), int(720 * 0.42)),
        (int(1280 * 0.95), int(720 * 0.55)),
        (220, 120, 20),
        -1,
    )
    assert h.is_date_edit(fr_edit) is True
    assert h.is_dt_menu(fr_edit) is False
