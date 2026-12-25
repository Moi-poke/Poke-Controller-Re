#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""watch_runner.py - コマンドスレッド内で動作する協調 watch 評価器（GUI 非依存）。

別スレッドから非同期に回復入力を送るとコマンド本体の入力と競合するため、
`checkIfAlive()` / `wait()` / `screen.wait_until()` 等の協調ポイントでのみ
同一スレッド上で評価・回復する。回復中は再入防止フラグで二重発火を防ぐ。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from loguru import logger
from pokecon.domain.watch_spec import (
    WatchRuleSpec,
    WatchStepSpec,
    WatchTriggeredError,
    parse_watch_yaml,
)
from pokecon.runtime.ocr_engine import OcrEngine, get_ocr_engine
from pokecon.runtime.scene_evaluator import (
    _eval_condition,
    load_regions,
    resolve_pack_roots,
)

DEFAULT_MIN_POLL_INTERVAL_S = 0.25


def load_watch_rules(roots: Sequence[Path]) -> list[WatchRuleSpec]:
    """探索ルート配下の watch/*.yaml を先勝ちマージで読み込む。"""
    seen: set[str] = set()
    rules: list[WatchRuleSpec] = []
    for root in roots:
        wdir = root / "watch"
        if not wdir.is_dir():
            continue
        for path in sorted(wdir.glob("*.yaml")):
            text = path.read_text(encoding="utf-8")
            for rule in parse_watch_yaml(text):
                if rule.name in seen:
                    continue
                seen.add(rule.name)
                rules.append(rule)
    return rules


def _default_step_runner(command: Any, step: WatchStepSpec) -> None:
    """同一コマンドスレッド上で回復ステップを実行する。"""
    if step.neutral:
        neutral_fn = getattr(command, "sendNeutralAll", None)
        if callable(neutral_fn):
            neutral_fn()
        else:
            keys = getattr(command, "keys", None)
            ser = getattr(keys, "ser", None)
            if ser is not None and callable(getattr(ser, "sendNeutralAll", None)):
                ser.sendNeutralAll()
    if step.buttons:
        press_fn = getattr(command, "press", None)
        if callable(press_fn):
            from pokecon.domain.Keys import Button

            resolved = [
                Button.__members__[b] for b in step.buttons if b in Button.__members__
            ]
            if resolved:
                btn_arg: Any = resolved[0] if len(resolved) == 1 else resolved
                press_fn(btn_arg, duration=step.duration_s, wait=step.wait_s)
                return
    if step.wait_s > 0.0:
        check_alive = getattr(command, "checkIfAlive", None)
        wait_fn = getattr(command, "wait", None)
        if callable(wait_fn):
            wait_fn(step.wait_s)
        else:
            time.sleep(step.wait_s)
            if callable(check_alive):
                check_alive()


class WatchCoordinator:
    """協調 watch 評価・回復実行器（コマンドスレッド専用・再入防止付き）。"""

    def __init__(
        self,
        rules: Sequence[WatchRuleSpec],
        *,
        app_dir: str | Path,
        pack: str | None = None,
        active_pack: str | None = None,
        requires: Sequence[str] = (),
        frame_getter: Callable[[], np.ndarray | None] | None = None,
        command: Any = None,
        step_runner: Callable[[Any, WatchStepSpec], None] | None = None,
        ocr_engine: OcrEngine | None = None,
        min_poll_interval_s: float = DEFAULT_MIN_POLL_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rules = list(rules)
        self._app_dir = Path(app_dir)
        self._pack_roots = resolve_pack_roots(
            self._app_dir, pack=pack, active_pack=active_pack, requires=requires
        )
        self._regions = load_regions(self._pack_roots)
        self._frame_getter = frame_getter
        self._command = command
        self._step_runner = step_runner or _default_step_runner
        self._ocr_engine = ocr_engine or get_ocr_engine()
        self._min_poll_interval_s = max(0.0, float(min_poll_interval_s))
        self._clock = clock

        self._in_recovery = False
        self._last_poll_at = -1.0
        self._last_fired: dict[str, float] = {}
        self.attempts: dict[str, int] = {}

    def poll(self, *, force: bool = False) -> list[str]:
        """ルールを協調評価する。回復済みルール名一覧を返し、停止条件時は WatchTriggeredError。"""
        if not self.rules or self._in_recovery:
            return []
        now = self._clock()
        if (
            not force
            and self._last_poll_at >= 0.0
            and (now - self._last_poll_at) < self._min_poll_interval_s
        ):
            return []
        self._last_poll_at = now

        frame = self._frame_getter() if self._frame_getter is not None else None
        if frame is None:
            return []

        recovered: list[str] = []
        for rule in self.rules:
            last_at = self._last_fired.get(rule.name)
            # force=True は最小ポーリング間隔のみバイパスし、cooldown_s は連続発火防止のため維持する
            if last_at is not None and (now - last_at) < rule.cooldown_s:
                continue
            ok, score = _eval_condition(
                rule.condition,
                frame,
                self._regions,
                app_dir=self._app_dir,
                pack_roots=self._pack_roots,
                ocr_engine=self._ocr_engine,
            )
            if not ok:
                continue

            self._last_fired[rule.name] = now
            cur_attempts = self.attempts.get(rule.name, 0) + 1
            self.attempts[rule.name] = cur_attempts

            if rule.action == "recover" and cur_attempts <= rule.max_attempts:
                logger.info(
                    f"watch: ルール '{rule.name}' 回復開始 ({cur_attempts}/{rule.max_attempts}, score={score:.3f})"
                )
                self._record_recovery(rule, cur_attempts, score)
                self._in_recovery = True
                try:
                    for step in rule.steps:
                        self._step_runner(self._command, step)
                finally:
                    self._in_recovery = False
                recovered.append(rule.name)
                continue

            frame_path = self._save_flag_frame(rule, cur_attempts, score)
            raise WatchTriggeredError(
                rule.name,
                action=rule.action,
                attempts=cur_attempts,
                reason=f"watch '{rule.name}' 発火（action={rule.action}, attempts={cur_attempts}/{rule.max_attempts}, score={score:.3f}）",
                frame_path=frame_path,
            )
        return recovered

    def _record_recovery(self, rule: WatchRuleSpec, attempt: int, score: float) -> None:
        report = getattr(self._command, "report", None)
        rec_fn = getattr(report, "record", None)
        if callable(rec_fn):
            try:
                rec_fn(
                    watch_recovery=rule.name,
                    attempt=attempt,
                    score=round(float(score), 4),
                )
            except Exception as exc:
                logger.warning(
                    f"watch: 回復ログ記録に失敗しました ({rule.name}): {exc}"
                )

    def _save_flag_frame(
        self, rule: WatchRuleSpec, attempts: int, score: float
    ) -> str | None:
        frame_path: str | None = None
        screen = getattr(self._command, "screen", None)
        keep_fn = getattr(screen, "keep", None)
        if callable(keep_fn):
            try:
                saved = keep_fn(f"watch_{rule.name}")
                frame_path = str(saved) if saved else None
            except Exception as exc:
                logger.warning(
                    f"watch: 証拠フレーム保存に失敗しました ({rule.name}): {exc}"
                )
                frame_path = None
        report = getattr(self._command, "report", None)
        flag_fn = getattr(report, "flag", None)
        if callable(flag_fn):
            try:
                flag_fn(
                    f"watch:{rule.name}",
                    note=f"action={rule.action} attempts={attempts}/{rule.max_attempts} score={score:.3f}",
                    frame=frame_path,
                )
            except Exception as exc:
                logger.warning(f"watch: フラグ記録に失敗しました ({rule.name}): {exc}")
        return frame_path
