"""Blockly record event-to-step conversion (press/wait/chord)."""

from __future__ import annotations

from typing import Any

from pokecon.domain import InputLog

#: 0.05秒単位に丸めるための刻み。編集画面の DURATION・WAIT 欄が
#: 0.05秒刻みでも扱いやすいよう、ここで寄せる。
STEP_ROUND = 0.05
#: 丸めた後の最小値。0にすると「押していない」ことになり、
#: 編集画面の数値欄でも 0 は許すが、再現時に押したことが消える。
STEP_MIN = 0.05
#: 丸めた後の上限。60秒を超える待ちは、再現時に固まったように見える。
STEP_MAX = 60.0
#: 最後の手順の待ち。次が無いため、次の操作までの時間は測れない。
#: 編集画面の既定（0.1秒）に揃える。
LAST_WAIT = 0.1

#: chord連鎖の hold 間 wait の刻み。press 系の 0.05 とは分け、0.01 で丸める。
#: 同時開始のずれを出さないよう 0 も許す（press 系の最小 0.05 へは寄せない）。
CHORD_ROUND = 0.01
#: hold の WAIT 欄の上限。超えた分は pokecon_wait 相当（kind:wait）へ分割する。
#: ブロック欄の上限（pokecon_hold の WAIT は最大60）に合わせる。
CHORD_WAIT_MAX = 60.0
#: 延長後のクリップ長の警告閾値（秒）。長押しの吸収で記録全体が1クリップに
#: 膨らんだとき、編集しにくくなるため warnings へ1件だけ知らせる。仮値。
CLIP_WARN_S = 10.0
#: 軌跡記録の許容誤差（u8 の XY 距離）。表示用の DEFAULT_EPS=2.5 より詰め、
#: 再生軌跡のずれを小さくする。点は増えるが、圧縮は 8ms 格子で行うため
#: 通常の操作ならブロック数は実用範囲に収まる。
RECORD_EPS = 1.5


def _round_step(value: float) -> float:
    """0.05秒単位に丸め、最小0.05・上限60に収める。"""
    try:
        stepped = round(float(value) / STEP_ROUND) * STEP_ROUND
    except (TypeError, ValueError):
        return STEP_MIN
    # 丸めの浮動小数点誤差（0.30000000000000004等）を欄の桁に寄せる。
    stepped = round(stepped, 2)
    if stepped < STEP_MIN:
        return STEP_MIN
    if stepped > STEP_MAX:
        return STEP_MAX
    return stepped


def _trailing_wait(since: float, stop_at: float | None) -> float:
    """最後の操作から記録停止までの待ちを返す。

    stop_at は記録を止めた perf_counter。無ければ従来どおり LAST_WAIT。
    0.1秒未満は既定へ寄せ、0.05秒単位・上限60秒で丸める。停止時刻が
    分かるときだけ、記録の末尾に残った無操作時間を再現できる。
    """
    if stop_at is None:
        return LAST_WAIT
    try:
        gap = float(stop_at) - float(since)
    except (TypeError, ValueError):
        return LAST_WAIT
    if gap <= LAST_WAIT:
        return LAST_WAIT
    return _round_step(gap)


def _wait_steps(total: float) -> list[dict[str, Any]]:
    """無操作の秒数を kind:wait の並びへ直す。

    0.05秒未満は捨てる（再生しても分からないため）。60秒を超える分は
    pokecon_wait の秒数へ割って残す。
    """
    try:
        seconds = float(total)
    except (TypeError, ValueError):
        return []
    if seconds < STEP_MIN:
        return []
    return [{"kind": "wait", "wait": chunk} for chunk in _split_chord_wait(seconds)]


def _step_target(ev: InputLog.InputEvent) -> str:
    """イベントをブロックの入力欄の値の書式へ直す。

    ボタンは `Button.A` 形、十字キーは `Hat.TOP` 形のまま返す。
    スティックは `command_target` が8方向名（`Direction.UP` 等）を返す
    ときはそのまま使い、半倒し・中間角度で座標のまま
    （`Direction(Stick.LEFT, ...)`）のときは8方向へ丸める。丸めるのは、
    記録の目的が「押すブロックの並び」で、座標のままでは入力欄の候補に
    無い値になり、挿入時に選べないため。
    """
    if ev.kind != "stick":
        return ev.name
    try:
        target = InputLog.command_target(ev)
    except Exception:
        target = ""
    if target.startswith("Direction.") and "(" not in target:
        return target
    # 座標のまま・空のときは8方向へ丸める。左右の区別は名前の末尾で見る。
    label = InputLog.snap_direction(ev.deg)
    if not label:
        return target or ev.name
    prefix = "R_" if ev.name.endswith("RIGHT") else ""
    return f"Direction.{prefix}{label}"


def events_to_steps(
    events: list[InputLog.InputEvent],
    stop_at: float | None = None,
) -> list[dict[str, Any]]:
    """イベント列を手順（押す・待つの並び）へ変換する。純関数。

    各 RELEASE ごとに `{"target": 値, "duration": 秒, "wait": 秒}` を作る。
    `duration` は押していた時間（RELEASE の `duration`）、`wait` は離して
    から次の PRESS までの時間。次の PRESS が無い最後の手順は、stop_at
    （記録停止時刻）があれば停止までの無操作時間、無ければ 0.1 秒にする。
    どちらも 0.05秒単位に丸め、最小 0.05、上限 60。PRESS が無い RELEASE
    （記録開始前から押しっぱなしだったもの）は捨てる。同時押し（重なり）は、
    重なった区間を無視して離した順に並べるだけで、同時押しの再現はしない。
    """
    releases = [ev for ev in events if ev.action == "RELEASE"]
    presses = sorted(
        (ev for ev in events if ev.action == "PRESS"),
        key=lambda ev: ev.at,
    )
    steps: list[dict[str, Any]] = []
    trailing_from: float | None = None
    for rel in releases:
        if rel.duration is None:
            # PRESS が無い RELEASE。開始前から押していたものなので捨てる。
            continue
        target = _step_target(rel)
        if not target:
            continue
        duration = _round_step(rel.duration)
        # 次の PRESS（この RELEASE より後の最初のもの）までの時間。
        # 重なりの区間は無視し、離した順に並べるだけにする。
        wait: float = LAST_WAIT
        found_next = False
        for pr in presses:
            if pr.at > rel.at:
                wait = _round_step(pr.at - rel.at)
                found_next = True
                break
        if not found_next:
            trailing_from = float(rel.at)
        steps.append({"target": target, "duration": duration, "wait": wait})
    if steps:
        # 次が無い最後の手順だけ、記録停止までの無操作を待ちへ載せる。
        # stop_at が無い（記録以外の呼び出し）ときは従来どおり既定の待ち。
        if stop_at is not None and trailing_from is not None:
            steps[-1]["wait"] = _trailing_wait(trailing_from, stop_at)
        elif stop_at is None:
            steps[-1]["wait"] = LAST_WAIT
    return steps


# ---------------------------------------------------------------------------
# 同時押しの記録（chord連鎖）
# ---------------------------------------------------------------------------
# events_to_steps は重なりを無視して離した順に並べるだけだった。物理パッドの
# 直送では同時押しが増えたため、真に重なる区間の連結成分だけ hold/holdEnd の
# 連鎖にして残す。重ならない単独押しは press のまま（可読性・既存保存物のため）。
#
# 再生時の送信行は hold の積み重ね（A→A+R→R→中立）になる。完全同時の PRESS 対も
# 連鎖化するため、元の1行に対する過渡1行が入る。マクロ用途の合意事項とする。
# Hat の切替ロールは hold(新)→holdEnd(旧) の順に入れ替え、中立過渡を出さない
# （holdButton残留ガードと inputEnd の hold_hat 復元に依存する。参照は関数名で
# 行い、行番号では行わないこと）。


#: 押下区間（名前, 種類, 開始at, 終了at|None, PRESS, RELEASE|None）。
_PressSpan = tuple[
    str, str, float, float | None, InputLog.InputEvent, InputLog.InputEvent | None
]


def _press_intervals(events: list[InputLog.InputEvent]) -> list[_PressSpan]:
    """ボタン/Hat の押下区間を返す。

    PRESS→RELEASE を名前ごとに先入れ先出しで組にする。開始前の RELEASE
    （PRESS が無いもの）は捨てる。停止時に押したまま（RELEASE が無いもの）は
    終了 None で残す。stick・CHANGE は扱わない（stick 混じりは motion 側の仕事）。
    """
    pending: dict[str, list[tuple[float, InputLog.InputEvent]]] = {}
    spans: list[_PressSpan] = []
    for ev in events:
        if ev.kind not in ("button", "hat"):
            continue
        if ev.action == "PRESS":
            pending.setdefault(ev.name, []).append((float(ev.at), ev))
        elif ev.action == "RELEASE":
            queue = pending.get(ev.name)
            if not queue:
                # 開始前から押していたもの。捨てる（件数は返さない）。
                continue
            start, press_ev = queue.pop(0)
            spans.append((ev.name, press_ev.kind, start, float(ev.at), press_ev, ev))
    for queue in pending.values():
        for start, press_ev in queue:
            spans.append((press_ev.name, press_ev.kind, start, None, press_ev, None))
    return spans


def _chord_grid(moment: float, origin: float) -> float:
    """連鎖先頭からの経過を 0.01 秒単位の格子へ寄せる（累積丸めの土台）。"""
    try:
        stepped = round((float(moment) - float(origin)) / CHORD_ROUND) * CHORD_ROUND
    except (TypeError, ValueError):
        return 0.0
    return round(stepped, 2)


def _split_chord_wait(total: float) -> list[float]:
    """待ちを CHORD_WAIT_MAX 以下の塊へ割る。0 以下は空にする。"""
    total = round(float(total), 2)
    if not total > 0.0:
        return []
    chunks: list[float] = []
    while total > CHORD_WAIT_MAX:
        chunks.append(CHORD_WAIT_MAX)
        total = round(total - CHORD_WAIT_MAX, 2)
    if total > 0.0:
        chunks.append(total)
    return chunks


def events_to_chord_steps(
    events: list[InputLog.InputEvent],
    stop_at: float | None = None,
) -> list[dict[str, Any]]:
    """イベント列を同時押し再現の手順（hold連鎖）へ変換する。純関数。

    PRESS→RELEASE を区間化し、真に重なる連結成分
    （max(開始) < min(終了)。端点タッチは重なりとみなさない）だけ
    hold/holdEnd の連鎖にし、孤立区間は events_to_steps 互換の press のまま
    （kind だけ足す）。stick・CHANGE は扱わない。

    Hat は単一値チャンネルのため、新優先・旧即RELEASE で区間を詰める。
    同atの Hat RELEASE＋PRESS 対（切替ロール。単独でも）は
    hold(新)→holdEnd(旧) の順に入れ替える（新先旧後。中立過渡を出さない）。

    hold の WAIT は次のエッジまでの差分を、連鎖先頭基準の累積丸め
    （0.01 刻み・0 許容。上限超は kind:wait へ分割）で付ける。holdEnd の後の
    間隔と連鎖末尾の間隔は kind:wait（pokecon_wait 相当）で出す。
    開始前の RELEASE は捨てる。停止時に押下中は、孤立なら press
    （duration＝停止−押下）、連鎖内なら holdEnd で閉じる。
    stop_at を渡したときは、最後のエッジから停止までの無操作も待ちへ残す。
    同一 target の未解放 hold が重なったら ValueError（Keys.hold は重複を
    黙って捨てるため、変換の出口で検出する）。
    """
    if not events:
        return []
    explicit_stop = stop_at is not None
    if stop_at is None:
        stop_at = max(float(ev.at) for ev in events)
    event_seq = {id(ev): index for index, ev in enumerate(events)}
    button_order = {name: index for index, name in enumerate(InputLog.BUTTON_NAMES)}
    # 区間化し、終了の無いものは停止時刻で閉じる。
    spans: list[dict[str, Any]] = []
    for name, kind, start, end, press_ev, release_ev in _press_intervals(events):
        spans.append(
            {
                "name": name,
                "kind": kind,
                "start": start,
                "end": stop_at if end is None else end,
                "press_seq": event_seq.get(id(press_ev), 0),
                "rel_seq": event_seq.get(id(release_ev), 0)
                if release_ev is not None
                else -1,
            }
        )
    # Hat は新優先・旧即RELEASE で詰める（単一値チャンネルのため）。
    hat_starts = sorted(
        (sp for sp in spans if sp["kind"] == "hat"),
        key=lambda sp: (sp["start"], sp["press_seq"]),
    )
    for newer in hat_starts:
        for older in spans:
            if older["kind"] != "hat" or older["name"] == newer["name"]:
                continue
            if older["start"] < newer["start"] < older["end"]:
                older["end"] = newer["start"]
                older["rel_seq"] = newer["press_seq"]
    # 同名 Hat の端点連結は1区間へ畳む（離すと二重holdになる）。
    spans.sort(key=lambda sp: (sp["kind"] != "hat", sp["name"], sp["start"]))
    chained: list[dict[str, Any]] = []
    for span in spans:
        prev = chained[-1] if chained else None
        if (
            prev is not None
            and span["kind"] == "hat"
            and prev["kind"] == "hat"
            and prev["name"] == span["name"]
            and prev["end"] == span["start"]
        ):
            prev["end"] = max(prev["end"], span["end"])
            prev["rel_seq"] = span["rel_seq"]
            continue
        chained.append(span)
    spans = chained
    # 真に重なる区間の連結成分を作る。Hat 同士の端点連結（切替ロール）も
    # 同じ成分にする。ボタンの端点タッチは重なりとみなさない。
    count = len(spans)
    parent = list(range(count))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for i in range(count):
        for j in range(i + 1, count):
            first = spans[i]
            second = spans[j]
            if (
                first["kind"] == "hat"
                and second["kind"] == "hat"
                and first["name"] != second["name"]
                and (first["end"] == second["start"] or second["end"] == first["start"])
            ):
                union(i, j)
            elif max(first["start"], second["start"]) < min(
                first["end"], second["end"]
            ):
                union(i, j)
    groups: dict[int, list[int]] = {}
    for index in range(count):
        groups.setdefault(find(index), []).append(index)
    ordered = sorted(
        groups.values(),
        key=lambda idxs: (
            min(spans[i]["start"] for i in idxs),
            min(spans[i]["end"] for i in idxs),
        ),
    )
    comp_starts = [min(spans[i]["start"] for i in idxs) for idxs in ordered]
    press_times = sorted(sp["start"] for sp in spans)
    steps: list[dict[str, Any]] = []
    for group_no, idxs in enumerate(ordered):
        origin = comp_starts[group_no]
        next_start = comp_starts[group_no + 1] if group_no + 1 < len(ordered) else None
        if len(idxs) == 1:
            # 孤立区間は events_to_steps 互換の press のまま。
            span = spans[idxs[0]]
            duration = _round_step(span["end"] - span["start"])
            wait = LAST_WAIT
            found_next = False
            for moment in press_times:
                if moment > span["end"]:
                    wait = _round_step(moment - span["end"])
                    found_next = True
                    break
            if not found_next and explicit_stop:
                wait = _trailing_wait(span["end"], stop_at)
            steps.append(
                {
                    "kind": "press",
                    "target": span["name"],
                    "duration": duration,
                    "wait": wait,
                }
            )
            continue
        # 連鎖内では Hat 入替対（同at RELEASE＋PRESS）を新先旧後にする。
        swap_pressers = {
            presser
            for presser in idxs
            for releaser in idxs
            if presser != releaser
            and spans[releaser]["kind"] == "hat"
            and spans[presser]["kind"] == "hat"
            and spans[releaser]["name"] != spans[presser]["name"]
            and spans[releaser]["end"] == spans[presser]["start"]
        }
        edges: list[tuple[float, int, int, int, int, bool, str]] = []
        for pos in idxs:
            span = spans[pos]
            if span["kind"] == "hat":
                # 同at Hat RELEASE＋PRESS 対は hold(新)→holdEnd(旧) に入替
                # （新先旧後。中立過渡を出さない）。それ以外は入力順保存
                # （Hat は RELEASE→PRESS）。種別 0=PRESS（新先）、
                # 1=RELEASE、2=PRESS（旧・通常）。
                if pos in swap_pressers:
                    press_kind = 0
                else:
                    press_kind = 2
                edges.append(
                    (
                        span["start"],
                        press_kind,
                        span["press_seq"],
                        0,
                        0,
                        True,
                        span["name"],
                    )
                )
                edges.append(
                    (span["end"], 1, span["rel_seq"], 0, 0, False, span["name"])
                )
            else:
                # 同時刻エッジ順序は入力順序を保存する。ボタンは1行あたり
                # BUTTON_NAMES 表順で届くため、表順が入力順になる。
                rank = button_order.get(span["name"], len(button_order))
                edges.append((span["start"], 2, 0, 0, rank, True, span["name"]))
                edges.append((span["end"], 1, 0, 0, rank, False, span["name"]))
        edges.sort(key=lambda edge: (edge[0], edge[1], edge[2], edge[3], edge[4]))
        grid = {edge[0]: _chord_grid(edge[0], origin) for edge in edges}
        grid_next = _chord_grid(next_start, origin) if next_start is not None else 0.0
        times = sorted(grid)
        by_time: dict[float, list[tuple[float, int, int, int, int, bool, str]]] = {}
        for edge in edges:
            by_time.setdefault(edge[0], []).append(edge)
        held: set[str] = set()
        for pos, moment in enumerate(times):
            group = by_time[moment]
            following = times[pos + 1] if pos + 1 < len(times) else None
            gap = 0.0
            if following is not None:
                gap = max(0.0, round(grid[following] - grid[moment], 2))
            group_has_release = any(not edge[5] for edge in group)
            # 同時 PRESS 群の間隔は末尾の hold が担う（先頭担いだと
            # 「A→A+R」の過渡が次の待ちで延び、同時開始がずれる）。
            # 同一時刻に離すものが混ざるときは、間隔を hold の WAIT へ載せず
            # 後ろの kind:wait へ一本化する（二重に待たないため）。
            hold_chunks = _split_chord_wait(gap) if not group_has_release else []
            press_edges = [edge for edge in group if edge[5]]
            last_press = press_edges[-1] if press_edges else None
            for edge in group:
                is_press = edge[5]
                target = edge[6]
                if is_press:
                    if target in held:
                        raise ValueError(
                            f"同時押しの変換で {target} の二重holdが出ました"
                            "（Keys.hold は重複を黙って捨てるため、"
                            "変換の出口で検出しています）"
                        )
                    held.add(target)
                    chunks = hold_chunks if edge == last_press else []
                    steps.append(
                        {
                            "kind": "hold",
                            "target": target,
                            "wait": chunks[0] if chunks else 0.0,
                        }
                    )
                    for chunk in chunks[1:]:
                        steps.append({"kind": "wait", "wait": chunk})
                else:
                    held.discard(target)
                    steps.append({"kind": "hold_end", "target": target})
            if group_has_release and following is not None:
                for chunk in _split_chord_wait(gap):
                    steps.append({"kind": "wait", "wait": chunk})
        # 連鎖末尾の間隔（次の成分まで）。次の成分が無いときは、記録停止
        # 時刻が分かっていれば停止までの無操作を残し、無ければ既定の待ち。
        if next_start is not None:
            tail = max(0.0, round(grid_next - grid[times[-1]], 2))
            for chunk in _split_chord_wait(tail):
                steps.append({"kind": "wait", "wait": chunk})
        elif explicit_stop:
            last_edge = max(edge[0] for edge in edges)
            steps.extend(_wait_steps(_trailing_wait(last_edge, stop_at)))
        else:
            steps.append({"kind": "wait", "wait": LAST_WAIT})
    return steps


#: スティック操作をクリップとみなす r の閾値（u8 距離）。
#: motion.DEADZONE_R と同じ意味。ここでは座標で判定する。
MOTION_DEADZONE_XY = 8.0
#: クリップ終了の無操作継続（秒）。両スティック中立かつボタン保持なしが
#: これだけ続けばクリップを閉じる。
CLIP_IDLE_S = 0.15
#: 解放用の固定の斜め座標。両軸が閾値 127 を超えるため両 tilt が返り、
#: 両軸とも解放される（ID:006 確定。中立 Direction では片軸が残る）。
RELEASE_XY = (218, 218)
