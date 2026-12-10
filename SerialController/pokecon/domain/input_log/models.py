#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""InputLog.py - シリアル送信行から入力イベントを起こしてログに出す.

Sender.writeRow() が送る1行（Keys.SendFormat.convert2str の出力）を feed() に
渡すだけで、前回の状態との差分から press / release を組み立て、押していた時間を
添えて出力する。判定材料は「実際に送った1行」だけなので、GUI・キーボード・
Python コマンドのどの経路の操作でも同じように記録できる。

表示はテンプレート文字列で組み替える。リネームツールの yyyy/mm/dd と同じ発想で、
{name} や {dur} といった差し込み欄を並べ替えれば書式が変わる。
角括弧 [...] で囲んだ範囲は、中の差し込み欄が空のときだけ丸ごと消える。
press には押下時間が無いので、[...] で括れば1つの書式で press/release を賄える。
角括弧そのものを出したいときは [[ ]] と二重にする。
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# 送信フォーマットの定義（Keys.SendFormat.convert2str と対で保つ）
# ---------------------------------------------------------------------------

BUTTON_NAMES = (
    "Button.Y",
    "Button.B",
    "Button.A",
    "Button.X",
    "Button.L",
    "Button.R",
    "Button.ZL",
    "Button.ZR",
    "Button.MINUS",
    "Button.PLUS",
    "Button.LCLICK",
    "Button.RCLICK",
    "Button.HOME",
    "Button.CAPTURE",
)

HAT_NAMES = (
    "Hat.TOP",
    "Hat.TOP_RIGHT",
    "Hat.RIGHT",
    "Hat.BTM_RIGHT",
    "Hat.BTM",
    "Hat.BTM_LEFT",
    "Hat.LEFT",
    "Hat.TOP_LEFT",
    "Hat.CENTER",
)

HAT_CENTER = 8
NEUTRAL = 128
BUTTON_SHIFT = 2  # 下位2bitは L/R スティックの変更フラグ
FLAG_R_STICK = 0x1
FLAG_L_STICK = 0x2

STICK_DEADZONE = 0.05  # これ以下の倒し量は中立とみなす（0.0〜1.0）
#: 傾けたままの向き変更をイベントにする最小角度（表示ログの既定）。
#: 軌跡記録用の InputLogger は 0 を指定し、送信行ごとの変化を残す。
CHANGE_MIN_DEG = 15.0

# 向きが同じでも倒し量がこれだけ変われば記録する（0.0〜1.0）。
# 角度だけを見ていると「真上に浅く倒す→深く倒す」が1行も出ない。
# 0 にすると倒し量の変化では記録しない（従来の挙動）。
CHANGE_MIN_MAG = 0.25

# スティックの向きを Keys.Direction の名前へ戻すための対応表。
# 角度は Keys.py の Direction.UP = 90 などと同じ定義に揃える。
DIRECTION_ANGLES = (
    ("RIGHT", 0.0),
    ("UP_RIGHT", 45.0),
    ("UP", 90.0),
    ("UP_LEFT", 135.0),
    ("LEFT", 180.0),
    ("DOWN_LEFT", -135.0),
    ("DOWN", -90.0),
    ("DOWN_RIGHT", -45.0),
)

# 8方向のいずれかとみなす許容差(度)。45度間隔の半分なので、どの角度も
# 必ずどれか1つに寄る。これを超える中間角度は名前を付けず座標で出す。
DIRECTION_SNAP_DEG = 22.5

# これ以上倒していれば「目一杯倒した」とみなす。Keys 側の既定は 1.0 で、
# 実際の送信値は丸めの都合で 0.99 程度になるため少し余裕を持たせる。
DIRECTION_FULL_MAG = 0.95

# 倒したまま向きを変え続けたとき、「回した」とみなす累積回転量(度)。
# 270度あれば、ぐるりと回す意図だったと判断してよい。これ未満は
# 「倒しながら向きを直した」程度なので、最後の向きだけを見る。
ROTATE_MIN_DEG = 270.0


# ---------------------------------------------------------------------------
# イベント
# ---------------------------------------------------------------------------

# 実時刻の型。def 行が長くなりすぎるので短い別名を用意する
# （以前は wall: float と書いてあったが実際は datetime）。
WallTime = datetime.datetime


@dataclass
class InputEvent:
    """1つの操作。press / release / change のいずれか。"""

    action: str  # PRESS / RELEASE / CHANGE
    kind: str  # button / hat / stick
    name: str  # Button.A / Hat.TOP / Stick.LEFT
    at: float  # time.perf_counter() の値
    wall: WallTime  # 実時刻
    duration: float | None = None  # RELEASE のときだけ入る（秒）
    x: int | None = None
    y: int | None = None
    deg: float | None = None
    mag: float | None = None
    raw: str = ""
    held: tuple = ()
    # 倒している間の軌跡。スティックの RELEASE でだけ入る。
    from_deg: float | None = None  # 倒し始めた向き
    max_mag: float | None = None  # その間の最大の倒し量
    turn: float | None = None  # 累積の回転量（度。+が反時計回り）
    moves: int = 0  # 向きが変わった回数


# ---------------------------------------------------------------------------
# 書式（テンプレート）
# ---------------------------------------------------------------------------

PRESETS = {
    "simple": "{time} {mark} {name}[ {dir}][ ({dur})][ ※{turn}]",
    "detail": (
        "{time:HH:mm:ss.fff} {event:<7} {name:<14}"
        "[ {dir}][ dur={dur:>7}][ deg={deg:6.1f} mag={mag:.2f}]"
        "[ held={held}][ ※{turn}]"
    ),
    "compact": "{time:mm:ss.fff} {mark} {short}[ +{dur:ms}ms]",
    "csv": (
        "{time:yyyy/MM/dd HH:mm:ss.fff},{event},{kind},{name},"
        "{dir},{dur:s.3},{deg:.1f},{turn}"
    ),
    "command": "self.press({cmd}[, duration={dur:s.2}])[  # {turn}]",
    "command_raw": "self.press({raw_cmd}[, duration={dur:s.2}])[  # {turn}]",
    "raw": "{time} {event:<7} {name} <- {raw}",
}

# プリセットごとの既定の対象イベント。press を組み立てる書式は
# 「離した時に1行」が自然なので絞る。
PRESET_ACTIONS = {"command": ("RELEASE",), "command_raw": ("RELEASE",)}

# 設定画面に出す説明。書式そのものは PRESETS が持つので、ここは用途だけ。
PRESET_LABELS = {
    "simple": "標準（時刻・記号・ボタン名・押下時間）",
    "detail": "詳細（イベント種別・角度・同時押しまで出す）",
    "compact": "簡易（短い名前とミリ秒だけ）",
    "csv": "CSV（表計算へ貼る用。カンマ区切り）",
    "command": "コマンド（self.press(...)。方向は Direction.UP に丸める）",
    "command_raw": "コマンド・座標そのまま（倒した角度と量を丸めない）",
    "raw": "生データ（送信した1行を併記。不具合調査用）",
}

# 差し込み欄の一覧。設定画面のヘルプに出す（欄名, 説明）。
# resolve() が解釈する名前と対で保つこと。
FIELD_HELP = (
    ("{time}", "時刻。{time:HH:mm:ss.fff} のように書式を付けられる"),
    ("{date}", "日付。既定は yyyy/MM/dd"),
    ("{elapsed}", "起動してからの経過時間"),
    ("{mark}", "押下 v / 解放 ^ / 変化 ~ の記号"),
    ("{event}", "PRESS / RELEASE / CHANGE"),
    ("{name}", "Button.A のような完全な名前"),
    ("{short}", "A のような短い名前。スティックは L:UP_RIGHT の形"),
    ("{dir}", "スティックを倒した向き。Direction.UP の形。ボタンでは空"),
    ("{cmd}", "press に渡せる名前。ボタンはボタン名、スティックは向き"),
    ("{raw_dir}", "倒した向きを丸めずに Direction(Stick.LEFT, 27, 0.09) 形式で"),
    ("{raw_cmd}", "{cmd} の丸めない版。実際の角度と倒し量をそのまま出す"),
    ("{turn}", "スティックを回した操作の説明。回していなければ空"),
    ("{deg2}", "倒し始めたときの向き（度）"),
    ("{kind}", "button / hat / stick の別"),
    ("{dur}", "押していた時間。解放時のみ。{dur:ms} で数値だけ"),
    ("{held}", "そのとき押しっぱなしのボタン一覧"),
    ("{count}", "同時に押している数"),
    ("{deg}", "スティックの角度（度）"),
    ("{mag}", "スティックの倒し量（0.0〜1.0）"),
    ("{x}", "スティックの X（0〜255）"),
    ("{y}", "スティックの Y（0〜255）"),
    ("{raw}", "実際に送った1行"),
)

DEFAULT_FORMAT = PRESETS["simple"]

MARKS = {"PRESS": "v", "RELEASE": "^", "CHANGE": "~"}

# --- 流量の制御 -------------------------------------------------------------
# 入力ログは1操作で press と release の2行が出る。連打やスティック操作では
# 毎秒数十行になり、同じ欄に出る他のログ（コマンドの print・システム
# メッセージ）が押し流されて読めなくなる。以下で「出す行そのもの」を減らす。

# 同じ操作がこの間隔以内に「連続して」繰り返されたら1行にまとめる（秒）。
# 間に別の操作が入った時点で集約は打ち切る（押した順を崩さないため）。
# 0 にすると集約しない。
REPEAT_WINDOW = 0.5

# まとめた行を出すまでの猶予（秒）。この時間だけ次の同じ操作を待ってから
# 「A x12」の形で出す。短すぎると集約されず、長すぎると表示が遅れて
# 「押したのにログが出ない」と見える。
REPEAT_FLUSH = 0.4

# 1秒あたりに出してよい行数の上限。超えた分は捨て、落ち着いてから
# 「... N行省略 ...」と1行で知らせる。GUI が固まるのを防ぐ最後の砦。
# 左右への高速往復は毎秒100行に達することがあり、40では6割が捨てられて
# 「正確に記録できない」状態になっていた。描画は200ms間隔でまとめて
# 行うので、200行/秒でも1回あたり40行と現実的な量に収まる。
MAX_LINES_PER_SEC = 200

_TIME_MAP = {
    "yyyy": "%Y",
    "yy": "%y",
    "MM": "%m",
    "dd": "%d",
    "HH": "%H",
    "mm": "%M",
    "ss": "%S",
}
_TIME_RE = re.compile("yyyy|yy|MM|dd|HH|mm|ss")
_FIELD_RE = re.compile(r"\{(\w+)(?::([^{}\[\]]*))?\}")
_GROUP_RE = re.compile(r"\[([^\[\]]*)\]")

_ESC_OPEN = "\x00"  # [[ の退避先。省略ブロックの解析から外すために使う
_ESC_CLOSE = "\x01"

DEFAULT_TIME_PATTERN = "HH:mm:ss.fff"
DEFAULT_DATE_PATTERN = "yyyy/MM/dd"


