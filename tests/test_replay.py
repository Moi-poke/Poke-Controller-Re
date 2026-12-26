#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""replay.py の単体テスト（モード A: M7 スコア分布 / モード B: MockCapture+RecordingTransport）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from pokecon.runtime.replay import (
    evaluate_replay_frames,
    load_replay_source,
    record_frames_from_getter,
    replay_command,
)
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


def _write_test_video(
    tmp_path: Path, frames: list[np.ndarray], fps: float = 10.0
) -> Path:
    h, w = frames[0].shape[:2]
    for ext, fourcc_str in ((".mp4", "mp4v"), (".avi", "MJPG")):
        out = tmp_path / f"sample{ext}"
        fourcc = cv2.VideoWriter_fourcc(*fourcc_str)  # type: ignore[attr-defined]
        writer = cv2.VideoWriter(str(out), fourcc, fps, (w, h))
        if not writer.isOpened():
            writer.release()
            continue
        for fr in frames:
            writer.write(fr)
        writer.release()
        if out.is_file() and out.stat().st_size > 0:
            return out
    pytest.skip("利用可能な OpenCV VideoWriter コーデックが見つかりません")


def test_load_video_frames_and_replay_source_samples_at_fps(tmp_path: Path) -> None:
    black = np.zeros((64, 80, 3), dtype=np.uint8)
    white = np.full((64, 80, 3), 255, dtype=np.uint8)
    # 10fps x 20 frames = 2.0s（前半10枚=黒、後半10枚=白）
    video = _write_test_video(tmp_path, [black] * 10 + [white] * 10, fps=10.0)

    loaded = load_replay_source(video, fps=2.0, start_s=0.0, max_frames=10)
    assert 3 <= len(loaded) <= 5
    assert loaded[0][0].startswith("frame_00001_")

    sliced = load_replay_source(
        video, fps=5.0, start_s=0.5, duration_s=1.0, max_frames=3
    )
    assert len(sliced) == 3

    res = evaluate_replay_frames(loaded, app_dir=tmp_path)
    assert res["frames_total"] == len(loaded)


def test_record_frames_from_getter_saves_sequence_and_roundtrips(
    tmp_path: Path,
) -> None:
    now = [0.0]

    def _clock() -> float:
        return now[0]

    def _sleep(dt: float) -> None:
        now[0] += dt

    img = np.zeros((32, 40, 3), dtype=np.uint8)
    img[:, :20] = 200
    ok, png_buf = cv2.imencode(".png", img)
    assert ok
    png_bytes = png_buf.tobytes()

    calls = [0]

    def _getter() -> bytes | np.ndarray:
        calls[0] += 1
        return png_bytes if calls[0] % 2 == 1 else img

    out_dir = tmp_path / "rec"
    rec = record_frames_from_getter(
        _getter,
        out_dir,
        duration_s=1.0,
        fps=4.0,
        max_frames=10,
        fmt="png",
        sleep_fn=_sleep,
        clock_fn=_clock,
    )
    assert rec["frame_count"] == 4
    assert rec["format"] == "png"
    assert len(rec["files"]) == 4

    reloaded = load_replay_source(out_dir, max_frames=2)
    assert len(reloaded) == 2

    with pytest.raises(ValueError):
        record_frames_from_getter(_getter, out_dir, duration_s=0.01)


def test_pokecon_ctl_replay_accepts_video_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tools_dir = Path(__file__).resolve().parent.parent / "tools"
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import pokecon_ctl

    black = np.zeros((64, 80, 3), dtype=np.uint8)
    video = _write_test_video(tmp_path, [black] * 10, fps=10.0)
    rc = pokecon_ctl.main(
        [
            "replay",
            str(video),
            "--fps",
            "2",
            "--max-frames",
            "2",
            "--app-dir",
            str(tmp_path),
            "--json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["data"]["frames_total"] == 2
