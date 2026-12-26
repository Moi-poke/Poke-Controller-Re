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
