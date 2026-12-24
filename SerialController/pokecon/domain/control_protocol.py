#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_protocol.py - Local Control API の純粋プロトコル定義・検証・ログリングバッファ。

tkinter・HTTP・ファイル I/O を持たない純粋層（pokecon/domain/）。
ディスカバリ JSON スキーマ、Bearer トークン検証、クエリ引数検証、
およびスレッドセーフな単調増加 seq 付きログリングバッファを提供する。
"""

from __future__ import annotations

import hmac
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from pokecon.domain.config import sanitize_profile
from pokecon.domain.log_model import PROBLEM_LEVELS, LogEntry

PROTOCOL_VERSION = 1
CONTROL_MODE_READONLY = "readonly"
DEFAULT_PROFILE_KEY = "default"

VALID_LOG_TABS: tuple[str, ...] = ("main", "problem", "input")
VALID_FRAME_FORMATS: tuple[str, ...] = ("jpeg", "png")

DEFAULT_LOG_RING_CAPACITY = 2000
DEFAULT_LOG_LIMIT = 200
MAX_LOG_LIMIT = 1000

DEFAULT_FRAME_QUALITY = 85
MIN_FRAME_QUALITY = 10
MAX_FRAME_QUALITY = 100
MIN_FRAME_WIDTH = 32
MAX_FRAME_WIDTH = 3840

MAX_CONTROL_BODY_BYTES = 1 * 1024 * 1024


def normalize_profile_key(profile: str | None) -> str:
    """プロファイル名をディスカバリ用キーへ正規化する（空なら 'default'）。"""
    cleaned = sanitize_profile(profile or "")
    return cleaned if cleaned else DEFAULT_PROFILE_KEY


def verify_bearer_token(auth_header: str | None, expected_token: str) -> bool:
    """Authorization: Bearer <token> を定数時間比較で検証する。"""
    if not auth_header or not expected_token:
        return False
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    provided = parts[1].strip()
    if not provided:
        return False
    return hmac.compare_digest(provided, expected_token)


@dataclass(frozen=True, slots=True)
class DiscoveryRecord:
    """起動中インスタンスの接続情報（SerialController/.runtime/control.<profile>.json）。"""

    version: int
    pid: int
    profile: str
    host: str
    port: int
    token: str
    mode: str
    started_at: str

    @property
    def origin(self) -> str:
        return f"http://{self.host}:{self.port}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "pid": self.pid,
            "profile": self.profile,
            "host": self.host,
            "port": self.port,
            "token": self.token,
            "mode": self.mode,
            "started_at": self.started_at,
        }

    def to_public_dict(self) -> dict[str, Any]:
        """トークンを除いた公開向け辞書（instances 一覧やログ表示用）。"""
        return {
            "version": self.version,
            "pid": self.pid,
            "profile": self.profile,
            "host": self.host,
            "port": self.port,
            "origin": self.origin,
            "mode": self.mode,
            "started_at": self.started_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DiscoveryRecord:
        try:
            version = int(raw["version"])
            pid = int(raw["pid"])
            profile = str(raw["profile"])
            host = str(raw["host"])
            port = int(raw["port"])
            token = str(raw["token"])
            mode = str(raw["mode"])
            started_at = str(raw["started_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"ディスカバリ JSON の形式が不正です: {exc}") from exc
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError(f"許可されないホストです: {host}")
        if not (1 <= port <= 65535):
            raise ValueError(f"ポート番号が範囲外です: {port}")
        if pid <= 0 or not token:
            raise ValueError("pid または token が不正です")
        return cls(
            version=version,
            pid=pid,
            profile=profile,
            host=host,
            port=port,
            token=token,
            mode=mode,
            started_at=started_at,
        )


@dataclass(frozen=True, slots=True)
class FrameQuery:
    """GET /v1/frame の検証済みクエリ引数。"""

    fmt: str = "jpeg"
    max_width: int | None = None
    quality: int = DEFAULT_FRAME_QUALITY
    crop: tuple[int, int, int, int] | None = None


def parse_frame_query(params: Mapping[str, list[str]]) -> FrameQuery:
    """GET /v1/frame のクエリ辞書を検証して FrameQuery を返す。不正時は ValueError。"""
    raw_fmt = (params.get("format", ["jpeg"])[0] or "jpeg").strip().lower()
    if raw_fmt == "jpg":
        raw_fmt = "jpeg"
    if raw_fmt not in VALID_FRAME_FORMATS:
        raise ValueError("format は jpeg または png を指定してください")

    max_width: int | None = None
    raw_mw = params.get("max_width", [""])[0].strip()
    if raw_mw:
        try:
            mw = int(raw_mw)
        except ValueError as exc:
            raise ValueError("max_width は整数で指定してください") from exc
        if not (MIN_FRAME_WIDTH <= mw <= MAX_FRAME_WIDTH):
            raise ValueError(
                f"max_width は {MIN_FRAME_WIDTH}〜{MAX_FRAME_WIDTH} の範囲で指定してください"
            )
        max_width = mw

    quality = DEFAULT_FRAME_QUALITY
    raw_q = params.get("quality", [""])[0].strip()
    if raw_q:
        try:
            q = int(raw_q)
        except ValueError as exc:
            raise ValueError("quality は整数で指定してください") from exc
        if not (MIN_FRAME_QUALITY <= q <= MAX_FRAME_QUALITY):
            raise ValueError(
                f"quality は {MIN_FRAME_QUALITY}〜{MAX_FRAME_QUALITY} の範囲で指定してください"
            )
        quality = q

    crop: tuple[int, int, int, int] | None = None
    raw_crop = params.get("crop", [""])[0].strip()
    if raw_crop:
        parts = [p.strip() for p in raw_crop.split(",")]
        if len(parts) != 4:
            raise ValueError("crop は x1,y1,x2,y2 形式で指定してください")
        try:
            x1, y1, x2, y2 = (int(p) for p in parts)
        except ValueError as exc:
            raise ValueError(
                "crop は 4 つの整数 x1,y1,x2,y2 で指定してください"
            ) from exc
        if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1:
            raise ValueError("crop は 0 <= x1 < x2 かつ 0 <= y1 < y2 にしてください")
        crop = (x1, y1, x2, y2)

    return FrameQuery(fmt=raw_fmt, max_width=max_width, quality=quality, crop=crop)


def parse_logs_query(params: Mapping[str, list[str]]) -> tuple[str, int, int]:
    """GET /v1/logs のクエリ辞書を検証し (tab, since, limit) を返す。"""
    tab = (params.get("tab", ["main"])[0] or "main").strip().lower()
    if tab not in VALID_LOG_TABS:
        raise ValueError(
            f"tab は {', '.join(VALID_LOG_TABS)} のいずれかを指定してください"
        )

    raw_since = (params.get("since", ["0"])[0] or "0").strip()
    try:
        since = int(raw_since)
    except ValueError as exc:
        raise ValueError("since は 0 以上の整数で指定してください") from exc
    if since < 0:
        raise ValueError("since は 0 以上の整数で指定してください")

    raw_limit = (params.get("limit", [str(DEFAULT_LOG_LIMIT)])[0] or "").strip()
    if raw_limit:
        try:
            limit = int(raw_limit)
        except ValueError as exc:
            raise ValueError("limit は正の整数で指定してください") from exc
        if not (1 <= limit <= MAX_LOG_LIMIT):
            raise ValueError(f"limit は 1〜{MAX_LOG_LIMIT} の範囲で指定してください")
    else:
        limit = DEFAULT_LOG_LIMIT

    return tab, since, limit


@dataclass(frozen=True, slots=True)
class ControlLogItem:
    """ControlLogRing 内の 1 行（単調増加 seq 付き）。"""

    seq: int
    ts: float
    level: str
    text: str
    pin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "level": self.level,
            "text": self.text,
            "pin": self.pin,
        }


class ControlLogRing:
    """タブ別（main / problem / input）のスレッドセーフなログリングバッファ。"""

    def __init__(self, capacity: int = DEFAULT_LOG_RING_CAPACITY) -> None:
        if capacity < 1:
            raise ValueError("capacity は 1 以上にしてください")
        self._capacity = int(capacity)
        self._lock = threading.Lock()
        self._buffers: dict[str, deque[ControlLogItem]] = {
            tab: deque(maxlen=self._capacity) for tab in VALID_LOG_TABS
        }
        self._next_seq: dict[str, int] = {tab: 1 for tab in VALID_LOG_TABS}

    def append(
        self,
        tab: str,
        text: str,
        *,
        level: str = "info",
        ts: float | None = None,
        pin: bool = False,
    ) -> int:
        """指定タブへ 1 行追記し、割り当てた seq を返す。"""
        if tab not in self._buffers:
            raise ValueError(f"未知のログタブです: {tab}")
        stamp = time.time() if ts is None else float(ts)
        with self._lock:
            seq = self._next_seq[tab]
            self._next_seq[tab] = seq + 1
            self._buffers[tab].append(
                ControlLogItem(seq=seq, ts=stamp, level=level, text=text, pin=pin)
            )
            return seq

    def append_entry(self, entry: LogEntry, *, is_input: bool = False) -> None:
        """LogEntry を適切なタブ（main / problem / input）へ振り分けて追記する。"""
        if is_input:
            self.append(
                "input",
                entry.text,
                level=entry.level,
                ts=entry.ts,
                pin=entry.pin,
            )
            return
        self.append(
            "main",
            entry.text,
            level=entry.level,
            ts=entry.ts,
            pin=entry.pin,
        )
        if entry.pin or entry.level in PROBLEM_LEVELS:
            self.append(
                "problem",
                entry.text,
                level=entry.level,
                ts=entry.ts,
                pin=entry.pin,
            )

    def clear(self, target: str = "all") -> None:
        """指定タブのバッファ内容を消去する（seq の単調増加は維持）。"""
        with self._lock:
            if target == "stream":
                self._buffers["main"].clear()
            elif target == "pins":
                self._buffers["problem"].clear()
            elif target == "input":
                self._buffers["input"].clear()
            elif target == "all":
                for buf in self._buffers.values():
                    buf.clear()

    def read(
        self,
        tab: str = "main",
        *,
        since: int = 0,
        limit: int = DEFAULT_LOG_LIMIT,
    ) -> dict[str, Any]:
        """seq > since の行を最大 limit 件返す。リング溢れで欠落した件数も dropped で返す。"""
        if tab not in self._buffers:
            raise ValueError(f"未知のログタブです: {tab}")
        with self._lock:
            buf = self._buffers[tab]
            next_seq = self._next_seq[tab]
            if not buf:
                return {
                    "tab": tab,
                    "since": since,
                    "next_seq": next_seq,
                    "dropped": 0,
                    "entries": [],
                }
            oldest_seq = buf[0].seq
            # since + 1 より古い行がリングから押し出されていれば欠落件数を算出する
            dropped = max(0, oldest_seq - (since + 1)) if since > 0 else 0
            entries = [item.to_dict() for item in buf if item.seq > since][:limit]
            last_seq = entries[-1]["seq"] if entries else max(since, next_seq - 1)
            return {
                "tab": tab,
                "since": since,
                "next_seq": last_seq + 1 if entries else next_seq,
                "dropped": dropped,
                "entries": entries,
            }


#: アプリ全体で共有する既定ログリングバッファ（GUI 非依存）。
CONTROL_LOG_RING = ControlLogRing()


class ControlReadProvider(Protocol):
    """ControlServer がアプリ本体から読み取り情報を得るための DI 契約（Tk 非依存）。"""

    def get_app_dir(self) -> str: ...

    def get_state(self) -> dict[str, Any]: ...

    def list_commands(
        self, *, tag: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]: ...

    def get_logs(
        self, *, tab: str = "main", since: int = 0, limit: int = DEFAULT_LOG_LIMIT
    ) -> dict[str, Any]: ...

    def get_latest_frame(self) -> tuple[Any | None, float]: ...
