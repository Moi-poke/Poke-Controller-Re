#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ImageProcPythonCommand.switch2 が提供する Switch 2 読み取り・判定窓口.

ボタン操作などの副作用は一切持たず、`frame=None` 時は `frame_getter()` で
最新フレームを取得して `pokecon.domain.switch_home` / `switch2_settings` へ委譲する。
カメラ未取得または `frame=None` の場合は例外を投げず安全に `False` / `None` /
`NONE_CURSOR` / `-1` を返す。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import numpy as np
from pokecon.domain.switch2_settings import (
    is_auto_sync_on as _is_auto_sync_on,
    is_date_edit as _is_date_edit,
    is_dt_menu as _is_dt_menu,
    is_dt_menu_row3_focused as _is_dt_menu_row3_focused,
    is_settings as _is_settings,
    is_settings_left_sys as _is_settings_left_sys,
    is_settings_left_sys_box_lit as _is_settings_left_sys_box_lit,
    is_settings_left_sys_focused as _is_settings_left_sys_focused,
    is_settings_top as _is_settings_top,
    read_dt_menu_datetime as _read_dt_menu_datetime,
    read_dt_menu_datetime_fast as _read_dt_menu_datetime_fast,
)
from pokecon.domain.switch_home import (
    NONE_CURSOR,
    USER_ROW_MAX_SLOTS,
    HomeCursor,
    UiTheme,
    bottom_bar_focus_idx as _bottom_bar_focus_idx,
    detect_home_cursor as _detect_home_cursor,
    detect_ui_theme as _detect_ui_theme,
    is_switch_home as _is_switch_home,
)
from pokecon.runtime.ocr_engine import WindowsOcrEngine


class Switch2Handle:
    """Switch 2 固有の画面判定・日時読み取り API（副作用なし）."""

    def __init__(
        self,
        frame_getter: Callable[[], np.ndarray | None],
        *,
        ocr_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._frame_getter = frame_getter
        self._ocr_factory = ocr_factory or WindowsOcrEngine
        self._ocr_engine: Any = None
        self._ocr_init_failed: bool = False

    def _resolve_frame(self, frame: np.ndarray | None) -> np.ndarray | None:
        if frame is not None:
            return frame
        try:
            return self._frame_getter()
        except Exception as exc:
            print(f"警告: Switch 2 フレーム取得に失敗しました ({exc})")
            return None

    def _get_ocr_engine(self) -> Any:
        if self._ocr_engine is not None:
            return self._ocr_engine
        if self._ocr_init_failed:
            return None
        try:
            self._ocr_engine = self._ocr_factory()
        except Exception as exc:
            self._ocr_init_failed = True
            print(f"警告: OCR エンジン初期化に失敗しました ({exc})")
            return None
        return self._ocr_engine

    # ---- テーマ判定・ホーム画面 ----

    def theme(self, frame: np.ndarray | None = None) -> UiTheme | None:
        """現在フレームの Switch 2 テーマ（'dark' / 'light'）を自動判定する."""
        fr = self._resolve_frame(frame)
        return None if fr is None else _detect_ui_theme(fr)

    def is_home(self, frame: np.ndarray | None = None) -> bool:
        """現在フレーム（または指定 frame）が Switch 2 ホーム画面か判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_switch_home(fr)

    def home_cursor(
        self,
        frame: np.ndarray | None = None,
        *,
        check_home: bool = True,
        max_users: int = USER_ROW_MAX_SLOTS,
    ) -> HomeCursor:
        """ホーム画面 3 行（user / game / bottom）のカーソル位置を検出する."""
        fr = self._resolve_frame(frame)
        if fr is None:
            return NONE_CURSOR
        return _detect_home_cursor(fr, check_home=check_home, max_users=max_users)

    def bottom_bar_index(self, frame: np.ndarray | None = None) -> int:
        """ホーム下部ピルバー 10 アイコンのフォーカス添字（0..9、未選択は -1）."""
        fr = self._resolve_frame(frame)
        return -1 if fr is None else _bottom_bar_focus_idx(fr)

    # ---- 設定・日付と時刻・日時編集 ----

    def is_settings(self, frame: np.ndarray | None = None) -> bool:
        """設定の分割ペイン画面か判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_settings(fr)

    def is_settings_left_sys(self, frame: np.ndarray | None = None) -> bool:
        """設定画面で左ペイン「本体」が選択状態か判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_settings_left_sys(fr)

    def is_settings_left_sys_box_lit(self, frame: np.ndarray | None = None) -> bool:
        """右ペイン描画を待たずに左ペイン最下段「本体」枠の点灯だけを判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_settings_left_sys_box_lit(fr)

    def is_settings_left_sys_focused(self, frame: np.ndarray | None = None) -> bool:
        """設定画面で左ペイン「本体」枠そのものにフォーカスがあるか判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_settings_left_sys_focused(fr)

    def is_settings_top(self, frame: np.ndarray | None = None) -> bool:
        """設定画面で左ペイン最上段「機内モード」が選択状態か判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_settings_top(fr)

    def is_dt_menu(self, frame: np.ndarray | None = None) -> bool:
        """「日付と時刻」サブメニュー画面か判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_dt_menu(fr)

    def is_dt_menu_row3_focused(self, frame: np.ndarray | None = None) -> bool:
        """「日付と時刻」メニューで 3 行目「現在の日付と時刻」にフォーカスがあるか判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_dt_menu_row3_focused(fr)

    def is_auto_sync_on(self, frame: np.ndarray | None = None) -> bool:
        """「インターネットで時間をあわせる」トグルが ON か判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_auto_sync_on(fr)

    def is_date_edit(self, frame: np.ndarray | None = None) -> bool:
        """「現在の日付と時刻」編集画面か判定する."""
        fr = self._resolve_frame(frame)
        return False if fr is None else _is_date_edit(fr)

    def read_dt_menu_datetime_fast(
        self,
        frame: np.ndarray | None = None,
        *,
        min_score: float | None = None,
        min_margin: float = 0.06,
    ) -> datetime | None:
        """内蔵数字テンプレートで「日付と時刻」右側日時を高速読み取りする（約 0.5 ms）."""
        fr = self._resolve_frame(frame)
        if fr is None:
            return None
        return _read_dt_menu_datetime_fast(
            fr, min_score=min_score, min_margin=min_margin
        )

    def read_dt_menu_datetime(
        self,
        frame: np.ndarray | None = None,
        *,
        use_ocr_fallback: bool = True,
    ) -> datetime | None:
        """「日付と時刻」メニューから現在日時を読み取る（高速テンプレ優先＋OCR フォールバック）."""
        fr = self._resolve_frame(frame)
        if fr is None:
            return None
        ocr = self._get_ocr_engine() if use_ocr_fallback else None
        return _read_dt_menu_datetime(fr, ocr_engine=ocr)


__all__ = ["Switch2Handle"]
