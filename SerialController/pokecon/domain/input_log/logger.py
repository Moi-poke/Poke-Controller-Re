"""Stateful InputLogger diffing serial rows into collapsed/formatted log lines."""

from __future__ import annotations

import datetime
import math
import threading
import time
from collections.abc import Callable
from typing import Any

from pokecon.domain.input_log.formatter import (
    LogFormatter,
    snap_direction,
)
from pokecon.domain.input_log.models import (
    BUTTON_NAMES,
    CHANGE_MIN_DEG,
    CHANGE_MIN_MAG,
    DEFAULT_FORMAT,
    HAT_CENTER,
    HAT_NAMES,
    MAX_LINES_PER_SEC,
    NEUTRAL,
    PRESET_ACTIONS,
    REPEAT_FLUSH,
    REPEAT_WINDOW,
    STICK_DEADZONE,
    InputEvent,
    WallTime,
)
from pokecon.domain.input_log.parser import (
    parse_input_row,
    parse_legacy_row,
    parse_s_row,
)


class InputLogger:
    """送信行の差分から press / release を組み立ててログへ流す。"""

    def __init__(
        self,
        template: str = DEFAULT_FORMAT,
        emit: Callable[[str], None] | None = None,
        enabled: bool = True,
        log_stick_change: bool = False,
        deadzone: float = STICK_DEADZONE,
        actions: Any = None,
        change_min_deg: float = CHANGE_MIN_DEG,
        change_min_mag: float = CHANGE_MIN_MAG,
    ) -> None:
        self.formatter = LogFormatter(template)
        self.emit = emit if emit is not None else print
        self.enabled = enabled
        self.log_stick_change = log_stick_change
        self.deadzone = deadzone
        # CHANGE を出す最小の変化量。表示ログは既定（15度・倒し量0.25）で
        # 間引くが、軌跡記録は 0 にして送信行ごとの変化を残せる。
        self.change_min_deg = max(0.0, float(change_min_deg))
        self.change_min_mag = max(0.0, float(change_min_mag))
        self.actions: tuple[str, ...] | None = None
        # 状態を守るロック。再入不可(Lock)なので、
        # 「ロックを持ったまま _emit_limited / _write を呼ばない」
        # ことを全経路で守る（呼ぶと同じスレッドで二重取得になり固まる）。
        # 出す行はロック内で作ってリストへ溜め、抜けてから書き出す。
        # set_format より先に作る。初期化の書式設定でも錠を使うため。
        self._lock = threading.Lock()
        self.set_format(template, actions)
        self.started = time.perf_counter()

        # 連打の集約用。直前に出そうとした行と、その繰り返し回数
        self.repeat_window = REPEAT_WINDOW
        self.repeat_flush = REPEAT_FLUSH
        # 保留中の反復。キーは _collapse_key が作る
        # （スティックは向きまで含む）。値は text/count/emitted/at/seq。
        self._pending: dict[tuple, dict[str, Any]] = {}
        self._seq = 0  # 保留の登録順。出力順を押した順に保つ

        # 流量制限用。1秒ごとに出した行数を数え、超えた分は捨てる
        self.max_lines_per_sec = MAX_LINES_PER_SEC
        self._window_start = 0.0
        self._window_count = 0
        self._dropped = 0
        self._reset_state()

    # -- 設定 ---------------------------------------------------------------

    def set_format(self, template: str, actions: Any = None) -> None:
        """表示書式を差し替える。プリセット名でも生のテンプレートでもよい。

        actions に ("PRESS",) のように渡すと、その種別だけを出力する。
        省略時はプリセット既定（command は RELEASE のみ、他は全種別）に従う。
        書式と対象は feed と競合するため錠の中で替える。
        """
        with self._lock:
            self.formatter.set_template(template)
            if actions is None:
                actions = PRESET_ACTIONS.get(template)
            if isinstance(actions, str):
                actions = tuple(
                    a.strip().upper() for a in actions.split(",") if a.strip()
                )
            self.actions = tuple(actions) if actions else None

    def set_enabled(self, enabled: bool) -> None:
        """出力を止める・再開する。feed と競合するため錠の中で替える。"""
        with self._lock:
            self.enabled = bool(enabled)

    # -- 状態 ---------------------------------------------------------------

    def _reset_state(self) -> None:
        self._btn = 0
        self._hat = HAT_CENTER
        self._stick = {
            "Stick.LEFT": (NEUTRAL, NEUTRAL),
            "Stick.RIGHT": (NEUTRAL, NEUTRAL),
        }
        self._since: dict[str, float] = {}  # 押し始めた時刻 {name: perf_counter}
        # 倒している間の軌跡 {stick名: {from,last,max_mag,turn,moves}}。
        # 離した瞬間の座標は中立なので、向きはここから取り出す。
        self._track: dict[str, dict[str, Any]] = {}

    def reset(self) -> None:
        """保持している押下状態を捨てる（'end' 受信やポート再接続のとき）。

        解放イベントは集約を通さず直接書き出す。ここを通る時点で操作は
        終わっているので待つ意味が無く、保留にすると「切断したのに後から
        ログが出る」ように見える。
        """
        with self._lock:
            events = self._release_all(
                time.perf_counter(), datetime.datetime.now(), "end"
            )
            self._reset_state()
            # 溜まっていた保留を先に出し切る（順序を保つため）
            pending = self._pop_pending(list(self._pending))

        for line in pending:
            self._emit_limited(line)

        for ev in events:
            if self.actions is not None and ev.action not in self.actions:
                continue
            try:
                self._emit_limited(self.formatter.format(ev, self.started))
            except Exception:
                pass

    # -- 入口 ---------------------------------------------------------------

    def feed(self, row: str) -> None:
        """送信した1行を渡す。Sender.writeRow から毎回呼ぶ。"""
        if not self.enabled or not row:
            return
        if row.strip() == "end":
            self.reset()
            return
        with self._lock:
            events = self._diff(row.strip())
        self._output(events)

    def _output(self, events: list) -> None:
        """イベントを行にして出す。連打はまとめ、出しすぎは抑える。"""
        for ev in events:
            if self.actions is not None and ev.action not in self.actions:
                continue
            try:
                text = self.formatter.format(ev, self.started)
            except Exception:  # 表示の失敗で操作を止めない
                continue
            self._emit_collapsed(ev, text)

    @staticmethod
    def _collapse_key(ev: InputEvent) -> tuple:
        """「同じ操作の繰り返し」とみなす単位を決める。

        ボタンや十字キーは (種別, 名前) で足りるが、スティックは足りない。
        Stick.LEFT という名前は「どちらのスティックか」でしかないため、
        左右へ高速に往復させると全部が同じキーになり、『同じ操作の反復』
        と誤判定されて x5 のようにまとめられ、往復の内容が消えていた。

        そこで倒した向きを 8方向へ丸めてキーへ加える。丸めるのは、
        角度そのものを使うと1度違うだけで別キーになり、手ぶれのたびに
        1行出て集約が意味を失うため。倒し量は含めない（同じ方向で深さ
        だけ変える操作まで別扱いにすると細かすぎる）。
        """
        if ev.kind != "stick" or ev.deg is None:
            return (ev.action, ev.kind, ev.name)

        return (ev.action, ev.kind, ev.name, snap_direction(ev.deg))

    def _emit_collapsed(self, ev: InputEvent, text: str) -> None:
        """同じ操作の繰り返しだけをまとめ、初回は必ず即座に出す。

        連打すると同じ行が並び、他のログが押し流される。そこで反復は
        「A 押下 x11」の形にまとめる。ただし、まとめてよいのは同じ操作の
        繰り返しだけで、違う操作は待たせてはいけない。

        以前は初回も保留していたため、a押下→b押下→b解放→a解放のように
        別々の操作を続けた場合、どれも「反復待ち」に入ったまま画面に出ず、
        最大 repeat_flush 秒あとにまとめて現れていた。操作した瞬間に
        見えないログは、押し順を確かめる用途では使いものにならない。

        そこで「初回は即座に出し、2回目以降だけ数える」形にした。
        emitted に出した数を持たせ、確定時は未出力ぶん(count - emitted)
        だけを出す。これで初回が二重に出ることもない。

        さらに、別の操作が来た時点で他の保留をすべて確定させる。
        以前は repeat_window が過ぎるまで待っていたため、A と B を
        交互に押すと2回目以降が保留に残り、実際に押した順ではなく
        登録順であとからまとめて出ていた。
        """
        if self.repeat_window <= 0:
            self._emit_limited(text)
            return

        now = time.perf_counter()
        key = self._collapse_key(ev)
        stale = []
        with self._lock:
            slot = self._pending.get(key)
            if slot is not None and now - slot["at"] <= self.repeat_window:
                # 同じ操作の反復。ここでは出さず数だけ増やす
                slot["count"] += 1
                slot["at"] = now
                slot["text"] = text
                return

            # 間隔が空いた同じ操作は、前の分を確定してから積み直す
            if slot is not None:
                stale += self._pop_pending([key])

            self._seq += 1
            self._pending[key] = {
                "text": text,
                "count": 1,
                "emitted": 1,
                "at": now,
                "seq": self._seq,
            }
            # 別の操作が来た時点で、他の保留はすべて確定させる。
            # 時間の経過を待つと、押した順に出せなくなる。
            others = [k for k in self._pending if k != key]
            stale += self._pop_pending(others)

        for line in stale:
            self._emit_limited(line)
        self._emit_limited(text)  # 初回は待たせずに出す

    def _pop_pending(self, keys: list) -> list:
        """保留を取り出して行にする（呼び出し側でロック済み）。

        まだ出していないぶん(count - emitted)だけを出す。初回は即時に
        出してあるので、反復が無ければ何も返らない。押された順に並べたい
        ので、登録した順番(seq)で整列する。時刻ではなく連番を使うのは、
        perf_counter の分解能が粗い環境で同時刻になっても順序が保たれる
        ようにするため。
        """
        keys.sort(key=lambda k: self._pending[k]["seq"])
        lines = []
        for key in keys:
            slot = self._pending.pop(key, None)
            if slot is None:
                continue
            extra = slot["count"] - slot["emitted"]
            if extra <= 0:
                continue
            text = slot["text"]
            # 繰り返しの示し方は書式に合わせる。command 書式では
            # 「x17」ではなく pressRep(...) にしないと貼って動かない。
            lines.append(self._repeat_text(text, extra))
        return lines

    @staticmethod
    def _split_first_arg(args: str) -> tuple[str, str]:
        """引数の並びを「第1引数」と「それ以降」に分ける。

        単純に ', ' で切ると Direction(Stick.LEFT, 27, 0.09) のように
        引数自体が括弧を持つ場合に中身で切れてしまう。括弧の深さを
        数えて、いちばん外側のカンマだけを区切りとして扱う。
        """
        depth = 0
        for i, ch in enumerate(args):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == "," and depth == 0:
                return args[:i], args[i + 1 :].lstrip()
        return args, ""

    def _repeat_text(self, text: str, count: int) -> str:
        """同じ操作が続いたことを、書式に合った書き方で表す。

        既定は「... x17」。ただし command 書式のときは、その行を
        コマンドへ貼ることが目的なので、貼って動く形でなければ
        意味がない。self.press(A) を17回という意図は pressRep で
        表せるので、第1引数の直後へ回数を差し込む。

            self.press(Direction.UP, duration=0.08)
              → self.pressRep(Direction.UP, 17, duration=0.08)

        引数が括弧を含む場合（command_raw 書式）も壊さないこと。
        以前は ', ' で切っていたため
            self.press(Direction(Stick.LEFT, 27, 0.09), ...)
        が Direction(Stick.LEFT, 17, 27, 0.09) となり、角度も倒し量も
        ずれたうえ引数の数が合わず貼っても動かなかった。
        """
        if count <= 1:
            return text

        # 末尾のコメント（回した説明など）は分けておき、最後に戻す
        body, sep, comment = text.partition("  # ")
        head = "self.press("
        if not body.startswith(head) or not body.endswith(")"):
            return f"{text} x{count}"

        target, rest = self._split_first_arg(body[len(head) : -1])
        if rest:
            out = f"self.pressRep({target}, {count}, {rest})"
        else:
            out = f"self.pressRep({target}, {count})"
        return out + (sep + comment if sep else "")

    def flush(self) -> None:
        """反復が途切れた操作を確定させる。

        初回は即時に出しているので、ここで出るのは「2回目以降がある
        もの」だけ。GUI が一定間隔で呼ぶことで、連打をやめた後に
        「x11」が取り残されずに表示される。
        """
        deadline = time.perf_counter() - self.repeat_flush
        with self._lock:
            keys = [k for k, v in self._pending.items() if v["at"] <= deadline]
            lines = self._pop_pending(keys)
        for line in lines:
            self._emit_limited(line)

    def _emit_limited(self, text: str) -> None:
        """1秒あたりの行数を制限して出す。

        集約しても、次々に別の操作が来る場合は行数が減らない。GUI が
        描画で詰まると操作そのものが重くなるため、上限を超えた分は捨てて
        件数だけ覚えておき、落ち着いたところで「N行省略」と1行で伝える。
        """
        now = time.perf_counter()
        with self._lock:
            if now - self._window_start >= 1.0:
                dropped, self._dropped = self._dropped, 0
                self._window_start = now
                self._window_count = 0
            else:
                dropped = 0

            over = self._window_count >= self.max_lines_per_sec
            if self.max_lines_per_sec > 0 and over:
                self._dropped += 1
                return
            self._window_count += 1

        if dropped:
            self._write(f"... 入力ログ {dropped} 行省略 ...")
        self._write(text)

    def _write(self, text: str) -> None:
        """実際の出力。emit の失敗で操作を止めない。"""
        try:
            self.emit(text)
        except Exception:
            pass

    # -- 解析 ---------------------------------------------------------------

    def _parse_s_row(self, row: str) -> tuple[Any, ...] | None:
        return parse_s_row(row)

    def _parse_legacy(self, row: str) -> tuple[Any, ...] | None:
        return parse_legacy_row(row, self._stick)

    def _parse(self, row: str) -> tuple[Any, ...] | None:
        return parse_input_row(row, self._stick)

    def _diff(self, row: str) -> list:
        parsed = self._parse(row)
        if parsed is None:
            return []
        btn, hat, lx, ly, rx, ry = parsed
        now, wall = time.perf_counter(), datetime.datetime.now()
        events = []
        events += self._diff_buttons(btn, now, wall, row)
        events += self._diff_hat(hat, now, wall, row)
        events += self._diff_stick("Stick.LEFT", lx, ly, now, wall, row)
        events += self._diff_stick("Stick.RIGHT", rx, ry, now, wall, row)
        held = self._held_names()
        for ev in events:
            ev.held = held
        return events

    def _held_names(self) -> tuple:
        return tuple(sorted(self._since))

    def _make(
        self,
        action: str,
        kind: str,
        name: str,
        now: float,
        wall: WallTime,
        row: str,
        **kw: Any,
    ) -> InputEvent:
        return InputEvent(
            action=action, kind=kind, name=name, at=now, wall=wall, raw=row, **kw
        )

    def _press(
        self, kind: str, name: str, now: float, wall: WallTime, row: str, **kw: Any
    ) -> InputEvent:
        self._since[name] = now
        return self._make("PRESS", kind, name, now, wall, row, **kw)

    def _release(
        self, kind: str, name: str, now: float, wall: WallTime, row: str, **kw: Any
    ) -> InputEvent:
        since = self._since.pop(name, None)
        duration = None if since is None else now - since
        return self._make(
            "RELEASE", kind, name, now, wall, row, duration=duration, **kw
        )

    def _diff_buttons(self, btn: int, now: float, wall: WallTime, row: str) -> list:
        changed = btn ^ self._btn
        self._btn = btn
        if not changed:
            return []
        events = []
        for i, name in enumerate(BUTTON_NAMES):
            bit = 1 << i
            if not changed & bit:
                continue
            if btn & bit:
                events.append(self._press("button", name, now, wall, row))
            else:
                events.append(self._release("button", name, now, wall, row))
        return events

    def _diff_hat(self, hat: int, now: float, wall: WallTime, row: str) -> list:
        if hat == self._hat:
            return []
        before, self._hat = self._hat, hat
        events = []
        if before != HAT_CENTER:
            events.append(self._release("hat", HAT_NAMES[before], now, wall, row))
        if hat != HAT_CENTER:
            events.append(self._press("hat", HAT_NAMES[hat], now, wall, row))
        return events

    def _diff_stick(
        self, name: str, x: int, y: int, now: float, wall: WallTime, row: str
    ) -> list:
        """スティックの変化を press / release / change に振り分ける。

        倒している間は「軌跡」を貯める。マウス操作では倒したまま向きが
        変わり続けるため、離した瞬間の値（中立）だけを見ると、どちらへ
        倒していたのかが完全に失われる。実機で self.press(Stick.LEFT)
        としか出なかったのはこれが原因。

        貯めるのは4つだけにする。押し始めの向き・直前の向き・最大の
        倒し量・累積の回転量。全部の点を持つとメモリも表示も膨れるうえ、
        ログとして知りたいのは「どこからどこへ、どれだけ回したか」に
        尽きるため。
        """
        before = self._stick[name]
        if before == (x, y):
            return []
        self._stick[name] = (x, y)
        was = self._tilted(*before)
        is_now = self._tilted(x, y)
        deg, mag = self.angle(x, y)

        if is_now and not was:
            self._track[name] = {
                "from": deg,
                "last": deg,
                "max_mag": mag,
                "turn": 0.0,
                "moves": 0,
                # CHANGE の比較基準。押し始めの値から始める
                "emit_deg": deg,
                "emit_mag": mag,
            }
            return [
                self._press("stick", name, now, wall, row, x=x, y=y, deg=deg, mag=mag)
            ]

        if was and not is_now:
            # 離した。座標は中立なので、軌跡から「倒していた向き」を渡す
            track = self._track.pop(name, None)
            if track is None:
                last_deg, max_mag, turn, moves = None, None, None, 0
            else:
                last_deg = track["last"]
                max_mag = track["max_mag"]
                turn = track["turn"]
                moves = track["moves"]
            return [
                self._release(
                    "stick",
                    name,
                    now,
                    wall,
                    row,
                    x=x,
                    y=y,
                    deg=last_deg,
                    mag=max_mag,
                    from_deg=None if track is None else track["from"],
                    max_mag=max_mag,
                    turn=turn,
                    moves=moves,
                )
            ]

        if was and is_now:
            track = self._track.get(name)
            if track is not None:
                # 最短回りの差分を足していく。+180/-180 をまたいでも
                # 一気に 350 度回ったことにならないようにするため。
                step = (deg - track["last"] + 180.0) % 360.0 - 180.0
                track["turn"] += step
                track["last"] = deg
                track["max_mag"] = max(track["max_mag"], mag)
                track["moves"] += 1
            if not self.log_stick_change:
                return []

            # 前回「記録した」ときからの差で見る。直前の1行との差だと、
            # ゆっくり動かしたとき1回ぶんが常に閾値未満になり、どれだけ
            # 動かしても永久に記録されない。基準は押し始めの値から始まり、
            # 1行出すたびに更新する。
            base = track if track is not None else {}
            fallback = self.angle(*before)
            last_deg = base.get("emit_deg", fallback[0])
            last_mag = base.get("emit_mag", fallback[1])

            gap = abs((deg - last_deg + 180.0) % 360.0 - 180.0)
            # 倒し量だけが変わる操作（真上に浅く→深く）も拾う。
            # 角度だけを見ていると、この間ずっと1行も出なかった。
            mag_gap = abs(mag - last_mag)
            turned = gap >= self.change_min_deg
            pushed = self.change_min_mag > 0 and mag_gap >= self.change_min_mag
            if turned or pushed:
                if track is not None:
                    track["emit_deg"] = deg
                    track["emit_mag"] = mag
                return [
                    self._make(
                        "CHANGE",
                        "stick",
                        name,
                        now,
                        wall,
                        row,
                        x=x,
                        y=y,
                        deg=deg,
                        mag=mag,
                        from_deg=base.get("from"),
                        max_mag=base.get("max_mag"),
                        turn=base.get("turn"),
                        moves=base.get("moves", 0),
                    )
                ]
        return []

    def _tilted(self, x: int, y: int) -> bool:
        return self.angle(x, y)[1] > self.deadzone

    @staticmethod
    def angle(x: int, y: int) -> tuple[float, float]:
        """送信値 (x, y) から角度[度]と倒し量[0-1]を求める。

        受け取るのは「実際にシリアルへ送った値」であって、Direction が
        内部で持つ値ではない。この2つは y の向きが逆になっている。

        Keys.Direction は数学の座標系で作る（上が +90度）:
            dir.y = 127.5*sin(角度) + 127.5   → UP のとき 255
        ところが SendFormat.setAnyDirection が送信時に反転する:
            format['ly'] = 255 - dir.y        → UP のとき 0
        つまり送信値は画面座標系（上が小さい）。ここへ来るのは後者なので、
        dy = NEUTRAL - y として上を正に戻す。

        2026/08/08 に一度 dy = y - NEUTRAL へ変えたが、これは誤り。
        Direction 側の定義だけを見て、SendFormat の反転を見落としていた。
        実機で「上に入れたのに Direction.DOWN と出る／左右は正しい」
        という形で表面化した（y だけ反転するので左右は影響を受けない）。
        """
        dx, dy = x - NEUTRAL, NEUTRAL - y
        deg = math.degrees(math.atan2(dy, dx))
        mag = min(math.hypot(dx, dy) / NEUTRAL, 1.0)
        return deg, mag

    def _release_all(self, now: float, wall: WallTime, row: str) -> list:
        """押しっぱなしの操作をすべて解放イベントにする。

        'end' 受信や切断のときに呼ぶ。ここで出さないと、次に接続した
        ときまで「押したまま」の状態が残り、最初の release の押下時間が
        異常な値になる。
        """
        events = []
        for name in sorted(self._since):
            if name.startswith("Button."):
                kind = "button"
            elif name.startswith("Hat."):
                kind = "hat"
            else:
                kind = "stick"
            events.append(self._release(kind, name, now, wall, row))
        return events
