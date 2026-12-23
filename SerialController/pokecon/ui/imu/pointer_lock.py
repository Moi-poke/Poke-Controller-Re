#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pointer_lock.py - マウスジャイロ捕獲中のカーソル隠蔽・クリック遮断・仮想パッド解放。

ImuPanel から Tk ウィジェット走査による bindtags / cursor="none" 操作と
仮想パッド・カメラ面のポインタ状態解放を分離する。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

CAPTURE_BLOCK_TAG = "PokeConMouseCaptureBlock"


class PointerLockController:
    """マウスジャイロ捕獲中のカーソル非表示とクリック遮断を管理する。"""

    def __init__(self, block_tag: str = CAPTURE_BLOCK_TAG) -> None:
        self._block_tag = block_tag
        self.saved_cursors: list[tuple[Any, str]] = []
        self.saved_bindtags: list[tuple[Any, tuple[str, ...]]] = []

    @staticmethod
    def block_mouse_event(_event: Any) -> str:
        """キャプチャ中に Tk のマウス処理へ渡さない。"""
        return "break"

    @staticmethod
    def release_pad_pointer_state(
        pad_provider: Callable[[], Any] | None,
        preview_provider: Callable[[], Any] | None,
    ) -> None:
        """キャプチャ切替時に、マウスで掴んだスティック/ボタンを解放する。"""
        try:
            pad = pad_provider() if pad_provider is not None else None
        except Exception:
            pad = None
        if pad is not None:
            release = getattr(pad, "releaseAllHeld", None)
            if callable(release):
                try:
                    release()
                except Exception:
                    pass
        try:
            preview = preview_provider() if preview_provider is not None else None
        except Exception:
            preview = None
        if preview is None:
            return
        release_all = getattr(preview, "releaseActiveSticks", None)
        if callable(release_all):
            try:
                release_all()
            except Exception:
                pass
            return
        for attr, method_name in (
            ("_stick_left", "mouseLeftRelease"),
            ("_stick_right", "mouseRightRelease"),
        ):
            state = getattr(preview, attr, None)
            if not bool(getattr(state, "active", False)):
                continue
            release = getattr(preview, method_name, None)
            if callable(release):
                try:
                    release()
                except Exception:
                    pass

    def set_cursor_hidden(self, frame: Any, hidden: bool) -> None:
        """キャプチャ中だけカーソルを隠し、GUI クリックを止める。"""
        if hidden:
            if self.saved_cursors or self.saved_bindtags:
                return
            widgets: list[Any] = []
            try:
                widgets.append(frame.winfo_toplevel())
            except Exception:
                return
            index = 0
            while index < len(widgets):
                widget = widgets[index]
                index += 1
                try:
                    previous = str(widget.cget("cursor"))
                except Exception:
                    previous = ""
                try:
                    widget.configure(cursor="none")
                except Exception:
                    pass
                else:
                    self.saved_cursors.append((widget, previous))
                try:
                    original = widget.bindtags()
                    widget.bindtags((self._block_tag, *original))
                except Exception:
                    pass
                else:
                    self.saved_bindtags.append((widget, original))
                try:
                    widgets.extend(widget.winfo_children())
                except Exception:
                    pass
            return
        saved_tags, self.saved_bindtags = self.saved_bindtags, []
        for widget, tags in saved_tags:
            try:
                widget.bindtags(tags)
            except Exception:
                pass
        saved, self.saved_cursors = self.saved_cursors, []
        for widget, cursor in saved:
            try:
                widget.configure(cursor=cursor)
            except Exception:
                pass
