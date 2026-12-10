"""Blockly record stick-trajectory and gyro clip conversion."""

from __future__ import annotations

import math
import threading
from typing import Any

from pokecon.domain import InputLog, motion as _motion
from pokecon.runtime.blockly.record.steps import (
    CLIP_WARN_S,
    _PressSpan,
    _press_intervals,
    _wait_steps,
    events_to_steps,
)

MOTION_DEADZONE_XY = 8.0
CLIP_IDLE_S = 0.15
RELEASE_XY = (218, 218)


class _MotionLogger(InputLog.InputLogger):
    """軌跡記録用の聞き手。PRESS/RELEASE/CHANGE をすべて溜める。

    CHANGE にはその瞬間の座標・角度・倒し量が入る。親の集約・流量制限は
    通さない（記録は表示ではないため）。ただしスティックの CHANGE は
    log_stick_change=False だと生成されないため、記録用は True で作る。
    さらに CHANGE の間引き（15度・倒し量0.25）を 0 にして、送信行ごとの
    変化を残す。表示ログ用の間引きだと、小さな往復や浅い倒し込みが
    1点も残らず、軌跡が直線になる。
    """

    def __init__(self) -> None:
        super().__init__(
            emit=lambda _line: None,
            log_stick_change=True,
            change_min_deg=0.0,
            change_min_mag=0.0,
        )
        self._events_lock = threading.Lock()
        self._events: list[InputLog.InputEvent] = []

    def _output(self, events: list[InputLog.InputEvent]) -> None:
        """全イベントを錠つきのリストへ溜める。"""
        if not events:
            return
        with self._events_lock:
            self._events.extend(events)

    def snapshot(self) -> list[InputLog.InputEvent]:
        """溜めたイベントの写しを返す。"""
        with self._events_lock:
            return list(self._events)

    def clear(self) -> None:
        """溜めたイベントを捨て、押下状態も中立へ戻す。"""
        with self._lock:
            self._reset_state()
        with self._events_lock:
            self._events.clear()


def _stick_xy_at(
    events: list[InputLog.InputEvent],
) -> list[tuple[str, float, float, float]]:
    """スティック座標の時系列 [(side, at, x, y)] を抜く。

    PRESS/CHANGE の x・y を使う。RELEASE の座標は中立のため使わない
    （離す直前の値は CHANGE/PRESS 側にある）。RELEASE の at は抜かず、
    クリップ分割（_split_clips）の入力として別に集める。at は perf_counter 値。
    """
    out: list[tuple[str, float, float, float]] = []
    for ev in events:
        if ev.kind != "stick":
            continue
        if ev.action not in ("PRESS", "CHANGE"):
            continue
        if ev.x is None or ev.y is None:
            continue
        side = "R" if ev.name.endswith("RIGHT") else "L"
        out.append((side, float(ev.at), float(ev.x), float(ev.y)))
    return out


def _stick_releases(
    events: list[InputLog.InputEvent],
) -> list[tuple[str, float]]:
    """スティックの解放 [(side, at)] を時刻順で返す。

    RELEASE の座標は中立のため使わず、at だけを使う。RELEASE が無い
    （停止時に押下中・運転席に残った）側は出さない。クリップ分割で
    「離した瞬間」を区切りに使う（離したのに中立へ戻らない残留の修正）。
    """
    out: list[tuple[str, float]] = []
    for ev in events:
        if ev.kind != "stick" or ev.action != "RELEASE":
            continue
        side = "R" if ev.name.endswith("RIGHT") else "L"
        out.append((side, float(ev.at)))
    out.sort(key=lambda item: item[1])
    return out


def _motion_buttons(
    events: list[InputLog.InputEvent], t0: float
) -> list[tuple[float, str, bool]]:
    """ボタン/Hat の on/off [(t_ms, name, on)] を時刻順で返す。"""
    out: list[tuple[float, str, bool]] = []
    for ev in events:
        if ev.kind == "stick":
            continue
        if ev.action == "PRESS":
            out.append(((float(ev.at) - t0) * 1000.0, ev.name, True))
        elif ev.action == "RELEASE":
            out.append(((float(ev.at) - t0) * 1000.0, ev.name, False))
    out.sort(key=lambda item: item[0])
    return out


def build_motion_steps(
    events: list[InputLog.InputEvent],
    eps: float = _motion.DEFAULT_EPS,
    warnings: list[dict[str, Any]] | None = None,
    stop_at: float | None = None,
) -> list[dict[str, Any]]:
    """イベント列を motion ブロックの材料へ変換する。純関数。

    返すのは [{kind, ...}] の並び。kind は "stick"（単独）/"stick2"（L+R 同時）/
    "hold" / "hold_end" / "release_stick" / "press" / "wait"（クリップ外の手順と
    無操作）。時刻はすべて ms（整数）。T（移行時間）には 0.05 秒丸めを適用しない。

    クリップの切り方: 開始はどちらかのスティックが r >= 8、終了は両スティック
    中立かつボタン保持なしが 150ms 継続。倒したまま CHANGE が出ない保持時間は
    その側の RELEASE（無ければ stop_at）まで含める。押下区間がクリップに
    かかるボタンはクリップに含める（境界をまたぐ場合はクリップを広げる）。
    クリップ外は events_to_steps と同じ press 変換へ回す。
    クリップと交差する押下区間は、開始・終了とも延長して吸収する（延長で
    新たに交差するものも取り込む。不動点まで繰り返す）。開始側の延長は
    押下開始まで、終了側は解放まで。吸収した区間のイベントはクリップ外
    （press 側）へ出さない。延長後のクリップ長が CLIP_WARN_S を超えたら、
    warnings（渡したときだけ）へ {"code": "clip_long", "seconds": 長さ} を
    1件足す（分割はしない）。hold/hold_end には at_ms（クリップ先頭からの
    ms。挿入側の WAIT 引継ぎ用）を付ける。

    クリップの前後（次の操作まで・停止まで）の無操作は wait として残す。
    停止時刻 stop_at を渡すと、最後の操作から停止までの無操作も残す。
    """
    if not events:
        return []
    sticks = _stick_xy_at(events)
    if not sticks:
        # スティック操作なし。従来の press 変換そのまま（停止までの無操作も含む）。
        return [
            {"kind": "press", **step}
            for step in events_to_steps(events, stop_at=stop_at)
        ]
    t0 = min(ev.at for ev in events)
    buttons = _motion_buttons(events, t0)
    # クリップ区間を求める（スティックが動いている範囲＋跨ぎ区間の吸収）。
    intervals = _press_intervals(events)
    releases = _stick_releases(events)
    clips, absorbed = _split_clips(sticks, intervals, releases, stop_at)
    if warnings is not None:
        for clip_start, clip_end in clips:
            if clip_end - clip_start > CLIP_WARN_S:
                warnings.append(
                    {"code": "clip_long", "seconds": round(clip_end - clip_start, 2)}
                )
                break
    if not clips:
        return [
            {"kind": "press", **step}
            for step in events_to_steps(events, stop_at=stop_at)
        ]
    steps: list[dict[str, Any]] = []
    # クリップ外の press 変換用に、イベントをクリップ区間で区切る。吸収済みは除く。
    # stick の RELEASE はクリップ側が引き受ける（press 側へ出すと中立へ戻す
    # press が余計に1個増え、方向が化けることがある）。
    for index, (clip_start, clip_end) in enumerate(clips):
        # クリップ前の press 区間。最後の press の wait はクリップ開始まで
        # 延ばす（クリップ前の無操作を落とさない）。
        prev_end = clips[index - 1][1] if index > 0 else None
        before = [
            ev
            for ev in events
            if (prev_end is None or ev.at >= prev_end)
            and ev.at < clip_start
            and id(ev) not in absorbed
            and not (ev.kind == "stick" and ev.action == "RELEASE")
        ]
        before_steps = events_to_steps(before, stop_at=clip_start)
        if not before_steps and index > 0:
            # 前のクリップ終了からこのクリップ開始まで操作が無い。
            steps.extend(_wait_steps(clip_start - clips[index - 1][1]))
        for step in before_steps:
            steps.append({"kind": "press", **step})
        steps.extend(
            _clip_to_steps(sticks, buttons, t0, clip_start, clip_end, eps, releases)
        )
    # 最後のクリップ後の press 区間。クリップ終了から次の操作（無ければ
    # 停止）までの無操作を wait として残す。
    after = [
        ev
        for ev in events
        if ev.at >= clips[-1][1]
        and id(ev) not in absorbed
        and not (ev.kind == "stick" and ev.action == "RELEASE")
    ]
    after_events = [ev for ev in after if ev.action in ("PRESS", "RELEASE")]
    boundary: float | None
    if after_events:
        boundary = min(float(ev.at) for ev in after_events)
    else:
        boundary = stop_at
    if boundary is not None:
        steps.extend(_wait_steps(boundary - clips[-1][1]))
    for step in events_to_steps(after, stop_at=stop_at):
        steps.append({"kind": "press", **step})
    return steps


def _split_clips(
    sticks: list[tuple[str, float, float, float]],
    intervals: list[_PressSpan],
    releases: list[tuple[str, float]] | None = None,
    stop_at: float | None = None,
) -> tuple[list[tuple[float, float]], set[int]]:
    """クリップ区間 [(開始 at, 終了 at)] と吸収した押下イベントの id 集合を返す。

    at は perf_counter 値。クリップと交差する押下区間（端点タッチを含む）は
    開始・終了とも延長して吸収し、延長で新たに交差するものも取り込む
    （不動点まで）。開始側の延長は押下開始まで。吸収した区間の PRESS/RELEASE
    はクリップ外へ出さない（二重化防止）。

    スティックを倒したまま CHANGE が出ない時間（保持）は、その側の RELEASE
    までクリップへ含める。RELEASE も無いまま停止したときは stop_at まで
    含める（含めないと保持していた時間が記録から消える）。RELEASE で区間は
    分けない（分けると次の区間の先頭で姿勢を送り直す必要があり、直前の
    release_stick と衝突する）。離している間は _clip_to_steps が中立サンプル
    で埋めるため、「離して置いた静止」は倒し続けにならない。
    """
    # スティックが動いている時刻の範囲を求める。
    active = [
        at
        for _, at, x, y in sticks
        if math.hypot(x - 128.0, y - 128.0) >= MOTION_DEADZONE_XY
    ]
    if not active:
        return [], set()
    release_list = list(releases or [])
    all_start = min(active)
    idle_end = max(active) + CLIP_IDLE_S
    # 側ごとの最後の active と、その後の RELEASE。RELEASE までを保持時間と
    # みなし、クリップの終了を延ばす。
    last_active: dict[str, float] = {}
    for side, at, x, y in sticks:
        if math.hypot(x - 128.0, y - 128.0) >= MOTION_DEADZONE_XY:
            last_active[side] = max(last_active.get(side, float(at)), float(at))
    released_after = [
        float(at)
        for side, at in release_list
        if side in last_active and float(at) >= last_active[side]
    ]
    held = [
        side
        for side, at in last_active.items()
        if not any(
            r_side == side and float(r_at) >= at for r_side, r_at in release_list
        )
    ]
    all_end = idle_end
    if released_after:
        # 全側が離されているなら、最後の RELEASE が操作の終わり。
        # 最後の CHANGE から 150ms を足すと、離した後も倒したままになる。
        release_end = max(released_after)
        all_end = max(idle_end, release_end) if held else release_end
    if held and stop_at is not None:
        # 倒したまま停止した側は、停止時刻まで保持していたとみなす。
        all_end = max(all_end, float(stop_at))
    # RELEASE で区間は分けない。分けると次の区間の先頭で姿勢を送り直す
    # 必要があり、直前の release_stick と衝突する。離している間は
    # _clip_to_steps が中立サンプルで埋める。
    bounds = [all_start, all_end]
    clips: list[tuple[float, float]] = []
    absorbed: set[int] = set()
    for seg_start, seg_end in zip(bounds, bounds[1:]):
        if seg_end <= seg_start:
            continue
        seg_active = [at for at in active if seg_start <= at <= seg_end]
        if not seg_active:
            # 離した後の静止だけの区間はクリップにしない。次の active
            # （押し直し）があればそちらで拾う。
            continue
        start, end = seg_start, seg_end
        growing = True
        while growing:
            growing = False
            for _name, _kind, press_at, release_at, press_ev, release_ev in intervals:
                release_eff = float("inf") if release_at is None else release_at
                if press_at <= end and release_eff >= start:
                    if press_at < start:
                        if start > all_start:
                            # 前の区切りにかかる押下は吸収だけし、開始は割らない
                            # （跨ぎ区間が2クリップへ分裂して二重holdになるのを防ぐ）。
                            absorbed.add(id(press_ev))
                            if release_ev is not None:
                                absorbed.add(id(release_ev))
                            continue
                        # 最初の区切りは跨ぎ吸収の起点のため開始側へ延長する
                        # （ZL長押し等の警告対象）。
                        start = press_at
                        growing = True
                    if release_at is not None and release_at > end:
                        end = release_at
                        growing = True
                    absorbed.add(id(press_ev))
                    if release_ev is not None:
                        absorbed.add(id(release_ev))
        clips.append((start, end))
    return clips, absorbed


def _clip_to_steps(
    sticks: list[tuple[str, float, float, float]],
    buttons: list[tuple[float, str, bool]],
    t0: float,
    clip_start: float,
    clip_end: float,
    eps: float,
    releases: list[tuple[str, float]] | None = None,
) -> list[dict[str, Any]]:
    """1 クリップを stick/hold 系の材料へ変換する。

    スティックの RELEASE 時刻には中立 (128, 128) のサンプルを足してから
    圧縮する。足さないと、離して置いた区間を前後の座標が直線で結び、
    離している間も倒したまま（またはゆっくり戻る）軌跡になる。
    """
    # チャンネルごとに圧縮する。
    release_list = list(releases or [])
    tracks: dict[str, list[_motion.Waypoint]] = {}
    for side in ("L", "R"):
        samples = [(at, x, y) for s, at, x, y in sticks if s == side]
        # クリップ範囲内のサンプルだけ使う。
        samples = [s for s in samples if clip_start - 0.05 <= s[0] <= clip_end]
        if len(samples) >= 2 and samples[0][0] > clip_start:
            # ボタン保持などでクリップがスティック操作より前に始まったとき、
            # 最初のサンプルより前は中立。足さないと最初の値を倒したまま
            # 引き延ばし、操作前から倒れている軌跡になる。
            samples.append((clip_start, 128.0, 128.0))
        # 離した瞬間は中立。RELEASE は座標を持たないため、ここで補う。
        # 次の押下までの格子は中立で埋まり、離している間の姿勢が残らない。
        # ただし実サンプルが1点だけの単発押しは、press 変換（押す・離す）に
        # 任せる。motion にすると開始姿勢を送る手順が無く、倒し切る前に
        # 戻る軌跡になる。
        if len(samples) >= 2:
            for r_side, r_at in release_list:
                if r_side != side:
                    continue
                at = float(r_at)
                if clip_start <= at <= clip_end:
                    samples.append((at, 128.0, 128.0))
        samples.sort(key=lambda s: s[0])
        tracks[side] = _motion.compress_track(samples, clip_start, eps)
    base_ms = 0.0
    # 分割時刻: L/R の waypoint ∪ クリップ内のボタン/Hat イベント時刻。
    cuts = {base_ms}
    for side in ("L", "R"):
        for w in tracks[side]:
            cuts.add(float(w.t))
    for t_ms, _name, _on in buttons:
        at = t0 + t_ms / 1000.0
        if clip_start <= at <= clip_end:
            cuts.add((at - clip_start) * 1000.0)
    # クリップ終了も区切りに含める。
    cuts.add((clip_end - clip_start) * 1000.0)
    ordered = sorted(cuts)
    steps: list[dict[str, Any]] = []
    # クリップ内のボタン/Hat は hold/holdEnd（待ちなし）へ。
    for t_ms, name, on in buttons:
        at = t0 + t_ms / 1000.0
        if clip_start <= at <= clip_end:
            steps.append(
                {
                    "kind": "hold" if on else "hold_end",
                    "target": name,
                    "at_ms": round((at - clip_start) * 1000.0),
                }
            )
    # 区間ごとに stick 材料を作る。分割点の値は圧縮後の折れ線から補間で求める
    # （生データから取らない。極座標で線形な区間を途中で切っても ε 保証が保たれる）。
    for lo_ms, hi_ms in zip(ordered, ordered[1:]):
        span = hi_ms - lo_ms
        if span <= 0:
            continue
        seg: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {}
        for side in ("L", "R"):
            pts = tracks[side]
            if not pts:
                continue
            r0, th0 = _motion._restore_polar(pts, lo_ms)
            r1, th1 = _motion._restore_polar(pts, hi_ms)
            seg[side] = ((round(r0), round(th0)), (round(r1), round(th1)))
        if not seg:
            continue
        t_int = int(round(span))
        # 両側とも無変化の区間は stick_move が待つだけで何も送らない。
        # 以前は捨てていたため、捨てた区間の時間が再生総時間から消え、
        # ゆっくり操作が超高速で再生されていた。静止区間として残す。
        if all(f == t for f, t in seg.values()):
            (side, ((fr, fth), (_tr, _tth))) = next(iter(seg.items()))
            steps.append(
                {
                    "kind": "stick",
                    "side": side,
                    "from": [fr, fth],
                    "to": [fr, fth],
                    "t_ms": t_int,
                    "static": True,
                }
            )
            continue
        if len(seg) == 2:
            (l0, l1), (r0v, r1v) = seg["L"], seg["R"]
            steps.append(
                {
                    "kind": "stick2",
                    "l_from": [l0[0], l0[1]],
                    "l_to": [l1[0], l1[1]],
                    "r_from": [r0v[0], r0v[1]],
                    "r_to": [r1v[0], r1v[1]],
                    "t_ms": t_int,
                }
            )
        else:
            (side, ((fr, fth), (tr, tth))) = next(iter(seg.items()))
            steps.append(
                {
                    "kind": "stick",
                    "side": side,
                    "from": [fr, fth],
                    "to": [tr, tth],
                    "t_ms": t_int,
                }
            )
    # クリップ終端では動かした側ごとに解放する（設計 ID:006）。
    # end="hold" の引き継ぎは生成側（END 欄）で選ぶ。ここでは既定の
    # 解放材料を出し、最後の区間の END を RELEASE にするのは insertSteps 側。
    moved = [side for side in ("L", "R") if tracks[side]]
    if moved:
        if len(moved) == 2:
            steps.append({"kind": "release_stick", "side": "BOTH"})
        else:
            steps.append({"kind": "release_stick", "side": moved[0]})
    # 時刻順に並べ替える（hold と stick の混在を時刻順にする）。
    # stick 区間の開始時刻は ordered（記録時刻順）の区間開始を使う。
    # 以前は出した区間の span だけを積算していたため、捨てた無変化区間の
    # 時間が再生総時間から消え、ゆっくり操作が超高速で再生されていた。
    # 無変化区間の時間も ordered 上に残る（後続区間が前倒しにならない）。
    timed: list[tuple[float, int, dict[str, Any]]] = []
    tail: list[dict[str, Any]] = []
    bounds = [lo for lo, _hi in zip(ordered, ordered[1:]) if _hi > lo]
    pos = 0
    for step in steps:
        if step["kind"] in ("hold", "hold_end"):
            timed.append((float(step["at_ms"]), 0, step))
        elif step["kind"] == "release_stick":
            # 終端の解放は常に最後（時刻ソートの対象外）。
            tail.append(step)
        else:
            start = bounds[pos] if pos < len(bounds) else 0.0
            pos += 1
            timed.append((start, 1, step))
    timed.sort(key=lambda item: (item[0], item[1]))
    return [step for _, _, step in timed] + tail
