"""IPC primitives, TCP loopback socket queue, and subprocess spawning for BCON."""

from __future__ import annotations

import base64
import math
import os
import pickle
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from typing import Any

from pokecon.domain.transport.bcon_protocol import BAUD_TABLE
from pokecon.domain.transport.bcon_shared import (
    imu_plan_frames as _imu_plan_frames,
)

PROC_PRESET_NAME = "switch-bcon"
PROC_PRESET_DESCRIPTION = (
    "Switch-bconへSTATEバイナリを送る（Pico 2 W・既定1Mbps・HELLO必須・別プロセス送出）"
)
PROC_RPC_MARGIN_S = 5.0
PROC_ALIVE_POLL_S = 0.2
PROC_IMU_INFLIGHT_MAX = 2
PROC_IMU_MERGE_MAX = 20
PROC_IMU_WINDOW_S = 0.1
PROC_IMU_BATCH_MAX = 64
PROC_IMU_CHUNKS_MAX = 3
PROC_HUNT_FIXED_S = 0.85
PROC_HUNT_UPGRADE_S = 3.8
PROC_HUNT_SLACK_S = 2.0
PROC_BAUD_HUNT_MIN_TIMEOUT_S = 45.0

_ALLOWED_CALLS = frozenset(
    {
        "is_open",
        "hello",
        "ping",
        "request_status",
        "request_color",
        "last_status",
        "last_player_info",
        "last_rumble",
        "rx_dead",
        "baud_hunt",
        "set_baud_index",
        "set_wired_mode",
        "set_emulate_mode",
        "send_beacon",
        "send_config",
        "send_keyboard",
        "start_live_loop",
        "stop_live_loop",
        "live_loop_running",
        "live_stats",
        "request_bootsel",
        "request_reconnect",
        "hello_established",
        "hold_input",
        "current_baud",
        "send_imu",
    }
)


def _picklable(value: Any) -> bool:
    """IPCに載せられる値か。"""
    try:
        pickle.dumps(value)
    except Exception:
        return False
    return True


def _baud_hunt_rpc_timeout(candidates: Any, timeout_per: Any) -> float:
    """baud_hunt の RPC 待ち（秒）を子の最悪時間から見積もる。

    子は候補ごとに quick HELLO(0.15s)→呼び水(0.7s)→HELLO(per) を
    最大2回試し（呼び水の後の成功でもう一度確認するため）、lock 後に
    set_baud_index(3)（最大2.0s・失敗時は旧rateへ戻す）と旧rateの
    HELLO確認（0.5s×2＋呼び水0.7s）を足す。
    scan の再走は無い。候補数は子が重複を削る前の件数で見積もる（上限）。
    子の clamp と同じ範囲へ per を丸め、推定値が小さいときは従来の固定
    30sより広い下限へ揃える。timeout_per の解釈は子（BconTransport）と揃える。
    """
    try:
        per = float(timeout_per)
    except (TypeError, ValueError):
        per = 0.5
    if math.isnan(per):
        per = 0.5
    elif math.isinf(per):
        per = 2.0
    else:
        per = max(0.1, min(per, 2.0))
    try:
        attempts = len(candidates) if candidates is not None else len(BAUD_TABLE)
    except TypeError:
        attempts = len(BAUD_TABLE)
    scan = max(1, int(attempts)) * (PROC_HUNT_FIXED_S + 2.0 * per)
    return max(
        PROC_BAUD_HUNT_MIN_TIMEOUT_S,
        scan + PROC_HUNT_UPGRADE_S + PROC_HUNT_SLACK_S,
    )


def _enable_tcp_nodelay(sock: Any) -> None:
    """ループバックの小包をNagle/遅延ACKで溜めない（失敗は握る）。

    IMUは5ms刻みの小さなopを親→子へ流す。Nagleが効くと20ms級に
    まとめられ、子の送出周期と噛み合わず遅延・取りこぼしになる。
    設定できない環境（非TCPの差し替え等）でも続行する。
    """
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass


class _PeerGone(EOFError):
    """相手が死んだ（ソケットEOF）。"""


#: 非ブロッキングgetで「まだ無い」を表す。None（有効なメッセージ）と区別する。
_NO_IMU = object()


def _queue_get_nowait(q: Any) -> Any:
    """キューから1件を非ブロッキングで取る。無ければ `_NO_IMU`。

    `_SocketQueue` はソケットをselect(0)で覗く。標準のqueue.Queueは
    get_nowait()。どちらも「空」と「壊れた」を混ぜない。
    """
    getter = getattr(q, "get_nowait", None)
    if callable(getter):
        try:
            return getter()
        except queue.Empty:
            return _NO_IMU
    try:
        return q.get(timeout=0)
    except queue.Empty:
        return _NO_IMU


def _imu_plan_for_worker(
    samples: list[tuple[int, int, int, int, int, int]],
    carry: list[int],
) -> tuple[list[tuple[int, int, int, int, int, int]], list[int]]:
    """PROC_IMU_CHUNKS_MAX を反映して IMU フレーム列を組む。"""
    return _imu_plan_frames(samples, carry, chunks_max=PROC_IMU_CHUNKS_MAX)


_MAX_IPC_FRAME_BYTES = 16 * 1024 * 1024


def _pack_frame(obj: Any) -> bytes:
    """オブジェクトを 4B 長さ接頭辞つきの pickle バイト列へ詰める。"""
    raw = pickle.dumps(obj, protocol=4)
    return len(raw).to_bytes(4, "big") + raw


class _SocketQueue:
    """TCP上のキュー代役。put/get(timeout)の口だけ持つ。

    1本の全二重ソケットを方向別に2つ包んで使う（受信バッファは
    包み毎に独立。送受信の混用はしないこと）。
    """

    _COMPACT_THRESHOLD = 65536

    def __init__(self, sock: socket.socket, name: str = "") -> None:
        self._sock = sock
        self._name = name
        self._buf = bytearray()
        self._pos = 0
        self._send_lock = threading.Lock()
        try:
            sock.setblocking(True)
        except Exception:
            pass

    def put_raw(self, blob: bytes) -> None:
        """既にフレーム化済みのバイト列を送る（二重 pickle 回避用）。"""
        with self._send_lock:
            self._sock.sendall(blob)

    def put(self, obj: Any) -> None:
        self.put_raw(_pack_frame(obj))

    def _compact_buf(self) -> None:
        if self._pos >= len(self._buf):
            self._buf.clear()
            self._pos = 0
        elif self._pos >= self._COMPACT_THRESHOLD:
            del self._buf[: self._pos]
            self._pos = 0

    def _pop_frame(self) -> tuple[bool, Any]:
        """受信バッファから完全な 1 フレームを取り出す。(有無, 値) を返す。"""
        buf = self._buf
        while len(buf) - self._pos >= 4:
            pos = self._pos
            mv = memoryview(buf)
            size = int.from_bytes(mv[pos : pos + 4], "big")
            if size > _MAX_IPC_FRAME_BYTES:
                mv.release()
                raise _PeerGone(f"{self._name} frame too large: {size}")
            end = pos + 4 + size
            if len(buf) < end:
                mv.release()
                return False, None
            payload_view = mv[pos + 4 : end]
            try:
                item = pickle.loads(payload_view)
            except Exception:
                payload_view.release()
                mv.release()
                self._pos = end
                self._compact_buf()
                continue
            payload_view.release()
            mv.release()
            self._pos = end
            self._compact_buf()
            return True, item
        return False, None

    def get(self, timeout: float | None = None) -> Any:
        import select as _select

        deadline = None if timeout is None else time.monotonic() + float(timeout)
        while True:
            found, item = self._pop_frame()
            if found:
                return item
            if deadline is not None:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    raise queue.Empty()
            else:
                remain = None
            try:
                ready, _, _ = _select.select([self._sock], [], [], remain)
            except Exception as err:
                raise _PeerGone(f"{self._name} select failed") from err
            if not ready:
                raise queue.Empty()
            try:
                chunk = self._sock.recv(65536)
            except Exception as err:
                raise _PeerGone(f"{self._name} recv failed") from err
            if not chunk:
                raise _PeerGone(f"{self._name} EOF")
            self._buf.extend(chunk)

    def get_nowait(self) -> Any:
        """1件を非ブロッキングで取る。無ければ `_NO_IMU`。"""
        import select as _select

        while True:
            found, item = self._pop_frame()
            if found:
                return item
            try:
                ready, _, _ = _select.select([self._sock], [], [], 0)
            except Exception as err:
                raise _PeerGone(f"{self._name} select failed") from err
            if not ready:
                return _NO_IMU
            try:
                chunk = self._sock.recv(65536)
            except Exception as err:
                # ブロッキングソケットのselect(0)直後は通常起きない。
                # 起きたら「まだ無い」と誤認せず相手死亡として扱う。
                raise _PeerGone(f"{self._name} recv failed") from err
            if not chunk:
                raise _PeerGone(f"{self._name} EOF")
            self._buf.extend(chunk)

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass


class _QueueLogWriter:
    """子のprintを親へ運ぶ。LogPaneのリダイレクタと同型。"""

    def __init__(self, evt_q: Any) -> None:
        self._evt_q = evt_q

    def write(self, text: Any) -> int:
        try:
            chunk = str(text)
        except Exception:
            return 0
        try:
            for line in chunk.splitlines():
                if line.strip():
                    self._evt_q.put(("log", line))
        except Exception:
            pass
        return len(chunk)

    def flush(self) -> None:
        return None


class _PopenHandle:
    """subprocess.Popenの最小handle（is_alive/terminate/join）。"""

    def __init__(self, proc: Any) -> None:
        self._proc = proc

    def is_alive(self) -> bool:
        try:
            return self._proc.poll() is None
        except Exception:
            return False

    def terminate(self) -> None:
        try:
            self._proc.terminate()
        except Exception:
            pass

    def join(self, timeout: float | None = None) -> None:
        try:
            self._proc.wait(timeout=timeout)
        except Exception:
            pass


def _default_spawn(entry: Any, cfg: dict) -> tuple[Any, Any, Any]:
    """本物の起動。素のPopen＋TCPループバック集合で集合する。

    multiprocessing.spawnのハンドル複製が効かない環境でも動く。
    子は `-m pokecon.domain.transport.bcon_proc_child` で起動する。
    """
    _ = entry
    transport_dir = os.path.dirname(os.path.abspath(__file__))
    # transport → domain → pokecon → SerialController（sys.path に置く場所）
    controller_dir = os.path.dirname(os.path.dirname(os.path.dirname(transport_dir)))
    child_mod = os.path.join(transport_dir, "bcon_proc_child.py")
    if not os.path.isfile(child_mod):
        raise RuntimeError("bcon_proc_child module not found")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(15.0)
        port = int(listener.getsockname()[1])
        token = secrets.token_hex(16)
        try:
            cfg_raw = pickle.dumps(dict(cfg or {}), protocol=4)
        except Exception as err:
            raise RuntimeError("proc cfg not picklable") from err
        cfg_b64 = base64.b64encode(cfg_raw).decode("ascii")
        env = dict(os.environ)
        path_key = "PYTHONPATH"
        env[path_key] = controller_dir + os.pathsep + env.get(path_key, "")
        child_exe = sys.executable
        if (
            sys.platform == "win32"
            and os.path.basename(child_exe).lower() == "pythonw.exe"
        ):
            # ランチャー経由では pythonw.exe で動くため、子には同階層の python.exe を使う
            # （CREATE_NO_WINDOW を付けるのでコンソール窓は出ない）。
            candidate = os.path.join(os.path.dirname(child_exe), "python.exe")
            if os.path.isfile(candidate):
                child_exe = candidate
        proc = subprocess.Popen(
            [
                child_exe,
                "-m",
                "pokecon.domain.transport.bcon_proc_child",
                str(port),
                token,
                cfg_b64,
            ],
            cwd=controller_dir,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=(
                subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            ),
        )
        try:
            conn, _addr = listener.accept()
        except Exception as err:
            try:
                proc.terminate()
            except Exception:
                pass
            raise RuntimeError("proc child did not connect") from err
        _enable_tcp_nodelay(conn)
        try:
            conn.settimeout(15.0)
            _facade = sys.modules.get("pokecon.domain.transport.bcon_proc")
            _recv_fn = getattr(_facade, "_recv_framed", _recv_framed)
            hello = _recv_fn(conn)
        except Exception as err:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
            raise RuntimeError("proc child hello failed") from err
        finally:
            try:
                listener.close()
            except Exception:
                pass
        if (
            not isinstance(hello, tuple)
            or len(hello) != 2
            or hello[0] != "hello-child"
            or hello[1] != token
        ):
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
            raise RuntimeError("proc child token mismatch")
        try:
            conn.settimeout(None)
        except Exception:
            pass
    except Exception:
        try:
            listener.close()
        except Exception:
            pass
        raise
    cmd_q = _SocketQueue(conn, name="cmd")
    evt_q = _SocketQueue(conn, name="evt")
    return _PopenHandle(proc), cmd_q, evt_q


def _recv_framed(sock: socket.socket) -> Any:
    """1フレーム受信（集合時のhello用）。"""
    need = 4
    buf = bytearray()
    while len(buf) < need:
        chunk = sock.recv(need - len(buf))
        if not chunk:
            raise _PeerGone("hello EOF")
        buf.extend(chunk)
    size = int.from_bytes(bytes(buf[:4]), "big")
    if size > _MAX_IPC_FRAME_BYTES:
        raise _PeerGone(f"hello frame too large: {size}")
    while len(buf) < 4 + size:
        chunk = sock.recv(4 + size - len(buf))
        if not chunk:
            raise _PeerGone("hello EOF")
        buf.extend(chunk)
    return pickle.loads(bytes(buf[4 : 4 + size]))
