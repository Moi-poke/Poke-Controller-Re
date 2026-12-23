"""BCON 別プロセスワーカーと JSON ループバック IPC 層（pickle 不使用）。

認証は必ず生トークン行の ``hmac.compare_digest`` 検証を先に済ませてから
JSON フレームを読み始める。起動口: ``python -m pokecon.domain.transport.bcon_worker``。
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import threading
from collections import deque
from typing import Any

from pokecon.domain.transport.bcon_protocol import BAUD_TABLE
from pokecon.domain.transport.bcon_shared import (
    imu_plan_frames,
    parse_clamped_timeout,
    precise_timer,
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

_MAX_FRAME_BYTES = 1024 * 1024
_LEN_STRUCT = struct.Struct(">I")
_ACCEPT_TIMEOUT_S = 15.0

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
        "hold_input",
        "current_baud",
        "hello_established",
        "request_bootsel",
        "request_reconnect",
        "send_imu",
    }
)


class _PeerGone(EOFError):
    """IPC 相手が切断された。"""


def _encode_value(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray)):
        return {"__b64__": base64.b64encode(bytes(obj)).decode("ascii")}
    if isinstance(obj, (list, tuple)):
        return [_encode_value(v) for v in obj]
    if isinstance(obj, dict):
        return {str(k): _encode_value(v) for k, v in obj.items()}
    return obj


def _decode_value(obj: Any) -> Any:
    if isinstance(obj, dict):
        if len(obj) == 1 and "__b64__" in obj and isinstance(obj["__b64__"], str):
            return base64.b64decode(obj["__b64__"].encode("ascii"))
        return {k: _decode_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_decode_value(v) for v in obj]
    return obj


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise _PeerGone("socket EOF")
        buf.extend(chunk)
    return bytes(buf)


def _enable_tcp_nodelay(sock: socket.socket) -> None:
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


class _JsonChannel:
    """長さプレフィックス付き UTF-8 JSON のスレッドセーフ通信路。"""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._send_lock = threading.Lock()
        self._closed = False
        _enable_tcp_nodelay(sock)

    def send(self, msg: dict[str, Any]) -> None:
        body = json.dumps(_encode_value(msg), separators=(",", ":")).encode("utf-8")
        if len(body) > _MAX_FRAME_BYTES:
            raise ValueError(f"IPC frame too large: {len(body)}")
        frame = _LEN_STRUCT.pack(len(body)) + body
        with self._send_lock:
            if self._closed:
                raise _PeerGone("channel closed")
            try:
                self._sock.sendall(frame)
            except OSError as exc:
                raise _PeerGone(str(exc)) from exc

    def recv(self, timeout: float | None = None) -> dict[str, Any]:
        self._sock.settimeout(timeout)
        try:
            header = _recv_exact(self._sock, _LEN_STRUCT.size)
            (length,) = _LEN_STRUCT.unpack(header)
            if length <= 0 or length > _MAX_FRAME_BYTES:
                raise _PeerGone(f"invalid frame length: {length}")
            body = _recv_exact(self._sock, length)
        except OSError as exc:
            raise _PeerGone(str(exc)) from exc
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise _PeerGone("invalid IPC payload type")
        return _decode_value(data)

    def close(self) -> None:
        with self._send_lock:
            self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


def _baud_hunt_rpc_timeout(candidates: Any = None, timeout_per: Any = 0.5) -> float:
    """baud_hunt 全体の最悪所要時間に余裕を足した RPC 待機秒。"""
    per = parse_clamped_timeout(
        timeout_per, nan_value=0.5, min_s=0.1, max_s=2.0, fallback=0.5
    )
    assert per is not None
    if candidates is None:
        attempts = len(set(BAUD_TABLE.values()))
    else:
        try:
            raw = list(candidates)
        except TypeError:
            attempts = len(set(BAUD_TABLE.values()))
        else:
            attempts = max(1, len(raw))
    budget = (
        attempts * (PROC_HUNT_FIXED_S + 2.0 * per)
        + PROC_HUNT_UPGRADE_S
        + PROC_HUNT_SLACK_S
    )
    return max(PROC_BAUD_HUNT_MIN_TIMEOUT_S, budget)


def _child_python_executable() -> str:
    """pythonw.exe 起動時は兄弟の python.exe を選び、子窓を出さないようにする。"""
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        candidate = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.exists(candidate):
            return candidate
    return exe


class _ProcessHandle:
    """Popen を簡易 handle へ包む。"""

    def __init__(self, popen: subprocess.Popen[Any]) -> None:
        self._popen = popen

    def is_alive(self) -> bool:
        return self._popen.poll() is None

    def join(self, timeout: float | None = None) -> None:
        try:
            self._popen.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass

    def terminate(self) -> None:
        try:
            self._popen.terminate()
        except OSError:
            pass


def spawn_worker_process(cfg: dict[str, Any]) -> tuple[_ProcessHandle, _JsonChannel]:
    """認証トークン付き loopback TCP でワーカー子プロセスを起動して接続する。"""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(_ACCEPT_TIMEOUT_S)
        port = int(server.getsockname()[1])
        token = secrets.token_hex(32)
        cfg_b64 = base64.urlsafe_b64encode(
            json.dumps(cfg, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")

        env = os.environ.copy()
        serial_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "..")
        )
        old_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{serial_root}{os.pathsep}{old_pp}" if old_pp else serial_root
        )

        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        popen = subprocess.Popen(
            [
                _child_python_executable(),
                "-m",
                "pokecon.domain.transport.bcon_worker",
                str(port),
                token,
                cfg_b64,
            ],
            **kwargs,
        )
        try:
            conn, _ = server.accept()
        except OSError:
            popen.terminate()
            raise
        try:
            conn.settimeout(_ACCEPT_TIMEOUT_S)
            # JSON デコード前に生のトークン行を定数時間比較で検証する。
            raw = bytearray()
            while len(raw) < 128:
                ch = conn.recv(1)
                if not ch:
                    raise _PeerGone("child closed before auth")
                if ch == b"\n":
                    break
                raw.extend(ch)
            received = raw.decode("ascii", "replace")
            if not hmac.compare_digest(received, token):
                conn.close()
                popen.terminate()
                raise PermissionError("bcon worker auth token mismatch")
        except Exception:
            conn.close()
            if popen.poll() is None:
                popen.terminate()
            raise
        return _ProcessHandle(popen), _JsonChannel(conn)
    finally:
        server.close()


class _ChannelLogWriter:
    """ワーカー内の print() を親プロセスへ転送する stdout ラッパ。"""

    def __init__(self, chan: _JsonChannel) -> None:
        self._chan = chan
        self._buf = ""

    def write(self, text: str) -> int:
        if not text:
            return 0
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line:
                try:
                    self._chan.send({"op": "log", "text": line})
                except _PeerGone:
                    break
        return len(text)

    def flush(self) -> None:
        if self._buf:
            line, self._buf = self._buf, ""
            try:
                self._chan.send({"op": "log", "text": line})
            except _PeerGone:
                pass


def _worker_main(chan: _JsonChannel, cfg: dict[str, Any]) -> None:
    """子プロセス本体。BconTransport を独占し、コマンドを逐次実行する。"""
    from pokecon.domain.transport.bcon import BconTransport

    precise_timer(True)
    old_stdout = sys.stdout
    sys.stdout = _ChannelLogWriter(chan)
    transport = BconTransport(use_len12=bool(cfg.get("use_len12", False)))

    def _safe_send(msg: dict[str, Any]) -> None:
        try:
            chan.send(msg)
        except _PeerGone:
            pass

    transport.set_hooks(
        lambda row, show: _safe_send(
            {"op": "hook", "kind": "begin", "row": row, "show": bool(show)}
        ),
        lambda row, show: _safe_send(
            {"op": "hook", "kind": "end", "row": row, "show": bool(show)}
        ),
    )
    transport.subscribe_rx(
        lambda frame: _safe_send(
            {
                "op": "rx",
                "type": int(frame[0]),
                "payload": frame[1],
                "seq": int(frame[2]),
            }
        )
    )
    transport.add_listener(lambda row: _safe_send({"op": "tx", "row": row}))

    cmd_q: deque[dict[str, Any]] = deque()
    q_lock = threading.Lock()
    q_event = threading.Event()
    stop_flag = threading.Event()

    def _reader() -> None:
        while not stop_flag.is_set():
            try:
                msg = chan.recv(timeout=None)
            except _PeerGone:
                stop_flag.set()
                q_event.set()
                return
            except Exception:
                continue
            with q_lock:
                cmd_q.append(msg)
            q_event.set()

    threading.Thread(target=_reader, name="BconWorkerRx", daemon=True).start()
    carry = [0, 0, 0]

    def _drain_imu(first: dict[str, Any]) -> None:
        nonlocal carry
        batch = [first]
        with q_lock:
            rest: deque[dict[str, Any]] = deque()
            while cmd_q and len(batch) < PROC_IMU_BATCH_MAX:
                item = cmd_q.popleft()
                if item.get("op") == "imu":
                    batch.append(item)
                else:
                    rest.append(item)
            if rest:
                rest.extend(cmd_q)
                cmd_q.clear()
                cmd_q.extend(rest)
        samples = [tuple(int(v) for v in m["sample"][:6]) for m in batch]
        # 角度の合計を保ったまま int16 の最大 chunks_max フレームへ割る。
        frames, carry = imu_plan_frames(
            samples,
            carry,
            chunks_max=PROC_IMU_CHUNKS_MAX,
        )
        for sample in frames:
            transport.send_imu(*sample)
        last_seq = int(batch[-1].get("seq", 0))
        _safe_send({"op": "imu_ack", "seq": last_seq})

    try:
        while not stop_flag.is_set():
            msg: dict[str, Any] | None = None
            with q_lock:
                if cmd_q:
                    msg = cmd_q.popleft()
            if msg is None:
                q_event.wait(timeout=0.05)
                q_event.clear()
                continue
            op = msg.get("op")
            if op == "stop":
                break
            if op == "stage":
                transport.send_row(str(msg["row"]), bool(msg.get("measure", True)))
                continue
            if op == "poke":
                transport.flush_pending()
                continue
            if op == "imu_reset":
                carry = [0, 0, 0]
                continue
            if op == "imu":
                _drain_imu(msg)
                continue
            if op == "open":
                cid = int(msg["cid"])
                try:
                    ok = transport.open(
                        int(msg["port_num"]),
                        str(msg.get("port_name", "")),
                        int(msg["baudrate"]),
                    )
                    err = transport.last_open_error() if not ok else ""
                    carry = [0, 0, 0]
                    _safe_send(
                        {
                            "op": "reply",
                            "cid": cid,
                            "ok": True,
                            "result": [bool(ok), err],
                        }
                    )
                except Exception as exc:
                    _safe_send(
                        {"op": "reply", "cid": cid, "ok": False, "result": repr(exc)}
                    )
                continue
            if op == "close":
                cid = int(msg["cid"])
                carry = [0, 0, 0]
                transport.close()
                _safe_send({"op": "reply", "cid": cid, "ok": True, "result": True})
                continue
            if op == "call":
                cid = int(msg["cid"])
                method = str(msg.get("method", ""))
                args = list(msg.get("args", []))
                kwargs = dict(msg.get("kwargs", {}))
                if method not in _ALLOWED_CALLS:
                    _safe_send(
                        {
                            "op": "reply",
                            "cid": cid,
                            "ok": False,
                            "result": f"disallowed RPC: {method}",
                        }
                    )
                    continue
                try:
                    result = getattr(transport, method)(*args, **kwargs)
                    _safe_send(
                        {"op": "reply", "cid": cid, "ok": True, "result": result}
                    )
                except Exception as exc:
                    _safe_send(
                        {"op": "reply", "cid": cid, "ok": False, "result": repr(exc)}
                    )
    finally:
        stop_flag.set()
        try:
            transport.close()
        except Exception:
            pass
        sys.stdout = old_stdout
        chan.close()
        precise_timer(False)


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit(2)
    port = int(sys.argv[1])
    token = sys.argv[2]
    cfg = json.loads(
        base64.urlsafe_b64decode(sys.argv[3].encode("ascii")).decode("utf-8")
    )
    sock = socket.create_connection(("127.0.0.1", port), timeout=_ACCEPT_TIMEOUT_S)
    try:
        sock.sendall((token + "\n").encode("ascii"))
    except OSError:
        sock.close()
        raise SystemExit(1) from None
    _worker_main(_JsonChannel(sock), cfg)


if __name__ == "__main__":
    main()
