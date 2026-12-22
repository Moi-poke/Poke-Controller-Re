"""IMU の 3D ジャイロプレビュー（pygame 子プロセス）。

Tk 側の ``MotionPreview`` が毎サンプル ``Orientation`` を積分し、共有メモリへ
クォータニオンと monotonic 時刻を非ブロッキングで公開する。pygame の窓は
別プロセス（spawn）で動かし、Tk/SDL のグローバル状態を共有しない。

子プロセスは Tk もハードウェアも触らない。受け取った最新姿勢を 60fps で
描くだけ。滑らかなモデルと質感の描画は ``imu_preview_gpu`` が担う。
"""

from __future__ import annotations

import ctypes
import importlib.util
import multiprocessing
import os
import sys
import threading
import time
import traceback
from typing import Any, Final

from pokecon.domain.controller_preview import PreviewControls
from pokecon.domain.imu_orientation import Orientation, relative_orientation
from pokecon.ui.imu.preview_fonts import PreviewFonts as _Fonts
from pokecon.ui.imu.preview_hud import (
    _RESET_RECT,
    _TAB_RECTS,
    _badge as _badge,
    _draw_ui,
    _mix as _mix,
    _point_in_rect,
    _window_caption,
    hud_state_key,
)

#: 子プロセスの窓サイズ（要件の目安 720x540）。
WINDOW_W: Final = 720
WINDOW_H: Final = 540
FPS: Final = 60

#: これを超えて新しいサンプルが来なければ「入力停止」と表示する。
STALE_SECONDS: Final = 0.5
#: Orientation が積分に使う 1 ステップの上限。これより大きい dt は
#: ギャップとして 0.0 を渡し、回転を飛ばす（ドメイン側も >0.1s は捨てる）。
MAX_STEP_SECONDS: Final = 0.1

#: start() が子の初期化を待つ上限。待ち切れなくてもプロセスが生きていれば
#: 起動成功として返し、窓は後から出る。
START_READY_TIMEOUT_S: Final = 1.5
#: close() の終了待ち。child は 60fps で stop_event を見るので通常は一瞬。
CLOSE_JOIN_S: Final = 1.0
TERMINATE_JOIN_S: Final = 0.5

#: 姿勢と操作を同じ世代で渡す。時刻は別々に持ち、入力途絶を混同しない。
#: 0..3=姿勢、4=IMU時刻、5=世代、6=ボタン、7..10=左右スティック、
#: 11=パッド接続状態、12=パッド取得時刻。
_SNAPSHOT_LEN: Final = 13
_STAMP_INDEX: Final = 4
_SEQ_INDEX: Final = 5
_CONTROLS_STAMP_INDEX: Final = 12
_ERROR_BYTES: Final = 4096


class MotionPreview:
    """IMU の 3D プレビューを別プロセスで開く。

    - ``push(sample, controls, controls_stamp)``: IMU 6値と同じ入力源の操作状態、
      その取得時刻を渡す。姿勢は毎サンプル積分し、最新値を共有メモリへ公開する。
    - 正面リセットは子の表示基準だけを変更する。現在の持ち方を正面とし、
      以後はその姿勢からの相対回転を表示する。積分状態と送出値は変えない。
    - ``close()`` は stop を立て、join を bounded に待ってから terminate/kill。
      再 ``start()`` できる。close 後も送信側へ影響を与えない。

    子プロセスの起動失敗は ``start()`` が ``RuntimeError`` を投げる。
    起動後に落ちた場合は ``is_alive()`` が False になり、``last_error`` /
    ``exitcode`` で理由を確認できる。
    """

    def __init__(self) -> None:
        self._ctx = multiprocessing.get_context("spawn")
        self._process: Any = None
        self._snapshot: Any = None
        self._stop_event: Any = None
        self._ready_event: Any = None
        self._error_buf: Any = None
        self._write_lock: Any = threading.Lock()
        self._orientation = Orientation()
        self._orient_lock = threading.Lock()
        self._last_stamp: float | None = None
        self._last_error_text = ""
        self._last_exitcode: int | None = None

    # ------------------------------------------------------------------ 公開API
    def start(self) -> None:
        """子プロセスを起動する。すでに生きていれば何もしない。

        失敗（pygame なし、spawn 失敗、子の即時エラー）は例外にする。
        """
        if self._process is not None:
            if self._process.is_alive():
                return
            self._close_process()

        try:
            pygame_spec = importlib.util.find_spec("pygame")
        except Exception:
            pygame_spec = None
        if pygame_spec is None:
            raise RuntimeError("pygame が見つかりません（IMU 3Dプレビューに必要です）")

        self._last_error_text = ""
        self._last_exitcode = None
        self._last_stamp = None
        self._orientation.reset()
        self._snapshot = self._ctx.RawArray(ctypes.c_double, _SNAPSHOT_LEN)
        self._stop_event = self._ctx.Event()
        self._ready_event = self._ctx.Event()
        self._error_buf = self._ctx.RawArray(ctypes.c_char, _ERROR_BYTES)

        process = self._ctx.Process(
            target=_preview_main,
            args=(
                self._snapshot,
                self._stop_event,
                self._ready_event,
                self._error_buf,
            ),
            name="pokecon-imu-preview",
            daemon=True,
        )
        self._process = process
        try:
            process.start()
        except Exception as exc:
            self._process = None
            self._clear_shared()
            raise RuntimeError(f"3Dプレビューを起動できません: {exc}") from exc

        self._wait_ready(process)

    def push(
        self,
        sample: tuple[int, int, int, int, int, int],
        controls: PreviewControls,
        controls_stamp: float,
    ) -> None:
        """生サンプル 1 件を積分して最新姿勢を子へ公開する（非ブロッキング）。"""
        if not self.is_alive():
            return

        with self._orient_lock:
            now = time.monotonic()
            last = self._last_stamp
            self._last_stamp = now
            if last is None:
                dt = 0.0
            else:
                dt = now - last
                if dt <= 0.0 or dt > MAX_STEP_SECONDS:
                    # ギャップは回転を飛ばす。ドメインも >0.1s は積分しない。
                    dt = 0.0

            self._orientation.update(sample, dt)
            quaternion = self._orientation.quaternion
        self._publish(quaternion, now, controls, controls_stamp)

    def close(self) -> None:
        """子を止めて共有資源を解放する。多重呼び出し・未起動でも安全。"""
        self._close_process()
        self._clear_shared()

    def is_alive(self) -> bool:
        process = self._process
        if process is None:
            return False
        try:
            return bool(process.is_alive())
        except Exception:
            return False

    @property
    def last_error(self) -> str:
        """子が書き残したエラー（トレースバック）。なければ空文字。"""
        return self._read_error()

    @property
    def exitcode(self) -> int | None:
        process = self._process
        if process is None:
            return self._last_exitcode
        try:
            return process.exitcode
        except Exception:
            return None

    # ------------------------------------------------------------------ 内部
    def _publish(
        self,
        quaternion: tuple[float, float, float, float],
        stamp: float,
        controls: PreviewControls,
        controls_stamp: float,
    ) -> None:
        snapshot = self._snapshot
        lock = self._write_lock
        if snapshot is None or lock is None:
            return
        if not lock.acquire(False):
            # 別スレッドが書き中。次のサンプルで十分。
            return
        try:
            sequence = int(snapshot[_SEQ_INDEX])
            # 奇数 = 書き込み中。子はこの間を読まない。
            snapshot[_SEQ_INDEX] = float(sequence + 1)
            snapshot[0] = float(quaternion[0])
            snapshot[1] = float(quaternion[1])
            snapshot[2] = float(quaternion[2])
            snapshot[3] = float(quaternion[3])
            snapshot[_STAMP_INDEX] = float(stamp)
            snapshot[6] = float(controls.buttons)
            snapshot[7] = controls.lx
            snapshot[8] = controls.ly
            snapshot[9] = controls.rx
            snapshot[10] = controls.ry
            snapshot[11] = float(controls.connected)
            snapshot[_CONTROLS_STAMP_INDEX] = controls_stamp
            snapshot[_SEQ_INDEX] = float(sequence + 2)
        finally:
            lock.release()

    def _wait_ready(self, process: Any) -> None:
        ready = self._ready_event
        deadline = time.monotonic() + START_READY_TIMEOUT_S
        while time.monotonic() < deadline:
            if ready is not None and ready.wait(0.05):
                return
            if self._read_error():
                break
            if not process.is_alive():
                break
        if ready is not None and ready.is_set():
            return
        error = self._read_error()
        if error or not process.is_alive():
            self.close()
            raise RuntimeError(error or "3Dプレビューの初期化に失敗しました")

    def _close_process(self) -> None:
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            stop = self._stop_event
            if stop is not None:
                stop.set()
            if process.is_alive():
                process.join(CLOSE_JOIN_S)
            if process.is_alive():
                process.terminate()
                process.join(TERMINATE_JOIN_S)
            if process.is_alive():
                process.kill()
                process.join(TERMINATE_JOIN_S)
        except Exception:
            pass
        # 終了直前のエラー / 終了コードも残す。
        self._read_error()
        try:
            self._last_exitcode = process.exitcode
        except Exception:
            self._last_exitcode = None
        try:
            process.close()
        except Exception:
            pass

    def _clear_shared(self) -> None:
        self._snapshot = None
        self._stop_event = None
        self._ready_event = None
        self._error_buf = None
        self._last_stamp = None

    def _read_error(self) -> str:
        buffer = self._error_buf
        if buffer is None:
            return self._last_error_text
        try:
            raw = bytes(buffer.raw).split(b"\0", 1)[0]
        except Exception:
            return self._last_error_text
        text = raw.decode("utf-8", "replace").strip()
        if text:
            self._last_error_text = text
            return text
        return self._last_error_text


# ====================================================================== 子プロセス


def _preview_main(
    snapshot: Any,
    stop_event: Any,
    ready_event: Any,
    error_buf: Any,
) -> None:
    """spawn 子プロセスの入口（トップレベル関数）。

    pygame の import / 初期化に失敗しても親を巻き込まず、エラーを共有バッファと
    stderr に残して終了する。stdout には何も出さない。
    """
    pygame: Any = None
    try:
        # pygame の起動メッセージを抑止。SDL の窓は画面中央へ。
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        os.environ.setdefault("SDL_VIDEO_CENTERED", "1")
        import pygame as pygame_module

        pygame = pygame_module
        _run_preview(pygame, snapshot, stop_event, ready_event)
    except BaseException:
        error = traceback.format_exc()
        _write_child_error(error_buf, error)
        try:
            print(error, file=sys.stderr)
        except Exception:
            pass
    finally:
        if pygame is not None:
            try:
                pygame.quit()
            except Exception:
                pass


def _run_preview(
    pygame: Any,
    snapshot: Any,
    stop_event: Any,
    ready_event: Any,
) -> None:
    from pokecon.ui.imu_preview_gpu import PreviewRenderer

    pygame.display.init()
    pygame.font.init()
    pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MAJOR_VERSION, 3)
    pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MINOR_VERSION, 3)
    pygame.display.gl_set_attribute(
        pygame.GL_CONTEXT_PROFILE_MASK, pygame.GL_CONTEXT_PROFILE_CORE
    )
    pygame.display.gl_set_attribute(pygame.GL_DEPTH_SIZE, 24)
    pygame.display.set_mode((WINDOW_W, WINDOW_H), pygame.OPENGL | pygame.DOUBLEBUF)
    pygame.display.set_caption(_window_caption(1))
    clock = pygame.time.Clock()

    fonts = _Fonts(pygame)
    renderer = PreviewRenderer(pygame, (WINDOW_W, WINDOW_H))
    overlay = pygame.Surface((WINDOW_W, WINDOW_H), pygame.SRCALPHA)

    model_id = 1
    quaternion = (1.0, 0.0, 0.0, 0.0)
    orientation_reference = quaternion
    stamp = 0.0
    sequence = 0
    reset_pending = False
    controls = PreviewControls()
    controls_stamp = 0.0
    last_hud_key: tuple[Any, ...] | None = None

    if ready_event is not None:
        ready_event.set()

    running = True
    try:
        while running and not (stop_event is not None and stop_event.is_set()):
            now = time.monotonic()
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                    continue
                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        running = False
                    elif event.key in (pygame.K_1, pygame.K_KP1):
                        model_id = 1
                        pygame.display.set_caption(_window_caption(1))
                    elif event.key in (pygame.K_2, pygame.K_KP2):
                        model_id = 2
                        pygame.display.set_caption(_window_caption(2))
                    elif event.key in (pygame.K_3, pygame.K_KP3):
                        model_id = 3
                        pygame.display.set_caption(_window_caption(3))
                    elif event.key == pygame.K_r:
                        reset_pending = True
                    continue
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    if _point_in_rect(_RESET_RECT, event.pos):
                        reset_pending = True
                    else:
                        for index, rect in enumerate(_TAB_RECTS, start=1):
                            if _point_in_rect(rect, event.pos):
                                model_id = index
                                pygame.display.set_caption(_window_caption(index))
                                break

            latest = _read_snapshot(snapshot, sequence)
            if latest is not None:
                quaternion, stamp, sequence, controls, controls_stamp = latest
            if reset_pending and stamp > 0.0:
                # 新しい入力を待たず、最後に受け取った姿勢をその場で正面にする。
                orientation_reference = quaternion
                reset_pending = False
            display_quaternion = relative_orientation(quaternion, orientation_reference)

            age = (now - stamp) if stamp > 0.0 else None
            waiting = age is None
            stale = age is not None and age > STALE_SECONDS
            if waiting:
                dim = 0.55
            elif stale:
                dim = 0.68
            else:
                dim = 1.0
            if now - controls_stamp > STALE_SECONDS or not controls.connected:
                controls = PreviewControls()

            hud_key = hud_state_key(
                model_id,
                display_quaternion,
                stamp,
                age,
                reset_pending,
                pygame.mouse.get_pos(),
            )
            hud_dirty = hud_key != last_hud_key
            if hud_dirty:
                overlay.fill((0, 0, 0, 0))
                _draw_ui(
                    pygame,
                    overlay,
                    fonts,
                    model_id,
                    display_quaternion,
                    stamp,
                    age,
                    reset_pending,
                )
                last_hud_key = hud_key
            renderer.render(
                display_quaternion,
                model_id,
                dim,
                overlay,
                controls,
                overlay_dirty=hud_dirty,
            )
            pygame.display.flip()
            clock.tick(FPS)
    finally:
        renderer.close()


def _write_child_error(buffer: Any, text: str) -> None:
    if buffer is None:
        return
    try:
        raw = text.encode("utf-8", "replace")[: _ERROR_BYTES - 1]
        for index, value in enumerate(raw):
            buffer[index] = bytes((value,))
        buffer[len(raw)] = b"\0"
    except Exception:
        pass


def _read_snapshot(
    snapshot: Any, last_sequence: int
) -> (
    tuple[tuple[float, float, float, float], float, int, PreviewControls, float] | None
):
    """seqlock で最新スナップショットを読む。新しくなければ None。"""
    if snapshot is None:
        return None
    for _ in range(4):
        try:
            first = int(snapshot[_SEQ_INDEX])
        except Exception:
            return None
        if first <= 0 or (first & 1):
            return None
        quaternion = (
            float(snapshot[0]),
            float(snapshot[1]),
            float(snapshot[2]),
            float(snapshot[3]),
        )
        stamp = float(snapshot[_STAMP_INDEX])
        controls = PreviewControls(
            buttons=int(snapshot[6]),
            lx=float(snapshot[7]),
            ly=float(snapshot[8]),
            rx=float(snapshot[9]),
            ry=float(snapshot[10]),
            connected=bool(snapshot[11]),
        )
        controls_stamp = float(snapshot[_CONTROLS_STAMP_INDEX])
        try:
            second = int(snapshot[_SEQ_INDEX])
        except Exception:
            return None
        if first == second:
            if first == last_sequence:
                return None
            return quaternion, stamp, first, controls, controls_stamp
    return None


# ====================================================================== 描画


__all__ = ["MotionPreview"]
