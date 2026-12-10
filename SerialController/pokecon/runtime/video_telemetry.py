#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""video_telemetry.py - 映像・描画・GC・表示クロックの定期実測ロガー。

log_panel.py から映像テレメトリ責務を分離したもの。
取込 fps / 表示 fps / ログフラッシュ遅延 / 世代別 GC 回数 / 表示クロック状態を
5 秒ごと（25 tick ごと）に 1 行の debug ログへ出力する。
"""

from __future__ import annotations

import gc
from collections.abc import Callable
from typing import Any

from loguru import logger


class VideoTelemetryLogger:
    """映像・GC・表示クロックの実測を周期的に debug ログへ出す。"""

    def __init__(self, *, interval_ticks: int = 25) -> None:
        self._interval = max(1, int(interval_ticks))
        self._ticks = 0
        self._gc_prev: list[int] | None = None

    def tick(
        self,
        *,
        camera: Any,
        preview: Any,
        runner: Any,
        log_flush_ms: float = 0.0,
        log_flush_max_ms: float = 0.0,
        pump_gap_max_ms: float = 0.0,
        publish_video_stats: Callable[[float], Any] | None = None,
    ) -> bool:
        """1 ポンプ周期ぶん進め、出力タイミングなら debug ログを出して True を返す。"""
        self._ticks += 1
        if self._ticks % self._interval != 0:
            return False
        try:
            cap = camera.getStats() if camera is not None else None
            shown = preview.getStats() if preview is not None else None
        except Exception as e:
            logger.debug(f"映像実測を取れませんでした: {e}")
            return True

        if cap is None:
            cap_text = "-"
        else:
            cap_text = f"{cap.get('fps', 0.0)}fps(avg {cap.get('avg_ms', 0.0)}ms)"

        if shown is None:
            shown_text = "-"
        else:
            if publish_video_stats is not None:
                publish_video_stats(float(shown.get("fps", 0.0)))
            shown_text = (
                f"{shown.get('fps', 0.0)}fps"
                f"(draw {shown.get('draw_ms', 0.0)}ms/max {shown.get('draw_max_ms', 0.0)}ms)"
            )

        log_ms = round(float(log_flush_ms), 1)
        log_max = round(float(log_flush_max_ms), 1)
        gap_max = round(float(pump_gap_max_ms), 1)

        try:
            gc_now = [int(g["collections"]) for g in gc.get_stats()[:3]]
        except Exception:
            gc_now = []
        gc_prev = self._gc_prev
        self._gc_prev = gc_now
        if gc_prev is not None and len(gc_now) == 3 and len(gc_prev) == 3:
            gc_text = (
                f"gc +{gc_now[0] - gc_prev[0]}"
                f"/+{gc_now[1] - gc_prev[1]}"
                f"/+{gc_now[2] - gc_prev[2]}"
            )
        else:
            gc_text = "gc -/-/-"

        try:
            run_state = runner.state
        except Exception:
            run_state = "?"

        clock_text = ""
        try:
            clock = getattr(preview, "_preview_clock", None)
            if clock is not None:
                snap = clock.health_snapshot()
                clock_text = (
                    f" / clock {clock.mode()}"
                    f" tick={snap.get('main_dispatch_count', 0)}"
                    f"/{snap.get('worker_tick_published_count', 0)}"
                    f" sup+{snap.get('pending_tick_superseded_count', 0)}"
                )
        except Exception:
            clock_text = ""

        logger.debug(
            f"映像: 取込 {cap_text} / 表示 {shown_text} / "
            f"ログ {log_ms}ms(max {log_max}ms) / ポンプ間隔max {gap_max}ms"
            f" / {gc_text}{clock_text} [{run_state}]"
        )
        return True
