"""Formatting helpers, LogFormatter, and sample preview for InputLog."""

from __future__ import annotations

import datetime
import re
import time
from typing import Any

from pokecon.domain.input_log.models import (
    DEFAULT_DATE_PATTERN,
    DEFAULT_FORMAT,
    DEFAULT_TIME_PATTERN,
    DIRECTION_ANGLES,
    DIRECTION_FULL_MAG,
    DIRECTION_SNAP_DEG,
    MARKS,
    PRESETS,
    ROTATE_MIN_DEG,
    _ESC_CLOSE,
    _ESC_OPEN,
    _FIELD_RE,
    _GROUP_RE,
    _TIME_MAP,
    _TIME_RE,
    InputEvent,
    WallTime,
)


def format_time(wall: WallTime, pattern: str) -> str:
    """yyyy/MM/dd HH:mm:ss.fff 形式のパターンを実際の文字列にする。"""
    if not pattern:
        pattern = DEFAULT_TIME_PATTERN
    if "%" in pattern:
        return wall.strftime(pattern)
    # fff は strftime に無いので、先に実数字へ置き換えてしまう
    pattern = pattern.replace("fff", "{:03d}".format(wall.microsecond // 1000))
    return wall.strftime(_TIME_RE.sub(lambda m: _TIME_MAP[m.group(0)], pattern))


_ALIGN_RE = re.compile(r"^(.?[<>^])?(\d+)$")


def _event_mag(ev: InputEvent) -> float | None:
    """その行に書くべき倒し量を選ぶ。

    RELEASE は離した瞬間の座標が中立なので、倒していた間の最大を使う。
    PRESS / CHANGE は「その瞬間」の値がそのまま入っているのでそちらを
    使う。ここを一律に max_mag にすると、一度深く倒してから浅くした
    直後の CHANGE が、実際より深い値で出てしまう。
    """
    if ev.action == "RELEASE" and ev.max_mag is not None:
        return ev.max_mag
    return ev.mag if ev.mag is not None else ev.max_mag


def snap_direction(deg: float | None) -> str:
    """角度を8方向のうち最も近いものの名前へ丸める。

    向きの判定は「表示名を作る」「集約の単位を決める」の2か所で要る。
    同じ計算を両方に書くと、丸め方を変えたとき片方だけ直す事故が起きる
    ので、ここへ集約する。返すのは RIGHT / UP_LEFT のような素の名前で、
    Direction. や R_ の接頭辞は呼び出し側が付ける。
    """
    if deg is None:
        return ""
    best, gap = "", 360.0
    for label, base in DIRECTION_ANGLES:
        diff = abs((deg - base + 180.0) % 360.0 - 180.0)
        if diff < gap:
            best, gap = label, diff
    return best


def direction_gap(deg: float | None) -> float:
    """snap_direction が選んだ向きから、実際の角度が何度ずれているか。"""
    if deg is None:
        return 360.0
    label = snap_direction(deg)
    for name, base in DIRECTION_ANGLES:
        if name == label:
            return abs((deg - base + 180.0) % 360.0 - 180.0)
    return 360.0


def direction_raw(ev: InputEvent) -> str:
    """スティックの向きを、8方向へ寄せずに Direction(...) の形で返す。

    direction_name() は「目一杯・8方向に近い」ときだけ Direction.UP の
    ような名前へ丸める。読むぶんには分かりやすいが、実際に倒した角度と
    倒し量は失われる。手ぶれや微妙な傾きまで含めて、操作をそのまま
    再現したいときはこちらを使う。

        Direction.UP
          → Direction(Stick.LEFT, 90, 1.00)

    どちらも Keys.Direction の引数そのままなので、貼れば動く。
    書式の {raw_dir} / {raw_cmd} から呼ばれる。
    """
    if ev.kind != "stick":
        return ""
    mag = _event_mag(ev)
    if ev.deg is None or not mag:
        return ""
    return f"Direction({ev.name}, {ev.deg:.0f}, {mag:.2f})"


def direction_name(ev: InputEvent) -> str:
    """スティックの向きを Keys.Direction の書き方へ戻す。

    Stick.LEFT / Stick.RIGHT は「どちらのスティックか」でしかなく、
    どちらへ倒したかを持たない。そのままログに出しても情報が無く、
    self.press(Stick.LEFT) は Keys に無い書き方なので貼っても動かない。
    実際に押せる名前（Direction.UP など）へ直す。

    離した瞬間の座標は中立(128,128)なので、その値をそのまま使うと
    向きが失われる。RELEASE では「離す直前に倒していた向き」を
    _diff_stick が入れてくるので、そちらを見る。

    8方向のどれにも寄らない角度や、途中までしか倒していない場合は、
    Direction(Stick.LEFT, 30, 0.6) の形で組み立てて返す。こちらも
    Keys.Direction の引数そのままなので、コピーすれば動く。
    """
    if ev.kind != "stick":
        return ""
    # 倒し量の選び方は _event_mag に集約している（RELEASE は最大値、
    # PRESS / CHANGE はその瞬間の値）。
    mag = _event_mag(ev)
    if ev.deg is None or not mag:
        return ""
    # 丸め方は snap_direction / direction_gap に集約している。
    prefix = "R_" if ev.name.endswith("RIGHT") else ""
    label = snap_direction(ev.deg)
    if direction_gap(ev.deg) <= DIRECTION_SNAP_DEG and mag >= DIRECTION_FULL_MAG:
        return f"Direction.{prefix}{label}"

    # 8方向に寄らない中間や半倒し。丸めない形と同じなので使い回す。
    return direction_raw(ev)


def short_name(ev: InputEvent) -> str:
    """短い表示名。スティックは「どちら側＋倒した向き」にする。

    単に name の末尾を取ると Stick.LEFT が "LEFT" になり、左スティックを
    右上へ倒しても "LEFT" と出る。左へ倒したと読めてしまい、短い書式
    （compact）ではこれが唯一の手がかりなので誤読が避けられない。

        Stick.LEFT を右上へ  → L:UP_RIGHT
        Stick.RIGHT を上へ   → R:UP
        倒していない/不明     → L（向きが取れないときは側だけ）

    ボタンと十字キーは従来どおり末尾を返す（Button.A → A）。
    """
    tail = ev.name.split(".")[-1]
    if ev.kind != "stick":
        return tail
    side = "R" if ev.name.endswith("RIGHT") else "L"
    label = snap_direction(ev.deg) if _event_mag(ev) else ""
    return f"{side}:{label}" if label else side


def is_rotation(ev: InputEvent) -> bool:
    """倒したままぐるりと回した操作かどうか。"""
    return bool(ev.turn is not None and abs(ev.turn) >= ROTATE_MIN_DEG)


def rotation_text(ev: InputEvent) -> str:
    """回した操作を1行の説明にする。回していなければ空。

    1周回す操作は、どの Direction 1つでも表せない。press を並べて
    再現するものでもないので、何をしたのかが分かる説明を残す。
    """
    if not is_rotation(ev) or ev.turn is None:
        return ""
    turns = abs(ev.turn) / 360.0
    way = "反時計回り" if ev.turn > 0 else "時計回り"
    return f"{ev.name} を{way}に {turns:.1f}周（{ev.from_deg:.0f}°→{ev.deg:.0f}°）"


def command_target(ev: InputEvent) -> str:
    """press に渡せる形の名前を返す（ボタン・十字キーはそのまま）。"""
    if ev.kind == "stick":
        return direction_name(ev)
    return ev.name


def command_raw_target(ev: InputEvent) -> str:
    """press に渡せる形の名前を返す（スティックは丸めずに座標で）。

    command_target() との違いはスティックだけ。8方向の名前へ寄せず、
    実際に倒した角度と倒し量をそのまま Direction(...) で出す。
    """
    if ev.kind == "stick":
        return direction_raw(ev)
    return ev.name


def format_duration(seconds: float | None, spec: str) -> str:
    """押下時間を書式に従って文字列にする。None なら空文字。

    spec は ms / s / s.2 / ms.1 / auto のほか、'>7' のような桁揃えだけの指定も
    受け付ける（その場合は auto の結果を指定幅に寄せる）。
    """
    if seconds is None:
        return ""
    align = _ALIGN_RE.match(spec) if spec else None
    if align:  # 桁揃えのみ。中身は auto で作る
        return format(format_duration(seconds, ""), spec)
    if not spec or spec == "auto":
        if seconds < 1.0:
            return "{:.0f}ms".format(seconds * 1000)
        return "{:.2f}s".format(seconds)
    if spec == "ms":
        return "{:.0f}".format(seconds * 1000)
    if spec == "s":
        return "{:.3f}".format(seconds)
    if spec.startswith("s."):
        try:
            return "{:.{}f}".format(seconds, int(spec[2:]))
        except (TypeError, ValueError):
            return "{:.2f}s".format(seconds)
    if spec.startswith("ms."):
        try:
            return "{:.{}f}".format(seconds * 1000, int(spec[3:]))
        except (TypeError, ValueError):
            return "{:.0f}ms".format(seconds * 1000)
    try:
        return format(seconds, spec)
    except (TypeError, ValueError):
        return str(seconds)


def _unescape(text: str) -> str:
    """退避しておいた [[ ]] を本来の角括弧へ戻す。"""
    return text.replace(_ESC_OPEN, "[").replace(_ESC_CLOSE, "]")


def _fmt(value: Any, spec: str) -> str:
    """None は空文字、それ以外は書式指定に従って文字列化する。"""
    if value is None:
        return ""
    return format(value, spec) if spec else str(value)


class LogFormatter:
    """テンプレート文字列を1度だけ解析し、イベントを行文字列にする。"""

    def __init__(self, template: str = DEFAULT_FORMAT) -> None:
        self.set_template(template)

    def set_template(self, template: str) -> None:
        """プリセット名またはテンプレート文字列を設定する。"""
        self.template = PRESETS.get(template, template)
        escaped = self.template.replace("[[", _ESC_OPEN).replace("]]", _ESC_CLOSE)
        self._segments = self._compile(escaped)

    def _compile(self, template: str) -> list:
        """[ ] の省略ブロックと { } の差し込み欄に分解する。"""
        segments = []
        pos = 0
        for group in _GROUP_RE.finditer(template):
            if group.start() > pos:
                head = template[pos : group.start()]
                segments.append((False, self._split_fields(head)))
            segments.append((True, self._split_fields(group.group(1))))
            pos = group.end()
        if pos < len(template):
            segments.append((False, self._split_fields(template[pos:])))
        return segments

    @staticmethod
    def _split_fields(text: str) -> list[str | tuple[str, str]]:
        """文字列を「素の文字」と「(欄名, 書式)」の並びにする。"""
        parts: list[str | tuple[str, str]] = []
        pos = 0
        for m in _FIELD_RE.finditer(text):
            if m.start() > pos:
                parts.append(_unescape(text[pos : m.start()]))
            parts.append((m.group(1), m.group(2) or ""))
            pos = m.end()
        if pos < len(text):
            parts.append(_unescape(text[pos:]))
        return parts

    def format(self, ev: InputEvent, started: float) -> str:
        """イベント1件をテンプレートに流し込む。"""
        out = []
        for optional, parts in self._segments:
            text, filled, has_field = [], False, False
            for part in parts:
                if isinstance(part, str):
                    text.append(part)
                    continue
                has_field = True
                value = self.resolve(ev, started, part[0], part[1])
                if value:
                    filled = True
                text.append(value)
            if optional and has_field and not filled:
                continue  # 中身が空の [ ] ブロックは丸ごと落とす
            out.append("".join(text))
        return "".join(out)

    @staticmethod
    def resolve(ev: InputEvent, started: float, name: str, spec: str) -> str:
        """差し込み欄1つを文字列にする。未知の欄名はそのまま返して気づけるようにする。"""
        if name == "time":
            return format_time(ev.wall, spec or DEFAULT_TIME_PATTERN)
        if name == "date":
            return format_time(ev.wall, spec or DEFAULT_DATE_PATTERN)
        if name == "elapsed":
            return format_duration(ev.at - started, spec)
        if name in ("dur", "duration"):
            return format_duration(ev.duration, spec)
        if name in ("event", "action"):
            return _fmt(ev.action, spec)
        if name == "mark":
            return _fmt(MARKS.get(ev.action, "?"), spec)
        if name == "name":
            return _fmt(ev.name, spec)
        if name == "short":
            return _fmt(short_name(ev), spec)
        if name == "dir":
            return _fmt(direction_name(ev) or None, spec)
        if name == "cmd":
            return _fmt(command_target(ev) or None, spec)
        if name == "raw_dir":
            return _fmt(direction_raw(ev) or None, spec)
        if name == "raw_cmd":
            return _fmt(command_raw_target(ev) or None, spec)
        if name == "turn":
            return _fmt(rotation_text(ev) or None, spec)
        if name == "deg2":
            return _fmt(ev.from_deg, spec)
        if name == "kind":
            return _fmt(ev.kind, spec)
        if name == "raw":
            return _fmt(ev.raw, spec)
        if name == "held":
            return _fmt(", ".join(ev.held) if ev.held else None, spec)
        if name == "count":
            return _fmt(len(ev.held), spec)
        if name == "deg":
            return _fmt(ev.deg, spec)
        if name == "mag":
            return _fmt(ev.mag, spec)
        if name == "x":
            return _fmt(ev.x, spec)
        if name == "y":
            return _fmt(ev.y, spec)
        return "{" + name + "}"


# ---------------------------------------------------------------------------
# 書式の下見（設定画面用）
# ---------------------------------------------------------------------------


def sample_events() -> list[InputEvent]:
    """書式の見本を作るための、決め打ちのイベント列を返す。

    設定画面で「この書式だとこう出る」を見せるために使う。実機の操作を
    待たずに確かめられるよう、押下・解放・十字キー・スティックの4種を
    ひと通り含める。時刻に実時刻を使うのは、{time} の書式指定をその場で
    試せるようにするため。
    """
    now = time.perf_counter()
    wall = datetime.datetime.now()
    raw = "0x0004 8 80 80 80 80"
    return [
        InputEvent(
            "PRESS", "button", "Button.A", now, wall, raw=raw, held=("Button.A",)
        ),
        InputEvent(
            "RELEASE",
            "button",
            "Button.A",
            now + 0.082,
            wall,
            duration=0.082,
            raw=raw,
            held=(),
        ),
        InputEvent(
            "PRESS", "hat", "Hat.TOP", now + 0.20, wall, raw=raw, held=("Hat.TOP",)
        ),
        InputEvent(
            "RELEASE",
            "stick",
            "Stick.LEFT",
            now + 1.35,
            wall,
            duration=1.35,
            x=128,
            y=128,
            deg=90.0,
            mag=1.0,
            max_mag=1.0,
            from_deg=90.0,
            turn=0.0,
            raw=raw,
            held=(),
        ),
        # マウスで1周回した例。Direction 1つでは表せない操作
        InputEvent(
            "RELEASE",
            "stick",
            "Stick.LEFT",
            now + 2.10,
            wall,
            duration=0.71,
            x=128,
            y=128,
            deg=177.0,
            mag=1.0,
            max_mag=1.0,
            from_deg=15.0,
            turn=523.0,
            moves=15,
            raw=raw,
            held=(),
        ),
    ]


def preview_lines(template: str, actions: Any = None) -> list[str]:
    """テンプレートを見本イベントに当てて、出力される行を返す。

    設定画面はこれを呼ぶだけでよい。書式が壊れていても例外を投げず、
    その旨を1行返す。入力の途中は必ず壊れた状態を通るので、打つたびに
    例外が飛ぶと使いものにならない。
    """
    try:
        formatter = LogFormatter(template)
        started = time.perf_counter()
        wanted = tuple(actions) if actions else None
        return [
            formatter.format(ev, started)
            for ev in sample_events()
            if wanted is None or ev.action in wanted
        ]
    except Exception as e:
        return [f"(この書式は使えません: {e})"]


# ---------------------------------------------------------------------------
# 差分の検出とログ出力
# ---------------------------------------------------------------------------


