#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""replay.py - 静止画シーケンスによる軽量ヘッドレス検証（Switch / 実カメラ不要）。

- モード A (`evaluate_replay_frames`): 連番画像へ scenes / regions / watch を一括評価し、
  シーン遷移・watch 発火・テンプレート一致度分布（M7 しきい値余裕）を集計する。
- モード B (`MockCapture` + `RecordingTransport` + `replay_command`):
  送信を一切行わない偽カメラ・偽シリアルで `ImageProcPythonCommand.do()` を回帰再生する。
"""

from __future__ import annotations

import math
import statistics
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from pokecon.domain.scene_spec import ConditionSpec
from pokecon.domain.watch_spec import WatchTriggeredError
from pokecon.runtime.command_context import RunContext, ScreenHandle
from pokecon.runtime.ocr_engine import OcrEngine, get_ocr_engine
from pokecon.runtime.scene_evaluator import (
    _eval_condition,
    describe_frame,
    load_regions,
    load_scenes,
    resolve_pack_roots,
)
from pokecon.runtime.watch_runner import WatchCoordinator, load_watch_rules

_IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".bmp"})
_VIDEO_EXTS: frozenset[str] = frozenset({".mp4", ".mov", ".mkv", ".avi", ".webm"})


def load_frame_files(
    frames_dir: str | Path,
    *,
    max_frames: int | None = None,
) -> list[tuple[str, np.ndarray]]:
    """ディレクトリ内の画像をファイル名順で読み込む。"""
    base = Path(frames_dir)
    if not base.is_dir():
        raise FileNotFoundError(f"フレームディレクトリが見つかりません: {base}")
    paths = sorted(
        p for p in base.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTS
    )
    if max_frames is not None:
        if max_frames < 1:
            raise ValueError("max_frames は 1 以上を指定してください")
        paths = paths[:max_frames]
    loaded: list[tuple[str, np.ndarray]] = []
    for p in paths:
        raw = np.fromfile(str(p), dtype=np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if img is not None and img.size > 0:
            loaded.append((p.name, img))
    return loaded


def load_video_frames(
    video_path: str | Path,
    *,
    fps: float = 2.0,
    start_s: float = 0.0,
    duration_s: float | None = None,
    max_frames: int = 300,
) -> list[tuple[str, np.ndarray]]:
    """動画ファイル（.mp4 等）から指定 FPS で静止画フレームをサンプリング抽出する。"""
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(f"動画ファイルが見つかりません: {path}")
    if fps <= 0:
        raise ValueError("fps は 0 より大きい値を指定してください")
    if start_s < 0:
        raise ValueError("start_s は 0 以上を指定してください")
    if duration_s is not None and duration_s <= 0:
        raise ValueError("duration_s は 0 より大きい値を指定してください")
    if max_frames < 1:
        raise ValueError("max_frames は 1 以上を指定してください")

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        raise ValueError(f"動画ファイルを開けませんでした: {path}")

    loaded: list[tuple[str, np.ndarray]] = []
    try:
        raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        src_fps = raw_fps if (math.isfinite(raw_fps) and raw_fps > 0.0) else 30.0
        interval_s = 1.0 / float(fps)
        end_s = (start_s + duration_s) if duration_s is not None else None
        next_sample_s = float(start_s)
        frame_idx = 0

        if start_s > 0.0:
            start_frame = int(math.floor(start_s * src_fps))
            if start_frame > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, float(start_frame))
                actual_pos = cap.get(cv2.CAP_PROP_POS_FRAMES)
                if math.isfinite(actual_pos) and actual_pos >= 0:
                    frame_idx = int(round(actual_pos))

        while len(loaded) < max_frames:
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                break
            t_s = frame_idx / src_fps
            frame_idx += 1
            if end_s is not None and t_s > end_s + 1e-6:
                break
            if t_s + 1e-6 < next_sample_s:
                continue
            name = f"frame_{len(loaded) + 1:05d}_{t_s:06.2f}s.png"
            loaded.append((name, frame))
            while next_sample_s <= t_s + 1e-6:
                next_sample_s += interval_s
    finally:
        cap.release()

    if not loaded:
        raise ValueError(f"動画からフレームを抽出できませんでした: {path}")
    return loaded


def load_replay_source(
    source: str | Path,
    *,
    fps: float = 2.0,
    start_s: float = 0.0,
    duration_s: float | None = None,
    max_frames: int | None = None,
) -> list[tuple[str, np.ndarray]]:
    """連番静止画ディレクトリ / 動画ファイル / 単一画像を自動判別して読み込む。"""
    p = Path(source)
    if p.is_dir():
        return load_frame_files(p, max_frames=max_frames)
    if p.is_file():
        suffix = p.suffix.lower()
        if suffix in _VIDEO_EXTS:
            return load_video_frames(
                p,
                fps=fps,
                start_s=start_s,
                duration_s=duration_s,
                max_frames=300 if max_frames is None else max_frames,
            )
        if suffix in _IMAGE_EXTS:
            raw = np.fromfile(str(p), dtype=np.uint8)
            img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
            if img is None or img.size == 0:
                raise ValueError(f"画像ファイルを読み込めませんでした: {p}")
            return [(p.name, img)]
        raise ValueError(
            f"未対応のリプレイ入力形式です: {p.suffix or '(拡張子なし)'} "
            f"(対応: ディレクトリ / {', '.join(sorted(_VIDEO_EXTS | _IMAGE_EXTS))})"
        )
    raise FileNotFoundError(f"リプレイ入力が見つかりません: {p}")


def record_frames_from_getter(
    frame_getter: Callable[[], bytes | np.ndarray],
    out_dir: str | Path,
    *,
    duration_s: float = 5.0,
    fps: float = 2.0,
    max_frames: int = 120,
    fmt: str = "png",
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """実カメラ等のフレーム取得関数から指定 FPS・秒数で連番画像を保存する。"""
    if not (0.1 <= float(duration_s) <= 300.0):
        raise ValueError("duration_s は 0.1〜300.0 秒の範囲で指定してください")
    if not (0.1 <= float(fps) <= 10.0):
        raise ValueError("fps は 0.1〜10.0 の範囲で指定してください")
    if not (1 <= int(max_frames) <= 600):
        raise ValueError("max_frames は 1〜600 の範囲で指定してください")
    norm_fmt = str(fmt).strip().lower()
    if norm_fmt not in ("png", "jpeg", "jpg"):
        raise ValueError("fmt は png または jpeg を指定してください")
    ext = "jpg" if norm_fmt in ("jpeg", "jpg") else "png"

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    interval_s = 1.0 / float(fps)
    t0 = float(clock_fn())
    saved: list[str] = []

    while len(saved) < int(max_frames):
        elapsed = max(0.0, float(clock_fn()) - t0)
        if saved and elapsed >= float(duration_s):
            break
        raw = frame_getter()
        filename = f"frame_{len(saved) + 1:05d}_{elapsed:06.2f}s.{ext}"
        target = out_path / filename
        if isinstance(raw, (bytes, bytearray)):
            target.write_bytes(bytes(raw))
        elif isinstance(raw, np.ndarray):
            ok, buf = cv2.imencode(f".{ext}", raw)
            if not ok:
                raise RuntimeError(f"フレームのエンコードに失敗しました: {filename}")
            target.write_bytes(buf.tobytes())
        else:
            raise TypeError(f"未対応のフレーム型です: {type(raw).__name__}")
        saved.append(filename)

        if len(saved) >= int(max_frames):
            break
        now = float(clock_fn())
        if now - t0 >= float(duration_s):
            break
        next_t = t0 + len(saved) * interval_s
        wait_s = min(next_t - now, (t0 + float(duration_s)) - now)
        if wait_s > 0.0:
            sleep_fn(wait_s)

    total_elapsed = max(0.0, float(clock_fn()) - t0)
    return {
        "out_dir": str(out_path),
        "frame_count": len(saved),
        "elapsed_s": round(total_elapsed, 3),
        "fps_requested": float(fps),
        "duration_requested_s": float(duration_s),
        "format": "jpeg" if ext == "jpg" else "png",
        "files": saved[:20],
        "files_truncated": len(saved) > 20,
    }


def _iter_template_conditions(cond: ConditionSpec) -> list[dict[str, Any]]:
    if cond.kind == "template":
        return [dict(cond.params)]
    found: list[dict[str, Any]] = []
    for child in cond.children:
        found.extend(_iter_template_conditions(child))
    return found


def evaluate_replay_frames(
    frames: Sequence[tuple[str, np.ndarray]],
    *,
    app_dir: str | Path,
    pack: str | None = None,
    requires: Sequence[str] = (),
    ocr_engine: OcrEngine | None = None,
) -> dict[str, Any]:
    """モード A: 静止画シーケンスに対する scenes / watch / M7 スコア分布評価。"""
    roots = resolve_pack_roots(app_dir, pack=pack, requires=requires)
    regions = load_regions(roots)
    scenes = load_scenes(roots)
    rules = load_watch_rules(roots)
    engine = ocr_engine or get_ocr_engine()

    # M7: template ごとの元 ConditionSpec（crop/region/use_gray 保持）とスコア履歴
    score_specs: dict[str, ConditionSpec] = {}
    score_samples: dict[str, list[float]] = {}
    score_matched: dict[str, list[float]] = {}
    score_unmatched: dict[str, list[float]] = {}
    score_thresholds: dict[str, float] = {}

    def _register_tmpl_specs(cond: ConditionSpec) -> None:
        for tp in _iter_template_conditions(cond):
            tname = str(tp.get("template", "")).strip()
            if not tname:
                continue
            score_specs.setdefault(tname, ConditionSpec(kind="template", params=tp))
            score_samples.setdefault(tname, [])
            score_matched.setdefault(tname, [])
            score_unmatched.setdefault(tname, [])
            score_thresholds[tname] = float(tp.get("threshold", 0.7))

    for sc in scenes:
        _register_tmpl_specs(sc.condition)
    for rule in rules:
        _register_tmpl_specs(rule.condition)

    transitions: list[dict[str, Any]] = []
    watch_triggers: list[dict[str, Any]] = []
    prev_scene: str | None = None

    for idx, (fname, img) in enumerate(frames):
        desc = describe_frame(
            img,
            frame_ts=float(idx),
            app_dir=app_dir,
            pack=pack,
            requires=requires,
            ocr_engine=engine,
        )
        scene_name = str(desc["scene"])
        scene_score = float(desc["scene_score"])

        for tname, orig_cond in score_specs.items():
            ok_t, val = _eval_condition(
                orig_cond,
                img,
                regions,
                app_dir=app_dir,
                pack_roots=roots,
                ocr_engine=engine,
            )
            fval = float(val)
            score_samples[tname].append(fval)
            if ok_t:
                score_matched[tname].append(fval)
            else:
                score_unmatched[tname].append(fval)

        hit_rules: list[str] = []
        for rule in rules:
            ok, rscore = _eval_condition(
                rule.condition,
                img,
                regions,
                app_dir=app_dir,
                pack_roots=roots,
                ocr_engine=engine,
            )
            if ok:
                hit_rules.append(rule.name)
                watch_triggers.append(
                    {
                        "index": idx,
                        "file": fname,
                        "rule": rule.name,
                        "action": rule.action,
                        "score": round(float(rscore), 4),
                    }
                )

        if scene_name != prev_scene or hit_rules:
            transitions.append(
                {
                    "index": idx,
                    "file": fname,
                    "scene": scene_name,
                    "score": scene_score,
                    "watch_hits": hit_rules,
                }
            )
            prev_scene = scene_name

    m7_scores: dict[str, dict[str, Any]] = {}
    for tname, vals in sorted(score_samples.items()):
        if not vals:
            continue
        thr = score_thresholds[tname]
        # しきい値からの最小距離と、成立/非成立群それぞれの分離統計を返す
        min_margin = min(abs(v - thr) for v in vals)
        matched_vals = score_matched.get(tname, [])
        unmatched_vals = score_unmatched.get(tname, [])
        sep: float | None = None
        if matched_vals and unmatched_vals:
            sep = round(min(matched_vals) - max(unmatched_vals), 4)
        m7_scores[tname] = {
            "count": len(vals),
            "threshold": thr,
            "min": round(min(vals), 4),
            "p50": round(float(statistics.median(vals)), 4),
            "max": round(max(vals), 4),
            "min_margin": round(min_margin, 4),
            "matched_count": len(matched_vals),
            "unmatched_count": len(unmatched_vals),
            "separation": sep,
        }

    return {
        "mode": "evaluate",
        "frames_total": len(frames),
        "packs_checked": [p.name for p in roots if p.is_dir()],
        "transitions": transitions,
        "watch_triggers": watch_triggers,
        "m7_scores": m7_scores,
    }


class MockCapture:
    """モード B 用: 静止画シーケンスを順送りする偽カメラ。"""

    def __init__(self, frames: Sequence[np.ndarray], *, loop: bool = False) -> None:
        if not frames:
            raise ValueError("MockCapture には 1 枚以上のフレームが必要です")
        self._frames = [fr.copy() for fr in frames]
        self._loop = bool(loop)
        self._idx = 0
        self._seq = 0

    def isOpened(self) -> bool:
        return True

    def readFrame(self, copy: bool = False) -> np.ndarray:
        frame = self._frames[self._idx]
        if self._idx + 1 < len(self._frames):
            self._idx += 1
        elif self._loop:
            self._idx = 0
        self._seq += 1
        return frame.copy() if copy else frame

    def readFrameWithSeq(self, copy: bool = False) -> tuple[np.ndarray, int]:
        fr = self.readFrame(copy=copy)
        return fr, self._seq

    def peekFrame(self) -> np.ndarray:
        return self._frames[self._idx]


class RecordingTransport:
    """モード B 用: シリアルへ一切送信せず入力行を記録する偽トランスポート。"""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._opened = True

    def isOpened(self) -> bool:
        return self._opened

    def writeRow(self, row: str, is_show: bool = False) -> None:
        self.events.append({"ts": time.monotonic(), "row": str(row)})

    def sendNeutralAll(self, source: str | None = None) -> bool:
        self.events.append({"ts": time.monotonic(), "row": "NEUTRAL", "source": source})
        return True


def replay_command(
    cmd_cls: type[Any],
    frames: Sequence[np.ndarray],
    *,
    app_dir: str | Path,
    pack: str | None = None,
    requires: Sequence[str] = (),
    ocr_engine: OcrEngine | None = None,
    loop_frames: bool = False,
) -> dict[str, Any]:
    """モード B: Switch / カメラなしでコマンドの do() を回帰リプレイする。"""
    cap = MockCapture(frames, loop=loop_frames)
    transport = RecordingTransport()
    ctx = RunContext(command_name=str(getattr(cmd_cls, "NAME", cmd_cls.__name__)))
    ctx._screen_handle = ScreenHandle(
        ctx.run_id,
        store=None,
        frame_getter=cap.readFrame,
        app_dir=str(app_dir),
        active_pack=pack,
        requires=requires,
    )

    try:
        cmd = cmd_cls(cap)
    except TypeError:
        cmd = cmd_cls()
    cmd._run_context = ctx
    cmd.alive = True

    roots = resolve_pack_roots(app_dir, pack=pack, requires=requires)
    rules = load_watch_rules(roots)
    coordinator = WatchCoordinator(
        rules,
        app_dir=app_dir,
        pack=pack,
        requires=requires,
        frame_getter=cap.readFrame,
        command=cmd,
        ocr_engine=ocr_engine,
        min_poll_interval_s=0.0,
    )
    cmd._watch_poll = coordinator.poll

    # キー送信を RecordingTransport へ逃がす最小フェイク
    class _FakeKeys:
        def __init__(self, ser: RecordingTransport) -> None:
            self.ser = ser

        def input(self, btns: Any, if_end: bool = True) -> None:
            self.ser.writeRow(f"INPUT:{btns}")

        def inputEnd(self, btns: Any) -> None:
            self.ser.writeRow(f"END:{btns}")

        def end(self) -> None:
            self.ser.sendNeutralAll()

    cmd.keys = _FakeKeys(transport)

    status = "ok"
    error_msg = ""
    watch_error: dict[str, Any] | None = None
    try:
        cmd.do()
    except WatchTriggeredError as exc:
        status = "watch_abort"
        error_msg = str(exc)
        watch_error = {
            "rule": exc.rule_name,
            "action": exc.action,
            "attempts": exc.attempts,
            "reason": exc.reason,
        }
    except Exception as exc:
        status = "error"
        error_msg = str(exc)

    summary = ctx.finalize_if_missing(status=status, reason=error_msg)
    return {
        "mode": "command_replay",
        "command": ctx.command_name,
        "status": summary.status,
        "error": error_msg,
        "recorded_inputs": transport.events,
        "report": ctx.report.snapshot(),
        "checkpoint": ctx.state.latest,
        "watch_attempts": dict(coordinator.attempts),
        "watch_error": watch_error,
    }
