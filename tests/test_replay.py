#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""replay.py の単体テスト（モード A: M7 スコア分布 / モード B: MockCapture+RecordingTransport）。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from pokecon.runtime.replay import evaluate_replay_frames, replay_command
from pokecon.runtime.scene_evaluator import save_template


def test_replay_mode_a_evaluates_m7_scores_and_watch_triggers(tmp_path: Path) -> None:
    base = np.zeros((100, 120, 3), dtype=np.uint8)
    tmpl = np.zeros((20, 20, 3), dtype=np.uint8)
    tmpl[:, :10] = 240
    hit_frame = base.copy()
    hit_frame[10:30, 10:30] = tmpl
    white_frame = np.full((100, 120, 3), 255, dtype=np.uint8)

    save_template(
        tmp_path, pack="_draft", name="mark", frame=hit_frame, crop=(10, 10, 30, 30)
    )
    draft = tmp_path / "Packs" / "_draft"
    (draft / "scenes.yaml").write_text(
        """
scenes:
  marked:
    priority: 10
    when:
      kind: template
      template: "_draft/mark.png"
      threshold: 0.9
""",
        encoding="utf-8",
    )
    wdir = draft / "watch"
    wdir.mkdir(parents=True, exist_ok=True)
    (wdir / "err.yaml").write_text(
        """
rules:
  all_white:
    action: abort
    when:
      kind: hsv
      lower: [0, 0, 200]
      upper: [179, 40, 255]
      ratio: 0.9
""",
        encoding="utf-8",
    )

    res = evaluate_replay_frames(
        [("01.png", base), ("02.png", hit_frame), ("03.png", white_frame)],
        app_dir=tmp_path,
    )
    assert res["frames_total"] == 3
    assert "_draft/mark.png" in res["m7_scores"]
    assert res["m7_scores"]["_draft/mark.png"]["max"] >= 0.99
    assert len(res["watch_triggers"]) == 1
    assert res["watch_triggers"][0]["rule"] == "all_white"


def test_replay_mode_b_runs_command_without_hardware_and_triggers_watch(
    tmp_path: Path,
) -> None:
    black = np.zeros((80, 100, 3), dtype=np.uint8)
    white = np.full((80, 100, 3), 255, dtype=np.uint8)
    wdir = tmp_path / "Packs" / "_draft" / "watch"
    wdir.mkdir(parents=True, exist_ok=True)
    (wdir / "abort.yaml").write_text(
        """
rules:
  flash_abort:
    action: abort
    when:
      kind: hsv
      lower: [0, 0, 200]
      upper: [179, 40, 255]
      ratio: 0.9
""",
        encoding="utf-8",
    )

    class _DummyCmd:
        NAME = "ReplayDummy"

        def __init__(self, cam: object) -> None:
            self.cam = cam
            self.alive = True
            self.keys: object = None
            self._run_context: object = None
            self._watch_poll: object = None

        def do(self) -> None:
            self._run_context.state.checkpoint({"step": 1})  # type: ignore[attr-defined]
            self.keys.input("A")  # type: ignore[attr-defined]
            self._watch_poll()  # type: ignore[operator]  # black -> OK
            self._watch_poll()  # type: ignore[operator]  # white -> abort

    res = replay_command(_DummyCmd, [black, white], app_dir=tmp_path)
    assert res["status"] == "watch_abort"
    assert res["watch_error"]["rule"] == "flash_abort"
    assert res["checkpoint"] == {"step": 1}
    assert res["recorded_inputs"] and res["recorded_inputs"][0]["row"] == "INPUT:A"
