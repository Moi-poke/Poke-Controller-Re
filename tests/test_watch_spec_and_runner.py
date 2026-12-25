#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""watch_spec.py / watch_runner.py の単体テスト。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from pokecon.domain.watch_spec import (
    WatchStepSpec,
    WatchTriggeredError,
    parse_watch_yaml,
)
from pokecon.runtime.command_context import RunContext
from pokecon.runtime.watch_runner import WatchCoordinator


def test_parse_watch_yaml_validates_actions_and_steps() -> None:
    rules = parse_watch_yaml(
        """
rules:
  comm_error:
    action: recover
    max_attempts: 2
    cooldown_s: 0.5
    when:
      kind: hsv
      lower: [0, 0, 200]
      upper: [179, 40, 255]
      ratio: 0.5
    steps:
      - neutral: true
        buttons: ["A"]
        duration_s: 0.05
        wait_s: 0.05
"""
    )
    assert len(rules) == 1
    assert rules[0].name == "comm_error"
    assert rules[0].max_attempts == 2
    assert rules[0].steps[0].neutral is True
    assert rules[0].steps[0].buttons == ("A",)


def test_watch_coordinator_recovers_with_reentry_guard_then_aborts(
    tmp_path: Path,
) -> None:
    rules = parse_watch_yaml(
        """
rules:
  white_screen:
    action: recover
    max_attempts: 1
    cooldown_s: 0.0
    when:
      kind: hsv
      lower: [0, 0, 200]
      upper: [179, 40, 255]
      ratio: 0.8
    steps:
      - buttons: ["A"]
        duration_s: 0.0
        wait_s: 0.0
"""
    )
    white = np.full((60, 80, 3), 255, dtype=np.uint8)
    ctx = RunContext(command_name="WatchTest", run_id="r-watch")

    class _Cmd:
        report = ctx.report

    cmd = _Cmd()
    recovered_steps: list[WatchStepSpec] = []
    coord_holder: list[WatchCoordinator] = []

    def _step_runner(_cmd: object, step: WatchStepSpec) -> None:
        recovered_steps.append(step)
        # 回復中に再入 poll() されても二重発火しない
        assert coord_holder[0].poll(force=True) == []

    coord = WatchCoordinator(
        rules,
        app_dir=tmp_path,
        frame_getter=lambda: white,
        command=cmd,
        step_runner=_step_runner,
        min_poll_interval_s=0.0,
    )
    coord_holder.append(coord)

    # 1 回目: recover 実行
    assert coord.poll(force=True) == ["white_screen"]
    assert len(recovered_steps) == 1
    assert coord.attempts["white_screen"] == 1
    assert len(ctx.report.snapshot()["records"]) == 1

    # 2 回目: max_attempts=1 超過 -> flag 記録 + WatchTriggeredError（BaseException 継承）
    with pytest.raises(WatchTriggeredError) as exc_info:
        coord.poll(force=True)
    assert exc_info.value.rule_name == "white_screen"
    assert not isinstance(exc_info.value, Exception)
    assert len(ctx.report.snapshot()["flags"]) == 1


def test_watch_yaml_rejects_unknown_button_and_force_keeps_cooldown(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        parse_watch_yaml(
            """
rules:
  bad_btn:
    action: recover
    when:
      kind: hsv
      lower: [0, 0, 200]
      upper: [179, 40, 255]
      ratio: 0.5
    steps:
      - buttons: ["NOT_A_BUTTON"]
"""
        )
    rules = parse_watch_yaml(
        """
rules:
  cd_rule:
    action: recover
    max_attempts: 3
    cooldown_s: 10.0
    when:
      kind: hsv
      lower: [0, 0, 200]
      upper: [179, 40, 255]
      ratio: 0.8
    steps: []
"""
    )
    white = np.full((60, 80, 3), 255, dtype=np.uint8)
    now_box = [100.0]
    coord = WatchCoordinator(
        rules,
        app_dir=tmp_path,
        frame_getter=lambda: white,
        command=object(),
        step_runner=lambda _c, _s: None,
        min_poll_interval_s=0.0,
        clock=lambda: now_box[0],
    )
    assert coord.poll(force=True) == ["cd_rule"]
    now_box[0] = 101.0
    assert coord.poll(force=True) == []
    now_box[0] = 111.0
    assert coord.poll(force=True) == ["cd_rule"]
