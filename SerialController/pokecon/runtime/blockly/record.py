#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""record.py - Blockly v2 操作記録バックエンド（GUI 非依存）。

旧 `runtime/blockly/` に依存せず、`domain.InputLog` と `domain.motion_track`
のみを使って v2 Blockly JSON ブロック列を生成する。

2 モード:
- `precision_gyro=False`（既定・シンプル）: ボタン/十字キーは `pokecon_press`
  （同時押しは `pokecon_hold` / `pokecon_wait` / `pokecon_hold_end`）、
  スティックは `pokecon_stick`（`PAD="angle,mag"` の `FieldStickPad` 形式）、
  無操作区間は `pokecon_wait`。`.pgyro` ファイルは生成しない。
- `precision_gyro=True`（精密・ジャイロ）: スティック軌跡を `pokecon_motion` /
  `pokecon_motion2` へ圧縮し、ジャイロ入力が実際に記録された場合のみ `.pgyro`
  を保存して `pokecon_gyro_play` を出力する。
"""

from __future__ import annotations

import datetime
import math
import threading
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from loguru import logger
from pokecon.domain import InputLog, input_track
from pokecon.domain.blockly.schema import ScopeSpec
from pokecon.domain.motion_track import (
    PGYRO_PERIOD_US,
    MotionRecorder,
    resample_to_grid,
)
from pokecon.domain.scene_spec import PACKS_DIRNAME, sanitize_pack_name
from pokecon.domain.serial.arbitration import HUMAN_SOURCES
from pokecon.runtime.blockly.live_hub import LiveHub

STEP_ROUND = 0.05
STEP_MIN = 0.05
STEP_MAX = 60.0
LAST_WAIT = 0.1
CHORD_ROUND = 0.01
MOTION_MIN_GAP_S = 0.02
MOTION_EPS_U8 = 2.5


def _new_block_id(prefix: str = "rec") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _round_step(value: float) -> float:
    try:
        stepped = round(float(value) / STEP_ROUND) * STEP_ROUND
    except (TypeError, ValueError):
        return STEP_MIN
    stepped = round(stepped, 2)
    return max(STEP_MIN, min(STEP_MAX, stepped))


def _round_chord(value: float) -> float:
    try:
        return round(max(0.0, float(value)) / CHORD_ROUND) * CHORD_ROUND
    except (TypeError, ValueError):
        return 0.0


def _split_wait(total: float, *, min_step: float = STEP_MIN) -> list[float]:
    rem = round(max(0.0, float(total)), 2)
    chunks: list[float] = []
    while rem > STEP_MAX:
        chunks.append(STEP_MAX)
        rem = round(rem - STEP_MAX, 2)
    if rem >= min_step:
        chunks.append(rem)
    return chunks


def _angle_deg_to_pad(deg: float | None, mag: float | None) -> str:
    """InputLog の deg (-180..180, 0=右, 90=上) と mag (0..1) を PAD='angle,mag' に変換。"""
    angle = 90 if deg is None or not math.isfinite(deg) else round(float(deg)) % 360
    mag_pct = (
        100
        if mag is None or not math.isfinite(mag)
        else max(0, min(100, round(float(mag) * 100.0)))
    )
    return f"{angle},{mag_pct}"


def _xy_to_polar_str(x: int, y: int) -> str:
    """0..255 のスティック座標（y 下向き正）を 'r,angle'（r:0..127, angle:0..359）へ変換。"""
    dx = float(x) - float(InputLog.NEUTRAL)
    dy = float(InputLog.NEUTRAL) - float(y)
    r = min(127, max(0, round(math.hypot(dx, dy))))
    if r == 0:
        return "0,0"
    ang = round(math.degrees(math.atan2(dy, dx))) % 360
    return f"{r},{ang}"


def _chain_blocks(blocks: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """ブロック dict の列を `next.block` 連結リストへ組み上げる。"""
    if not blocks:
        return None
    cloned = [dict(b) for b in blocks]
    for i in range(len(cloned) - 1):
        cloned[i]["next"] = {"block": cloned[i + 1]}
    return cloned[0]


def _make_press(target: str, duration: float, wait: float) -> dict[str, Any]:
    return {
        "type": "pokecon_press",
        "id": _new_block_id("rp"),
        "fields": {
            "TARGET": target,
            "DURATION": round(duration, 2),
            "WAIT": round(wait, 2),
        },
    }


def _make_hold(target: str, wait: float) -> dict[str, Any]:
    return {
        "type": "pokecon_hold",
        "id": _new_block_id("rh"),
        "fields": {"TARGET": target, "WAIT": round(wait, 2)},
    }


def _make_hold_end(target: str) -> dict[str, Any]:
    return {
        "type": "pokecon_hold_end",
        "id": _new_block_id("re"),
        "fields": {"TARGET": target},
    }


def _make_stick(stick: str, pad: str, duration: float, wait: float) -> dict[str, Any]:
    side = "RIGHT" if str(stick).upper().endswith("RIGHT") else "LEFT"
    return {
        "type": "pokecon_stick",
        "id": _new_block_id("rs"),
        "fields": {
            "STICK": side,
            "PAD": pad,
            "DURATION": round(duration, 2),
            "WAIT": round(wait, 2),
        },
    }


def _make_wait(sec: float) -> dict[str, Any]:
    return {
        "type": "pokecon_wait",
        "id": _new_block_id("rw"),
        "fields": {"SEC": round(sec, 2)},
    }


def _make_motion(
    stick: str, from_pt: str, to_pt: str, t_ms: int, end: str = "CONT"
) -> dict[str, Any]:
    side = "RIGHT" if str(stick).upper().endswith("RIGHT") else "LEFT"
    return {
        "type": "pokecon_motion",
        "id": _new_block_id("rm"),
        "fields": {
            "STICK": side,
            "FROM": from_pt,
            "TO": to_pt,
            "T_MS": max(1, int(t_ms)),
            "END": "RELEASE" if end == "RELEASE" else "CONT",
        },
    }


def _make_motion2(
    fl: str, tl: str, fr: str, tr: str, t_ms: int, end: str = "CONT"
) -> dict[str, Any]:
    return {
        "type": "pokecon_motion2",
        "id": _new_block_id("rm2"),
        "fields": {
            "FROM_L": fl,
            "TO_L": tl,
            "FROM_R": fr,
            "TO_R": tr,
            "T_MS": max(1, int(t_ms)),
            "END": "RELEASE" if end == "RELEASE" else "CONT",
        },
    }


def _make_gyro_play(rel_path: str) -> dict[str, Any]:
    return {
        "type": "pokecon_gyro_play",
        "id": _new_block_id("rg"),
        "fields": {"PATH": rel_path},
    }


def _extract_spans(
    events: Sequence[InputLog.InputEvent],
    stop_at: float | None,
) -> list[dict[str, Any]]:
    """PRESS/RELEASE イベントを `(kind, name, start, end, deg, max_mag)` 区間へまとめる。"""
    pending: dict[str, list[InputLog.InputEvent]] = {}
    spans: list[dict[str, Any]] = []
    ordered = sorted(events, key=lambda e: float(e.at))
    fallback_end = float(stop_at) if stop_at is not None else None
    for ev in ordered:
        if ev.action == "PRESS":
            pending.setdefault(ev.name, []).append(ev)
        elif ev.action == "RELEASE":
            q = pending.get(ev.name)
            if not q:
                continue
            pr = q.pop(0)
            spans.append(
                {
                    "kind": pr.kind,
                    "name": pr.name,
                    "start": float(pr.at),
                    "end": float(ev.at),
                    "deg": ev.deg if ev.deg is not None else pr.deg,
                    "mag": (
                        ev.max_mag
                        if ev.max_mag is not None
                        else (ev.mag if ev.mag is not None else pr.mag)
                    ),
                }
            )
    for q in pending.values():
        for pr in q:
            end_t = (
                max(float(pr.at) + STEP_MIN, fallback_end)
                if fallback_end is not None
                else float(pr.at) + LAST_WAIT
            )
            spans.append(
                {
                    "kind": pr.kind,
                    "name": pr.name,
                    "start": float(pr.at),
                    "end": end_t,
                    "deg": pr.deg,
                    "mag": pr.mag,
                }
            )
    spans.sort(key=lambda sp: (sp["start"], sp["end"], sp["name"]))
    return spans


def _stick_samples_to_intervals(
    samples: Sequence[tuple[float, int, int, int, int]],
) -> list[
    tuple[
        float,
        float,
        dict[str, Any],
        tuple[int, int, int, int, int, int, int, int] | None,
    ]
]:
    """(at, lx, ly, rx, ry) 列から (start, end, block, raw_endpoints) を作る。

    中立区間は `pokecon_wait` に分離し、待機後の急なスティック入力が低速ドリフトに
    化けないようにする。
    """
    if len(samples) < 2:
        return []
    out: list[
        tuple[
            float,
            float,
            dict[str, Any],
            tuple[int, int, int, int, int, int, int, int] | None,
        ]
    ] = []
    n = InputLog.NEUTRAL
    start_idx = 0
    for i in range(1, len(samples)):
        prev = samples[start_idx]
        cur = samples[i]
        is_last = i == len(samples) - 1
        prev_neutral = prev[1] == n and prev[2] == n and prev[3] == n and prev[4] == n
        cur_neutral = cur[1] == n and cur[2] == n and cur[3] == n and cur[4] == n
        if prev_neutral and cur_neutral:
            if is_last:
                wait_dt = float(cur[0]) - float(prev[0])
                if wait_dt >= STEP_MIN:
                    t_cur = float(prev[0])
                    for chunk in _split_wait(wait_dt):
                        out.append((t_cur, t_cur + chunk, _make_wait(chunk), None))
                        t_cur += chunk
                start_idx = i
            continue
        if prev_neutral and not cur_neutral:
            # 中立から動き始めたら、直前の中立サンプルまでを wait として切り出す
            edge_idx = i - 1
            if edge_idx > start_idx:
                edge = samples[edge_idx]
                wait_dt = float(edge[0]) - float(prev[0])
                if wait_dt >= STEP_MIN:
                    t_cur = float(prev[0])
                    for chunk in _split_wait(wait_dt):
                        out.append((t_cur, t_cur + chunk, _make_wait(chunk), None))
                        t_cur += chunk
                start_idx = edge_idx
                prev = samples[start_idx]
        dt = float(cur[0]) - float(prev[0])
        if dt < MOTION_MIN_GAP_S and not is_last:
            continue
        dl = math.hypot(cur[1] - prev[1], cur[2] - prev[2])
        dr = math.hypot(cur[3] - prev[3], cur[4] - prev[4])
        if dl < MOTION_EPS_U8 and dr < MOTION_EPS_U8 and not is_last:
            continue
        l_active = dl >= MOTION_EPS_U8 or prev[1] != n or prev[2] != n
        r_active = dr >= MOTION_EPS_U8 or prev[3] != n or prev[4] != n
        if not l_active and not r_active:
            start_idx = i
            continue
        t_ms = max(1, round(dt * 1000.0))
        l_end_neutral = cur[1] == n and cur[2] == n
        r_end_neutral = cur[3] == n and cur[4] == n
        raw_pair = (
            prev[1],
            prev[2],
            cur[1],
            cur[2],
            prev[3],
            prev[4],
            cur[3],
            cur[4],
        )
        if l_active and r_active:
            end = (
                "RELEASE" if ((l_end_neutral and r_end_neutral) or is_last) else "CONT"
            )
            blk = _make_motion2(
                _xy_to_polar_str(prev[1], prev[2]),
                _xy_to_polar_str(cur[1], cur[2]),
                _xy_to_polar_str(prev[3], prev[4]),
                _xy_to_polar_str(cur[3], cur[4]),
                t_ms,
                end=end,
            )
        elif l_active:
            end = "RELEASE" if (l_end_neutral or is_last) else "CONT"
            blk = _make_motion(
                "LEFT",
                _xy_to_polar_str(prev[1], prev[2]),
                _xy_to_polar_str(cur[1], cur[2]),
                t_ms,
                end=end,
            )
        else:
            end = "RELEASE" if (r_end_neutral or is_last) else "CONT"
            blk = _make_motion(
                "RIGHT",
                _xy_to_polar_str(prev[3], prev[4]),
                _xy_to_polar_str(cur[3], cur[4]),
                t_ms,
                end=end,
            )
        out.append((float(prev[0]), float(cur[0]), blk, raw_pair))
        start_idx = i
    return out


def _compress_stick_samples(
    samples: Sequence[tuple[float, int, int, int, int]],
) -> list[dict[str, Any]]:
    """(at, lx, ly, rx, ry) サンプル列から `pokecon_motion`/`pokecon_motion2`/`pokecon_wait` を作る。"""
    return [blk for _s, _e, blk, _r in _stick_samples_to_intervals(samples)]


def _split_motion_block(
    start_t: float,
    end_t: float,
    blk: dict[str, Any],
    cuts: Sequence[float],
    raw_pair: tuple[int, int, int, int, int, int, int, int] | None = None,
) -> list[tuple[float, float, dict[str, Any]]]:
    """ボタンイベント境界 `cuts` で motion ブロックの時間と座標を線形補間分割する。"""
    inner = [t for t in cuts if start_t + 0.001 < t < end_t - 0.001]
    if not inner:
        return [(start_t, end_t, blk)]
    total = max(1e-6, end_t - start_t)
    pts = [start_t, *inner, end_t]
    pieces: list[tuple[float, float, dict[str, Any]]] = []
    for i in range(len(pts) - 1):
        ps, pe = pts[i], pts[i + 1]
        is_last = i == len(pts) - 1
        cloned = {
            "type": blk["type"],
            "id": _new_block_id("rm2" if blk["type"] == "pokecon_motion2" else "rm"),
            "fields": dict(blk["fields"]),
        }
        cloned["fields"]["T_MS"] = max(1, round((pe - ps) * 1000.0))
        if raw_pair is not None:
            lx0, ly0, lx1, ly1, rx0, ry0, rx1, ry1 = raw_pair
            u0 = max(0.0, min(1.0, (ps - start_t) / total))
            u1 = max(0.0, min(1.0, (pe - start_t) / total))
            ilx0, ily0 = round(lx0 + (lx1 - lx0) * u0), round(ly0 + (ly1 - ly0) * u0)
            ilx1, ily1 = round(lx0 + (lx1 - lx0) * u1), round(ly0 + (ly1 - ly0) * u1)
            irx0, iry0 = round(rx0 + (rx1 - rx0) * u0), round(ry0 + (ry1 - ry0) * u0)
            irx1, iry1 = round(rx0 + (rx1 - rx0) * u1), round(ry0 + (ry1 - ry0) * u1)
            if blk["type"] == "pokecon_motion2":
                cloned["fields"]["FROM_L"] = _xy_to_polar_str(ilx0, ily0)
                cloned["fields"]["TO_L"] = _xy_to_polar_str(ilx1, ily1)
                cloned["fields"]["FROM_R"] = _xy_to_polar_str(irx0, iry0)
                cloned["fields"]["TO_R"] = _xy_to_polar_str(irx1, iry1)
            elif blk["fields"].get("STICK") == "RIGHT":
                cloned["fields"]["FROM"] = _xy_to_polar_str(irx0, iry0)
                cloned["fields"]["TO"] = _xy_to_polar_str(irx1, iry1)
            else:
                cloned["fields"]["FROM"] = _xy_to_polar_str(ilx0, ily0)
                cloned["fields"]["TO"] = _xy_to_polar_str(ilx1, ily1)
        if not is_last:
            cloned["fields"]["END"] = "CONT"
        pieces.append((ps, pe, cloned))
    return pieces


def _interleave_precision_timeline(
    spans: Sequence[dict[str, Any]],
    stick_samples: Sequence[tuple[float, int, int, int, int]],
    *,
    start_at: float | None,
    stop_at: float | None,
) -> list[dict[str, Any]]:
    """ボタン hold/hold_end とスティック motion を単一タイムライン上に時系列配置する。"""
    btn_events: list[tuple[float, int, str, dict[str, Any]]] = []
    cut_times: list[float] = []
    for sp in spans:
        # 同時刻は end -> hold -> motion の順にし、Hat 切替の解放先行を保証する
        btn_events.append((sp["start"], 1, "hold", {"target": sp["name"]}))
        btn_events.append((sp["end"], 0, "end", {"target": sp["name"]}))
        cut_times.append(sp["start"])
        cut_times.append(sp["end"])
    cut_times.sort()

    motion_items: list[tuple[float, int, str, dict[str, Any]]] = []
    for ms, me, blk, raw_pair in _stick_samples_to_intervals(stick_samples):
        if blk["type"] == "pokecon_wait":
            continue
        for ps, pe, piece in _split_motion_block(ms, me, blk, cut_times, raw_pair):
            motion_items.append((ps, 2, "motion", {"end": pe, "block": piece}))

    timeline = sorted([*btn_events, *motion_items], key=lambda a: (a[0], a[1]))
    if not timeline:
        if start_at is not None and stop_at is not None:
            gap = float(stop_at) - float(start_at)
            if gap >= CHORD_ROUND:
                return [_make_wait(c) for c in _split_wait(gap, min_step=CHORD_ROUND)]
        return []

    cur_t = float(start_at) if start_at is not None else float(timeline[0][0])
    blocks: list[dict[str, Any]] = []

    def _emit_gap(gap: float) -> None:
        if gap < CHORD_ROUND:
            return
        rem = _round_chord(gap)
        if blocks and blocks[-1]["type"] == "pokecon_hold":
            cur_wait = float(blocks[-1]["fields"].get("WAIT", 0.0) or 0.0)
            avail = max(0.0, STEP_MAX - cur_wait)
            take = min(rem, avail)
            if take >= CHORD_ROUND:
                blocks[-1]["fields"]["WAIT"] = round(cur_wait + take, 2)
                rem = round(rem - take, 2)
        for chunk in _split_wait(rem, min_step=CHORD_ROUND):
            blocks.append(_make_wait(chunk))

    for at, _prio, kind, data in timeline:
        _emit_gap(float(at) - cur_t)
        if kind == "hold":
            blocks.append(_make_hold(data["target"], 0.0))
            cur_t = max(cur_t, float(at))
        elif kind == "end":
            blocks.append(_make_hold_end(data["target"]))
            cur_t = max(cur_t, float(at))
        else:
            blocks.append(data["block"])
            cur_t = max(cur_t, float(data["end"]))

    if stop_at is not None:
        _emit_gap(float(stop_at) - cur_t)
    return blocks


def events_to_v2_blocks(
    events: Sequence[InputLog.InputEvent],
    *,
    precision_gyro: bool = False,
    stick_samples: Sequence[tuple[float, int, int, int, int]] = (),
    gyro_rel_path: str | None = None,
    start_at: float | None = None,
    stop_at: float | None = None,
) -> list[dict[str, Any]]:
    """記録イベント列を Blockly v2 ブロック dict 配列へ変換する純粋関数。"""
    spans = _extract_spans(events, stop_at)
    # 精密モード、またはスティックサンプルがありボタン/スティックが重なる場合は
    # ブロッキング stick を避け、motion タイムラインへ織り込む
    has_stick_span = any(sp["kind"] == "stick" for sp in spans)
    use_motion = bool(len(stick_samples) >= 2 and (precision_gyro or has_stick_span))
    filtered = [sp for sp in spans if not (use_motion and sp["kind"] == "stick")]

    blocks: list[dict[str, Any]] = []
    if precision_gyro and gyro_rel_path:
        blocks.append(_make_gyro_play(gyro_rel_path))

    if use_motion:
        blocks.extend(
            _interleave_precision_timeline(
                filtered,
                stick_samples,
                start_at=start_at,
                stop_at=stop_at,
            )
        )
        return blocks

    # 重なり合う連結成分ごとに単独 or chord へ展開
    groups: list[list[dict[str, Any]]] = []
    for sp in filtered:
        if not groups or sp["start"] >= max(g["end"] for g in groups[-1]):
            groups.append([sp])
        else:
            groups[-1].append(sp)

    if start_at is not None and groups:
        lead_gap = float(groups[0][0]["start"]) - float(start_at)
        if lead_gap >= STEP_MIN:
            for chunk in _split_wait(lead_gap):
                blocks.append(_make_wait(chunk))

    for gi, grp in enumerate(groups):
        next_start = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else stop_at
        grp_end = max(s["end"] for s in grp)
        gap_after = (
            float(next_start) - float(grp_end) if next_start is not None else LAST_WAIT
        )

        if len(grp) == 1:
            sp = grp[0]
            dur = _round_step(max(STEP_MIN, sp["end"] - sp["start"]))
            wait = _round_step(gap_after) if gap_after >= STEP_MIN else LAST_WAIT
            if sp["kind"] == "stick":
                pad = _angle_deg_to_pad(sp["deg"], sp["mag"])
                blocks.append(_make_stick(sp["name"], pad, dur, wait))
            else:
                blocks.append(_make_press(sp["name"], dur, wait))
            if gap_after > STEP_MAX:
                for extra in _split_wait(gap_after - STEP_MAX):
                    blocks.append(_make_wait(extra))
        else:
            # 同時押しは hold / hold_end 連鎖で再現（stick はそのまま pokecon_stick）
            actions: list[tuple[float, int, str, dict[str, Any]]] = []
            for sp in grp:
                if sp["kind"] == "stick":
                    dur = _round_step(max(STEP_MIN, sp["end"] - sp["start"]))
                    pad = _angle_deg_to_pad(sp["deg"], sp["mag"])
                    actions.append(
                        (
                            sp["start"],
                            2,
                            "stick",
                            {
                                "side": sp["name"],
                                "pad": pad,
                                "dur": dur,
                                "end": float(sp["end"]),
                            },
                        )
                    )
                else:
                    # 同時刻は end -> hold -> stick の順にし、Hat 切替時の解放先行を保証
                    actions.append((sp["start"], 1, "hold", {"target": sp["name"]}))
                    actions.append((sp["end"], 0, "end", {"target": sp["name"]}))
            actions.sort(key=lambda a: (a[0], a[1]))
            for ai, (at, _prio, kind, data) in enumerate(actions):
                if ai + 1 < len(actions):
                    dt = _round_chord(actions[ai + 1][0] - at)
                else:
                    dt = _round_step(gap_after) if gap_after >= STEP_MIN else 0.0
                if kind == "hold":
                    if dt > STEP_MAX:
                        blocks.append(_make_hold(data["target"], STEP_MAX))
                        for chunk in _split_wait(dt - STEP_MAX):
                            blocks.append(_make_wait(chunk))
                    else:
                        blocks.append(_make_hold(data["target"], dt))
                elif kind == "end":
                    blocks.append(_make_hold_end(data["target"]))
                    if dt >= STEP_MIN:
                        for chunk in _split_wait(dt):
                            blocks.append(_make_wait(chunk))
                else:
                    # pokecon_stick は dur + wait ブロックするため、待機時間は stick 終了時刻基準で計算
                    if ai + 1 < len(actions):
                        stick_gap = max(
                            0.0, float(actions[ai + 1][0]) - float(data["end"])
                        )
                    else:
                        stick_gap = max(0.0, float(gap_after))
                    stick_wait = (
                        _round_step(stick_gap) if stick_gap >= STEP_MIN else 0.0
                    )
                    blocks.append(
                        _make_stick(
                            data["side"],
                            data["pad"],
                            data["dur"],
                            min(stick_wait, STEP_MAX),
                        )
                    )
                    if stick_wait > STEP_MAX:
                        for chunk in _split_wait(stick_wait - STEP_MAX):
                            blocks.append(_make_wait(chunk))

    return blocks


def _make_input_play(rel_path: str, speed: float = 1.0) -> dict[str, Any]:
    return {
        "type": "pokecon_input_play",
        "id": _new_block_id("rip"),
        "fields": {"PATH": rel_path, "SPEED": float(speed)},
    }


def _scope_commands_dir(app_dir: Path, scope: ScopeSpec) -> Path:
    if scope.kind == "pack":
        safe = sanitize_pack_name(scope.pack)
        return app_dir / PACKS_DIRNAME / safe / "commands"
    return app_dir / "Commands" / "PythonCommands"


def _save_pinput_for_scope(
    app_dir: Path,
    scope: ScopeSpec,
    track: input_track.InputTrack,
    *,
    stem_override: str | None = None,
) -> str:
    """`.pinput` を保存し `app_dir` 相対 POSIX パスを返す。"""
    target_dir = _scope_commands_dir(app_dir, scope)
    target_dir.mkdir(parents=True, exist_ok=True)
    if stem_override:
        filename = (
            stem_override
            if stem_override.endswith(input_track.INPUT_TRACK_EXT)
            else f"{stem_override}{input_track.INPUT_TRACK_EXT}"
        )
    else:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S_%f")[:19]
        filename = f"blockly_{stamp}{input_track.INPUT_TRACK_EXT}"
    out_path = target_dir / filename
    input_track.save_input_track(out_path, track)
    return out_path.relative_to(app_dir).as_posix()


def resolve_input_track_path(app_dir: str | Path, rel_path: str) -> Path:
    """相対パスを `app_dir` 配下の `.pinput` に閉じ込めて解決する。"""
    raw = str(rel_path or "").strip()
    if not raw:
        raise ValueError("入力記録のパスが空です。")
    base = Path(app_dir).resolve()
    cand = Path(raw)
    if cand.is_absolute():
        target = cand.resolve()
    else:
        target = (base / raw).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ValueError("アプリ外のファイルにはアクセスできません。") from exc
    if target.suffix.lower() != input_track.INPUT_TRACK_EXT:
        raise ValueError(".pinput ファイルのみ操作できます。")
    return target


def inspect_input_track(app_dir: str | Path, rel_path: str) -> dict[str, Any]:
    """`.pinput` のメタ情報（長さ・フレーム数・イベント要約・プレビュー列・ジャイロ連動）を返す。"""
    base = Path(app_dir).resolve()
    target = resolve_input_track_path(base, rel_path)
    if not target.is_file():
        raise ValueError(f"入力記録が見つかりません: {rel_path}")
    track = input_track.load_input_track(target)
    auto_s, auto_e = input_track.compute_auto_trim_range(track)
    return {
        "path": target.relative_to(base).as_posix(),
        "durationMs": int(track.duration_ms),
        "frameCount": len(track.frames),
        "gyroPath": track.gyro_path,
        "events": [ev.to_dict() for ev in input_track.summarize_input_track(track)],
        "autoTrimStartMs": int(auto_s),
        "autoTrimEndMs": int(auto_e),
        "previewFrames": input_track.build_preview_frames(track),
    }


def trim_input_track_file(
    app_dir: str | Path,
    rel_path: str,
    *,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> dict[str, Any]:
    """`.pinput` ファイルを指定範囲でトリムして原子的上書きする。"""
    base = Path(app_dir).resolve()
    target = resolve_input_track_path(base, rel_path)
    if not target.is_file():
        raise ValueError(f"入力記録が見つかりません: {rel_path}")
    track = input_track.load_input_track(target)
    trimmed = input_track.trim_input_track(track, start_ms=start_ms, end_ms=end_ms)
    input_track.save_input_track(target, trimmed)
    return {
        "path": target.relative_to(base).as_posix(),
        "durationMs": int(trimmed.duration_ms),
        "frameCount": len(trimmed.frames),
    }


def split_input_track_file(
    app_dir: str | Path,
    rel_path: str,
    split_ms: int,
) -> dict[str, Any]:
    """`.pinput` ファイルを指定時刻で `_part1` / `_part2` に分割保存する。"""
    base = Path(app_dir).resolve()
    target = resolve_input_track_path(base, rel_path)
    if not target.is_file():
        raise ValueError(f"入力記録が見つかりません: {rel_path}")
    track = input_track.load_input_track(target)
    p1, p2 = input_track.split_input_track(track, int(split_ms))
    stem = target.stem
    out1 = target.with_name(f"{stem}_part1{input_track.INPUT_TRACK_EXT}")
    out2 = target.with_name(f"{stem}_part2{input_track.INPUT_TRACK_EXT}")
    input_track.save_input_track(out1, p1)
    input_track.save_input_track(out2, p2)
    return {
        "part1Path": out1.relative_to(base).as_posix(),
        "part2Path": out2.relative_to(base).as_posix(),
        "part1DurationMs": int(p1.duration_ms),
        "part2DurationMs": int(p2.duration_ms),
        "blocks": [
            _make_input_play(out1.relative_to(base).as_posix()),
            _make_input_play(out2.relative_to(base).as_posix()),
        ],
    }


def expand_input_track_to_blocks(app_dir: str | Path, rel_path: str) -> dict[str, Any]:
    """`.pinput` から編集可能な Blockly v2 ブロック列を展開して返す。"""
    base = Path(app_dir).resolve()
    target = resolve_input_track_path(base, rel_path)
    if not target.is_file():
        raise ValueError(f"入力記録が見つかりません: {rel_path}")
    track = input_track.load_input_track(target)
    logger_conv = _CollectingInputLogger()
    stick_samples: list[tuple[float, int, int, int, int]] = []
    from pokecon.domain.serial import encoding as wire_encoding

    for fr in track.frames:
        t_s = float(fr.t_ms) / 1000.0
        btn = input_track.button_names_to_mask(fr.buttons)
        hat = input_track.hat_name_to_code(fr.hat)
        row = wire_encoding.format_legacy_row(
            btn, hat, int(fr.lx), int(fr.ly), int(fr.rx), int(fr.ry), True, True
        )
        with logger_conv._lock:
            evs = logger_conv._diff(row)
            for ev in evs:
                ev.at = t_s
        logger_conv._output(evs)
        stick_samples.append((t_s, int(fr.lx), int(fr.ly), int(fr.rx), int(fr.ry)))

    events = logger_conv.snapshot()
    blocks = events_to_v2_blocks(
        events,
        precision_gyro=bool(track.gyro_path),
        stick_samples=stick_samples,
        gyro_rel_path=track.gyro_path or None,
        start_at=0.0,
        stop_at=float(track.duration_ms) / 1000.0,
    )
    return {
        "path": target.relative_to(base).as_posix(),
        "blockCount": len(blocks),
        "blocks": blocks,
        "chain": _chain_blocks(blocks),
    }


def _save_pgyro_for_scope(
    app_dir: Path,
    scope: ScopeSpec,
    t0: float,
    gyro_events: Sequence[tuple[float, tuple[int, int, int, int, int, int]]],
    end_t: float,
) -> str | None:
    """ジャイロサンプルが 1 件以上あれば `.pgyro` を保存し相対パスを返す。"""
    if not gyro_events:
        return None
    offset_us, grid = resample_to_grid(
        gyro_events, origin_s=t0, period_us=PGYRO_PERIOD_US, end_s=end_t
    )
    if not grid:
        return None
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S_%f")[:-3]
    filename = f"blockly_{stamp}.pgyro"
    if scope.kind == "pack" and scope.pack:
        safe_pack = sanitize_pack_name(scope.pack, allow_empty_as_draft=False)
        target_dir = app_dir / PACKS_DIRNAME / safe_pack / "commands"
        rel_path = filename
    else:
        target_dir = app_dir / "Commands" / "PythonCommands"
        rel_path = filename
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    with MotionRecorder(str(target), start_offset_us=offset_us) as rec:
        for sample in grid:
            rec.write(sample)
    return rel_path


def _normalize_scope(scope: ScopeSpec | str | None) -> ScopeSpec:
    if isinstance(scope, ScopeSpec):
        if scope.kind == "pack" and scope.pack.strip():
            return ScopeSpec(
                kind="pack",
                pack=sanitize_pack_name(scope.pack, allow_empty_as_draft=False),
            )
        return ScopeSpec(kind="standalone", pack="")
    raw = str(scope or "standalone").strip()
    if not raw or raw == "standalone":
        return ScopeSpec(kind="standalone", pack="")
    pname = raw.split(":", 1)[1].strip() if raw.startswith("pack:") else raw
    return ScopeSpec(
        kind="pack", pack=sanitize_pack_name(pname, allow_empty_as_draft=False)
    )


class _CollectingInputLogger(InputLog.InputLogger):
    """PRESS/RELEASE のみを保持する記録用ロガー。"""

    def __init__(self) -> None:
        super().__init__(emit=lambda _line: None)
        self._ev_lock = threading.Lock()
        self._events: list[InputLog.InputEvent] = []

    def _output(self, events: list[Any]) -> None:
        kept = [ev for ev in events if ev.action in ("PRESS", "RELEASE")]
        if not kept:
            return
        with self._ev_lock:
            self._events.extend(kept)

    def clear(self) -> None:
        with self._lock:
            self._reset_state()
        with self._ev_lock:
            self._events.clear()

    def snapshot(self) -> list[InputLog.InputEvent]:
        with self._ev_lock:
            return list(self._events)

    def count(self) -> int:
        with self._ev_lock:
            return len(self._events)


class RecordManager:
    """Blockly v2 の操作記録セッション管理クラス。"""

    def __init__(self, *, live_hub: LiveHub | None = None) -> None:
        self._live_hub = live_hub
        self._lock = threading.RLock()
        self._logger = _CollectingInputLogger()
        self._transport: Any = None
        self._imu_transport: Any = None
        self._precision_gyro = False
        self._record_mode = "blocks"
        self._auto_trim = True
        self._started_perf = 0.0
        self._started_wall = 0.0
        self._contaminated = False
        self._arb_base: tuple[int, int] | None = None
        self._stick_samples: list[tuple[float, int, int, int, int]] = []
        self._raw_samples: list[tuple[float, int, int, int, int, int, int]] = []
        self._last_sticks: dict[str, tuple[int, int]] = {
            "Stick.LEFT": (InputLog.NEUTRAL, InputLog.NEUTRAL),
            "Stick.RIGHT": (InputLog.NEUTRAL, InputLog.NEUTRAL),
        }
        self._gyro_events: list[tuple[float, tuple[int, int, int, int, int, int]]] = []
        self._sub_seq = 0

    @property
    def recording(self) -> bool:
        with self._lock:
            return self._transport is not None

    def _publish_state(self) -> None:
        if self._live_hub is not None:
            self._live_hub.publish("record_state", self.status())

    def _on_wire(self, row: str) -> None:
        with self._lock:
            if self._transport is None:
                return
            now = time.perf_counter()
            self._logger.feed(row)
            parsed = InputLog.parse_input_row(row, self._last_sticks)
            if parsed is None:
                return
            btn, hat, lx, ly, rx, ry = parsed
            self._last_sticks["Stick.LEFT"] = (lx, ly)
            self._last_sticks["Stick.RIGHT"] = (rx, ry)
            self._raw_samples.append((now, int(btn), int(hat), lx, ly, rx, ry))
            if self._precision_gyro or self._record_mode == "blocks":
                self._stick_samples.append((now, lx, ly, rx, ry))

    def _on_imu(self, sample: tuple[int, int, int, int, int, int]) -> None:
        try:
            vals = tuple(int(v) for v in sample)
            if len(vals) != 6:
                return
        except (TypeError, ValueError):
            return
        with self._lock:
            if not self._precision_gyro or self._transport is None:
                return
            self._gyro_events.append(
                (
                    time.perf_counter(),
                    (vals[0], vals[1], vals[2], vals[3], vals[4], vals[5]),
                )
            )

    def start(
        self,
        transport: Any,
        *,
        precision_gyro: bool = False,
        mode: str = "blocks",
        auto_trim: bool = True,
    ) -> dict[str, Any]:
        """送信線へ記録リスナーを接続して記録を開始する。"""
        rec_mode = "replay" if str(mode).strip().lower() == "replay" else "blocks"
        with self._lock:
            if self._transport is not None:
                raise ValueError("すでに操作を記録中です。")
            if transport is None:
                raise ValueError("本体と未接続のため操作を記録できません。")
            add_listener = getattr(transport, "add_listener", None)
            if not callable(add_listener):
                raise ValueError("この接続方式では操作記録に対応していません。")
            self._logger.clear()
            self._stick_samples.clear()
            self._raw_samples.clear()
            self._gyro_events.clear()
            self._last_sticks = {
                "Stick.LEFT": (InputLog.NEUTRAL, InputLog.NEUTRAL),
                "Stick.RIGHT": (InputLog.NEUTRAL, InputLog.NEUTRAL),
            }
            self._precision_gyro = bool(precision_gyro)
            self._record_mode = rec_mode
            self._auto_trim = bool(auto_trim)
            self._contaminated = False
            self._arb_base = None
            if not add_listener(self._on_wire):
                raise ValueError("送信線への記録リスナー登録に失敗しました。")
            self._transport = transport
            self._started_perf = time.perf_counter()
            self._started_wall = time.time()
            self._imu_transport = None
            if self._precision_gyro:
                add_imu = getattr(transport, "add_imu_listener", None)
                if callable(add_imu):
                    try:
                        if add_imu(self._on_imu):
                            self._imu_transport = transport
                    except Exception as exc:
                        logger.debug(f"IMU リスナー登録をスキップ: {exc}")
        st = self.status()
        self._publish_state()
        return st

    def follow(self, transport: Any) -> None:
        """記録中に送信線が差し替わった場合、リスナーを移し替える。"""
        with self._lock:
            if self._transport is None or transport is None:
                return
            if transport is self._transport:
                return
            self._detach_listeners_locked()
            add_listener = getattr(transport, "add_listener", None)
            if callable(add_listener) and add_listener(self._on_wire):
                self._transport = transport
                if self._precision_gyro:
                    add_imu = getattr(transport, "add_imu_listener", None)
                    if callable(add_imu):
                        try:
                            if add_imu(self._on_imu):
                                self._imu_transport = transport
                        except Exception:
                            self._imu_transport = None

    def observe_owners(
        self,
        owners: dict[str, Any] | None,
        arbitration: dict[str, Any] | None = None,
    ) -> bool:
        """記録中に手動操作以外（自動／AI 等）が混入していないか監視する。"""
        newly_contaminated = False
        with self._lock:
            if self._contaminated or self._transport is None:
                return self._contaminated
            if isinstance(owners, dict):
                for channel_val in owners.values():
                    if isinstance(channel_val, dict):
                        for owner, val in channel_val.items():
                            norm = str(owner).strip().lower()
                            if norm and norm not in HUMAN_SOURCES and val:
                                self._contaminated = True
                                newly_contaminated = True
                                break
                        if newly_contaminated:
                            break
                    elif isinstance(channel_val, str):
                        norm = channel_val.strip().lower()
                        if norm and norm not in HUMAN_SOURCES:
                            self._contaminated = True
                            newly_contaminated = True
                            break
                    elif isinstance(channel_val, (list, tuple, set)):
                        for owner in channel_val:
                            norm = str(owner).strip().lower()
                            if norm and norm not in HUMAN_SOURCES:
                                self._contaminated = True
                                newly_contaminated = True
                                break
                        if newly_contaminated:
                            break
            if not newly_contaminated and isinstance(arbitration, dict):
                try:
                    cur = (
                        int(arbitration.get("rejected_human", 0)),
                        int(arbitration.get("rejected_auto", 0)),
                    )
                    if self._arb_base is None:
                        self._arb_base = cur
                    elif cur[0] > self._arb_base[0] or cur[1] > self._arb_base[1]:
                        self._contaminated = True
                        newly_contaminated = True
                except (TypeError, ValueError):
                    pass
            contaminated = self._contaminated
        if newly_contaminated:
            self._publish_state()
        return contaminated

    def _detach_listeners_locked(self) -> None:
        tr, self._transport = self._transport, None
        itr, self._imu_transport = self._imu_transport, None
        if tr is not None:
            rem = getattr(tr, "remove_listener", None)
            if callable(rem):
                try:
                    rem(self._on_wire)
                except Exception:
                    pass
        if itr is not None:
            rem_imu = getattr(itr, "remove_imu_listener", None)
            if callable(rem_imu):
                try:
                    rem_imu(self._on_imu)
                except Exception:
                    pass

    def status(self) -> dict[str, Any]:
        with self._lock:
            rec = self._transport is not None
            elapsed = (
                round(max(0.0, time.perf_counter() - self._started_perf), 2)
                if rec
                else 0.0
            )
            return {
                "recording": rec,
                "elapsedSeconds": elapsed,
                "eventCount": self._logger.count(),
                "gyroSampleCount": len(self._gyro_events),
                "precisionGyro": self._precision_gyro,
                "contaminated": self._contaminated,
            }

    def abort(self) -> None:
        """変換せず安全に記録を破棄・リスナー解除する（サーバ終了時など）。"""
        with self._lock:
            self._detach_listeners_locked()
            self._logger.clear()
            self._stick_samples.clear()
            self._raw_samples.clear()
            self._gyro_events.clear()
        self._publish_state()

    def stop(
        self,
        app_dir: str | Path,
        *,
        scope: ScopeSpec | str | None = None,
        insert_mode: str = "inline",
    ) -> dict[str, Any]:
        """記録を停止して v2 Blockly JSON ブロックを返す。"""
        norm_scope = _normalize_scope(scope)
        mode = "subroutine" if str(insert_mode).strip() == "subroutine" else "inline"
        stop_at = time.perf_counter()
        with self._lock:
            if self._transport is None:
                raise ValueError("現在操作を記録していません。")
            precision = self._precision_gyro
            record_mode = self._record_mode
            auto_trim = self._auto_trim
            t0 = self._started_perf
            contaminated = self._contaminated
            try:
                self._detach_listeners_locked()
            finally:
                events = self._logger.snapshot()
                stick_samples = list(self._stick_samples)
                raw_samples = list(self._raw_samples)
                gyro_events = list(self._gyro_events)
                self._logger.clear()
                self._stick_samples.clear()
                self._raw_samples.clear()
                self._gyro_events.clear()

        gyro_rel_path: str | None = None
        if precision and gyro_events:
            gyro_rel_path = _save_pgyro_for_scope(
                Path(app_dir), norm_scope, t0, gyro_events, stop_at
            )

        input_track_path: str | None = None
        if record_mode == "replay":
            track = input_track.build_track_from_samples(
                raw_samples,
                start_at=t0,
                stop_at=stop_at,
                auto_trim=auto_trim,
                gyro_path=gyro_rel_path or "",
            )
            input_track_path = _save_pinput_for_scope(Path(app_dir), norm_scope, track)
            blocks = [_make_input_play(input_track_path)]
        else:
            blocks = events_to_v2_blocks(
                events,
                precision_gyro=precision,
                stick_samples=stick_samples,
                gyro_rel_path=gyro_rel_path,
                start_at=t0,
                stop_at=stop_at,
            )
        chain = _chain_blocks(blocks)
        sub_def: dict[str, Any] | None = None
        sub_call: dict[str, Any] | None = None
        sub_name = ""
        if mode == "subroutine" and chain is not None:
            with self._lock:
                self._sub_seq += 1
                sub_name = f"recorded_action_{self._sub_seq}"
            sub_def = {
                "type": "pokecon_sub_def",
                "id": _new_block_id("rsub"),
                "fields": {"NAME": sub_name, "ARGS": ""},
                "inputs": {"DO": {"block": chain}},
            }
            sub_call = {
                "type": "pokecon_sub_call",
                "id": _new_block_id("rcall"),
                "fields": {"NAME": sub_name},
            }

        self._publish_state()
        return {
            "status": "ok",
            "recordMode": record_mode,
            "insertMode": mode,
            "precisionGyro": precision,
            "contaminated": contaminated,
            "blockCount": len(blocks),
            "blocks": blocks,
            "chain": chain,
            "subDef": sub_def,
            "subCall": sub_call,
            "subName": sub_name,
            "gyroPath": gyro_rel_path,
            "inputTrackPath": input_track_path,
            "warnings": (
                ["記録中に他の操作が混ざった可能性があります。"] if contaminated else []
            ),
        }
