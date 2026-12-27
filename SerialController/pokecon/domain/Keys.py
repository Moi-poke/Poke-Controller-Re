#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import math
import time
from collections import OrderedDict
from enum import Enum, IntEnum, IntFlag, auto
from logging import DEBUG, NullHandler, getLogger
from typing import Any, ClassVar

from pokecon.domain.serial import encoding
from pokecon.domain.serial.input_facade import InputFacade


class Button(IntFlag):
    Y = auto()
    B = auto()
    A = auto()
    X = auto()
    L = auto()
    R = auto()
    ZL = auto()
    ZR = auto()
    MINUS = auto()
    PLUS = auto()
    LCLICK = auto()
    RCLICK = auto()
    HOME = auto()
    CAPTURE = auto()


class Hat(IntEnum):
    TOP = 0
    TOP_RIGHT = 1
    RIGHT = 2
    BTM_RIGHT = 3
    BTM = 4
    BTM_LEFT = 5
    LEFT = 6
    TOP_LEFT = 7
    CENTER = 8


class Stick(Enum):
    LEFT = auto()
    RIGHT = auto()


class Tilt(Enum):
    UP = auto()
    RIGHT = auto()
    DOWN = auto()
    LEFT = auto()
    R_UP = auto()
    R_RIGHT = auto()
    R_DOWN = auto()
    R_LEFT = auto()


# direction value definitions
MIN_VAL = 0
CENTER = 128
MAX_VAL = 255


# serial format
class SendFormat:
    def __init__(self) -> None:
        self._logger = getLogger(__name__)
        self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        # This format structure needs to be the same as the one written in Joystick.c
        self.format: OrderedDict[str, Any] = OrderedDict(
            [
                ("btn", 0),  # send bit array for buttons
                ("hat", Hat.CENTER),
                ("lx", CENTER),
                ("ly", CENTER),
                ("rx", CENTER),
                ("ry", CENTER),
            ]
        )

        self.L_stick_changed = False
        self.R_stick_changed = False
        self.Hat_pos = Hat.CENTER

    def setButton(self, btns: list[Any]) -> None:
        for btn in btns:
            self.format["btn"] |= btn

    def unsetButton(self, btns: list[Any]) -> None:
        for btn in btns:
            self.format["btn"] &= ~btn

    def resetAllButtons(self) -> None:
        self.format["btn"] = 0

    def setHat(self, btns: list[Any]) -> None:
        # self._logger.debug(btns)
        if not btns:
            self.format["hat"] = self.Hat_pos
        else:
            self.Hat_pos = btns[0]
            self.format["hat"] = btns[0]  # takes only first element

    def unsetHat(self) -> None:
        # if self.Hat_pos is not Hat.CENTER:
        self.Hat_pos = Hat.CENTER
        self.format["hat"] = self.Hat_pos

    def setAnyDirection(self, dirs: list[Any]) -> None:
        for dir in dirs:
            if dir.stick == Stick.LEFT:
                if self.format["lx"] != dir.x or self.format["ly"] != 255 - dir.y:
                    self.L_stick_changed = True

                self.format["lx"] = dir.x
                self.format["ly"] = 255 - dir.y  # NOTE: y axis directs under
            elif dir.stick == Stick.RIGHT:
                if self.format["rx"] != dir.x or self.format["ry"] != 255 - dir.y:
                    self.R_stick_changed = True

                self.format["rx"] = dir.x
                self.format["ry"] = 255 - dir.y

    def unsetDirection(self, dirs: list[Any]) -> None:
        if Tilt.UP in dirs or Tilt.DOWN in dirs:
            self.format["ly"] = CENTER
            self.format["lx"] = self.fixOtherAxis(self.format["lx"])
            self.L_stick_changed = True
        if Tilt.RIGHT in dirs or Tilt.LEFT in dirs:
            self.format["lx"] = CENTER
            self.format["ly"] = self.fixOtherAxis(self.format["ly"])
            self.L_stick_changed = True
        if Tilt.R_UP in dirs or Tilt.R_DOWN in dirs:
            self.format["ry"] = CENTER
            self.format["rx"] = self.fixOtherAxis(self.format["rx"])
            self.R_stick_changed = True
        if Tilt.R_RIGHT in dirs or Tilt.R_LEFT in dirs:
            self.format["rx"] = CENTER
            self.format["ry"] = self.fixOtherAxis(self.format["ry"])
            self.R_stick_changed = True

    # Use this to fix an either tilt to max when the other axis sets to 0
    def fixOtherAxis(self, fix_target: int) -> int:
        if fix_target == CENTER:
            return CENTER
        else:
            return 0 if fix_target < CENTER else 255

    def resetAllDirections(self) -> None:
        self.format["lx"] = CENTER
        self.format["ly"] = CENTER
        self.format["rx"] = CENTER
        self.format["ry"] = CENTER
        self.L_stick_changed = True
        self.R_stick_changed = True
        self.Hat_pos = Hat.CENTER

    def convert2str(self) -> str:
        # 行の組み立ては encoding.format_legacy_row へ寄せる。
        # Sender._buildRow も同じ関数を通すので、両者が食い違う余地が無い。
        row: str = encoding.format_legacy_row(
            self.format["btn"],
            self.format["hat"],
            self.format["lx"],
            self.format["ly"],
            self.format["rx"],
            self.format["ry"],
            self.L_stick_changed,
            self.R_stick_changed,
        )

        self.L_stick_changed = False
        self.R_stick_changed = False

        return row


# This class handle L stick and R stick at any angles
class Direction:
    # よく使う向きの定義済み実体。実体はクラス定義の直後で代入する。
    UP: ClassVar[Direction]
    RIGHT: ClassVar[Direction]
    DOWN: ClassVar[Direction]
    LEFT: ClassVar[Direction]
    UP_RIGHT: ClassVar[Direction]
    DOWN_RIGHT: ClassVar[Direction]
    DOWN_LEFT: ClassVar[Direction]
    UP_LEFT: ClassVar[Direction]
    R_UP: ClassVar[Direction]
    R_RIGHT: ClassVar[Direction]
    R_DOWN: ClassVar[Direction]
    R_LEFT: ClassVar[Direction]
    R_UP_RIGHT: ClassVar[Direction]
    R_DOWN_RIGHT: ClassVar[Direction]
    R_DOWN_LEFT: ClassVar[Direction]
    R_UP_LEFT: ClassVar[Direction]

    def __init__(
        self,
        stick: Stick,
        angle: float | tuple[int, int],
        magnification: float = 1.0,
        isDegree: bool = True,
        showName: str | None = None,
    ) -> None:
        self._logger = getLogger(__name__)
        self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        self.stick = stick
        self.angle_for_show = angle
        self.showName = showName
        if magnification > 1.0:
            self.mag = 1.0
        elif magnification < 0:
            self.mag = 0.0
        else:
            self.mag = magnification

        if isinstance(angle, tuple):
            # assuming (X, Y)
            self.x = angle[0]
            self.y = angle[1]
            self.showName = "(" + str(self.x) + ", " + str(self.y) + ")"
            # GUI（print）には出さない。座標指定のたびに出るとログ欄が埋まる。
            # ファイル側にだけ残す。
            self._logger.debug(f"押し込み量 {self.showName}")
        else:
            angle = math.radians(angle) if isDegree else angle

            # We set stick X and Y from 0 to 255, so they are calculated as below.
            # X = 127.5*cos(theta) + 127.5
            # Y = 127.5*sin(theta) + 127.5
            self.x = math.ceil(127.5 * math.cos(angle) * self.mag + 127.5)
            self.y = math.floor(127.5 * math.sin(angle) * self.mag + 127.5)

    def __repr__(self) -> str:
        if self.showName:
            return "<{}, {}>".format(self.stick, self.showName)
        else:
            return "<{}, {}[deg]>".format(self.stick, self.angle_for_show)

    def __eq__(self, other: object) -> bool:
        if type(other) is not Direction:
            return False

        if self.stick == other.stick and self.angle_for_show == other.angle_for_show:
            return True
        else:
            return False

    def getTilting(self) -> list[Any]:
        tilting = []
        if self.stick == Stick.LEFT:
            if self.x < CENTER:
                tilting.append(Tilt.LEFT)
            elif self.x > CENTER:
                tilting.append(Tilt.RIGHT)

            if self.y < CENTER - 1:
                tilting.append(Tilt.DOWN)
            elif self.y > CENTER - 1:
                tilting.append(Tilt.UP)
        elif self.stick == Stick.RIGHT:
            if self.x < CENTER:
                tilting.append(Tilt.R_LEFT)
            elif self.x > CENTER:
                tilting.append(Tilt.R_RIGHT)

            if self.y < CENTER - 1:
                tilting.append(Tilt.R_DOWN)
            elif self.y > CENTER - 1:
                tilting.append(Tilt.R_UP)
        return tilting


# Left stick for ease of use
Direction.UP = Direction(Stick.LEFT, 90, showName="UP")
Direction.RIGHT = Direction(Stick.LEFT, 0, showName="RIGHT")
Direction.DOWN = Direction(Stick.LEFT, -90, showName="DOWN")
Direction.LEFT = Direction(Stick.LEFT, -180, showName="LEFT")
Direction.UP_RIGHT = Direction(Stick.LEFT, 45, showName="UP_RIGHT")
Direction.DOWN_RIGHT = Direction(Stick.LEFT, -45, showName="DOWN_RIGHT")
Direction.DOWN_LEFT = Direction(Stick.LEFT, -135, showName="DOWN_LEFT")
Direction.UP_LEFT = Direction(Stick.LEFT, 135, showName="UP_LEFT")
# Right stick for ease of use
Direction.R_UP = Direction(Stick.RIGHT, 90, showName="UP")
Direction.R_RIGHT = Direction(Stick.RIGHT, 0, showName="RIGHT")
Direction.R_DOWN = Direction(Stick.RIGHT, -90, showName="DOWN")
Direction.R_LEFT = Direction(Stick.RIGHT, -180, showName="LEFT")
Direction.R_UP_RIGHT = Direction(Stick.RIGHT, 45, showName="UP_RIGHT")
Direction.R_DOWN_RIGHT = Direction(Stick.RIGHT, -45, showName="DOWN_RIGHT")
Direction.R_DOWN_LEFT = Direction(Stick.RIGHT, -135, showName="DOWN_LEFT")
Direction.R_UP_LEFT = Direction(Stick.RIGHT, 135, showName="UP_LEFT")


class _SenderPostureFormatView:
    """Sender の現在姿勢を SendFormat 互換の読み取り専用ビューとして返す。"""

    def __init__(self, ser: Any) -> None:
        self._ser = ser

    @property
    def format(self) -> OrderedDict[str, Any]:
        p = self._ser.getPosture()
        return OrderedDict(
            [
                ("btn", int(p["btn"])),
                ("hat", Hat(int(p["hat"]))),
                ("lx", int(p["lx"])),
                ("ly", int(p["ly"])),
                ("rx", int(p["rx"])),
                ("ry", int(p["ry"])),
            ]
        )

    @property
    def Hat_pos(self) -> Hat:
        p = self._ser.getPosture()
        return Hat(int(p["hat"]))

    @property
    def L_stick_changed(self) -> bool:
        return bool(getattr(self._ser, "_L_stick_changed", False))

    @property
    def R_stick_changed(self) -> bool:
        return bool(getattr(self._ser, "_R_stick_changed", False))

    def convert2str(self) -> str:
        """現在姿勢の行文字列を副作用なしで返す。"""
        p = self._ser.getPosture()
        return encoding.format_legacy_row(
            int(p["btn"]),
            int(p["hat"]),
            int(p["lx"]),
            int(p["ly"]),
            int(p["rx"]),
            int(p["ry"]),
            self.L_stick_changed,
            self.R_stick_changed,
        )


# handles serial input to Joystick.c
class KeyPress:
    def __init__(self, ser: Any, source: str = "script") -> None:
        self._logger = getLogger(__name__)
        self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        self.ser = ser
        # 操作元を示す名札。入力調停はこの名札を見て受理／拒否を決める。
        # 既定は "script" で、引数を渡さない既存の呼び出しの挙動は変わらない。
        # キーボード操作用の KeyPress には Window が "keyboard" を渡す。
        # human モードでは人の手入力として優先される。
        self.source = str(source) if source else "script"
        # 本番 Sender 経路では SendFormat を作らず二重状態を持たない。
        # 旧モック（writeRow のみ）のときだけ _get_legacy_format() で遅延生成する。
        self._legacy_format: SendFormat | None = None
        self.holdButton: list[Any] = []
        self.btn_name2 = [
            "LEFT",
            "RIGHT",
            "UP",
            "DOWN",
            "UP_LEFT",
            "UP_RIGHT",
            "DOWN_LEFT",
            "DOWN_RIGHT",
        ]

        self.pushing_to_show = None
        self.pushing: dict[str, Any] | None = None
        self.pushing2: dict[str, Any] | None = None
        self._pushing: dict[str, Any] | None = None
        self._chk_neutral: bool | None = None
        self.NEUTRAL: dict[str, Any] = {
            "btn": 0,
            "hat": Hat.CENTER,
            "lx": CENTER,
            "ly": CENTER,
            "rx": CENTER,
            "ry": CENTER,
        }

        self.input_time_0 = time.perf_counter()
        self.input_time_1 = time.perf_counter()
        self.inputEnd_time_0 = time.perf_counter()
        self.was_neutral = True

    @property
    def format(self) -> Any:
        """互換用ビュー。本番 Sender 経路では姿勢の正本を参照し、旧経路では遅延 SendFormat を返す。"""
        if self._posture_ready():
            return _SenderPostureFormatView(self.ser)
        return self._get_legacy_format()

    def _get_legacy_format(self) -> SendFormat:
        if self._legacy_format is None:
            self._legacy_format = SendFormat()
        return self._legacy_format

    def input(self, btns: Any, ifPrint: bool = True) -> None:
        """ボタン入力を送信する。

        ifPrint は現在未使用（後方互換のため引数だけ残置）。
        """
        if not isinstance(btns, list):
            btns = [btns]
        else:
            # 呼び出し元のリストを直接 append すると、hold() が渡した
            # リストまで書き換わる副作用が出るためコピーして扱う
            btns = list(btns)

        for btn in self.holdButton:
            if btn not in btns:
                btns.append(btn)

        if self._posture_ready():
            if self._applyToSender(btns):
                self.ser.sendPosture(source=self.source)
        else:
            fmt = self._get_legacy_format()
            fmt.setButton([btn for btn in btns if type(btn) is Button])
            fmt.setHat([btn for btn in btns if type(btn) is Hat])
            fmt.setAnyDirection([btn for btn in btns if type(btn) is Direction])
            self.ser.writeRow(fmt.convert2str())

        self.input_time_0 = time.perf_counter()

    def inputEnd(self, btns: Any, ifPrint: bool = True, unset_hat: bool = True) -> None:
        self.ed = time.perf_counter()
        if not isinstance(btns, list):
            btns = [btns]

        # get tilting direction from angles
        tilts = []
        for dir in [btn for btn in btns if type(btn) is Direction]:
            tiltings = dir.getTilting()
            for tilting in tiltings:
                tilts.append(tilting)

        # hold 中の Hat を守る。input 側と同じ「hold は守る」規則を
        # inputEnd にも通す。以前はボタンを離すだけで中立へ落ち、
        # 押しっぱなしの十字キーが解除されていたため。
        hold_hat = next((b for b in self.holdButton if type(b) is Hat), None)

        if self._posture_ready():
            self._releaseFromSender(btns, tilts, unset_hat, hold_hat)
            self.ser.sendPosture(source=self.source)
        else:
            fmt = self._get_legacy_format()
            fmt.unsetButton([btn for btn in btns if type(btn) is Button])
            if unset_hat:
                fmt.unsetHat()
                if hold_hat is not None:
                    # hold 中の十字キーは中立へ戻さず、押しっぱなしを保つ
                    fmt.setHat([hold_hat])
            fmt.unsetDirection(tilts)
            self.ser.writeRow(fmt.convert2str())

    def hold(self, btns: Any) -> None:
        if not isinstance(btns, list):
            btns = [btns]

        for btn in btns:
            if btn in self.holdButton:
                print("Warning: " + btn.name + " is already in holding state")
                self._logger.warning(f"Warning: {btn.name} is already in holding state")
                return

            self.holdButton.append(btn)
        # Hat の押しっぱなしを Sender へも申告する。
        # これが無いと、別の KeyPress が中立へ戻す申告をした時点で
        # 押しっぱなしの十字キーが落ちる。
        # holdButton は各 KeyPress が自分で持つため、他系統からは見えない。
        # Sender に預けることで、どの系統から中立が来ても守られる。
        hold_hat = next((b for b in btns if type(b) is Hat), None)
        if hold_hat is not None:
            hold = getattr(self.ser, "holdHat", None)
            if callable(hold):
                hold(int(hold_hat), source=self.source)
        self.input(btns)

    def holdEnd(self, btns: Any) -> None:
        if not isinstance(btns, list):
            btns = [btns]

        for btn in btns:
            # holdButton に無いものを remove すると ValueError で落ちるため
            # 存在チェックしてから外す（多重 holdEnd を許容する）
            if btn in self.holdButton:
                self.holdButton.remove(btn)
            else:
                self._logger.warning(f"{btn} is not in holding state")

        # Hat の押しっぱなしを取り下げる。自分の分だけ外すので、
        # 他の系統がまだ押していればその向きが残る。
        if any(type(b) is Hat for b in btns):
            if not any(type(b) is Hat for b in self.holdButton):
                release = getattr(self.ser, "releaseHat", None)
                if callable(release):
                    release(source=self.source)
        self.inputEnd(btns)

    def end(self) -> None:
        """押下状態をすべて解放し、中立の入力を実際に送る。

        'end' だけでは Switch に届かない。マイコン側は 'end' を受けると
        proc_state を NONE にして pc_report を中立へ書き換えるが、その値を
        送信する経路が無い（SwitchFunction の NONE は何もしない）。結果、
        押していたボタンが Switch 側に残り、長押しとして扱われる。

        そこで中立へ戻した状態を通常の座標行として1回送る。この行は
        既存の PC_CALL 経路（数字で始まる行）で処理され、そこには
        sendReportOnly があるので確実に Switch へ届く。マイコン側へ
        手を入れる必要は無い。
        """
        self.holdButton.clear()
        # end は「すべて中立」なので押しっぱなしも取り下げる。
        release = getattr(self.ser, "releaseHat", None)
        if callable(release):
            release(source=self.source)
        # 中立の座標行を必ず送る。
        self._writeNeutralAll()
        # 実行の終わりをマイコンへ知らせる（proc_state を NONE へ）。
        # live 経路（Pico の S 行）には 'end' という行が無い。そのまま
        # 送ると ERR になり、中立の保証まで怪しくなるため送らない。
        # legacy（Leonardo 系の数字行）では InputFacade.send_control 経由で送る。
        live = getattr(self.ser, "isLiveCapable", None)
        if callable(live) and live():
            return
        InputFacade(self.ser).send_control("end")

    def serialcommand_direct_send(
        self, serialcommands: list[str], waittime: list[float]
    ) -> None:
        for wtime, row in zip(waittime, serialcommands):
            time.sleep(wtime)
            self.ser.writeRow_wo_perf_counter(row, is_show=False)

    # ------------------------------------------------------------------
    # 姿勢を Sender へ委譲する
    # ------------------------------------------------------------------
    # 外向きの API は変えない:
    #   input / inputEnd / hold / holdEnd / end の名前・引数・意味は不変。
    #   既存コマンドは直さずに動く。
    #
    # 二重状態の廃止:
    #   本番 Sender 経路（_posture_ready() == True）では SendFormat を
    #   生成・更新せず、Sender を唯一の正本とする。self.format は
    #   Sender.getPosture() を返す互換ビューを返す。
    #
    # 退避:
    #   Sender が姿勢 API を持たない旧モックなら、遅延生成した
    #   SendFormat の convert2str() 行を従来どおり送る。

    def _posture_ready(self) -> bool:
        """Sender が姿勢を持つ版か。"""
        return all(
            callable(getattr(self.ser, n, None))
            for n in ("applyButtons", "applyHat", "applyStick", "_buildRow")
        )

    def _writeCurrent(self) -> None:
        """現在の姿勢を1行にして送る（後方互換ヘルパ）。"""
        if not self._posture_ready():
            self.ser.writeRow(self._get_legacy_format().convert2str())
            return
        self.ser.sendPosture(source=self.source)

    def _writeNeutralAll(self) -> None:
        """すべて中立へ戻した完全な行を必ず送る（end 専用）。"""
        if not self._posture_ready():
            fmt = self._get_legacy_format()
            fmt.resetAllButtons()
            fmt.resetAllDirections()
            fmt.unsetHat()
            self.ser.writeRow(fmt.convert2str())
            return
        self.ser.sendNeutralAll(source=self.source)

    # ------------------------------------------------------------------
    # 差分の申告
    # ------------------------------------------------------------------

    def _applyToSender(self, btns: list[Any]) -> bool:
        """押したものだけを Sender へ申告する（input から呼ぶ）。

        戻り値は「1 件でも申告が通ったか」。申告することが無い場合も
        True を返す（棄却ではなく「何もしない」なので、呼び出し側は
        従来どおり送信する）。
        """
        if not self._posture_ready():
            return True
        ok = False
        buttons = [int(b) for b in btns if type(b) is Button]
        hats = [b for b in btns if type(b) is Hat]
        dirs = [b for b in btns if type(b) is Direction]
        if not buttons and not hats and not dirs:
            return True
        if buttons and self.ser.pressButtons(buttons, source=self.source):
            ok = True
        if hats and self.ser.setHat(int(hats[0]), source=self.source):
            ok = True
        for d in dirs:
            # y の反転は SendFormat.setAnyDirection と同じ規則に揃える
            #   （Direction が持つ y は上が大きいが、送信行は上が小さい）。
            #   setStick は常時受理するので、ここで False にはならない。
            side = "L" if d.stick == Stick.LEFT else "R"
            if self.ser.setStick(side, int(d.x), int(255 - d.y), source=self.source):
                ok = True
        return ok

    def _releaseFromSender(
        self, btns: list[Any], tilts: list[Any], unset_hat: bool, hold_hat: Any = None
    ) -> None:
        """離したものだけを Sender へ申告する（inputEnd から呼ぶ）。

        スティックの片軸解除は Sender.releaseStickAxes へ委譲し、
        ロック内で原子的に中立化＋fixOtherAxis を計算させる。
        """
        if not self._posture_ready():
            return
        buttons = [int(b) for b in btns if type(b) is Button]
        if buttons:
            self.ser.releaseButtons(buttons, source=self.source)
        if unset_hat:
            # hold 中の Hat は中立へ戻さない（input 側と同じ規則）
            self.ser.setHat(
                None if hold_hat is None else int(hold_hat), source=self.source
            )
        release_axes = getattr(self.ser, "releaseStickAxes", None)
        l_clear_x = Tilt.LEFT in tilts or Tilt.RIGHT in tilts
        l_clear_y = Tilt.UP in tilts or Tilt.DOWN in tilts
        r_clear_x = Tilt.R_LEFT in tilts or Tilt.R_RIGHT in tilts
        r_clear_y = Tilt.R_UP in tilts or Tilt.R_DOWN in tilts
        if l_clear_x or l_clear_y:
            if callable(release_axes):
                release_axes(
                    "L", clear_x=l_clear_x, clear_y=l_clear_y, source=self.source
                )
            else:
                self.ser.setStick("L", CENTER, CENTER, source=self.source)
        if r_clear_x or r_clear_y:
            if callable(release_axes):
                release_axes(
                    "R", clear_x=r_clear_x, clear_y=r_clear_y, source=self.source
                )
            else:
                self.ser.setStick("R", CENTER, CENTER, source=self.source)
