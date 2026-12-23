"""ext 互換の TCP Socket 通信 Mixin（標準ライブラリ socket ベース・GUI 非依存）.

Poke-Controller-Modified-Extension の公開 API 仕様に基づくクリーンルーム実装。
受信待ちは短いタイムアウト刻みで ``_stop_event`` / ``checkIfAlive()`` を確認するため、
コマンド停止（Stop）で即座に抜けられハングしない。
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Sequence

from loguru import logger

_DEFAULT_SOCKET_HOST = "127.0.0.1"
_DEFAULT_SOCKET_PORT = 49152
_RECV_POLL_SLICE_S = 0.05
_RECV_CHUNK_BYTES = 4096


class SocketMixin:
    """``PythonCommand`` へ重ねる TCP Socket 通信 Mixin（ext 互換）."""

    _stop_event: threading.Event
    checkIfAlive: Callable[[], bool]

    def _ensure_socket_state(self) -> None:
        if not hasattr(self, "_socket_alive"):
            self._socket_alive: bool = True
        if not hasattr(self, "_socket_ipaddr"):
            self._socket_ipaddr: str = _DEFAULT_SOCKET_HOST
        if not hasattr(self, "_socket_port"):
            self._socket_port: int = _DEFAULT_SOCKET_PORT
        if not hasattr(self, "_socket_conn"):
            self._socket_conn: socket.socket | None = None
        if not hasattr(self, "_socket_rx_buf"):
            self._socket_rx_buf: str = ""
        if not hasattr(self, "_socket_lock"):
            self._socket_lock = threading.Lock()

    def socket_change_alive(self, flag: bool) -> None:
        """Socket 通信の有効／無効を切り替える（False 時は接続中ソケットも閉じる）."""
        self._ensure_socket_state()
        self._socket_alive = bool(flag)
        if not self._socket_alive:
            self.socket_disconnect()

    def socket_change_ipaddr(self, addr: str) -> None:
        """接続先 IP アドレス（またはホスト名）を変更する."""
        self._ensure_socket_state()
        text = str(addr).strip()
        if not text:
            raise ValueError("IP アドレスが空です。")
        self._socket_ipaddr = text

    def socket_change_port(self, port: int) -> None:
        """接続先ポート番号（1〜65535）を変更する."""
        self._ensure_socket_state()
        try:
            num = int(port)
        except (TypeError, ValueError):
            raise ValueError(f"ポート番号は整数で指定してください: {port!r}") from None
        if not 1 <= num <= 65535:
            raise ValueError(f"ポート番号は 1〜65535 の範囲です: {port!r}")
        self._socket_port = num

    def socket_connect(
        self,
        ipaddr: str | None = None,
        port: int | None = None,
        timeout: float = 5.0,
    ) -> bool:
        """TCP サーバーへ接続する。成功時は True、失敗または無効時は False."""
        self._ensure_socket_state()
        if ipaddr is not None:
            self.socket_change_ipaddr(ipaddr)
        if port is not None:
            self.socket_change_port(port)
        if not self._socket_alive:
            logger.info(
                "socket_change_alive(False) のため socket_connect を省略しました。"
            )
            return False

        self.socket_disconnect()
        try:
            conn = socket.create_connection(
                (self._socket_ipaddr, self._socket_port),
                timeout=max(0.1, float(timeout)),
            )
            conn.settimeout(_RECV_POLL_SLICE_S)
        except OSError as exc:
            logger.warning(
                f"Socket 接続に失敗しました ({self._socket_ipaddr}:{self._socket_port}): {exc}"
            )
            return False

        with self._socket_lock:
            self._socket_conn = conn
            self._socket_rx_buf = ""
        logger.info(f"Socket connected: {self._socket_ipaddr}:{self._socket_port}")
        return True

    def socket_disconnect(self) -> None:
        """接続中の TCP ソケットを安全に閉じる（二重呼び出し安全）."""
        self._ensure_socket_state()
        with self._socket_lock:
            conn = self._socket_conn
            self._socket_conn = None
            self._socket_rx_buf = ""
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass

    def socket_transmit_message(self, message: str) -> bool:
        """接続中の TCP ソケットへ UTF-8 文字列を送信する."""
        self._ensure_socket_state()
        if not self._socket_alive:
            return False
        with self._socket_lock:
            conn = self._socket_conn
        if conn is None:
            logger.warning("Socket が未接続のため送信できません。")
            return False
        try:
            conn.sendall(str(message).encode("utf-8"))
            return True
        except OSError as exc:
            logger.warning(f"Socket 送信に失敗しました: {exc}")
            return False

    @staticmethod
    def _matches_headers(text: str, headers: Sequence[str]) -> bool:
        if not headers:
            return bool(text)
        return any(text.startswith(h) for h in headers)

    def _pop_matching_from_buffer(self, headers: Sequence[str]) -> str | None:
        """受信バッファから条件一致するメッセージ（行単位または未改行塊）を取り出す."""
        while "\n" in self._socket_rx_buf:
            line, rest = self._socket_rx_buf.split("\n", 1)
            self._socket_rx_buf = rest
            cleaned = line.rstrip("\r")
            if self._matches_headers(cleaned, headers):
                return cleaned
        if self._socket_rx_buf:
            cleaned = self._socket_rx_buf.rstrip("\r")
            if self._matches_headers(cleaned, headers):
                self._socket_rx_buf = ""
                return cleaned
        return None

    def _receive_matching(
        self,
        headers: Sequence[str],
        *,
        show_msg: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        self._ensure_socket_state()
        if not self._socket_alive:
            return None
        with self._socket_lock:
            conn = self._socket_conn
        if conn is None:
            logger.warning("Socket が未接続のため受信できません。")
            return None

        deadline = (
            None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        )
        stop_ev = getattr(self, "_stop_event", None)
        check_alive = getattr(self, "checkIfAlive", None)

        while True:
            if stop_ev is not None and stop_ev.is_set() and callable(check_alive):
                check_alive()
            matched = self._pop_matching_from_buffer(headers)
            if matched is not None:
                if show_msg:
                    print(matched)
                return matched
            if deadline is not None and time.monotonic() >= deadline:
                return None

            try:
                conn.settimeout(_RECV_POLL_SLICE_S)
                chunk = conn.recv(_RECV_CHUNK_BYTES)
            except TimeoutError:
                continue
            except OSError as exc:
                logger.warning(f"Socket 受信中にエラーが発生しました: {exc}")
                return None

            if not chunk:
                # 相手側が切断した。残バッファを最後に1回だけ確認して終了する。
                matched = self._pop_matching_from_buffer(headers)
                if matched is not None:
                    if show_msg:
                        print(matched)
                    return matched
                self.socket_disconnect()
                return None

            self._socket_rx_buf += chunk.decode("utf-8", errors="replace")

    def socket_receive_message(
        self,
        header: str = "",
        show_msg: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        """指定した先頭ヘッダに一致するメッセージを受信するまで待機して返す."""
        headers: tuple[str, ...] = (str(header),) if header else ()
        return self._receive_matching(headers, show_msg=show_msg, timeout=timeout)

    def socket_receive_message2(
        self,
        headerlist: Sequence[str],
        show_msg: bool = False,
        timeout: float | None = None,
    ) -> str | None:
        """複数ヘッダ候補のいずれかに一致するメッセージを受信するまで待機して返す."""
        if isinstance(headerlist, (str, bytes)):
            headers: tuple[str, ...] = (str(headerlist),) if headerlist else ()
        else:
            headers = tuple(str(h) for h in headerlist if str(h))
        return self._receive_matching(headers, show_msg=show_msg, timeout=timeout)

    def _cleanup_socket(self) -> None:
        """コマンド終了・停止時にソケットを確実に閉じる."""
        if getattr(self, "_socket_conn", None) is not None:
            self.socket_disconnect()
