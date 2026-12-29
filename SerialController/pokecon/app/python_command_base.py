#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import inspect
import os
import threading
import time
import traceback
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import replace
from typing import Any, TypeVar

# Commands配下と同じ絶対importに統一する。相対importでは、パッケージとして
# 読み込む場合と単体で実行する場合とで、読み込めなくなる側が変わるため。
from Commands import CommandBase
from Commands.Keys import KeyPress
from loguru import logger
from pokecon.app.DiscordNotify import Discord_Notify

# 回復可能なエラーの分類と、利用者への再試行の案内。
from pokecon.domain import option_sets

# 音声認識の本体は domain 層にある。
from pokecon.domain.CommandAudio import AudioMixin

# 操作APIと待ち・StopThread の本体は domain 層にある。
from pokecon.domain.CommandOperate import (
    OperateMixin,
    StopThread as StopThread,
)

# 画像認識・テンプレート関数の本体は domain 層にある。
from pokecon.domain.CommandVision import (
    TEMPLATE_PATH as TEMPLATE_PATH,
    VisionMixin,
    clear_template_cache as clear_template_cache,
)
from pokecon.domain.SwitchKeyboard import KeyboardMixin
from pokecon.domain.audio_dsp import (
    band_power as band_power,
    is_tone as is_tone,
)
from pokecon.domain.comm import CommMixin
from pokecon.domain.gemini_decision import (
    DecisionBatch as DecisionBatch,
    DecisionChoice as DecisionChoice,
    DecisionNoul as DecisionNoul,
    DecisionScore as DecisionScore,
    DecisionUsage as DecisionUsage,
    GeminiApiKeyError as GeminiApiKeyError,
    GeminiRateLimitError as GeminiRateLimitError,
    GeminiServiceError as GeminiServiceError,
)
from pokecon.domain.procon_color import (
    build_color_payload as build_color_payload,
    config_reject_type as config_reject_type,
    describe_bcon_errcode as describe_bcon_errcode,
    is_bcon_transport as is_bcon_transport,
    parse_color_hex as parse_color_hex,
    send_config_frame as send_config_frame,
)
from pokecon.domain.recovery import (
    RecoverableError as RecoverableError,
    RecoveryAborted as RecoveryAborted,
    RecoveryAdvice as RecoveryAdvice,
    classify as classifyRecoverable,
)

# 対話部の本体は ui 層にある。PokeConDialogue は凍結互換名のため再公開する。
from pokecon.ui.command_dialog import (
    DialogMixin,
    PokeConDialogue as PokeConDialogue,
)

#: `input_value` の既定値未指定を表す番兵（None を明示の既定値にできる）。
_MISSING = object()

_TCmd = TypeVar("_TCmd", bound="PythonCommand")

#: アプリのディレクトリ（`Template/` の親。`pokecon/app/` から 3 階層上）。
_POKECON_APP_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


_TIMER_PERIOD_SET = False


def _begin_timer_period() -> None:
    """Windows のタイマー分解能を 1ms に上げる（初回コマンド開始時に遅延実行）。

    既定は約15.6ms で、time.sleep / Event.wait がその粒度でしか効かない。
    分解能を上げておくと _SPIN_MARGIN を 5ms から 1ms へ下げられ、
    ビジーループの時間を 1/5 にできる。プロセス全体に効く設定なので
    1度だけ呼び、終了時に戻す。
    """
    global _TIMER_PERIOD_SET
    if _TIMER_PERIOD_SET:
        return
    from pokecon.domain.win32_timer import acquire_high_res_timer

    if acquire_high_res_timer():
        _TIMER_PERIOD_SET = True


# Python command
class PythonCommand(
    CommandBase.Command, OperateMixin, KeyboardMixin, CommMixin, DialogMixin
):
    #: 実行時引数の宣言。Start 直前に GUI/answers/既定値で値を確定する。
    #: 生成コードはここへ `POKECON_INPUTS` を出す。空なら従来どおり。
    POKECON_INPUTS: Any = ()

    def __init__(self) -> None:
        super().__init__()
        # この操作が「誰のものか」を表す名札。
        #   do_safe が KeyPress を作るときに渡し、入力調停（Sender)が
        #   受理／拒否の判断に使う。既定は "script"（自動実行）。
        #   GUI の模擬コントローラやマウス操作は人の手によるものなので、
        #     派生クラス側で "gui" / "mouse" を指定する。
        #   調停が off（既定）の間はどの名札でも挙動は変わらない。
        self.input_source: str = "script"

        self.keys: Any = None
        self.thread: threading.Thread | None = None
        self._running: bool = False  # start〜do_safe 終了までの実行中フラグ
        self.alive: bool = True
        # 停止要求。wait() はこれで待つので、長い待ちの最中でも
        # Stop を押せば即座に起きる（例外を投げるのは checkIfAlive）
        self._stop_event = threading.Event()
        # 一時停止。set されている間が「実行中」で、clear すると
        # 待ち・操作の手前で足止めする（停止とは別の仕組み）。
        self._resume_event = threading.Event()
        self._resume_event.set()  # 既定は実行中
        self._paused_total = 0.0  # 通算の一時停止秒数
        self._pause_started = 0.0
        self.postProcess: Callable[[], None] | None = None
        self.message_dialogue = None
        # ダイアログを GUI スレッドで作るためのルート。Window が生成時に
        # 差し込む。CUI 実行やテストでは None のままで、その場合は従来
        # どおり呼び出し元のスレッドで直に作る。
        self.gui_root: Any | None = None
        # COM の設定は Window が Start の直前にここへ写す（通常の Python
        # 値の辞書）。tk 変数を持たせるとワーカースレッドから Tcl を触る
        # ことになるため、値だけを受け取る。無ければ reload_com_port は
        # 理由を出して False を返す（設定ファイルを読み直さない）。
        self.serial_config: dict[str, Any] | None = None
        # Start 前に確定した実行時引数（key → 値）。
        # GUI が `pokecon_input_values` を設定し、do() は input_value で読む。
        self.pokecon_input_values: dict[str, Any] = {}
        # CommandRunner が実行ごとに注入する RunContext（report / state）。
        # 単体テスト等で直接生成された場合はプロパティアクセス時にインメモリ生成する。
        self._run_context: Any = None
        # `use(Cls)` で生成したサブコマンドを親の 1 実行中だけ再利用するためのキャッシュ。
        self._sub_command_cache: dict[type[PythonCommand], PythonCommand] = {}

        # __post_init__ は do_safe 経由でしか呼ばれない。do() を直接呼ぶ
        # 使い方をされたときに AttributeError にならないよう None で初期化する。
        self.Discord: Any = None

        self.traceback_limit = 5

    def _ensure_run_context(self) -> Any:
        if self._run_context is None:
            from pokecon.runtime.command_context import RunContext

            self._run_context = RunContext(
                command_name=str(getattr(self, "NAME", self.__class__.__name__))
            )
        return self._run_context

    @property
    def report(self) -> Any:
        """実行レポート（record / table / flag / summary）への窓口。"""
        return self._ensure_run_context().report

    @property
    def state(self) -> Any:
        """再開状態（restore / checkpoint）への窓口。"""
        return self._ensure_run_context().state

    def __post_init__(self) -> None:
        self.Discord = Discord_Notify()

    @abstractmethod
    def do(self) -> None:
        pass

    def do_safe(self, ser: Any) -> None:
        # 初期化も try の内側で行う。ここを外に置くと、Discord_Notify の
        # コンストラクタや KeyPress の生成で落ちたとき
        # except にも finally にも入らず、後始末（_cleanup）が呼ばれない。
        # postProcess が永久に呼ばれないため Window は実行中のまま固まり、
        # しかもワーカー内の未捕捉例外は stderr へ出るのでログ欄にも出ない。
        try:
            self._history_failed = False
            self.__post_init__()

            if self.keys is None:
                # 派生が独自 __init__ で super() を呼ばない場合に備え、
                # 名札が無ければ既定を使う（無ければ AttributeError になる）。
                self.keys = KeyPress(
                    ser, source=getattr(self, "input_source", "script")
                )

            while self.alive:
                try:
                    self.do()
                    self.finish()
                except RecoveryAborted as exc:
                    # 利用者が「中止」を選んだ。traceback ではなく、
                    # 何をしたかを1行で残す。履歴はエラーとして閉じる。
                    self._abort_recovery(exc.cause)
                    break
                except StopThread:
                    # 正常終了・停止要求。後始末は finally に任せる。
                    raise
                except Exception as exc:
                    # 操作単位で拾えなかった回復可能エラー（テンプレート・
                    # カメラ・シリアル断など）。人が直してから、コマンドを
                    # 最初からやり直すか尋ねる。分類できない例外は
                    # プログラマ誤りとして、そのまま外へ出す。
                    decision = self._retry_after_recovery(exc)
                    if decision is None:
                        # 利用者が「中止」を選んだ。例外の traceback は出さない。
                        self._abort_recovery(exc)
                        break
                    if not decision:
                        raise
                    logger.warning(
                        "回復可能なエラーのため、コマンドを最初から再実行します"
                    )
                    self.alive = True
                    continue
                break
        except StopThread:
            print("-- finished successfully. --")
            logger.info("Command finished successfully")
        except BaseException as exc:
            from pokecon.domain.watch_spec import WatchTriggeredError

            if isinstance(exc, WatchTriggeredError):
                self._history_failed = True
                self.alive = False
                self._stop_event.set()
                print(f"-- watch により安全停止しました: {exc.reason} --")
                logger.warning(f"watch 安全停止: {exc.reason}")
                ctx = getattr(self, "_run_context", None)
                fin = getattr(ctx, "finalize_if_missing", None)
                if callable(fin):
                    try:
                        fin(status="watch_abort", reason=exc.reason)
                    except Exception:
                        logger.warning("watch_abort の summary.json 確定に失敗しました")
            elif isinstance(exc, Exception):
                self._history_failed = True
                print("例外が発生しました。")
                print("--------------------------------")

                print(traceback.format_exc(limit=self.traceback_limit))
                # 画面には直前の print で出したので、ファイルにだけ残す
                # （logger の ERROR はログ欄へも流れるため、二重になる）。
                logger.bind(gui=False).error(
                    traceback.format_exc(limit=self.traceback_limit)
                )
                print("--------------------------------")

                # ここで finish() を呼ぶと self.keys.ser を触るため、
                # 既に checkIfAlive が keys=None にしていた場合に二次例外となり、
                # 本来の例外が握り潰される。後始末は _cleanup に一本化する。
                self.alive = False
                # 待機中のスレッドを即座に起こす
                self._stop_event.set()
                # 後始末は finally へ一本化した（下の理由を参照）
            else:
                raise
        finally:
            # 実行中フラグはここで下ろす。thread 参照は None にしない。
            # finally はまだそのスレッドの中なので、None にすると
            # start() のガードが生きているうちに外れ、Start 連打で
            # 旧スレッドの末尾処理と新スレッドが同時に走る窓ができる。
            # 後始末は経路によらず必ず行う。以前は except Exception の
            # 中でしか呼んでおらず、Stop（StopThread）と正常終了では
            # keys.end() が走らなかった。押していたボタンが解放されず、
            # Switch 側で押しっぱなしになる（Stop 時の長押し）。
            self._cleanup(ser)
            self._running = False

    def _abort_recovery(self, cause: object) -> None:
        """利用者が回復を中止したときの後始末。"""
        self._history_failed = True
        print("-- 再試行を中止しました。 --")
        logger.warning(f"利用者が再試行を中止しました: {cause}")
        self.alive = False
        self._stop_event.set()

    def _retry_after_recovery(self, exc: BaseException) -> bool | None:
        """回復可能エラーで利用者に再試行を尋ねる。

        戻り値:
          True  … 再試行する
          False … 尋ねられない／回復不能。呼び出し側は元の例外を出す
          None  … 利用者が「中止」を選んだ

        尋ねる前に押している分を離す。人がファイルを置いたりカメラを
        繋ぎ直したりする間、Switch 側でボタンが押しっぱなしにならない
        ようにするため。再試行は最初からなので、姿勢は戻さない。
        """
        advice = classifyRecoverable(exc)
        if advice is None:
            return False
        # コマンド単位の再試行は最初からやり直す。すでに送った操作が
        # 繰り返されるため、そのことをダイアログ本文に必ず書く。
        note = (
            "再試行するとコマンドは最初からやり直しになります"
            "（すでに行った操作は繰り返されます）。"
        )
        if "最初から" not in advice.hint:
            hint = f"{advice.hint}\n{note}" if advice.hint else note
            advice = replace(advice, hint=hint)
        logger.warning(f"{advice.title}: {exc}")
        self._suspendPosture()
        self._setHandedOver(True)
        try:
            decision = self.ask_recovery(advice)
        finally:
            self._setHandedOver(False)
        if decision is None:
            return False
        if not decision:
            return None
        return True

    def _cleanup(self, ser: Any = None) -> None:
        """コマンド終了時の後始末。二重に呼ばれても安全にする。"""
        # マクロのジャイロ再生は keys とは別の送出ループで走るため、
        # ボタン解放より先に止める（止め損ねるとコマンド終了後も回り続ける）。
        stop_gyro = getattr(self, "_stop_gyro_playback", None)
        if callable(stop_gyro):
            try:
                stop_gyro()
            except Exception:
                logger.error(f"Failed to stop gyro playback: {traceback.format_exc()}")
        # 押しっぱなしの USB HID キーボード入力があれば必ず解放する。
        release_kb = getattr(self, "_release_keyboard_on_cleanup", None)
        if callable(release_kb):
            try:
                release_kb()
            except Exception:
                logger.error(f"Failed to release keyboard: {traceback.format_exc()}")
        # 接続中の Socket 通信があれば必ず閉じる。
        cleanup_comm = getattr(self, "_cleanup_comm", None)
        if callable(cleanup_comm):
            try:
                cleanup_comm()
            except Exception:
                logger.error(f"Failed to cleanup comm: {traceback.format_exc()}")
        # `use()` で保持したサブコマンド参照を破棄する（共有 keys の解放は親が担う）。
        sub_cache = getattr(self, "_sub_command_cache", None)
        if isinstance(sub_cache, dict):
            sub_cache.clear()
        keys = self.keys
        if keys is None and ser is not None:
            # 途中で keys を捨てられていてもボタンは必ず離す。ただし
            # ここが失敗すると postProcess へ到達せず、Window が実行中の
            # まま固まる。KeyPress の生成で落ちた流れではここも同じ例外に
            # なるため、後始末の続行を優先して握る。
            try:
                keys = KeyPress(ser, source=getattr(self, "input_source", "script"))
            except Exception:
                logger.error(f"Failed to recreate KeyPress: {traceback.format_exc()}")
        if keys is not None:
            try:
                keys.end()
            except Exception:
                logger.error(f"Failed to release keys: {traceback.format_exc()}")
        self.keys = None

        postProcess, self.postProcess = self.postProcess, None
        if postProcess is not None:
            # 後始末の失敗で本来の停止理由を上書きしない。ここで例外が
            # 抜けると checkIfAlive が StopThread を投げられず、正常な
            # 停止が do_safe の except Exception へ落ちて「異常終了」に
            # 化ける。ログにだけ残して再送出はしない。
            try:
                postProcess()
            except Exception:
                logger.error(f"postProcess failed: {traceback.format_exc()}")

    def start(self, ser: Any, postProcess: Callable[[], None] | None = None) -> bool:
        # 実行中かどうかは _running で見る。thread.is_alive() だけだと、
        # do_safe の finally がまだそのスレッドの中で走っている最中に
        # 判定が通り、旧スレッドの末尾処理と新スレッドが同時に走る。
        # 開始できたかどうかは戻り値で返す。呼び出し元（Window）は例外の
        # 有無しか見られず、「何も開始していないのに実行中の表示になる」
        # 状態を検出できなかった。
        if self._running or (self.thread is not None and self.thread.is_alive()):
            print("-- command is already running. --")
            logger.warning("Command is already running")
            return False

        _begin_timer_period()
        self._running = True
        self.alive = True
        self._stop_event.clear()
        # 一時停止の状態は毎回まっさらにする。前回の一時停止が残ると、
        # 次の実行が最初の待ちで固まる。
        self._resume_event.set()
        self._paused_total = 0.0
        self.postProcess = postProcess
        # 対話の委譲輪を回す。ここはGUIスレッドなのでafter予約は安全。
        # 作業側は積むだけでTkを触らない。CUI・テスト（root無し）では何もしない。
        try:
            from pokecon.ui.command_dialog import _ensure_gui_poll

            for _root in (
                getattr(self, "gui_root", None),
                getattr(self, "gui", None),
                getattr(getattr(self, "gui", None), "master", None),
            ):
                if _root is not None and hasattr(_root, "after"):
                    try:
                        _ensure_gui_poll(_root)
                    except Exception:
                        pass
        except Exception:
            pass
        # daemon=True にしないと、GUI を閉じてもコマンドのスレッドが
        # 生きているあいだプロセスが終わらない。画面だけ消えて残り続け、
        # 利用者からは「終了できない」ように見える。停止要求は出すが、
        # 長い wait の最中や外部I/O待ちでは即座に抜けられないため、
        # 最後の逃げ道としてデーモンにしておく。
        # 生成と開始の失敗で状態を残さない。ここで落ちると _running が
        # True のまま、postProcess も握ったままになり、以後この
        # コマンドは二重起動ガードに阻まれて二度と起動できなくなる。
        try:
            self.thread = threading.Thread(
                target=self.do_safe, args=(ser,), daemon=True
            )
            self.thread.start()
        except Exception:
            logger.error(f"Failed to start command thread: {traceback.format_exc()}")
            print("コマンドのスレッドを開始できませんでした。")
            self._running = False
            self.thread = None
            self.postProcess = None
            return False
        return True

    def end(self, ser: Any = None) -> None:
        self.sendStopRequest()

    def sendStopRequest(self) -> None:
        """停止を要求する。呼び出し元のスレッドでは例外を投げない。

        これは GUI スレッドからも呼ばれる。以前は checkIfAlive() を
        経由していたため StopThread が GUI 側へ飛んでいた。実際の
        後始末と脱出は、ワーカースレッドが次に checkIfAlive() を
        通ったときに行われる。
        """
        if self.alive:
            self.alive = False
            # 待機中のスレッドを即座に起こす。以前は次に checkIfAlive を
            # 通るまで最大 wait 秒かかっていた。
            self._stop_event.set()
            print("-- sent a stop request. --")
            logger.info("Sending stop request")

    # -- 一時停止 -----------------------------------------------------------
    #
    # 停止（Stop）は「最初からやり直し」になるため、長いスクリプトの
    # 途中で少しだけ手を離したい場面では使えない。そこで、状態を保った
    # まま足止めするだけの仕組みを別に用意する。
    #
    # 停止と一時停止は別の Event で持つ。1つの旗で兼ねると「止まって
    # いる理由」が区別できず、再開すべき場面で終了してしまう。

    def pause(self) -> None:
        """一時停止し、押している分を退避して人へ操作を渡す。

        足止めするだけでは、押しっぱなしのまま人へ渡ることになる。人が
        同じボタンを離すと、こちらの押下まで巻き込んで落ちる。そこで
        自分の所有分を退避して姿勢から外してから渡す。
        ゲーム側から見ると、一時停止した時点でボタンが離れる。

        退避した分は resume で戻すため、再開時に押し直す必要はない。
        押していない場面では退避するものが無く、姿勢は変わらない。
        """
        if not self.alive:
            return
        if self._resume_event.is_set():
            self._resume_event.clear()
            self._pause_started = time.perf_counter()
            self._suspendPosture()
            self._setHandedOver(True)
            print("-- paused. --")
            logger.info("Command paused")

    def resume(self) -> None:
        """一時停止を解除し、退避した分を戻す。"""
        if not self._resume_event.is_set():
            elapsed = time.perf_counter() - self._pause_started
            self._paused_total += elapsed
            self._restorePosture()
            self._setHandedOver(False)
            self._resume_event.set()
            print(f"-- resumed. ({elapsed:.1f}s paused) --")
            logger.info(f"Command resumed after {elapsed:.1f}s")

    def _posture_owner(self) -> str:
        """自分が姿勢を申告するときの名札。"""
        keys = getattr(self, "keys", None)
        return str(getattr(keys, "source", "script") or "script")

    def _suspendPosture(self) -> bool:
        """自分の所有分を退避する。対応していない Sender では何もしない。

        古い Sender と組み合わせても動くようにする。書き出しを
        片方だけ行った場合に、例外で一時停止そのものが失敗しないため。
        """
        ser = getattr(getattr(self, "keys", None), "ser", None)
        suspend = getattr(ser, "suspendOwner", None)
        if not callable(suspend):
            return False
        try:
            return bool(suspend(self._posture_owner()))
        except Exception:
            logger.error(f"suspendOwner failed: {traceback.format_exc()}")
            return False

    def _restorePosture(self) -> bool:
        """退避した所有分を戻す。対応していない Sender では何もしない。"""
        ser = getattr(getattr(self, "keys", None), "ser", None)
        restore = getattr(ser, "restoreOwner", None)
        if not callable(restore):
            return False
        try:
            return bool(restore(self._posture_owner()))
        except Exception:
            logger.error(f"restoreOwner failed: {traceback.format_exc()}")
            return False

    def _setHandedOver(self, handed: bool) -> bool:
        """操作を人へ渡している最中かを Sender へ伝える。

        調停の cooldown は『最後に自動側が申告してから何秒』で測る。
        一時停止しても keepalive や別スレッドの申告が続けば、その時計は
        止まらず、人はいつまでも拒否される。渡したという事実を明示的に
        伝えることで、時間に頼らずに判断できるようにする。

        対応していない Sender では何もしない。書き出しを片方だけ行った
        場合に、例外で一時停止そのものが失敗しないため。
        """
        ser = getattr(getattr(self, "keys", None), "ser", None)
        setter = getattr(ser, "setHandedOver", None)
        if not callable(setter):
            return False
        try:
            setter(bool(handed))
            return True
        except Exception:
            logger.error(f"setHandedOver failed: {traceback.format_exc()}")
            return False

    def togglePause(self) -> bool:
        """一時停止と再開を切り替える。切り替え後が一時停止なら True。"""
        if self._resume_event.is_set():
            self.pause()
        else:
            self.resume()
        return not self._resume_event.is_set()

    def isPaused(self) -> bool:
        """いま一時停止中かどうか。"""
        return not self._resume_event.is_set()

    @property
    def paused_total(self) -> float:
        """通算で一時停止していた秒数。一時停止中は現在進行分も含む。"""
        return self._pausedSeconds()

    def _pausedSeconds(self) -> float:
        """通算の一時停止秒数。一時停止中は現在進行分も足して返す。

        待ちの締切を補正するのに使う。resume したときだけ加算する
        作りだと、一時停止している最中は 0 のままになり、待ちの
        途中で参照しても補正できない。"""
        total = self._paused_total
        if not self._resume_event.is_set():
            total += time.perf_counter() - self._pause_started
        return total

    # NOTE: Use this function if you want to get out from a command loop by yourself
    def finish(self) -> None:
        self.alive = False
        self.checkIfAlive()

    def _instantiate_sub_command(
        self, target_cls: type[PythonCommand]
    ) -> PythonCommand:
        """call_command 用の子コマンドをシグネチャに応じて生成する。"""
        cam = getattr(self, "camera", None)
        gui = getattr(self, "gui", None)
        audio = getattr(self, "audio", None)
        if issubclass(target_cls, ImageProcPythonCommand):
            try:
                sig = inspect.signature(target_cls.__init__)
                params = [
                    p
                    for name, p in sig.parameters.items()
                    if name != "self"
                    and p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
                has_varargs = any(
                    p.kind == inspect.Parameter.VAR_POSITIONAL
                    for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                params = []
                has_varargs = False
            if (has_varargs or len(params) >= 2) and gui is not None:
                sub: PythonCommand = target_cls(cam, gui)
            else:
                sub = target_cls(cam)
            try:
                sub.audio = audio
                if hasattr(sub, "onSoundDetected") and not hasattr(
                    sub, "_sound_triggers"
                ):
                    sub._sound_triggers = []
            except Exception:
                pass
            return sub
        if issubclass(target_cls, AudioPythonCommand):
            try:
                sig = inspect.signature(target_cls.__init__)
                accepts_audio = any(
                    name != "self"
                    and p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        inspect.Parameter.VAR_POSITIONAL,
                    )
                    for name, p in sig.parameters.items()
                )
            except (TypeError, ValueError):
                accepts_audio = False
            if accepts_audio:
                return target_cls(audio)
            return target_cls()
        return target_cls()

    def _bind_sub_command(
        self,
        sub: PythonCommand,
        *,
        resolved_inputs: dict[str, Any] | None = None,
        depth: int | None = None,
    ) -> None:
        """子コマンドへ実行制御・入力・停止要求・RunContext を引き継ぐ."""
        parent = self
        shared_attrs: dict[str, Any] = {
            "keys": self.keys,
            "input_source": getattr(self, "input_source", "script"),
            "alive": True,
            "_stop_event": self._stop_event,
            "_resume_event": self._resume_event,
            "_paused_total": self._paused_total,
            "_pause_started": self._pause_started,
            "gui_root": getattr(self, "gui_root", None),
            "serial_config": getattr(self, "serial_config", None),
            "_run_context": getattr(self, "_run_context", None),
            "_watch_poll": getattr(self, "_watch_poll", None),
        }
        if resolved_inputs is not None:
            shared_attrs["pokecon_input_values"] = resolved_inputs
        if depth is not None:
            shared_attrs["_call_command_depth"] = depth
        if getattr(self, "sub_log_queue", None) is not None:
            shared_attrs["sub_log_queue"] = getattr(self, "sub_log_queue")
        for attr, val in shared_attrs.items():
            try:
                setattr(sub, attr, val)
            except Exception:
                pass

        # 二重ラップを避けつつ、子側の終了後始末で親の keys.end() が走らないよう無効化する。
        if not getattr(sub, "_bound_to_parent", False):
            orig_check_alive = sub.checkIfAlive

            def _child_cleanup(_ser: Any = None) -> None:
                return None

            def _child_check_alive() -> bool:
                if not parent.alive or parent._stop_event.is_set():
                    sub.alive = False
                return bool(orig_check_alive())

            try:
                setattr(sub, "_cleanup", _child_cleanup)
                setattr(sub, "checkIfAlive", _child_check_alive)
                setattr(sub, "_bound_to_parent", True)
            except Exception:
                pass

    def use(self, cmd_cls: type[_TCmd], *, fresh: bool = False) -> _TCmd:
        """別コマンドクラスを親に紐づけて取得し、任意のメソッドを 1 行で呼べるようにする.

        親コマンドの 1 回の実行中は `cmd_cls` ごとにインスタンスをキャッシュし、
        内部状態（OCR エンジンや追跡日時など）を再利用する。`fresh=True` なら新規生成する。
        """
        if not isinstance(cmd_cls, type) or not issubclass(cmd_cls, PythonCommand):
            raise TypeError(
                f"use() には PythonCommand のサブクラスを指定してください: {cmd_cls!r}"
            )
        if (
            issubclass(cmd_cls, ImageProcPythonCommand)
            and getattr(self, "camera", None) is None
        ):
            raise TypeError(
                f"{cmd_cls.__name__} は画像処理コマンドのため、"
                "カメラ付きの親コマンドからのみ use() できます"
            )
        self.checkIfAlive()
        cache = getattr(self, "_sub_command_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._sub_command_cache = cache
        if not fresh and cmd_cls in cache:
            cached = cache[cmd_cls]
            self._bind_sub_command(cached)
            return cached

        sub = self._instantiate_sub_command(cmd_cls)
        self._bind_sub_command(sub)
        sub.__post_init__()
        cache[cmd_cls] = sub
        return sub

    def call_command(
        self,
        name: str,
        *,
        inputs: dict[str, Any] | None = None,
        input_policy: str = "default",
    ) -> None:
        """登録済みコマンドを NAME で安全に呼び出す（直接 import 不要）。

        子コマンドが `self.finish()` を呼んでも親の `keys` や実行寿命は壊さず、
        親側の停止要求（`sendStopRequest`）と `WatchTriggeredError` は伝播させる。
        """
        from pokecon.domain import inputs as input_domain
        from pokecon.runtime.command_registry import resolve_command_class

        self.checkIfAlive()
        max_depth = 8
        depth = int(getattr(self, "_call_command_depth", 0))
        if depth >= max_depth:
            raise RuntimeError(
                f"call_command の呼び出し深さが上限（{max_depth}）を超えました: {name}"
            )

        key = str(name or "").strip()
        target_cls = resolve_command_class(key)
        if target_cls is None or not issubclass(target_cls, PythonCommand):
            raise ValueError(f"呼び出し先のコマンドが見つかりません: {key!r}")

        if input_policy not in ("default", "fail"):
            raise ValueError(
                "call_command の input_policy は 'default' または 'fail' を指定してください"
            )
        raw_spec = getattr(target_cls, "POKECON_INPUTS", None)
        resolved_inputs: dict[str, Any] = {}
        if raw_spec:
            specs, spec_errors = input_domain.parse_spec(raw_spec, _POKECON_APP_DIR)
            if spec_errors:
                raise ValueError(
                    f"コマンド '{key}' の POKECON_INPUTS 定義が不正です: "
                    + "; ".join(spec_errors)
                )
            res = input_domain.resolve(
                specs, inputs or {}, input_policy, _POKECON_APP_DIR
            )
            if not res.ok:
                parts = list(res.errors) + [
                    f"必須引数が未指定です: {m.get('key', '?')}" for m in res.missing
                ]
                raise ValueError(
                    f"コマンド '{key}' の実行時引数を解決できませんでした: "
                    + "; ".join(parts)
                )
            resolved_inputs = dict(res.values)
        elif inputs:
            raise ValueError(f"コマンド '{key}' は POKECON_INPUTS を宣言していません")

        sub = self._instantiate_sub_command(target_cls)
        self._bind_sub_command(
            sub,
            resolved_inputs=resolved_inputs,
            depth=depth + 1,
        )

        resolved_name = str(getattr(target_cls, "NAME", target_cls.__name__))
        ctx = getattr(self, "_run_context", None)
        report = getattr(ctx, "report", None)
        try:
            sub.__post_init__()
            sub.do()
        except StopThread:
            if not self.alive or self._stop_event.is_set():
                raise
            # 子が自発的に finish() しただけなら正常終了として親へ戻る。
        except BaseException as exc:
            if report is not None and callable(getattr(report, "record", None)):
                try:
                    report.record(
                        event="call_command",
                        command=resolved_name,
                        status="error",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                except Exception:
                    pass
            raise
        finally:
            try:
                self._paused_total = max(
                    self._paused_total, float(getattr(sub, "_paused_total", 0.0))
                )
            except Exception:
                pass

        if report is not None and callable(getattr(report, "record", None)):
            try:
                report.record(
                    event="call_command",
                    command=resolved_name,
                    status="ok",
                )
            except Exception:
                pass
        self.checkIfAlive()

    def input_value(self, key: str, default: Any = _MISSING) -> Any:
        """Start 前に確定した実行時引数を返す。

        `POKECON_INPUTS` の `key` を読む。未定義なら `KeyError`。
        `default` を渡したときだけ、未定義の代わりにそれを返す。
        """
        values = getattr(self, "pokecon_input_values", None)
        if isinstance(values, dict) and key in values:
            return values[key]
        if default is not _MISSING:
            return default
        raise KeyError(f"実行時引数がありません: {key}")

    def option_template(self, set_name: str, value: Any) -> str:
        """選択肢セットの値から、実在する画像のパス（拡張子込み）を返す。

        セットに無い値・読めないセットは `OptionSetError`（回復可能）。
        """
        return option_sets.option_template(_POKECON_APP_DIR, set_name, value)

    def pokecon_list(self, values: Any) -> Any:
        """一覧ブロック用の型確認。文字列を部分一致で扱わない。"""
        if not isinstance(values, (list, tuple)):
            raise TypeError(
                "一覧が必要です（単一選択の文字列が渡されています）: "
                f"{type(values).__name__}"
            )
        return values

    def pokecon_list_remove(self, values: Any, value: Any) -> None:
        """一覧に値があれば外す（無ければ何もしない）。"""
        target = self.pokecon_list(values)
        if value in target:
            target.remove(value)

    # -- 出力先の使い分け ---------------------------------------------------

    def print2(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """ログタブの「下側」へ出す。print と同じ書き方で使える。

        print は常時流れる進捗に使い、こちらは「後で見返したい結果」に
        使う。欄が分かれていれば、進捗がいくら流れても結果は残る。
        例) print("探索中...") / print2("見つかった: 色違い 3体目")

        出力先の解決には注意が要る。Window.py は起動時に __main__ と
        して実行されるため、ここで import Window とすると Python は
        同じファイルをもう一度読み込み、別モジュールとして扱う。
        その結果 sub_log_queue が2つでき、こちらが入れたキューを
        GUI 側は見ないまま（＝画面に何も出ないまま）になる。
        そこで実行中の __main__ を先に見て、そこに sub_log_queue が
        あればそれを使う。GUI が無い場合は通常の print へ落とす。
        """
        text = sep.join(str(a) for a in args) + end
        queue = self._subLogQueue()
        if queue is None:
            # GUI が無い（CUI 実行・テスト）。標準出力へ出しておけば失われない
            print(text, end="")
            return
        queue.put(text)

    def _subLogQueue(self) -> Any | None:
        """副ログ用のキューを返す。取れなければ None。

        旧実装は __main__ → import Window の順に sub_log_queue を探して
        いた。しかし Window.py はモジュール直下にこの名前を持たない
        （実体は LogPane.sub_log_queue で、Window は描画のとき参照する
        だけ）。そのため必ず None が返り、print2 / log2 は常に通常の
        print へ落ちて副ログ欄は永久に空だった。例外が出ないぶん、
        「動いているのに何も出ない」形で気づきにくい。

        LogPane を直接見る。LogPane.py が import するのは queue /
        threading / tkinter / typing だけで Commands を参照しないため
        循環しない（import Window のほうが Window→Commands→本モジュール
        の循環になっていた）。常に通常のモジュールとして読まれるので、
        Window.py が __main__ として動くときにキューが2つできる問題も
        起きない。CUI やテストでも読み込むだけで取れる。

        self.sub_log_queue を先に見るのは差し替え用。Window から明示的に
        注入したい場合や、テストで受け皿を差し込む場合に使う。
        """
        queue = getattr(self, "sub_log_queue", None)
        if queue is not None:
            return queue
        try:
            from pokecon.ui import LogPane
        except Exception:
            return None
        return getattr(LogPane, "sub_log_queue", None)

    def log2(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """print2 の別名。ログとして残す意図を明示したいとき用。"""
        self.print2(*args, sep=sep, end=end)

    # -- ext 互換 2 画面出力（Output#1=標準ログ / Output#2=副ログ） ----------

    def _clearLogTarget(self, target: str) -> None:
        """指定ログ欄の消去をキューへ積む。GUI 不在でも安全に無視する。"""
        from pokecon.domain.log_model import LogClearCommand

        injected = getattr(self, "sub_log_queue", None)
        if target == "pins" and injected is not None:
            injected.put(LogClearCommand(target="pins"))
            return
        try:
            from pokecon.ui import LogPane

            LogPane.clearLogTarget(target)
        except Exception:
            logger.debug(f"ログ欄の消去キュー投入をスキップしました: {target}")

    def _printWithMode(
        self,
        mode: str,
        target: str,
        args: tuple[Any, ...],
        *,
        sep: str = " ",
        end: str = "\n",
    ) -> None:
        """ext 互換の mode ('a' 追記 / 'w' クリア後出力 / 'd' クリアのみ) を処理する。"""
        m = str(mode).strip().lower()
        if m not in ("a", "w", "d"):
            raise ValueError(f"print モードは 'a' / 'w' / 'd' のいずれかです: {mode!r}")
        if m in ("w", "d"):
            self._clearLogTarget(target)
        if m == "d":
            return
        if target == "pins":
            self.print2(*args, sep=sep, end=end)
        else:
            print(*args, sep=sep, end=end)

    def print_t1(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Output#1（標準ログ）へ出力する（ext 互換）。"""
        print(*args, sep=sep, end=end)

    def print_t2(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Output#2（副ログ / print2 経路）へ出力する（ext 互換）。"""
        self.print2(*args, sep=sep, end=end)

    def print_s(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Stdout 側（標準ログ）へ出力する（ext 互換）。"""
        self.print_t1(*args, sep=sep, end=end)

    def print_ts(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Stdout 選択側（標準ログ）へ出力する（ext 互換）。"""
        self.print_t1(*args, sep=sep, end=end)

    def print_t(self, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Stdout 非選択側（副ログ）へ出力する（ext 互換）。"""
        self.print_t2(*args, sep=sep, end=end)

    def print_t1b(self, mode: str, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Output#1 へモード指定（'a'/'w'/'d'）で出力する（ext 互換）。"""
        self._printWithMode(mode, "stream", args, sep=sep, end=end)

    def print_t2b(self, mode: str, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Output#2 へモード指定（'a'/'w'/'d'）で出力する（ext 互換）。"""
        self._printWithMode(mode, "pins", args, sep=sep, end=end)

    def print_tbs(self, mode: str, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Stdout 選択側へモード指定（'a'/'w'/'d'）で出力する（ext 互換）。"""
        self._printWithMode(mode, "stream", args, sep=sep, end=end)

    def print_tb(self, mode: str, *args: Any, sep: str = " ", end: str = "\n") -> None:
        """Stdout 非選択側へモード指定（'a'/'w'/'d'）で出力する（ext 互換）。"""
        self._printWithMode(mode, "pins", args, sep=sep, end=end)

    # Use time glitch

    def _resolveDiscordName(self, name: str | None, keys: str) -> str | None:
        """ext 互換の keys 引数から Webhook 名を補完する。"""
        if name:
            return name
        if not keys or keys == "DISCORD_WEBHOOK":
            return None
        webhooks = getattr(self.Discord, "webhooks", None)
        if isinstance(webhooks, list):
            for wh in webhooks:
                if isinstance(wh, dict) and wh.get("name") == keys:
                    return keys
        return None

    def discord_text(
        self,
        content: str = "",
        index: int = 0,
        name: str | None = None,
        keys: str = "DISCORD_WEBHOOK",
    ) -> bool:
        """
        Discordにテキストメッセージを送信します。

        Args:
            content (str): 送信するテキストメッセージ。デフォルトは空文字列です。
            index (int): メッセージのインデックス番号。デフォルトは0です。
            name Optional(str): 通知先Webhookの名前。indexよりも優先されます。
            keys (str): ext 互換の Webhook 設定キー名。Webhook 名と一致すれば name として扱う。

        Returns:
            bool: 成功時はTrue、失敗時はFalse
        """
        without_image = True
        try:
            resolved_name = self._resolveDiscordName(name, keys)
            if resolved_name:
                self.Discord.send_message(
                    index=index,
                    content=content,
                    name=resolved_name,
                    without_image=without_image,
                )
            else:
                self.Discord.send_message(
                    index=index, content=content, without_image=without_image
                )

            return True
        except Exception as e:
            logger.error(f"Failed to send Discord text notification: {str(e)}")
            print(traceback.format_exc())
            return False

    def LINE_text(self, txt: str = "", token: str = "token") -> bool:
        """LINE Notify 互換スタブ（サービス終了済みのため送信せず警告ログのみ記録）。"""
        _ = token
        logger.warning(
            "LINE Notify はサービス終了済みのため LINE_text をスキップしました。"
            "代わりに discord_text() の利用を検討してください。"
        )
        if txt:
            logger.info(f"[LINE_text 互換スタブ] {txt}")
        return False

    # direct serial
    def direct_serial(self, serialcommands: list[str], waittime: list[float]) -> None:
        """生の文字列をそのまま送る。1件ごとに停止・一時停止を見る。

        旧実装はリストごと Keys 側へ丸投げしていたため、次の3つがあった。
        ①送信の手前で _gate() を通らないので、Pause 中でも送信が始まり、
        停止要求も見ない ②Keys 側の time.sleep は停止イベントを見ないため、
        リストの途中で Stop しても全件を送り終えるまで止まらない（waittime
        が長いとその間ずっと効かない）③zip が短い方に合わせて黙って
        打ち切るので、数がずれると後ろが無言で送られない。

        ループをこちら側へ持ち上げ、1件ごとに関所（_gate）と停止対応の
        待ち（wait）を挟む。Keys.py は触らずに済む。self.keys が None の
        場合も _gate が StopThread にするので、AttributeError にならない。
        """
        if len(serialcommands) != len(waittime):
            raise ValueError(
                f"serialcommands({len(serialcommands)}件)と"
                f"waittime({len(waittime)}件)の数が違います。"
            )
        # 余計なものが付いている可能性があるので確認して削除する
        checkedcommands = []
        for row in serialcommands:
            checkedcommands.append(row.replace("\r", "").replace("\n", ""))

        for row, wtime in zip(checkedcommands, waittime):
            self._gate()
            self.wait(float(wtime))
            # 待ちはこちらで済ませたので、Keys 側では待たせない
            self.keys.serialcommand_direct_send([row], [0.0])

    # Reload COM port (temporary function)
    def reload_com_port(self, retry: int = 3) -> bool:
        """COM ポートを開き直す。

        旧実装は closeSerial 後に自分自身を再帰呼び出ししていたため、
        切断に失敗して isOpened() が True を返し続けると RecursionError で
        落ちた。回数上限つきのループに置き換える。

        設定は Window が Start の直前に serial_config へ写した通常値だけを
        使う。ここで tk 変数（settings.com_port など）を読んではいけない。
        このメソッドはワーカースレッドで走るため、Tcl インタプリタを別の
        スレッドから触ることになり Tkinter の制約に反する。設定ファイルの
        読み直し（Settings.GuiSettings / configparser）も行わない。設定を
        読む責務を Window とここの2箇所に置くと、画面に出ている値と実際に
        繋ぐ先が食い違う経路ができる。
        """
        if self.keys is None or getattr(self.keys, "ser", None) is None:
            msg = "シリアルが未接続のため COM ポートを開き直せません。"
            print(msg)
            logger.error(msg)
            return False

        config = self._serialConfig()
        if config is None:
            return False

        port = config["com_port"]
        name = config["com_port_name"]
        baud = config["baud_rate"]

        for _ in range(max(1, retry)):
            if self.keys.ser.isOpened():
                print("Port is already opened and being closed.")
                self.keys.ser.closeSerial()
                if self.keys.ser.isOpened():
                    logger.warning("Failed to close the port. retrying...")
                    self.wait(0.5)
                    continue

            if self.keys.ser.openSerial(port, name, baud):
                from pokecon.domain.procon_color import is_bcon_transport

                target = getattr(self.keys.ser, "transport", None)
                if target is not None and is_bcon_transport(target):
                    if not target.hello(timeout=3.0):
                        self.keys.ser.closeSerial()
                        self.wait(0.5)
                        continue
                    if not self.keys.ser.startLiveWorker():
                        self.keys.ser.closeSerial()
                        self.wait(0.5)
                        continue
                msg = f"COM Port {name or port} connected successfully"
                print(msg)
                logger.debug(msg)
                return True

            self.wait(0.5)

        msg = f"COM Port {name or port} failed to reconnect"
        print(msg)
        logger.error(msg)
        return False

    def _serialConfig(self) -> dict[str, Any] | None:
        """Window が写した COM 設定を検証して返す。不正なら None。

        代わりの設定をここで作らないのが要点。無ければ「開き直せない」と
        知らせて失敗する。黙って既定の settings.ini を読むと、プロファイル
        起動中の台が別の台の COM 番号へ繋ぎに行く（launcher.py はプロファイル
        ごとに別プロセスを起こすので、並列起動は現実的な運用）。
        """
        config = getattr(self, "serial_config", None)
        if not isinstance(config, dict):
            msg = "COM の設定を受け取っていないため開き直せません。"
            print(msg)
            logger.error(
                f"serial_config is missing or invalid: {type(config).__name__}"
            )
            return None

        try:
            port = int(config["com_port"])
            name = str(config["com_port_name"])
            baud = int(config["baud_rate"])
        except (KeyError, TypeError, ValueError) as e:
            msg = f"COM の設定が不正なため開き直せません: {e}"
            print(msg)
            logger.error(msg)
            return None

        if not name and port <= 0:
            msg = "COM の設定が空のため開き直せません。"
            print(msg)
            logger.error(msg)
            return None

        return {"com_port": port, "com_port_name": name, "baud_rate": baud}


class ImageProcPythonCommand(PythonCommand, VisionMixin):
    """画像認識つきのコマンド基底クラス。

    画像認識の本体は domain 層（VisionMixin）にある。このクラスは
      PythonCommand（実行制御・操作・待ち・通知）と VisionMixin（画像認識）を
      重ねるだけの薄い層である。
    名前・継承関係・コンストラクタ引数は従来どおりなので、既存の設定は
      変えずに使える。
    ``template_path_name`` は ext 互換の参照属性で、``setTemplateDir()`` と
      同期し、コマンド開始（``__post_init__``）時に既定 ``TEMPLATE_PATH`` へ戻る。
    """

    template_path_name: str = TEMPLATE_PATH

    def __init__(self, cam: Any, gui: Any = None) -> None:
        super().__init__()
        # 画像認識に使う状態（camera / gui / GPU まわり）は VisionMixin が
        #   用意する。cv2.cuda_GpuMat() は CUDA 無効ビルドで AttributeError に
        #   なるため、実際に GPU 版を呼んだときだけ確保する作りも移してある。
        self._initVision(cam, gui)
        ImageProcPythonCommand.template_path_name = self.template_path_name

    def setTemplateDir(self, path: str | os.PathLike[str] | None) -> str:
        """テンプレート探索ディレクトリを切り替え、クラス属性も同期する（ext 互換）."""
        resolved = super().setTemplateDir(path)
        ImageProcPythonCommand.template_path_name = resolved
        return resolved

    def __post_init__(self) -> None:
        """通知の実体をカメラ付きで作り直し、テンプレート参照先を既定へ戻す。

        これは画像認識ではなく通知・開始時の初期化なので、VisionMixin には置いていない。
        Discord_Notify はこのファイルが読み込んでおり、
        画像認識側からは見えないため。
        """
        self.setTemplateDir(None)
        self.Discord = Discord_Notify(camera=self.camera)

    def _ensure_screen_handle(self) -> Any:
        # パック所属・依存関係・停止チェックがコマンド個体ごとに異なるため self に保持する。
        screen = getattr(self, "_screen_handle", None)
        if screen is None:
            from pokecon.paths import BASE_DIR
            from pokecon.runtime.command_context import ScreenHandle

            ctx = self._ensure_run_context()

            def _read_cam() -> Any | None:
                cam = getattr(self, "camera", None)
                if cam is None:
                    return None
                return cam.readFrame()

            screen = ScreenHandle(
                ctx.run_id,
                store=ctx.store,
                frame_getter=_read_cam,
                app_dir=BASE_DIR,
                active_pack=getattr(self, "_pokecon_pack_name", None),
                requires=tuple(getattr(self, "_pokecon_pack_requires", ()) or ()),
                check_alive=self.checkIfAlive,
                command=self,
            )
            self._screen_handle = screen
        return screen

    @property
    def screen(self) -> Any:
        """観測・OCR・待機・証拠保存（find / ocr / describe / wait_until / keep / scan_grid）への窓口。"""
        return self._ensure_screen_handle()

    def _ensure_switch2_handle(self) -> Any:
        # Switch 2 判定ハンドルはカメラ参照をコマンド個体ごとに束ねる。
        handle = getattr(self, "_switch2_handle", None)
        if handle is None:
            from pokecon.runtime.switch2_handle import Switch2Handle

            def _read_cam() -> Any | None:
                cam = getattr(self, "camera", None)
                if cam is None:
                    return None
                return cam.readFrame()

            handle = Switch2Handle(_read_cam)
            self._switch2_handle = handle
        return handle

    @property
    def switch2(self) -> Any:
        """Switch 2 固有の読み取り・判定 API（is_home / home_cursor / is_settings / read_dt_menu_datetime 等）。"""
        return self._ensure_switch2_handle()

    def discord_image(
        self,
        content: str = "",
        index: int = 0,
        name: str | None = None,
        crop_fmt: Any = "",
        crop: Any = None,
        keys: str = "DISCORD_WEBHOOK",
    ) -> bool:
        """
        Discordにテキストと画像を送信します。

        Args:
            content (str): 送信するテキストメッセージ。デフォルトは空文字列です。
            index (int): メッセージのインデックス番号。デフォルトは0です。
            name Optional(str): 通知先Webhookの名前。indexよりも優先されます。
            crop_fmt (int | str): ext 互換の切り抜き座標形式（"" / 1〜4 / 11〜14）。
            crop (Sequence[int] | None): 切り抜き矩形。空なら全画面を送信。
            keys (str): ext 互換の Webhook 設定キー名。

        Returns:
            bool: 成功時はTrue、失敗時はFalse
        """
        from pokecon.domain.vision.crop import normalize_crop

        try:
            norm_crop = normalize_crop(crop, crop_fmt)
            image_bgr = (
                self.getCameraImage(crop_fmt="", crop=norm_crop) if norm_crop else None
            )
            resolved_name = self._resolveDiscordName(name, keys)
            kwargs: dict[str, Any] = {"index": index, "content": content}
            if resolved_name:
                kwargs["name"] = resolved_name
            if image_bgr is not None:
                kwargs["image_bgr"] = image_bgr
            self.Discord.send_message(**kwargs)
            return True
        except Exception:
            logger.error("Failed to send Discord image notification.")
            print(traceback.format_exc())
            return False

    def LINE_image(
        self,
        txt: str = "",
        crop_fmt: Any = "",
        crop: Any = None,
        token: str = "token",
    ) -> bool:
        """LINE Notify 互換スタブ（サービス終了済みのため送信せず警告ログのみ記録）。"""
        from pokecon.domain.vision.crop import normalize_crop

        _ = token
        # 座標指定の誤りだけ早期に検知できるよう正規化を通しておく
        normalize_crop(crop, crop_fmt)
        logger.warning(
            "LINE Notify はサービス終了済みのため LINE_image をスキップしました。"
            "代わりに discord_image() の利用を検討してください。"
        )
        if txt:
            logger.info(f"[LINE_image 互換スタブ] {txt}")
        return False


class ImageProcAudioPythonCommand(ImageProcPythonCommand, AudioMixin):
    """画像認識＋音声検知の併用基底クラス。

    Blockly の画像ブロックと音声ブロックの併用時に使う。
    実行側（command_panel の ImageProc 分岐）にそのまま載る。
    カメラ・GUI は位置引数で、音声源は audio 引数か属性で渡す。
    """

    def __init__(self, cam: Any, gui: Any = None, audio: Any = None) -> None:
        super().__init__(cam, gui)
        self._initAudio(audio)


class AudioPythonCommand(PythonCommand, AudioMixin):
    """音声検知つきのコマンド基底クラス（ImageProcPythonCommand の音声版）。"""

    def __init__(self, audio: Any = None) -> None:
        super().__init__()
        self._initAudio(audio)
