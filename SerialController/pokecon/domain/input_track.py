#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""input_track.py - 忠実リプレイ用の生入力トラック（.pinput / JSONL）の純粋定義・入出力・編集。

GUI・Tk 非依存（pokecon/domain/）。送信線に流れたボタン・Hat・左右スティックの
状態変化を無劣化で JSONL 形式で保存・読込し、トリム・途中分割・ワイヤ行変換を提供する。

書式（UTF-8 JSONL）:
  1 行目（ヘッダ）:
    {"format": 1, "kind": "input_track", "duration_ms": 1200, "gyro_path": ""}
  2 行目以降（状態変化フレーム）:
    {"t_ms": 0, "buttons": ["A"], "hat": "CENTER", "lx": 128, "ly": 128, "rx": 128, "ry": 128}
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pokecon.domain.input_log import models as il_models
from pokecon.domain.serial import encoding

INPUT_TRACK_FORMAT = 1
INPUT_TRACK_KIND = "input_track"
INPUT_TRACK_EXT = ".pinput"

_SHORT_BUTTON_NAMES: tuple[str, ...] = tuple(
    n.split(".", 1)[1] if "." in n else n for n in il_models.BUTTON_NAMES
)
_BUTTON_NAME_TO_BIT: dict[str, int] = {
    name: i for i, name in enumerate(_SHORT_BUTTON_NAMES)
}
_SHORT_HAT_NAMES: tuple[str, ...] = tuple(
    n.split(".", 1)[1] if "." in n else n for n in il_models.HAT_NAMES
)
_HAT_NAME_TO_CODE: dict[str, int] = {name: i for i, name in enumerate(_SHORT_HAT_NAMES)}


def _clamp_u8(val: Any, default: int = il_models.NEUTRAL) -> int:
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return default
    return max(0, min(255, iv))


def mask_to_button_names(mask: int) -> list[str]:
    """ボタン bitmask を短縮名リスト（例: ["A", "R"]）へ変換する。"""
    m = int(mask)
    return [name for i, name in enumerate(_SHORT_BUTTON_NAMES) if m & (1 << i)]


def button_names_to_mask(names: Sequence[str]) -> int:
    """短縮名（または `Button.X`）リストをボタン bitmask へ変換する。"""
    mask = 0
    for raw in names:
        key = str(raw).strip().upper()
        if key.startswith("BUTTON."):
            key = key[7:]
        bit = _BUTTON_NAME_TO_BIT.get(key)
        if bit is not None:
            mask |= 1 << bit
    return mask


def hat_code_to_name(code: int) -> str:
    """Hat 整数コード（0..8）を短縮名へ変換する。範囲外は CENTER。"""
    idx = int(code)
    if 0 <= idx < len(_SHORT_HAT_NAMES):
        return _SHORT_HAT_NAMES[idx]
    return "CENTER"


def hat_name_to_code(name: str) -> int:
    """Hat 短縮名（または `Hat.X`）を整数コードへ変換する。未知は HAT_CENTER。"""
    key = str(name or "").strip().upper()
    if key.startswith("HAT."):
        key = key[4:]
    if key == "NEUTRAL":
        return il_models.HAT_CENTER
    return _HAT_NAME_TO_CODE.get(key, il_models.HAT_CENTER)


@dataclass(frozen=True, slots=True)
class InputFrame:
    """入力トラックの 1 状態変化フレーム。"""

    t_ms: int
    buttons: tuple[str, ...] = ()
    hat: str = "CENTER"
    lx: int = il_models.NEUTRAL
    ly: int = il_models.NEUTRAL
    rx: int = il_models.NEUTRAL
    ry: int = il_models.NEUTRAL

    def state_key(self) -> tuple[int, int, int, int, int, int]:
        return (
            button_names_to_mask(self.buttons),
            hat_name_to_code(self.hat),
            int(self.lx),
            int(self.ly),
            int(self.rx),
            int(self.ry),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "t_ms": int(self.t_ms),
            "buttons": list(self.buttons),
            "hat": str(self.hat),
            "lx": int(self.lx),
            "ly": int(self.ly),
            "rx": int(self.rx),
            "ry": int(self.ry),
        }

    def with_time(self, t_ms: int) -> InputFrame:
        return InputFrame(
            t_ms=int(t_ms),
            buttons=self.buttons,
            hat=self.hat,
            lx=self.lx,
            ly=self.ly,
            rx=self.rx,
            ry=self.ry,
        )


@dataclass(frozen=True, slots=True)
class InputTrack:
    """生入力トラック（`.pinput` のメモリ表現）。"""

    duration_ms: int
    frames: tuple[InputFrame, ...] = ()
    gyro_path: str = ""

    def to_header(self) -> dict[str, Any]:
        return {
            "format": INPUT_TRACK_FORMAT,
            "kind": INPUT_TRACK_KIND,
            "duration_ms": max(0, int(self.duration_ms)),
            "gyro_path": str(self.gyro_path or ""),
        }


def make_neutral_frame(t_ms: int = 0) -> InputFrame:
    """中立フレームを返す。"""
    return InputFrame(
        t_ms=max(0, int(t_ms)),
        buttons=(),
        hat="CENTER",
        lx=il_models.NEUTRAL,
        ly=il_models.NEUTRAL,
        rx=il_models.NEUTRAL,
        ry=il_models.NEUTRAL,
    )


def frame_is_neutral(frame: InputFrame) -> bool:
    """全ボタン解放・Hat 中立・両スティック中立なら True。"""
    return (
        not frame.buttons
        and hat_name_to_code(frame.hat) == il_models.HAT_CENTER
        and int(frame.lx) == il_models.NEUTRAL
        and int(frame.ly) == il_models.NEUTRAL
        and int(frame.rx) == il_models.NEUTRAL
        and int(frame.ry) == il_models.NEUTRAL
    )


def _dedupe_frames(frames: Sequence[InputFrame]) -> list[InputFrame]:
    """時刻順に整列し、状態が変化していない連続フレームを間引く。"""
    ordered = sorted(frames, key=lambda f: int(f.t_ms))
    if not ordered:
        return []
    out: list[InputFrame] = []
    last_state: tuple[int, int, int, int, int, int] | None = None
    for fr in ordered:
        st = fr.state_key()
        if out and st == last_state:
            continue
        out.append(fr)
        last_state = st
    return out


def build_track_from_samples(
    samples: Sequence[tuple[float, int, int, int, int, int, int]],
    *,
    start_at: float | None = None,
    stop_at: float | None = None,
    auto_trim: bool = True,
    gyro_path: str = "",
) -> InputTrack:
    """`(perf_at, btn, hat, lx, ly, rx, ry)` 生サンプル列から `InputTrack` を組む。"""
    if not samples:
        dur = (
            max(0, round((float(stop_at) - float(start_at)) * 1000.0))
            if start_at is not None and stop_at is not None
            else 0
        )
        return InputTrack(
            duration_ms=dur,
            frames=(make_neutral_frame(dur),) if dur > 0 else (),
            gyro_path=gyro_path,
        )

    origin = float(start_at) if start_at is not None else float(samples[0][0])
    raw_frames: list[InputFrame] = []
    for at, btn, hat, lx, ly, rx, ry in samples:
        t_ms = max(0, round((float(at) - origin) * 1000.0))
        raw_frames.append(
            InputFrame(
                t_ms=t_ms,
                buttons=tuple(mask_to_button_names(btn)),
                hat=hat_code_to_name(hat),
                lx=_clamp_u8(lx),
                ly=_clamp_u8(ly),
                rx=_clamp_u8(rx),
                ry=_clamp_u8(ry),
            )
        )
    deduped = _dedupe_frames(raw_frames)
    end_ms = (
        max(
            deduped[-1].t_ms,
            round((float(stop_at) - origin) * 1000.0),
        )
        if stop_at is not None
        else deduped[-1].t_ms
    )
    if not frame_is_neutral(deduped[-1]):
        deduped.append(make_neutral_frame(end_ms))
    track = InputTrack(
        duration_ms=max(0, int(end_ms)),
        frames=tuple(deduped),
        gyro_path=gyro_path,
    )
    if auto_trim:
        return trim_input_track(track, auto=True)
    return track


def trim_input_track(
    track: InputTrack,
    *,
    start_ms: int | None = None,
    end_ms: int | None = None,
    auto: bool = False,
) -> InputTrack:
    """トラックをトリムする。途中開始時は直前の押下状態を引き継ぎ、末尾中立を保証する。"""
    if not track.frames:
        return InputTrack(duration_ms=0, frames=(), gyro_path=track.gyro_path)

    if auto and start_ms is None and end_ms is None:
        first_active = next(
            (i for i, f in enumerate(track.frames) if not frame_is_neutral(f)), None
        )
        if first_active is None:
            return InputTrack(duration_ms=0, frames=(), gyro_path=track.gyro_path)
        t0 = track.frames[first_active].t_ms
        # 最後の非中立フレームの直後（解放フレーム）まで残す
        last_active = max(
            i for i, f in enumerate(track.frames) if not frame_is_neutral(f)
        )
        end_idx = min(len(track.frames) - 1, last_active + 1)
        t1 = track.frames[end_idx].t_ms
        sliced = [
            f.with_time(max(0, f.t_ms - t0))
            for f in track.frames[first_active : end_idx + 1]
        ]
        dur = max(0, t1 - t0)
        if not frame_is_neutral(sliced[-1]):
            sliced.append(make_neutral_frame(dur))
        return InputTrack(
            duration_ms=max(dur, sliced[-1].t_ms),
            frames=tuple(sliced),
            gyro_path=track.gyro_path,
        )

    s_ms = max(0, int(start_ms or 0))
    e_ms = (
        max(s_ms, int(end_ms))
        if end_ms is not None
        else max(s_ms, int(track.duration_ms))
    )

    carry: InputFrame | None = None
    body: list[InputFrame] = []
    for fr in track.frames:
        if fr.t_ms < s_ms:
            carry = fr
        elif fr.t_ms == s_ms:
            carry = fr
        elif fr.t_ms < e_ms:
            body.append(fr.with_time(fr.t_ms - s_ms))
        else:
            break

    out: list[InputFrame] = []
    if carry is not None:
        if not frame_is_neutral(carry) or body:
            out.append(carry.with_time(0))
    out.extend(body)
    dur = max(0, e_ms - s_ms)
    if not out:
        return InputTrack(duration_ms=0, frames=(), gyro_path=track.gyro_path)
    out = _dedupe_frames(out)
    if not frame_is_neutral(out[-1]):
        out.append(make_neutral_frame(dur))
    elif out[-1].t_ms < dur:
        # 終端中立時刻をトリム範囲に合わせて整える
        out[-1] = make_neutral_frame(dur)
    return InputTrack(
        duration_ms=max(dur, out[-1].t_ms),
        frames=tuple(out),
        gyro_path=track.gyro_path,
    )


def split_input_track(
    track: InputTrack, split_ms: int
) -> tuple[InputTrack, InputTrack]:
    """指定時刻（ms）でトラックを前半・後半の 2 本に分割する。"""
    cut = max(0, min(int(track.duration_ms), int(split_ms)))
    part1 = trim_input_track(track, start_ms=0, end_ms=cut)
    part2 = trim_input_track(track, start_ms=cut, end_ms=int(track.duration_ms))
    return part1, part2


def track_to_wire_rows(track: InputTrack) -> list[tuple[int, str]]:
    """各フレームを `(t_ms, legacy_wire_row)` リストへ変換する。"""
    rows: list[tuple[int, str]] = []
    for fr in track.frames:
        btn = button_names_to_mask(fr.buttons)
        hat = hat_name_to_code(fr.hat)
        row = encoding.format_legacy_row(
            btn, hat, int(fr.lx), int(fr.ly), int(fr.rx), int(fr.ry), True, True
        )
        rows.append((int(fr.t_ms), row))
    return rows


def save_input_track(path: str | Path, track: InputTrack) -> Path:
    """`InputTrack` を UTF-8 JSONL（`.pinput`）として原子的に書き出す。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(track.to_header(), ensure_ascii=False)]
    for fr in track.frames:
        lines.append(json.dumps(fr.to_dict(), ensure_ascii=False))
    payload = "\n".join(lines) + "\n"

    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp_pinput_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def load_input_track(path: str | Path) -> InputTrack:
    """`.pinput`（UTF-8 JSONL）を読み込んで `InputTrack` を返す。不正時は ValueError。"""
    target = Path(path)
    raw_lines = [
        ln.strip()
        for ln in target.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    if not raw_lines:
        raise ValueError(f"入力トラックが空です: {target}")
    try:
        header = json.loads(raw_lines[0])
    except json.JSONDecodeError as exc:
        raise ValueError(f"入力トラックのヘッダ JSON が不正です: {exc}") from exc
    if not isinstance(header, dict) or header.get("kind") != INPUT_TRACK_KIND:
        raise ValueError("入力トラックの形式（kind=input_track）ではありません。")

    gyro_path = str(header.get("gyro_path", "") or "")
    frames: list[InputFrame] = []
    for idx, line in enumerate(raw_lines[1:], start=2):
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"入力トラックの {idx} 行目の JSON が不正です: {exc}"
            ) from exc
        if not isinstance(item, dict):
            raise ValueError(
                f"入力トラックの {idx} 行目は JSON オブジェクトが必要です。"
            )
        raw_btns = item.get("buttons", [])
        btns = tuple(str(b) for b in raw_btns) if isinstance(raw_btns, list) else ()
        frames.append(
            InputFrame(
                t_ms=max(0, int(item.get("t_ms", 0))),
                buttons=btns,
                hat=hat_code_to_name(hat_name_to_code(str(item.get("hat", "CENTER")))),
                lx=_clamp_u8(item.get("lx", il_models.NEUTRAL)),
                ly=_clamp_u8(item.get("ly", il_models.NEUTRAL)),
                rx=_clamp_u8(item.get("rx", il_models.NEUTRAL)),
                ry=_clamp_u8(item.get("ry", il_models.NEUTRAL)),
            )
        )
    deduped = _dedupe_frames(frames)
    raw_dur = header.get("duration_ms")
    dur = (
        int(raw_dur)
        if isinstance(raw_dur, int) and not isinstance(raw_dur, bool)
        else 0
    )
    if deduped and deduped[-1].t_ms > dur:
        dur = deduped[-1].t_ms
    return InputTrack(
        duration_ms=max(0, dur),
        frames=tuple(deduped),
        gyro_path=gyro_path,
    )


# ---------------------------------------------------------------------------
# イベント要約・自動トリム範囲・プレビュー軽量フレーム抽出
# ---------------------------------------------------------------------------

_HAT_ARROWS: dict[str, str] = {
    "TOP": "↑",
    "TOP_RIGHT": "↗",
    "RIGHT": "→",
    "BTM_RIGHT": "↘",
    "BTM": "↓",
    "BTM_LEFT": "↙",
    "LEFT": "←",
    "TOP_LEFT": "↖",
}

_DIR8_ARROWS: tuple[str, ...] = ("→", "↗", "↑", "↖", "←", "↙", "↓", "↘")


@dataclass(frozen=True, slots=True)
class InputTrackEvent:
    """UI 表示・境界選択向けに要約した 1 操作イベント（または待機区間）。"""

    kind: str  # "idle" | "button" | "hat" | "stick" | "combo"
    label: str
    start_ms: int
    end_ms: int
    duration_ms: int
    safe_cut: bool
    safe_start: bool
    safe_end: bool
    count: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "startMs": int(self.start_ms),
            "endMs": int(self.end_ms),
            "durationMs": int(self.duration_ms),
            "safeCut": bool(self.safe_cut),
            "safeStart": bool(self.safe_start),
            "safeEnd": bool(self.safe_end),
            "count": int(self.count),
        }


def _fmt_sec(ms: int) -> str:
    sec = max(0, int(ms)) / 1000.0
    if sec >= 10.0:
        return f"{sec:.1f}s"
    return f"{sec:.2f}s"


def _stick_is_active(x: int, y: int, deadzone: int) -> bool:
    return (
        abs(int(x) - il_models.NEUTRAL) > deadzone
        or abs(int(y) - il_models.NEUTRAL) > deadzone
    )


def _frame_is_eff_neutral(fr: InputFrame, deadzone: int) -> bool:
    return (
        not fr.buttons
        and hat_name_to_code(fr.hat) == il_models.HAT_CENTER
        and not _stick_is_active(fr.lx, fr.ly, deadzone)
        and not _stick_is_active(fr.rx, fr.ry, deadzone)
    )


def _vec_to_arrow(dx: float, dy_down: float) -> str:
    """`(dx, dy_down)` から 8 方向矢印を返す（画面上方向が負の Y 座標系）。"""
    angle = math.atan2(-dy_down, dx)
    sector = round(angle / (math.pi / 4.0)) % 8
    return _DIR8_ARROWS[sector]


def _build_track_spans(track: InputTrack) -> list[tuple[int, int, InputFrame]]:
    """フレーム列を非重複 `[start_ms, end_ms, frame)` スパン列へ変換する。"""
    if not track.frames:
        return []
    total = max(int(track.duration_ms), int(track.frames[-1].t_ms))
    spans: list[tuple[int, int, InputFrame]] = []
    for i, fr in enumerate(track.frames):
        s_ms = max(0, int(fr.t_ms))
        e_ms = int(track.frames[i + 1].t_ms) if i + 1 < len(track.frames) else total
        if e_ms > s_ms:
            spans.append((s_ms, e_ms, fr))
    return spans


def _format_action_label(
    buttons: tuple[str, ...],
    hat: str,
    l_peak: tuple[float, float, float],
    r_peak: tuple[float, float, float],
    deadzone: int,
) -> tuple[str, str]:
    """`(kind, label)` を生成する。"""
    parts: list[str] = []
    has_btn = bool(buttons)
    has_hat = hat_name_to_code(hat) != il_models.HAT_CENTER
    has_l = l_peak[0] > deadzone
    has_r = r_peak[0] > deadzone

    if has_btn:
        parts.extend(buttons)
    if has_hat:
        parts.append(f"十字{_HAT_ARROWS.get(hat, hat)}")
    if has_l:
        parts.append(f"L{_vec_to_arrow(l_peak[1], l_peak[2])}")
    if has_r:
        parts.append(f"R{_vec_to_arrow(r_peak[1], r_peak[2])}")

    if not parts:
        return "idle", "待機"
    active_cats = int(has_btn) + int(has_hat) + int(has_l or has_r)
    if active_cats > 1 or len(buttons) > 1:
        kind = "combo"
    elif has_btn:
        kind = "button"
    elif has_hat:
        kind = "hat"
    else:
        kind = "stick"
    return kind, " + ".join(parts)


def _update_peak(
    peak: tuple[float, float, float], x: int, y: int
) -> tuple[float, float, float]:
    dx = float(int(x) - il_models.NEUTRAL)
    dy = float(int(y) - il_models.NEUTRAL)
    dist = math.hypot(dx, dy)
    return (dist, dx, dy) if dist > peak[0] else peak


def _group_active_spans(
    spans: list[tuple[int, int, InputFrame]],
    deadzone: int,
    chord_window_ms: int,
) -> list[dict[str, Any]]:
    """連続アクティブ区間をスティック畳み込み・同時押し統合して粗いイベント列にする。"""
    groups: list[dict[str, Any]] = []
    for s_ms, e_ms, fr in spans:
        btn_set = frozenset(fr.buttons)
        hat = hat_code_to_name(hat_name_to_code(fr.hat))
        if groups:
            cur = groups[-1]
            same_bh = cur["btn_set"] == btn_set and cur["hat"] == hat
            is_chord_add = (
                bool(cur["btn_set"])
                and cur["btn_set"] < btn_set
                and cur["hat"] == hat
                and (s_ms - int(cur["start_ms"])) <= chord_window_ms
            )
            if same_bh or is_chord_add:
                cur["end_ms"] = e_ms
                cur["btn_set"] = btn_set
                cur["buttons"] = tuple(sorted(btn_set))
                cur["l_peak"] = _update_peak(cur["l_peak"], fr.lx, fr.ly)
                cur["r_peak"] = _update_peak(cur["r_peak"], fr.rx, fr.ry)
                continue
        groups.append(
            {
                "start_ms": s_ms,
                "end_ms": e_ms,
                "btn_set": btn_set,
                "buttons": tuple(fr.buttons),
                "hat": hat,
                "l_peak": _update_peak((0.0, 0.0, 0.0), fr.lx, fr.ly),
                "r_peak": _update_peak((0.0, 0.0, 0.0), fr.rx, fr.ry),
            }
        )
    out: list[dict[str, Any]] = []
    for g in groups:
        kind, label = _format_action_label(
            g["buttons"], g["hat"], g["l_peak"], g["r_peak"], deadzone
        )
        out.append(
            {
                "kind": kind,
                "label": label,
                "start_ms": int(g["start_ms"]),
                "end_ms": int(g["end_ms"]),
                "buttons": g["buttons"],
                "pure_single_btn": kind == "button" and len(g["buttons"]) == 1,
            }
        )
    return out


def _collapse_mash_runs(
    items: list[dict[str, Any]],
    *,
    mash_gap_ms: int,
    mash_min_count: int,
) -> list[dict[str, Any]]:
    """短い中立を挟んだ同一単一ボタンの連続押下を `X 連打 ×N` へ畳み込む。"""
    result: list[dict[str, Any]] = []
    i = 0
    while i < len(items):
        cur = items[i]
        if cur["kind"] != "button" or not cur.get("pure_single_btn"):
            result.append(cur)
            i += 1
            continue
        btn_label = cur["label"]
        j = i + 1
        while j < len(items):
            nxt = items[j]
            if (
                nxt["kind"] == "button"
                and nxt.get("pure_single_btn")
                and nxt["label"] == btn_label
                and (int(nxt["start_ms"]) - int(items[j - 1]["end_ms"])) < mash_gap_ms
            ):
                j += 1
            else:
                break
        count = j - i
        if count >= mash_min_count:
            result.append(
                {
                    "kind": "button",
                    "label": f"{btn_label} 連打 ×{count}",
                    "start_ms": int(cur["start_ms"]),
                    "end_ms": int(items[j - 1]["end_ms"]),
                    "count": count,
                    "safe_start": bool(cur["safe_start"]),
                    "safe_end": bool(items[j - 1]["safe_end"]),
                }
            )
        else:
            result.extend(items[i:j])
        i = j
    return result


def summarize_input_track(
    track: InputTrack,
    *,
    idle_min_ms: int = 250,
    stick_deadzone: int = 19,
    chord_window_ms: int = 40,
    mash_gap_ms: int = 250,
    mash_min_count: int = 3,
) -> list[InputTrackEvent]:
    """生フレーム列を人間がトリム/分割しやすいイベント列へ要約する。"""
    spans = _build_track_spans(track)
    if not spans:
        return []

    # 1. 実効中立 / アクティブの連続ブロックへ分割
    runs: list[tuple[bool, int, int, list[tuple[int, int, InputFrame]]]] = []
    for sp in spans:
        s_ms, e_ms, fr = sp
        is_idle = _frame_is_eff_neutral(fr, stick_deadzone)
        if runs and runs[-1][0] == is_idle:
            prev_idle, prev_s, _prev_e, prev_sps = runs[-1]
            prev_sps.append(sp)
            runs[-1] = (prev_idle, prev_s, e_ms, prev_sps)
        else:
            runs.append((is_idle, s_ms, e_ms, [sp]))

    raw_items: list[dict[str, Any]] = []
    for idx, (is_idle, s_ms, e_ms, r_spans) in enumerate(runs):
        if is_idle:
            dur = e_ms - s_ms
            if dur >= idle_min_ms:
                raw_items.append(
                    {
                        "kind": "idle",
                        "label": f"待機 {_fmt_sec(dur)}",
                        "start_ms": s_ms,
                        "end_ms": e_ms,
                        "count": 1,
                        "safe_cut": True,
                        "safe_start": True,
                        "safe_end": True,
                    }
                )
            continue
        prev_is_safe = idx == 0 or runs[idx - 1][0]
        next_is_safe = idx == len(runs) - 1 or runs[idx + 1][0]
        grouped = _group_active_spans(r_spans, stick_deadzone, chord_window_ms)
        for gi, g in enumerate(grouped):
            g["count"] = 1
            g["safe_cut"] = False
            g["safe_start"] = prev_is_safe if gi == 0 else False
            g["safe_end"] = next_is_safe if gi == len(grouped) - 1 else False
            raw_items.append(g)

    collapsed = _collapse_mash_runs(
        raw_items, mash_gap_ms=mash_gap_ms, mash_min_count=mash_min_count
    )
    events: list[InputTrackEvent] = []
    for item in collapsed:
        s_ms = int(item["start_ms"])
        e_ms = int(item["end_ms"])
        events.append(
            InputTrackEvent(
                kind=str(item["kind"]),
                label=str(item["label"]),
                start_ms=s_ms,
                end_ms=e_ms,
                duration_ms=max(0, e_ms - s_ms),
                safe_cut=bool(item.get("safe_cut", False)),
                safe_start=bool(item.get("safe_start", False)),
                safe_end=bool(item.get("safe_end", False)),
                count=int(item.get("count", 1)),
            )
        )
    return events


def compute_auto_trim_range(
    track: InputTrack, *, stick_deadzone: int = 19
) -> tuple[int, int]:
    """先頭・末尾の実効中立区間を除いた `(start_ms, end_ms)` を返す。"""
    spans = _build_track_spans(track)
    if not spans:
        return 0, max(0, int(track.duration_ms))
    active_indices = [
        i
        for i, (_s, _e, fr) in enumerate(spans)
        if not _frame_is_eff_neutral(fr, stick_deadzone)
    ]
    if not active_indices:
        return 0, max(0, int(track.duration_ms))
    return int(spans[active_indices[0]][0]), int(spans[active_indices[-1]][1])


def build_preview_frames(
    track: InputTrack, *, max_frames: int = 600
) -> list[dict[str, Any]]:
    """ブラウザ内バーチャル再生用の軽量フレーム配列を返す（ボタン/Hat 変化を優先保持）。"""
    if not track.frames:
        return []
    total = len(track.frames)
    cap = max(2, int(max_frames))
    selected: list[int]
    if total <= cap:
        selected = list(range(total))
    else:
        mandatory: list[int] = [0]
        optional: list[int] = []
        prev_bh = (track.frames[0].buttons, track.frames[0].hat)
        for idx in range(1, total - 1):
            cur_bh = (track.frames[idx].buttons, track.frames[idx].hat)
            if cur_bh != prev_bh:
                mandatory.append(idx)
                prev_bh = cur_bh
            else:
                optional.append(idx)
        mandatory.append(total - 1)
        if len(mandatory) >= cap:
            step = (len(mandatory) - 1) / float(cap - 1)
            selected = sorted({mandatory[round(k * step)] for k in range(cap)})
        else:
            room = cap - len(mandatory)
            if len(optional) <= room:
                picked_opt = optional
            else:
                step = (
                    (len(optional) - 1) / float(max(1, room - 1)) if room > 1 else 0.0
                )
                picked_opt = (
                    [optional[0]]
                    if room == 1
                    else sorted({optional[round(k * step)] for k in range(room)})
                )
            selected = sorted(set(mandatory) | set(picked_opt))

    out: list[dict[str, Any]] = []
    for idx in selected:
        fr = track.frames[idx]
        out.append(
            {
                "t": int(fr.t_ms),
                "b": list(fr.buttons),
                "h": str(fr.hat),
                "lx": int(fr.lx),
                "ly": int(fr.ly),
                "rx": int(fr.rx),
                "ry": int(fr.ry),
            }
        )
    return out
