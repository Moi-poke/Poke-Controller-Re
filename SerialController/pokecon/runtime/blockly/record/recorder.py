"""Blockly recording session (Recorder / _RecordLogger)."""

from __future__ import annotations

import threading
import time
from typing import Any

from pokecon.domain import InputLog
from pokecon.runtime.blockly.record.motion import _MotionLogger, build_motion_steps
from pokecon.runtime.blockly.record.steps import (
    RECORD_EPS,
    events_to_chord_steps,
    events_to_steps,
)


class _RecordLogger(InputLog.InputLogger):
    """記録用の聞き手。行の書式化はせず、PRESS/RELEASE だけを溜める。

    `feed` は親のものをそのまま使い、`_output` だけを上書きする。
    親の集約・流量制限は通さない（記録は表示ではないため、まとめたり
    捨てたりしてはならない）。
    """

    def __init__(self) -> None:
        super().__init__(emit=lambda _line: None)
        self._events_lock = threading.Lock()
        self._events: list[InputLog.InputEvent] = []

    def _output(self, events: list[InputLog.InputEvent]) -> None:
        """PRESS/RELEASE だけを錠つきのリストへ溜める。"""
        kept = [ev for ev in events if ev.action in ("PRESS", "RELEASE")]
        if not kept:
            return
        with self._events_lock:
            self._events.extend(kept)

    def snapshot(self) -> list[InputLog.InputEvent]:
        """溜めたイベントの写しを返す。"""
        with self._events_lock:
            return list(self._events)

    def clear(self) -> None:
        """溜めたイベントを捨て、押下状態も中立へ戻す。

        押下状態を残すと、前回の記録の途中で押したままだったものが、
        次の記録で「長く押していた操作」として出てしまう。
        """
        with self._lock:
            self._reset_state()
        with self._events_lock:
            self._events.clear()


class Recorder:
    """送信線への記録の付け外しと、手順への変換を持つ。"""

    def __init__(self, use_motion: bool = True) -> None:
        self._logger = _RecordLogger()
        self._motion_logger = _MotionLogger()
        #: スティック軌跡の記録を使うか。True なら stick 操作は motion 区間
        #: （stick_move 系の材料）になり、False なら従来の press 変換だけ。
        self.use_motion = bool(use_motion)
        self._transport: Any = None
        self._motion_transport: Any = None
        #: 記録中に送った IMU サンプル（perf_counter, 6値）。Blockly の記録で
        #: ボタン操作と同時にジャイロを残すための材料。線の聞き手から来る。
        self._gyro_events: list[tuple[float, tuple[int, int, int, int, int, int]]] = []
        self._gyro_lock = threading.Lock()
        self._gyro_transport: Any = None
        self._gyro_t0 = 0.0
        #: 記録を始めた時刻（壁時計）。手順の変換には使わない。
        self.started_at: float = 0.0
        #: 記録中に本体側の操作が混ざったかの latch。一度立ったら次の
        #: 開始まで倒さない（停止後に読んで警告へ載せるため）。
        self._contaminated = False
        #: 調停の棄却件数の土台（human, auto）。初回の見回りで覚え、
        #: 増えたら混ざったとみなす。開始ごとに捨てる。
        self._arb_base: tuple[int, int] | None = None
        #: 最後に記録を止めた perf_counter。停止後の無操作時間を手順と
        #: ジャイロの終端へ含めるために持つ（記録中・開始直後は None）。
        self._stopped_at: float | None = None

    @property
    def recording(self) -> bool:
        """いま記録中か。"""
        return self._transport is not None

    @property
    def contaminated(self) -> bool:
        """記録中に本体側の操作が混ざったか（latch・読み取り専用）。"""
        return bool(self._contaminated)

    def observe_owners(
        self,
        owners: dict[str, Any] | None,
        arbitration: dict[str, Any] | None = None,
    ) -> bool:
        """所有者の写しと調停の様子を見て、汚染を latch する。

        GUI スレッドの見回りから呼ぶ（sender.getOwners()・getArbitration()
        の写しを渡す。持たない線では None でよい）。gamepad 以外の所有者
        が空でなければ汚染とする。調停の棄却件数が増えていても汚染とする。
        一度汚染したら次の開始まで倒さない。例外は外へ投げない。
        """
        try:
            if self._contaminated:
                return True
            if self._transport is None:
                return False
            if owners is not None:
                try:
                    btn = owners.get("btn", {})
                    hat = owners.get("hat", {})
                    stick = owners.get("stick", {})
                except Exception:
                    btn, hat, stick = {}, {}, {}
                if isinstance(btn, dict):
                    for owner, bits in btn.items():
                        if str(owner) == "gamepad":
                            continue
                        try:
                            if int(bits) != 0:
                                self._contaminated = True
                                return True
                        except Exception:
                            # 形が読めないものは「何か居る」とみなす。
                            self._contaminated = True
                            return True
                if isinstance(hat, dict):
                    for owner, claim in hat.items():
                        if str(owner) == "gamepad":
                            continue
                        # 中立（Sender.POSTURE_HAT_CENTER と同じ 8）の
                        # 置き土産は空とみなす。
                        value = claim
                        if isinstance(claim, (tuple, list)) and len(claim) > 0:
                            value = claim[0]
                        try:
                            if int(value) == 8:
                                continue
                        except Exception:
                            pass
                        self._contaminated = True
                        return True
                if isinstance(stick, dict):
                    for owner, claim in stick.items():
                        if str(owner) == "gamepad":
                            continue
                        points = claim
                        if isinstance(claim, (tuple, list)) and len(claim) == 2:
                            points = claim[0]
                        if not isinstance(points, dict):
                            # 形が違うものは「何か居る」とみなす。
                            self._contaminated = True
                            return True
                        live = False
                        for point in points.values():
                            try:
                                x, y = point
                            except Exception:
                                live = True
                                break
                            try:
                                # 中立（Sender.POSTURE_CENTER と同じ 128）
                                # だけなら空。
                                if int(x) != 128 or int(y) != 128:
                                    live = True
                                    break
                            except Exception:
                                live = True
                                break
                        if live:
                            self._contaminated = True
                            return True
            if isinstance(arbitration, dict):
                cur: tuple[int, int] | None
                try:
                    cur = (
                        int(arbitration.get("rejected_human", 0)),
                        int(arbitration.get("rejected_auto", 0)),
                    )
                except Exception:
                    cur = None
                if cur is not None:
                    if self._arb_base is None:
                        self._arb_base = cur
                    elif cur[0] > self._arb_base[0] or cur[1] > self._arb_base[1]:
                        self._contaminated = True
                        return True
            return bool(self._contaminated)
        except Exception:
            return bool(self._contaminated)

    def start(self, transport: Any) -> bool:
        """送信線に記録を付ける。付けたら True。例外は外へ投げない。

        既に記録中なら False を返す（二重に付けると同じ行が二重に届く）。
        """
        try:
            if self._transport is not None:
                return False
            add = getattr(transport, "add_listener", None)
            if not callable(add):
                return False
            self._logger.clear()
            if not add(self._logger.feed):
                return False
            self._transport = transport
            # 新しい記録では汚染を忘れる（停止後に読む分は stop が保つ）。
            self._contaminated = False
            self._arb_base = None
            # motion 用の聞き手も同じ線へ付ける。付けなくても press 記録は
            # 動く（motion 区間だけ作られない）。
            self._motion_transport = None
            if self.use_motion:
                try:
                    self._motion_logger.clear()
                    if add(self._motion_logger.feed):
                        self._motion_transport = transport
                except Exception:
                    self._motion_transport = None
            self.started_at = time.time()
            self._stopped_at = None
            # ジャイロも同じ記録に残す。IMU を送っている間だけ届く
            # （送っていなければ 0 件で、ボタンだけの記録になる）。
            self._gyro_transport = None
            with self._gyro_lock:
                self._gyro_events = []
            self._gyro_t0 = time.perf_counter()
            add_imu = getattr(transport, "add_imu_listener", None)
            if callable(add_imu):
                try:
                    if add_imu(self._on_imu_sample):
                        self._gyro_transport = transport
                except Exception:
                    self._gyro_transport = None
            return True
        except Exception:
            return False

    def _on_imu_sample(self, sample: tuple[int, int, int, int, int, int]) -> None:
        """送ったIMUサンプルを溜める（線のIMU loopスレッドから呼ばれる）。"""
        try:
            vals = tuple(int(v) for v in sample)
            if len(vals) != 6:
                return
        except (TypeError, ValueError):
            return
        at = time.perf_counter()
        with self._gyro_lock:
            self._gyro_events.append(
                (at, (vals[0], vals[1], vals[2], vals[3], vals[4], vals[5]))
            )

    def take_gyro(
        self,
    ) -> tuple[float, list[tuple[float, tuple[int, int, int, int, int, int]]]] | None:
        """記録したジャイロを取り出す（取り出したら空にする）。

        戻りは (記録開始の perf_counter, サンプル列)。ジャイロを1件も
        受け取っていなければ None。呼び出し側が .pgyro へ書く。
        """
        with self._gyro_lock:
            events = self._gyro_events
            self._gyro_events = []
        if not events:
            return None
        return (self._gyro_t0, events)

    def timeline_origin(self) -> float | None:
        """記録した操作のうち最も早い perf_counter。無ければ None。

        手順の再生は最初の操作から始まる（記録開始からの空白は再現しない）
        ため、ジャイロの起点もここへ合わせる。
        """
        ats = [ev.at for ev in self._logger.snapshot()]
        ats.extend(ev.at for ev in self._motion_logger.snapshot())
        return min(ats) if ats else None

    def timeline_end(self) -> float | None:
        """記録した操作の終端の perf_counter。無ければ None。

        停止済みなら停止時刻を返す（最後の操作から停止までの無操作も
        マクロの再生時間に含める。ジャイロの終端も同じ時刻へ揃える）。
        記録中は最も遅い操作の時刻。
        """
        if self._stopped_at is not None:
            return self._stopped_at
        ats = [ev.at for ev in self._logger.snapshot()]
        ats.extend(ev.at for ev in self._motion_logger.snapshot())
        return max(ats) if ats else None

    def follow(self, transport: Any) -> bool:
        """記録中に線が差し替わっていたら、聞き手を新しい線へ付け替える。

        本体の Sender.setTransport は自分の入力ログの聞き手しか移さない。
        付け替えないと古い線を聞き続け、記録中のまま何も溜まらなくなる。
        付け替えたら True。記録中でない・同じ線・付けられないときは False。
        """
        try:
            old = self._transport
            if old is None or transport is None or transport is old:
                return False
            add = getattr(transport, "add_listener", None)
            if not callable(add) or not add(self._logger.feed):
                return False
            try:
                remove = getattr(old, "remove_listener", None)
                if callable(remove):
                    remove(self._logger.feed)
            except Exception:
                pass
            self._transport = transport
            # motion 用も付け替える。付けられなくても press 記録は続ける。
            try:
                if self._motion_transport is not None:
                    remove_old = getattr(old, "remove_listener", None)
                    if callable(remove_old):
                        remove_old(self._motion_logger.feed)
                    self._motion_transport = None
                if self.use_motion and add(self._motion_logger.feed):
                    self._motion_transport = transport
            except Exception:
                self._motion_transport = None
            # ジャイロの聞き手も同じ線へ移す（移せなくても記録は続ける）。
            try:
                old_imu = getattr(old, "remove_imu_listener", None)
                if callable(old_imu) and self._gyro_transport is not None:
                    old_imu(self._on_imu_sample)
                self._gyro_transport = None
                add_imu = getattr(transport, "add_imu_listener", None)
                if callable(add_imu) and add_imu(self._on_imu_sample):
                    self._gyro_transport = transport
            except Exception:
                self._gyro_transport = None
            return True
        except Exception:
            return False

    def stop(
        self, warnings: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        """記録を外し、手順を返す。記録中でなければ空。例外は外へ投げない。

        stick 操作が無くボタン/Hat の重なりがあれば chord 連鎖（kind が
        press/hold/hold_end/wait のもの）を返す。stick 操作があれば motion
        区間の材料（kind が stick/stick2/hold/hold_end/release_stick のもの）
        を混ぜて返す。どちらでもなければ従来の press 変換だけ。
        warnings を渡すと motion 変換の警告（clip_long）を足す。汚染の
        latch は保ち、contaminated で読める。
        """
        try:
            transport, self._transport = self._transport, None
            if transport is None:
                return []
            try:
                remove = getattr(transport, "remove_listener", None)
                if callable(remove):
                    remove(self._logger.feed)
            except Exception:
                pass
            motion_transport, self._motion_transport = self._motion_transport, None
            if motion_transport is not None:
                try:
                    remove_motion = getattr(motion_transport, "remove_listener", None)
                    if callable(remove_motion):
                        remove_motion(self._motion_logger.feed)
                except Exception:
                    pass
            # ジャイロの聞き手を外す。溜めたサンプルは take_gyro で読むまで残す。
            gyro_transport, self._gyro_transport = self._gyro_transport, None
            if gyro_transport is not None:
                try:
                    remove_imu = getattr(gyro_transport, "remove_imu_listener", None)
                    if callable(remove_imu):
                        remove_imu(self._on_imu_sample)
                except Exception:
                    pass
            # 聞き手を外した後の時刻を記録の終端にする。最後の操作から
            # ここまでの無操作を手順・ジャイロの長さへ含める。
            stop_at = time.perf_counter()
            self._stopped_at = stop_at
            # 同時押しは motion より先に試す。stick 無し＋重なり有り（hold系が
            # 出る）のときだけ chord 手順を返す。stick 有りは従来どおり motion へ。
            try:
                chord_events = self._logger.snapshot()
                if not any(ev.kind == "stick" for ev in chord_events):
                    chord_steps = events_to_chord_steps(chord_events, stop_at=stop_at)
                    if any(
                        step.get("kind") in ("hold", "hold_end") for step in chord_steps
                    ):
                        return chord_steps
            except Exception:
                pass
            if motion_transport is not None:
                try:
                    motion_steps = build_motion_steps(
                        self._motion_logger.snapshot(),
                        eps=RECORD_EPS,
                        warnings=warnings,
                        stop_at=stop_at,
                    )
                    if any(
                        step.get("kind") in ("stick", "stick2", "hold", "hold_end")
                        for step in motion_steps
                    ):
                        return motion_steps
                except Exception:
                    pass
            return events_to_steps(self._logger.snapshot(), stop_at=stop_at)
        except Exception:
            return []


# ---------------------------------------------------------------------------
# スティック軌跡の記録（motion）
# ---------------------------------------------------------------------------
# PRESS/RELEASE だけでは落ちるスティックの途中経路を、極座標の waypoint 列
# として残す。圧縮の実体は core/motion.py（純粋層）。ここでは記録イベントの
# 収集・クリップ分割・区間合成・ブロック生成材料への変換だけを持つ。
#
# クリップの外側は従来どおり events_to_steps（pokecon_press 連鎖）へ回す。
# クリップ内は hold/holdEnd（待ちなし）＋ stick_move 系の呼び出し材料を作る。
# press を使うと待ちで軌跡が止まるため、クリップ内では使わない（ID:006）。
