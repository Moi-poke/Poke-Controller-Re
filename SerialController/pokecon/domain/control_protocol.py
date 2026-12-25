#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_protocol.py - Local Control API の純粋プロトコル定義・検証・ログリングバッファ。

tkinter・HTTP・ファイル I/O を持たない純粋層（pokecon/domain/）。
ディスカバリ JSON スキーマ、Bearer トークン検証、クエリ引数検証、
およびスレッドセーフな単調増加 seq 付きログリングバッファを提供する。
"""

from __future__ import annotations

import hmac
import math
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from pokecon.domain.Keys import Button, Hat
from pokecon.domain.config import sanitize_profile
from pokecon.domain.log_model import PROBLEM_LEVELS, LogEntry

PROTOCOL_VERSION = 1
CONTROL_MODE_READONLY = "readonly"
CONTROL_MODE_READWRITE = "readwrite"
CONTROL_MODE_DIRECT_INPUT = "direct_input"
DEFAULT_PROFILE_KEY = "default"
AI_CONTROL_SOURCE = "ai_control"

VALID_LOG_TABS: tuple[str, ...] = ("main", "problem", "input")
VALID_FRAME_FORMATS: tuple[str, ...] = ("jpeg", "png")
VALID_DIFF_MODES: tuple[str, ...] = ("auto", "bbox", "primary", "tile")
VALID_CONTROL_ACTIONS: tuple[str, ...] = ("stop", "pause", "resume", "reload")
VALID_INPUT_POLICIES: tuple[str, ...] = ("fail", "default")

MIN_RUN_MAX_SECONDS = 0.5
MAX_RUN_MAX_SECONDS = 3600.0

SYSTEM_BUTTONS: frozenset[str] = frozenset({"HOME", "CAPTURE"})
STICK_CENTER = 128
MAX_INPUT_ACTIONS = 32
MAX_ACTION_DURATION_MS = 5000
MAX_ACTION_WAIT_MS = 5000
MAX_INPUT_TOTAL_MS = 10000
MIN_POSTURE_TTL_MS = 50
MAX_POSTURE_TTL_MS = 5000
MAX_HOLD_DURATION_MS = 60000
HOLD_DEADMAN_TTL_MS = 1500
HOLD_DEADMAN_REFRESH_MS = 400
MAX_TRAJECTORY_WAYPOINTS = 128
MAX_TRAJECTORY_TOTAL_MS = 60000
MIN_TRAJECTORY_INTERVAL_MS = 8
MAX_TRAJECTORY_INTERVAL_MS = 200
DEFAULT_TRAJECTORY_INTERVAL_MS = 20
MAX_SETTLE_MS = 2000
MAX_EXPECT_RETRIES = 3
DEFAULT_EXPECT_SETTLE_MS = 350
MAX_EXPECT_SETTLE_MS = 2000
EXPECT_RETRY_BACKOFF_MS = 200
EXPECT_RECHECK_SETTLE_MS = 250
DEFAULT_RETURN_FRAME_WIDTH = 640
DEFAULT_RETURN_FRAME_QUALITY = 80

_HAT_ALIASES: dict[str, Hat] = {
    "TOP": Hat.TOP,
    "UP": Hat.TOP,
    "TOP_RIGHT": Hat.TOP_RIGHT,
    "UP_RIGHT": Hat.TOP_RIGHT,
    "RIGHT": Hat.RIGHT,
    "BTM_RIGHT": Hat.BTM_RIGHT,
    "DOWN_RIGHT": Hat.BTM_RIGHT,
    "BTM": Hat.BTM,
    "DOWN": Hat.BTM,
    "BTM_LEFT": Hat.BTM_LEFT,
    "DOWN_LEFT": Hat.BTM_LEFT,
    "LEFT": Hat.LEFT,
    "TOP_LEFT": Hat.TOP_LEFT,
    "UP_LEFT": Hat.TOP_LEFT,
    "CENTER": Hat.CENTER,
    "NEUTRAL": Hat.CENTER,
}

_STICK_DIRECTION_ANGLES: dict[str, float] = {
    "RIGHT": 0.0,
    "UP_RIGHT": 45.0,
    "UP": 90.0,
    "UP_LEFT": 135.0,
    "LEFT": -180.0,
    "DOWN_LEFT": -135.0,
    "DOWN": -90.0,
    "DOWN_RIGHT": -45.0,
}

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


def _parse_bool_query(raw: str, label: str) -> bool:
    val = raw.strip().lower()
    if not val or val in ("0", "false", "no", "off"):
        return False
    if val in ("1", "true", "yes", "on"):
        return True
    raise ValueError(f"{label} は true/false（または 1/0）で指定してください")


@dataclass(frozen=True, slots=True)
class FrameQuery:
    """GET /v1/frame の検証済みクエリ引数。"""

    fmt: str = "jpeg"
    max_width: int | None = None
    quality: int = DEFAULT_FRAME_QUALITY
    crop: tuple[int, int, int, int] | None = None
    diff_crop: bool = False
    diff_reset: bool = False
    diff_mode: str = "auto"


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

    diff_crop = _parse_bool_query(params.get("diff_crop", [""])[0], "diff_crop")
    diff_reset = _parse_bool_query(params.get("diff_reset", [""])[0], "diff_reset")
    raw_dm = (params.get("diff_mode", ["auto"])[0] or "auto").strip().lower()
    if raw_dm not in VALID_DIFF_MODES:
        raise ValueError(
            f"diff_mode は {', '.join(VALID_DIFF_MODES)} のいずれかを指定してください"
        )
    if diff_crop and crop is not None:
        raise ValueError("diff_crop と crop は同時に指定できません")

    return FrameQuery(
        fmt=raw_fmt,
        max_width=max_width,
        quality=quality,
        crop=crop,
        diff_crop=diff_crop,
        diff_reset=diff_reset,
        diff_mode=raw_dm,
    )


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


def parse_wait_query(
    params: Mapping[str, list[str]],
) -> tuple[str | None, int, tuple[str, ...] | None, float]:
    """GET /v1/wait のクエリを検証し (job_id, cursor, on_kinds, timeout_s) を返す。"""
    job_id = params.get("job_id", [""])[0].strip() or None
    raw_cursor = (params.get("cursor", ["0"])[0] or "0").strip()
    try:
        cursor = int(raw_cursor)
    except ValueError as exc:
        raise ValueError("cursor は 0 以上の整数で指定してください") from exc
    if cursor < 0:
        raise ValueError("cursor は 0 以上の整数で指定してください")

    raw_on = (params.get("on", [""])[0] or "").strip()
    kinds: tuple[str, ...] | None = None
    if raw_on:
        parsed_kinds = tuple(p.strip().lower() for p in raw_on.split(",") if p.strip())
        if parsed_kinds:
            kinds = parsed_kinds

    raw_timeout = (params.get("timeout_s", ["25"])[0] or "25").strip()
    try:
        timeout_s = float(raw_timeout)
    except ValueError as exc:
        raise ValueError("timeout_s は数値で指定してください") from exc
    if not math.isfinite(timeout_s) or timeout_s < 0.0:
        raise ValueError("timeout_s は 0 以上の有限数値で指定してください")
    timeout_s = min(30.0, timeout_s)
    return job_id, cursor, kinds, timeout_s


def parse_reports_query(
    params: Mapping[str, list[str]],
) -> tuple[str | None, tuple[str, ...] | None, str | None, int]:
    """GET /v1/reports のクエリを検証し (run_id, sections, table, limit) を返す。"""
    from pokecon.domain.run_report import sanitize_run_id, sanitize_table_name

    raw_run_id = params.get("run_id", [""])[0].strip() or None
    run_id = sanitize_run_id(raw_run_id, allow_latest=True) if raw_run_id else None
    raw_sec = (params.get("sections", [""])[0] or "").strip()
    sections: tuple[str, ...] | None = None
    if raw_sec:
        parsed_sec = tuple(p.strip().lower() for p in raw_sec.split(",") if p.strip())
        if parsed_sec:
            sections = parsed_sec
    raw_table = params.get("table", [""])[0].strip() or None
    table_name = sanitize_table_name(raw_table) if raw_table else None
    raw_limit = (params.get("limit", ["20"])[0] or "20").strip()
    try:
        limit = int(raw_limit)
    except ValueError as exc:
        raise ValueError("limit は正の整数で指定してください") from exc
    if not (1 <= limit <= 200):
        raise ValueError("limit は 1〜200 の範囲で指定してください")
    return run_id, sections, table_name, limit


def parse_describe_query(
    params: Mapping[str, list[str]],
) -> tuple[str | None, tuple[str, ...]]:
    """GET /v1/describe のクエリを検証し (pack, regions) を返す。"""
    pack = params.get("pack", [""])[0].strip() or None
    raw_regions = (params.get("regions", [""])[0] or "").strip()
    regions = (
        tuple(p.strip() for p in raw_regions.split(",") if p.strip())
        if raw_regions
        else ()
    )
    return pack, regions


def parse_template_add_payload(
    payload: Mapping[str, Any],
) -> tuple[str | None, str, tuple[int, int, int, int] | None]:
    """POST /v1/templates の本文を検証し (pack, name, crop) を返す。"""
    raw_pack = payload.get("pack")
    pack = str(raw_pack).strip() or None if raw_pack is not None else None
    name = str(payload.get("name", "") or "").strip()
    if not name:
        raise ControlOperationError(
            "invalid_request", "name（テンプレート名）は必須です", status=400
        )
    raw_crop = payload.get("crop")
    crop: tuple[int, int, int, int] | None = None
    if raw_crop is not None:
        if not isinstance(raw_crop, list) or len(raw_crop) != 4:
            raise ControlOperationError(
                "invalid_request",
                "crop は [x1, y1, x2, y2] で指定してください",
                status=400,
            )
        try:
            x1, y1, x2, y2 = (int(v) for v in raw_crop)
        except (TypeError, ValueError) as exc:
            raise ControlOperationError(
                "invalid_request", "crop は 4 つの整数にしてください", status=400
            ) from exc
        if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1:
            raise ControlOperationError(
                "invalid_request",
                "crop は 0 <= x1 < x2 かつ 0 <= y1 < y2 にしてください",
                status=400,
            )
        crop = (x1, y1, x2, y2)
    return pack, name, crop


def parse_region_add_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """POST /v1/regions の本文を検証して辞書で返す。"""
    raw_pack = payload.get("pack")
    pack = str(raw_pack).strip() or None if raw_pack is not None else None
    name = str(payload.get("name", "") or "").strip()
    if not name:
        raise ControlOperationError(
            "invalid_request", "name（領域名）は必須です", status=400
        )
    raw_rect = payload.get("rect")
    if not isinstance(raw_rect, list) or len(raw_rect) != 4:
        raise ControlOperationError(
            "invalid_request", "rect は [x1, y1, x2, y2] で必須です", status=400
        )
    try:
        x1, y1, x2, y2 = (int(v) for v in raw_rect)
    except (TypeError, ValueError) as exc:
        raise ControlOperationError(
            "invalid_request", "rect は 4 つの整数にしてください", status=400
        ) from exc
    if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1:
        raise ControlOperationError(
            "invalid_request",
            "rect は 0 <= x1 < x2 かつ 0 <= y1 < y2 にしてください",
            status=400,
        )
    return {
        "pack": pack,
        "name": name,
        "rect": (x1, y1, x2, y2),
        "ocr": bool(payload.get("ocr", False)),
        "ocr_opts": payload.get("ocr_opts")
        if isinstance(payload.get("ocr_opts"), dict)
        else None,
        "note": str(payload.get("note", "") or ""),
    }


def parse_queue_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """POST /v1/queue の本文を検証して辞書で返す（action: add | clear | resume）。"""
    action = str(payload.get("action", "add")).strip().lower()
    if action not in ("add", "clear", "resume"):
        raise ControlOperationError(
            "invalid_request",
            "action は add / clear / resume のいずれかを指定してください",
            status=400,
        )
    if action != "add":
        return {"action": action}
    req = parse_run_payload(payload)
    return {
        "action": "add",
        "target": req.target,
        "max_seconds": req.max_seconds,
        "answers": dict(req.answers),
        "input_policy": req.input_policy,
        "resume_from": req.resume_from,
    }


def parse_promote_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """POST /v1/promote の本文を検証して辞書で返す。"""
    pack_name = str(payload.get("pack_name", "") or "").strip()
    if not pack_name:
        raise ControlOperationError(
            "invalid_request", "pack_name は必須です", status=400
        )
    raw_req = payload.get("requires", [])
    requires = (
        tuple(str(r).strip() for r in raw_req if str(r).strip())
        if isinstance(raw_req, list)
        else ()
    )
    entry_src = payload.get("entry_source")
    entry_cleaned: str | None = None
    if entry_src:
        raw_entry = str(entry_src).strip()
        if raw_entry.startswith("\\\\") or raw_entry.startswith("//"):
            raise ControlOperationError(
                "invalid_request",
                "entry_source に UNC パスは使えません",
                status=400,
            )
        entry_cleaned = raw_entry
    return {
        "pack_name": pack_name,
        "version": str(payload.get("version", "0.1.0") or "0.1.0").strip(),
        "author": str(payload.get("author", "local") or "local").strip(),
        "description": str(payload.get("description", "") or "").strip(),
        "kind": str(payload.get("kind", "task") or "task").strip().lower(),
        "entry_source": entry_cleaned,
        "requires": requires,
        "source_pack": str(payload.get("source_pack", "_draft") or "_draft").strip(),
        "overwrite": bool(payload.get("overwrite", False)),
    }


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


class ControlOperationError(ValueError):
    """制御操作（実行・停止・リロード等）の明示的な失敗（HTTP ステータス・詳細付き）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = int(status)
        self.details = details


@dataclass(frozen=True, slots=True)
class RunCommandRequest:
    """POST /v1/commands/run の検証済みリクエスト。"""

    target: str
    max_seconds: float
    answers: dict[str, Any] = field(default_factory=dict)
    input_policy: str = "fail"
    resume_from: str | None = None


def parse_run_payload(payload: Mapping[str, Any]) -> RunCommandRequest:
    """POST /v1/commands/run の本文を検証して RunCommandRequest を返す。"""
    if payload.get("allow_input") is not True:
        raise ControlOperationError(
            "input_not_allowed",
            "コマンド実行には allow_input: true の明示同意が必要です",
            status=400,
        )

    raw_target = payload.get("target")
    if raw_target is None:
        raw_target = payload.get("name")
    target = str(raw_target).strip() if isinstance(raw_target, str) else ""
    if not target:
        raise ControlOperationError(
            "invalid_request",
            "実行対象（target または name）を文字列で指定してください",
            status=400,
        )

    raw_sec = payload.get("max_seconds")
    if raw_sec is None or isinstance(raw_sec, bool):
        raise ControlOperationError(
            "invalid_request",
            f"max_seconds（{MIN_RUN_MAX_SECONDS}〜{MAX_RUN_MAX_SECONDS} 秒）は必須です",
            status=400,
        )
    try:
        max_seconds = float(raw_sec)
    except (TypeError, ValueError):
        raise ControlOperationError(
            "invalid_request",
            "max_seconds は数値で指定してください",
            status=400,
        ) from None
    if not math.isfinite(max_seconds) or not (
        MIN_RUN_MAX_SECONDS <= max_seconds <= MAX_RUN_MAX_SECONDS
    ):
        raise ControlOperationError(
            "invalid_request",
            f"max_seconds は {MIN_RUN_MAX_SECONDS}〜{MAX_RUN_MAX_SECONDS} 秒の範囲で指定してください",
            status=400,
        )

    raw_answers = payload.get("answers")
    if raw_answers is None:
        answers: dict[str, Any] = {}
    elif isinstance(raw_answers, dict):
        answers = dict(raw_answers)
    else:
        raise ControlOperationError(
            "invalid_request",
            "answers は JSON オブジェクト（key -> 値）で指定してください",
            status=400,
        )

    raw_policy = payload.get("input_policy", "fail")
    policy = str(raw_policy).strip().lower() if isinstance(raw_policy, str) else ""
    if policy not in VALID_INPUT_POLICIES:
        raise ControlOperationError(
            "invalid_request",
            f"input_policy は {', '.join(VALID_INPUT_POLICIES)} のいずれかを指定してください",
            status=400,
        )

    raw_resume = payload.get("resume_from")
    resume_from: str | None = None
    if raw_resume is not None:
        if not isinstance(raw_resume, str):
            raise ControlOperationError(
                "invalid_request",
                "resume_from は run_id または 'latest' の文字列で指定してください",
                status=400,
            )
        cleaned_resume = raw_resume.strip()
        if cleaned_resume:
            from pokecon.domain.run_report import sanitize_run_id

            try:
                resume_from = sanitize_run_id(cleaned_resume, allow_latest=True)
            except ValueError as exc:
                raise ControlOperationError(
                    "invalid_request",
                    f"resume_from が不正です: {exc}",
                    status=400,
                ) from exc

    return RunCommandRequest(
        target=target,
        max_seconds=max_seconds,
        answers=answers,
        input_policy=policy,
        resume_from=resume_from,
    )


def parse_control_payload(payload: Mapping[str, Any]) -> str:
    """POST /v1/commands/control の本文を検証し action 名を返す。"""
    raw_action = payload.get("action")
    action = str(raw_action).strip().lower() if isinstance(raw_action, str) else ""
    if action not in VALID_CONTROL_ACTIONS:
        raise ControlOperationError(
            "invalid_request",
            f"action は {', '.join(VALID_CONTROL_ACTIONS)} のいずれかを指定してください",
            status=400,
        )
    return action


@dataclass(frozen=True, slots=True)
class FrameReturnSpec:
    """入力 API の応答へ同時同梱するフレーム設定。"""

    fmt: str = "jpeg"
    max_width: int | None = DEFAULT_RETURN_FRAME_WIDTH
    quality: int = DEFAULT_RETURN_FRAME_QUALITY
    crop: tuple[int, int, int, int] | None = None
    settle_ms: int = 0
    diff_crop: bool = False
    diff_mode: str = "auto"


def _parse_int_bounded(
    raw: Any, label: str, minimum: int, maximum: int, *, default: int | None = None
) -> int:
    if raw is None:
        if default is not None:
            return default
        raise ControlOperationError(
            "invalid_request", f"{label} は必須です", status=400
        )
    if isinstance(raw, bool):
        raise ControlOperationError(
            "invalid_request", f"{label} は整数で指定してください", status=400
        )
    try:
        if isinstance(raw, float) and not math.isfinite(raw):
            raise ValueError("not finite")
        val = int(raw)
    except (TypeError, ValueError):
        raise ControlOperationError(
            "invalid_request", f"{label} は整数で指定してください", status=400
        ) from None
    if not (minimum <= val <= maximum):
        raise ControlOperationError(
            "invalid_request",
            f"{label} は {minimum}〜{maximum} の範囲で指定してください",
            status=400,
        )
    return val


def _parse_buttons(
    raw: Any, *, allow_system_buttons: bool, field_name: str = "buttons"
) -> tuple[Button, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        items: list[Any] = [p.strip() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, list):
        items = raw
    else:
        raise ControlOperationError(
            "invalid_request",
            f"{field_name} はボタン名の配列または文字列で指定してください",
            status=400,
        )
    resolved: list[Button] = []
    seen: set[Button] = set()
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ControlOperationError(
                "invalid_request",
                f"{field_name} の要素は空でない文字列にしてください",
                status=400,
            )
        name = item.strip().upper()
        if name in SYSTEM_BUTTONS and not allow_system_buttons:
            raise ControlOperationError(
                "forbidden_button",
                f"システムボタン {name} は allow_system_buttons: true が必要です",
                status=403,
            )
        btn = Button.__members__.get(name)
        if btn is None:
            valid = ", ".join(Button.__members__.keys())
            raise ControlOperationError(
                "invalid_request",
                f"未知のボタン名です: {name}（有効値: {valid}）",
                status=400,
            )
        if btn not in seen:
            seen.add(btn)
            resolved.append(btn)
    return tuple(resolved)


def _parse_hat(raw: Any) -> Hat | None:
    """Hat 値を検証して返す。None は「未変更」ではなく「中立」として扱う呼び出し側契約。"""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ControlOperationError("invalid_request", "hat の値が不正です", status=400)
    if isinstance(raw, int):
        try:
            return Hat(raw)
        except ValueError:
            raise ControlOperationError(
                "invalid_request", "hat は 0〜8 の整数で指定してください", status=400
            ) from None
    if isinstance(raw, str):
        key = raw.strip().upper()
        if not key:
            return None
        found = _HAT_ALIASES.get(key)
        if found is None:
            valid = ", ".join(_HAT_ALIASES.keys())
            raise ControlOperationError(
                "invalid_request",
                f"未知の hat 名です: {key}（有効値: {valid}）",
                status=400,
            )
        return found
    raise ControlOperationError(
        "invalid_request", "hat は文字列・0〜8 の整数・null のいずれかです", status=400
    )


def _clamp_u8(val: int) -> int:
    return max(0, min(255, int(val)))


def _stick_polar_to_xy(angle_deg: float, mag: float) -> tuple[int, int]:
    """角度（0°=RIGHT, 90°=UP, 180°=LEFT, -90°=DOWN）と強度を対称な (x, y) へ変換する。"""
    rad = math.radians(angle_deg)
    dx = math.cos(rad) * mag
    dy = math.sin(rad) * mag
    x = STICK_CENTER + round(dx * (255 - STICK_CENTER if dx >= 0.0 else STICK_CENTER))
    y = STICK_CENTER + round(dy * (255 - STICK_CENTER if dy >= 0.0 else STICK_CENTER))
    return (_clamp_u8(x), _clamp_u8(y))


def _parse_stick(raw: Any, side: str) -> tuple[int, int]:
    """スティック指定を (x, y)（0..255、UP=y=255, RIGHT=x=255）へ変換する。"""
    label = f"{side}_stick"
    if raw is None:
        return (STICK_CENTER, STICK_CENTER)
    if isinstance(raw, str):
        key = raw.strip().upper()
        if not key or key in ("CENTER", "NEUTRAL"):
            return (STICK_CENTER, STICK_CENTER)
        angle = _STICK_DIRECTION_ANGLES.get(key)
        if angle is None:
            valid = "CENTER, " + ", ".join(_STICK_DIRECTION_ANGLES.keys())
            raise ControlOperationError(
                "invalid_request",
                f"未知の {label} 方向です: {key}（有効値: {valid}）",
                status=400,
            )
        return _stick_polar_to_xy(angle, 1.0)
    if isinstance(raw, Mapping):
        if "x" in raw or "y" in raw:
            x = _parse_int_bounded(
                raw.get("x"), f"{label}.x", 0, 255, default=STICK_CENTER
            )
            y = _parse_int_bounded(
                raw.get("y"), f"{label}.y", 0, 255, default=STICK_CENTER
            )
            return (x, y)
        if "angle" in raw:
            raw_angle = raw.get("angle")
            if isinstance(raw_angle, bool):
                raise ControlOperationError(
                    "invalid_request",
                    f"{label}.angle は数値で指定してください",
                    status=400,
                )
            try:
                angle = float(raw_angle)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                raise ControlOperationError(
                    "invalid_request",
                    f"{label}.angle は数値で指定してください",
                    status=400,
                ) from None
            if not math.isfinite(angle):
                raise ControlOperationError(
                    "invalid_request",
                    f"{label}.angle は有限値で指定してください",
                    status=400,
                )
            raw_mag = raw.get("mag", 1.0)
            if isinstance(raw_mag, bool):
                raise ControlOperationError(
                    "invalid_request",
                    f"{label}.mag は数値で指定してください",
                    status=400,
                )
            try:
                mag = float(raw_mag)
            except (TypeError, ValueError):
                raise ControlOperationError(
                    "invalid_request",
                    f"{label}.mag は数値で指定してください",
                    status=400,
                ) from None
            if not math.isfinite(mag) or not (0.0 <= mag <= 1.0):
                raise ControlOperationError(
                    "invalid_request",
                    f"{label}.mag は 0.0〜1.0 の範囲で指定してください",
                    status=400,
                )
            return _stick_polar_to_xy(angle, mag)
    raise ControlOperationError(
        "invalid_request",
        f"{label} は方向名 / {{x, y}} / {{angle, mag}} / null のいずれかで指定してください",
        status=400,
    )


def parse_frame_return(payload: Mapping[str, Any]) -> FrameReturnSpec | None:
    """return_frame / settle_ms オプションを検証して返す。未指定・false なら None。"""
    raw_rf = payload.get("return_frame")
    if not raw_rf:
        return None
    settle_ms = _parse_int_bounded(
        payload.get("settle_ms"), "settle_ms", 0, MAX_SETTLE_MS, default=0
    )
    if raw_rf is True:
        return FrameReturnSpec(settle_ms=settle_ms)
    if not isinstance(raw_rf, Mapping):
        raise ControlOperationError(
            "invalid_request",
            "return_frame は true / false / オブジェクトで指定してください",
            status=400,
        )
    params: dict[str, list[str]] = {}
    if raw_rf.get("format") is not None:
        params["format"] = [str(raw_rf["format"])]
    if raw_rf.get("max_width") is not None:
        params["max_width"] = [str(raw_rf["max_width"])]
    else:
        params["max_width"] = [str(DEFAULT_RETURN_FRAME_WIDTH)]
    if raw_rf.get("quality") is not None:
        params["quality"] = [str(raw_rf["quality"])]
    else:
        params["quality"] = [str(DEFAULT_RETURN_FRAME_QUALITY)]
    if raw_rf.get("crop") is not None:
        raw_crop = raw_rf["crop"]
        if isinstance(raw_crop, list) and len(raw_crop) == 4:
            params["crop"] = [",".join(str(v) for v in raw_crop)]
        else:
            params["crop"] = [str(raw_crop)]
    try:
        fq = parse_frame_query(params)
    except ValueError as exc:
        raise ControlOperationError("invalid_request", str(exc), status=400) from None
    inner_settle = raw_rf.get("settle_ms")
    if inner_settle is not None:
        settle_ms = _parse_int_bounded(
            inner_settle, "return_frame.settle_ms", 0, MAX_SETTLE_MS, default=0
        )
    raw_diff_crop = raw_rf.get("diff_crop")
    if raw_diff_crop not in (None, True, False):
        raise ControlOperationError(
            "invalid_request",
            "return_frame.diff_crop は true/false で指定してください",
            status=400,
        )
    diff_crop = raw_diff_crop is True
    if diff_crop and raw_rf.get("crop") is not None:
        raise ControlOperationError(
            "invalid_request",
            "return_frame.diff_crop と crop は同時に指定できません",
            status=400,
        )
    raw_dm = raw_rf.get("diff_mode")
    if raw_dm is None:
        diff_mode = "auto"
    elif isinstance(raw_dm, str) and raw_dm.strip().lower() in VALID_DIFF_MODES:
        diff_mode = raw_dm.strip().lower()
    else:
        raise ControlOperationError(
            "invalid_request",
            f"return_frame.diff_mode は {', '.join(VALID_DIFF_MODES)} のいずれかを指定してください",
            status=400,
        )
    return FrameReturnSpec(
        fmt=fq.fmt,
        max_width=fq.max_width,
        quality=fq.quality,
        crop=fq.crop,
        settle_ms=settle_ms,
        diff_crop=diff_crop,
        diff_mode=diff_mode,
    )


@dataclass(frozen=True, slots=True)
class InputActionStep:
    """POST /v1/input/actions の 1 ステップ。"""

    buttons: tuple[Button, ...] = ()
    hat: Hat | None = None
    left_stick: tuple[int, int] | None = None
    right_stick: tuple[int, int] | None = None
    duration_ms: int = 0
    wait_ms: int = 0
    expect_change: bool = False
    expect_retries: int = 0
    verify_settle_ms: int = 0


@dataclass(frozen=True, slots=True)
class InputActionsRequest:
    """POST /v1/input/actions の検証済みリクエスト。"""

    steps: tuple[InputActionStep, ...]
    allow_system_buttons: bool = False
    return_frame: FrameReturnSpec | None = None


@dataclass(frozen=True, slots=True)
class InputPostureRequest:
    """POST /v1/input/posture の検証済みリクエスト（ttl_ms デッドマン必須）。"""

    buttons: tuple[Button, ...]
    hat: Hat | None
    left_stick: tuple[int, int]
    right_stick: tuple[int, int]
    ttl_ms: int
    allow_system_buttons: bool = False
    return_frame: FrameReturnSpec | None = None


@dataclass(frozen=True, slots=True)
class InputNeutralRequest:
    """POST /v1/input/neutral の検証済みリクエスト。"""

    clear_all: bool = False
    return_frame: FrameReturnSpec | None = None


@dataclass(frozen=True, slots=True)
class InputHoldRequest:
    """POST /v1/input/hold の検証済みリクエスト（最大 60 秒・内部デッドマン自動更新）。"""

    buttons: tuple[Button, ...]
    hat: Hat | None
    left_stick: tuple[int, int]
    right_stick: tuple[int, int]
    duration_ms: int
    allow_system_buttons: bool = False
    return_frame: FrameReturnSpec | None = None


@dataclass(frozen=True, slots=True)
class TrajectoryWaypoint:
    """連続軌跡の 1 ウェイポイント（区間姿勢と継続時間）。"""

    buttons: tuple[Button, ...] = ()
    hat: Hat | None = None
    left_stick: tuple[int, int] = (STICK_CENTER, STICK_CENTER)
    right_stick: tuple[int, int] = (STICK_CENTER, STICK_CENTER)
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class InputTrajectoryRequest:
    """POST /v1/input/trajectory の検証済みリクエスト。"""

    waypoints: tuple[TrajectoryWaypoint, ...]
    interpolate: bool = False
    interval_ms: int = DEFAULT_TRAJECTORY_INTERVAL_MS
    allow_system_buttons: bool = False
    return_frame: FrameReturnSpec | None = None


def _require_allow_input(payload: Mapping[str, Any], message: str) -> None:
    if payload.get("allow_input") is not True:
        raise ControlOperationError("input_not_allowed", message, status=400)


def parse_input_actions_payload(payload: Mapping[str, Any]) -> InputActionsRequest:
    """POST /v1/input/actions の本文を検証して返す。"""
    _require_allow_input(payload, "直接入力には allow_input: true の明示同意が必要です")
    allow_sys = payload.get("allow_system_buttons") is True
    raw_actions = payload.get("actions")
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ControlOperationError(
            "invalid_request",
            "actions は 1 件以上の配列で指定してください",
            status=400,
        )
    if len(raw_actions) > MAX_INPUT_ACTIONS:
        raise ControlOperationError(
            "invalid_request",
            f"actions は最大 {MAX_INPUT_ACTIONS} 件までです",
            status=400,
        )

    steps: list[InputActionStep] = []
    total_ms = 0
    for idx, entry in enumerate(raw_actions):
        if not isinstance(entry, Mapping):
            raise ControlOperationError(
                "invalid_request",
                f"actions[{idx}] は JSON オブジェクトにしてください",
                status=400,
            )
        raw_btns = entry.get("buttons") if "buttons" in entry else entry.get("press")
        buttons = _parse_buttons(
            raw_btns,
            allow_system_buttons=allow_sys,
            field_name=f"actions[{idx}].buttons",
        )
        hat = _parse_hat(entry.get("hat")) if "hat" in entry else None
        left_stick = (
            _parse_stick(entry.get("left_stick"), "left")
            if "left_stick" in entry
            else None
        )
        right_stick = (
            _parse_stick(entry.get("right_stick"), "right")
            if "right_stick" in entry
            else None
        )
        duration_ms = _parse_int_bounded(
            entry.get("duration_ms"),
            f"actions[{idx}].duration_ms",
            0,
            MAX_ACTION_DURATION_MS,
            default=0,
        )
        wait_ms = _parse_int_bounded(
            entry.get("wait_ms"),
            f"actions[{idx}].wait_ms",
            0,
            MAX_ACTION_WAIT_MS,
            default=0,
        )
        has_input = (
            bool(buttons)
            or hat is not None
            or left_stick is not None
            or right_stick is not None
        )
        if has_input and "duration_ms" not in entry:
            duration_ms = 80
        raw_expect = entry.get("expect_change")
        if raw_expect not in (None, True, False):
            raise ControlOperationError(
                "invalid_request",
                f"actions[{idx}].expect_change は true/false で指定してください",
                status=400,
            )
        expect_change = raw_expect is True
        if expect_change and not has_input:
            raise ControlOperationError(
                "invalid_request",
                f"actions[{idx}].expect_change には入力（buttons/hat/stick）が必要です",
                status=400,
            )
        if not expect_change and (
            "expect_retries" in entry or "verify_settle_ms" in entry
        ):
            raise ControlOperationError(
                "invalid_request",
                f"actions[{idx}].expect_retries/verify_settle_ms は expect_change: true と一緒に指定してください",
                status=400,
            )
        expect_retries = _parse_int_bounded(
            entry.get("expect_retries"),
            f"actions[{idx}].expect_retries",
            0,
            MAX_EXPECT_RETRIES,
            default=1 if expect_change else 0,
        )
        verify_settle_ms = _parse_int_bounded(
            entry.get("verify_settle_ms"),
            f"actions[{idx}].verify_settle_ms",
            0,
            MAX_EXPECT_SETTLE_MS,
            default=DEFAULT_EXPECT_SETTLE_MS if expect_change else 0,
        )
        if expect_change:
            attempts = expect_retries + 1
            backoff_ms = EXPECT_RETRY_BACKOFF_MS * expect_retries * attempts // 2
            recheck_ms = EXPECT_RECHECK_SETTLE_MS * expect_retries
            total_ms += (
                (duration_ms + wait_ms + verify_settle_ms) * attempts
                + backoff_ms
                + recheck_ms
            )
        else:
            total_ms += duration_ms + wait_ms
        steps.append(
            InputActionStep(
                buttons=buttons,
                hat=hat,
                left_stick=left_stick,
                right_stick=right_stick,
                duration_ms=duration_ms,
                wait_ms=wait_ms,
                expect_change=expect_change,
                expect_retries=expect_retries,
                verify_settle_ms=verify_settle_ms,
            )
        )

    rf = parse_frame_return(payload)
    if rf is not None:
        total_ms += rf.settle_ms
    if total_ms > MAX_INPUT_TOTAL_MS:
        raise ControlOperationError(
            "invalid_request",
            f"合計実行時間（{total_ms}ms）が上限 {MAX_INPUT_TOTAL_MS}ms を超えています",
            status=400,
        )
    return InputActionsRequest(
        steps=tuple(steps),
        allow_system_buttons=allow_sys,
        return_frame=rf,
    )


def parse_input_posture_payload(payload: Mapping[str, Any]) -> InputPostureRequest:
    """POST /v1/input/posture の本文を検証して返す（省略項目は中立扱い）。"""
    _require_allow_input(payload, "直接入力には allow_input: true の明示同意が必要です")
    allow_sys = payload.get("allow_system_buttons") is True
    ttl_ms = _parse_int_bounded(
        payload.get("ttl_ms"),
        "ttl_ms",
        MIN_POSTURE_TTL_MS,
        MAX_POSTURE_TTL_MS,
    )
    buttons = _parse_buttons(
        payload.get("buttons"),
        allow_system_buttons=allow_sys,
        field_name="buttons",
    )
    hat = _parse_hat(payload.get("hat"))
    left_stick = _parse_stick(payload.get("left_stick"), "left")
    right_stick = _parse_stick(payload.get("right_stick"), "right")
    rf = parse_frame_return(payload)
    return InputPostureRequest(
        buttons=buttons,
        hat=hat,
        left_stick=left_stick,
        right_stick=right_stick,
        ttl_ms=ttl_ms,
        allow_system_buttons=allow_sys,
        return_frame=rf,
    )


def parse_input_neutral_payload(payload: Mapping[str, Any]) -> InputNeutralRequest:
    """POST /v1/input/neutral の本文を検証して返す（allow_input 不要）。"""
    clear_all = payload.get("all") is True
    rf = parse_frame_return(payload)
    return InputNeutralRequest(clear_all=clear_all, return_frame=rf)


def parse_input_hold_payload(payload: Mapping[str, Any]) -> InputHoldRequest:
    """POST /v1/input/hold の本文を検証して返す（最大 60 秒・省略項目は中立扱い）。"""
    _require_allow_input(
        payload, "長時間保持には allow_input: true の明示同意が必要です"
    )
    allow_sys = payload.get("allow_system_buttons") is True
    duration_ms = _parse_int_bounded(
        payload.get("duration_ms"),
        "duration_ms",
        1,
        MAX_HOLD_DURATION_MS,
    )
    buttons = _parse_buttons(
        payload.get("buttons"),
        allow_system_buttons=allow_sys,
        field_name="buttons",
    )
    hat = _parse_hat(payload.get("hat"))
    left_stick = _parse_stick(payload.get("left_stick"), "left")
    right_stick = _parse_stick(payload.get("right_stick"), "right")
    rf = parse_frame_return(payload)
    return InputHoldRequest(
        buttons=buttons,
        hat=hat,
        left_stick=left_stick,
        right_stick=right_stick,
        duration_ms=duration_ms,
        allow_system_buttons=allow_sys,
        return_frame=rf,
    )


def parse_input_trajectory_payload(
    payload: Mapping[str, Any],
) -> InputTrajectoryRequest:
    """POST /v1/input/trajectory の本文を検証して返す。"""
    _require_allow_input(
        payload, "連続軌跡入力には allow_input: true の明示同意が必要です"
    )
    allow_sys = payload.get("allow_system_buttons") is True
    raw_waypoints = payload.get("waypoints")
    if not isinstance(raw_waypoints, list) or not raw_waypoints:
        raise ControlOperationError(
            "invalid_request",
            "waypoints は 1 件以上の配列で指定してください",
            status=400,
        )
    if len(raw_waypoints) > MAX_TRAJECTORY_WAYPOINTS:
        raise ControlOperationError(
            "invalid_request",
            f"waypoints は最大 {MAX_TRAJECTORY_WAYPOINTS} 件までです",
            status=400,
        )
    raw_interp = payload.get("interpolate")
    if raw_interp not in (None, True, False):
        raise ControlOperationError(
            "invalid_request",
            "interpolate は true/false で指定してください",
            status=400,
        )
    interpolate = raw_interp is True
    interval_ms = _parse_int_bounded(
        payload.get("interval_ms"),
        "interval_ms",
        MIN_TRAJECTORY_INTERVAL_MS,
        MAX_TRAJECTORY_INTERVAL_MS,
        default=DEFAULT_TRAJECTORY_INTERVAL_MS,
    )

    waypoints: list[TrajectoryWaypoint] = []
    total_ms = 0
    for idx, entry in enumerate(raw_waypoints):
        if not isinstance(entry, Mapping):
            raise ControlOperationError(
                "invalid_request",
                f"waypoints[{idx}] はオブジェクトで指定してください",
                status=400,
            )
        buttons = _parse_buttons(
            entry.get("buttons", entry.get("press")),
            allow_system_buttons=allow_sys,
            field_name=f"waypoints[{idx}].buttons",
        )
        hat = _parse_hat(entry.get("hat"))
        left_stick = _parse_stick(entry.get("left_stick"), "left")
        right_stick = _parse_stick(entry.get("right_stick"), "right")
        duration_ms = _parse_int_bounded(
            entry.get("duration_ms"),
            f"waypoints[{idx}].duration_ms",
            0,
            MAX_TRAJECTORY_TOTAL_MS,
            default=0,
        )
        total_ms += duration_ms
        waypoints.append(
            TrajectoryWaypoint(
                buttons=buttons,
                hat=hat,
                left_stick=left_stick,
                right_stick=right_stick,
                duration_ms=duration_ms,
            )
        )

    if total_ms <= 0:
        raise ControlOperationError(
            "invalid_request",
            "waypoints の合計 duration_ms は 1ms 以上にしてください",
            status=400,
        )
    if total_ms > MAX_TRAJECTORY_TOTAL_MS:
        raise ControlOperationError(
            "invalid_request",
            f"waypoints の合計時間（{total_ms}ms）が上限 {MAX_TRAJECTORY_TOTAL_MS}ms を超えています",
            status=400,
        )
    rf = parse_frame_return(payload)
    return InputTrajectoryRequest(
        waypoints=tuple(waypoints),
        interpolate=interpolate,
        interval_ms=interval_ms,
        allow_system_buttons=allow_sys,
        return_frame=rf,
    )


class ControlWriteProvider(Protocol):
    """ControlServer がアプリ本体へコマンド制御・直接入力を委譲するための DI 契約（Tk 非依存）。"""

    def run_command(self, request: RunCommandRequest) -> dict[str, Any]: ...

    def control_command(self, action: str) -> dict[str, Any]: ...

    def input_actions(self, request: InputActionsRequest) -> dict[str, Any]: ...

    def set_input_posture(self, request: InputPostureRequest) -> dict[str, Any]: ...

    def input_hold(self, request: InputHoldRequest) -> dict[str, Any]: ...

    def input_trajectory(self, request: InputTrajectoryRequest) -> dict[str, Any]: ...

    def input_neutral(self, request: InputNeutralRequest) -> dict[str, Any]: ...
