#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_client.py - Local Control API 向けの Keep-Alive HTTP クライアント（GUI 非依存）。

標準ライブラリ `http.client` のみを使い、単一ループバック TCP 接続を再利用して
低遅延な連続リアルタイム操作（`input_actions` / `input_posture` / `frame` 等）を行う。
リダイレクトは追わず、localhost 限定・Bearer トークン付与を徹底する。
"""

from __future__ import annotations

import http.client
import json
import math
import threading
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from pokecon.domain.control_protocol import (
    DEFAULT_EXPECT_SETTLE_MS,
    EXPECT_RECHECK_SETTLE_MS,
    EXPECT_RETRY_BACKOFF_MS,
    DiscoveryRecord,
)
from pokecon.runtime.control_discovery import resolve_discovery

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_INPUT_TIMEOUT_MARGIN_S = 5.0


def _action_int(action: dict[str, Any], key: str, default: int) -> int:
    raw = action.get(key, default)
    if isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float) and math.isfinite(raw):
        return int(raw)
    if isinstance(raw, str):
        try:
            val = float(raw.strip())
            if not math.isfinite(val):
                return default
            return int(val)
        except (ValueError, OverflowError):
            return default
    return default


def estimate_input_actions_timeout_s(
    actions: list[dict[str, Any]],
    *,
    settle_ms: int = 0,
    return_frame_settle_ms: int = 0,
) -> float:
    """input_actions の最悪実行時間（検証リトライ込み）＋余裕から必要タイムアウトを見積もる。"""
    total_ms = int(settle_ms) + int(return_frame_settle_ms)
    for action in actions:
        has_input = bool(
            action.get("buttons")
            or action.get("press")
            or action.get("hat") is not None
            or action.get("left_stick") is not None
            or action.get("right_stick") is not None
        )
        duration = _action_int(action, "duration_ms", 80 if has_input else 0)
        wait = _action_int(action, "wait_ms", 0)
        if action.get("expect_change") is True:
            retries = _action_int(action, "expect_retries", 1)
            vsettle = _action_int(action, "verify_settle_ms", DEFAULT_EXPECT_SETTLE_MS)
            attempts = retries + 1
            backoff = EXPECT_RETRY_BACKOFF_MS * retries * attempts // 2
            total_ms += (
                (duration + wait + vsettle) * attempts
                + backoff
                + EXPECT_RECHECK_SETTLE_MS * retries
            )
        else:
            total_ms += duration + wait
    return total_ms / 1000.0 + _INPUT_TIMEOUT_MARGIN_S


def _extract_rf_settle_ms(return_frame: bool | dict[str, Any], settle_ms: int) -> int:
    rf_settle = int(settle_ms) if settle_ms > 0 else 0
    if isinstance(return_frame, dict):
        raw_rf_settle = return_frame.get("settle_ms", 0)
        if isinstance(raw_rf_settle, int) and not isinstance(raw_rf_settle, bool):
            rf_settle += raw_rf_settle
    return rf_settle


def estimate_input_hold_timeout_s(
    duration_ms: int,
    *,
    settle_ms: int = 0,
    return_frame_settle_ms: int = 0,
) -> float:
    """input_hold の実行時間＋余裕から必要タイムアウト秒数を見積もる。"""
    total_ms = int(duration_ms) + int(settle_ms) + int(return_frame_settle_ms)
    return total_ms / 1000.0 + _INPUT_TIMEOUT_MARGIN_S


def estimate_input_trajectory_timeout_s(
    waypoints: list[dict[str, Any]],
    *,
    settle_ms: int = 0,
    return_frame_settle_ms: int = 0,
) -> float:
    """input_trajectory の合計区間時間＋余裕から必要タイムアウト秒数を見積もる。"""
    total_ms = int(settle_ms) + int(return_frame_settle_ms)
    for wp in waypoints:
        total_ms += _action_int(wp, "duration_ms", 0)
    return total_ms / 1000.0 + _INPUT_TIMEOUT_MARGIN_S


class ControlApiError(RuntimeError):
    """Control API 呼び出しの失敗（HTTP エラー・通信失敗・JSON 不正）。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "request_failed",
        status: int = 0,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details


def _validate_origin(origin: str) -> tuple[str, int, str]:
    text = str(origin).strip()
    parts = urllib.parse.urlsplit(text)
    if parts.scheme.lower() != "http":
        raise ValueError("origin は http://127.0.0.1:<port> の形式で指定してください")
    host = (parts.hostname or "").lower()
    if host not in LOCAL_HOSTS:
        raise ValueError("接続先は localhost（127.0.0.1 / localhost）のみ許可されます")
    if parts.port is None:
        raise ValueError("ポート番号が必要です")
    port = int(parts.port)
    return host, port, f"http://{host}:{port}"


class ControlClient:
    """Local Control API の同期 Keep-Alive クライアント。"""

    def __init__(self, origin: str, token: str, *, timeout: float = 5.0) -> None:
        host, port, normalized = _validate_origin(origin)
        self._host = host
        self._port = port
        self.origin = normalized
        self.token = str(token).strip()
        if not self.token:
            raise ValueError("token が空です")
        self.timeout = float(timeout)
        if self.timeout <= 0:
            raise ValueError("timeout は正の秒数で指定してください")
        self._conn_lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None

    def __enter__(self) -> ControlClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        """保持中の Keep-Alive 接続を閉じる。"""
        with self._conn_lock:
            self._close_locked()

    def _close_locked(self) -> None:
        conn = self._conn
        self._conn = None
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def _ensure_conn_locked(self) -> http.client.HTTPConnection:
        if self._conn is None:
            self._conn = http.client.HTTPConnection(
                self._host, self._port, timeout=self.timeout
            )
        return self._conn

    @classmethod
    def from_record(
        cls, record: DiscoveryRecord, *, timeout: float = 5.0
    ) -> ControlClient:
        return cls(record.origin, record.token, timeout=timeout)

    @classmethod
    def from_discovery(
        cls,
        base_dir: str | Path,
        profile: str | None = None,
        *,
        timeout: float = 5.0,
    ) -> tuple[ControlClient, DiscoveryRecord]:
        rec = resolve_discovery(base_dir, profile=profile, prune_stale=True)
        return cls.from_record(rec, timeout=timeout), rec

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        if extra:
            headers.update(extra)
        return headers

    def _send_once(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None,
        headers: dict[str, str],
        timeout: float | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        conn = self._ensure_conn_locked()
        if timeout is not None:
            conn.timeout = timeout
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            self._close_locked()
            raise ControlApiError(
                "応答サイズが上限を超えました", code="response_too_large"
            )
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        if hdrs.get("connection", "").lower() == "close" or resp.will_close:
            self._close_locked()
        return int(resp.status), raw, hdrs

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: float | None = None,
        request_id: str | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        headers = self._headers(extra_headers)
        if request_id:
            headers["X-Request-Id"] = request_id
        effective_timeout = self.timeout if timeout is None else float(timeout)
        # 冪等な GET のみ、アイドル Keep-Alive 切断時に 1 回再接続する（POST 二重実行は避ける）
        attempts = 2 if method == "GET" else 1
        with self._conn_lock:
            for idx in range(attempts):
                try:
                    status, raw, hdrs = self._send_once(
                        method,
                        path,
                        body=body,
                        headers=headers,
                        timeout=effective_timeout,
                    )
                    break
                except TimeoutError as exc:
                    self._close_locked()
                    if idx + 1 < attempts:
                        continue
                    details: dict[str, Any] = {"timeout_s": effective_timeout}
                    if request_id:
                        details["request_id"] = request_id
                    if method != "GET":
                        details["may_have_executed"] = True
                    raise ControlApiError(
                        f"Control API の応答がタイムアウトしました（{effective_timeout:.2f}s）: {exc}",
                        code="timeout",
                        details=details,
                    ) from None
                except (
                    http.client.RemoteDisconnected,
                    http.client.BadStatusLine,
                    BrokenPipeError,
                    ConnectionResetError,
                ) as exc:
                    self._close_locked()
                    if idx + 1 < attempts:
                        continue
                    disc_details: dict[str, Any] | None = None
                    if method != "GET" or request_id:
                        disc_details = {}
                        if request_id:
                            disc_details["request_id"] = request_id
                        if method != "GET":
                            disc_details["may_have_executed"] = True
                    raise ControlApiError(
                        f"Control API との接続が切断されました: {exc}",
                        code="connection_error",
                        details=disc_details,
                    ) from None
                except (http.client.HTTPException, OSError) as exc:
                    self._close_locked()
                    conn_details: dict[str, Any] | None = None
                    if method != "GET" or request_id:
                        conn_details = {}
                        if request_id:
                            conn_details["request_id"] = request_id
                        if method != "GET":
                            conn_details["may_have_executed"] = True
                    raise ControlApiError(
                        f"Control API へ接続できません: {exc}",
                        code="connection_error",
                        details=conn_details,
                    ) from None

        if status >= 400:
            err_code = "http_error"
            err_msg = f"HTTP {status}"
            err_details: dict[str, Any] | None = None
            try:
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                err_obj = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(err_obj, dict):
                    err_code = str(err_obj.get("code") or err_code)
                    err_msg = str(err_obj.get("message") or err_msg)
                    raw_det = err_obj.get("details")
                    if isinstance(raw_det, dict):
                        err_details = raw_det
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            raise ControlApiError(
                err_msg, code=err_code, status=status, details=err_details
            )
        return raw, hdrs

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
        request_id: str | None = None,
    ) -> Any:
        body: bytes | None = None
        extra: dict[str, str] | None = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            extra = {"Content-Type": "application/json"}
        eff_req_id = request_id or (uuid.uuid4().hex[:12] if method != "GET" else None)
        raw, _ = self._request_raw(
            method,
            path,
            body=body,
            extra_headers=extra,
            timeout=timeout,
            request_id=eff_req_id,
        )
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ControlApiError(
                f"応答 JSON を解釈できません: {exc}",
                code="invalid_json",
            ) from None
        if not isinstance(parsed, dict) or parsed.get("ok") is not True:
            err_obj = parsed.get("error") if isinstance(parsed, dict) else None
            msg = (
                str(err_obj.get("message"))
                if isinstance(err_obj, dict) and err_obj.get("message")
                else "Control API が失敗を返しました"
            )
            code = (
                str(err_obj.get("code"))
                if isinstance(err_obj, dict) and err_obj.get("code")
                else "api_error"
            )
            raw_det = err_obj.get("details") if isinstance(err_obj, dict) else None
            details = raw_det if isinstance(raw_det, dict) else None
            raise ControlApiError(msg, code=code, details=details)
        return parsed.get("data")

    def health(self) -> dict[str, Any]:
        return dict(self._request_json("GET", "/v1/health"))

    def state(self) -> dict[str, Any]:
        return dict(self._request_json("GET", "/v1/state"))

    def commands(
        self,
        *,
        tag: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, str] = {}
        if tag:
            params["tag"] = tag
        if query:
            params["q"] = query
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        data = self._request_json("GET", f"/v1/commands{qs}")
        return list(data) if isinstance(data, list) else []

    def logs(
        self,
        *,
        tab: str = "main",
        since: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        qs = urllib.parse.urlencode({"tab": tab, "since": since, "limit": limit})
        return dict(self._request_json("GET", f"/v1/logs?{qs}"))

    def requests(self, *, request_id: str | None = None) -> dict[str, Any]:
        qs = f"?{urllib.parse.urlencode({'id': request_id})}" if request_id else ""
        return dict(self._request_json("GET", f"/v1/requests{qs}"))

    def write_log(
        self,
        message: str,
        *,
        level: str = "info",
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST",
                "/v1/logs/write",
                payload={"message": str(message), "level": str(level)},
                timeout=effective,
            )
        )

    def _resolve_timeout(
        self, timeout_s: float | None, estimated_s: float | None = None
    ) -> float:
        """timeout_s 明示時は短縮指定を含めそのまま尊重し、省略時のみ見積り＋既定値を使う。"""
        if timeout_s is not None:
            val = float(timeout_s)
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError("timeout_s は正の有限数値で指定してください")
            return val
        if estimated_s is not None:
            return max(self.timeout, float(estimated_s))
        return self.timeout

    def frame(
        self,
        *,
        fmt: str = "jpeg",
        max_width: int | None = None,
        quality: int = 85,
        crop: tuple[int, int, int, int] | None = None,
        diff_crop: bool = False,
        diff_reset: bool = False,
        diff_mode: str = "auto",
    ) -> tuple[bytes, dict[str, str]]:
        params: dict[str, str] = {"format": fmt, "quality": str(quality)}
        if max_width is not None:
            params["max_width"] = str(max_width)
        if crop is not None:
            params["crop"] = ",".join(str(v) for v in crop)
        if diff_crop:
            params["diff_crop"] = "1"
        if diff_reset:
            params["diff_reset"] = "1"
        if diff_mode and diff_mode != "auto":
            params["diff_mode"] = diff_mode
        qs = urllib.parse.urlencode(params)
        return self._request_raw(
            "GET",
            f"/v1/frame?{qs}",
            extra_headers={"Accept": "image/*"},
        )

    def vision_eval(
        self, payload: dict[str, Any], *, timeout_s: float | None = None
    ) -> dict[str, Any]:
        eff = (
            self._resolve_timeout(timeout_s) if timeout_s is not None else self.timeout
        )
        return dict(
            self._request_json("POST", "/v1/vision/eval", payload=payload, timeout=eff)
        )

    def run_command(
        self,
        target: str,
        *,
        max_seconds: float,
        allow_input: bool,
        answers: dict[str, Any] | None = None,
        input_policy: str = "fail",
        resume_from: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "target": target,
            "max_seconds": float(max_seconds),
            "allow_input": bool(allow_input),
            "input_policy": input_policy,
        }
        if answers is not None:
            payload["answers"] = answers
        if resume_from:
            payload["resume_from"] = str(resume_from)
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST", "/v1/commands/run", payload=payload, timeout=effective
            )
        )

    def wait(
        self,
        *,
        job_id: str | None = None,
        cursor: int = 0,
        on: str | None = None,
        timeout_s: float = 25.0,
    ) -> dict[str, Any]:
        params: dict[str, str] = {
            "cursor": str(max(0, int(cursor))),
            "timeout_s": str(min(30.0, max(0.0, float(timeout_s)))),
        }
        if job_id:
            params["job_id"] = str(job_id)
        if on:
            params["on"] = str(on)
        qs = urllib.parse.urlencode(params)
        eff_http_timeout = max(self.timeout, min(30.0, float(timeout_s)) + 5.0)
        # 長時間 wait が共有 Keep-Alive 接続ロックを占有しないよう一時クライアントで実行する
        wait_client = ControlClient(self.origin, self.token, timeout=eff_http_timeout)
        try:
            return dict(
                wait_client._request_json(
                    "GET", f"/v1/wait?{qs}", timeout=eff_http_timeout
                )
            )
        finally:
            wait_client.close()

    def report(
        self,
        *,
        run_id: str | None = None,
        sections: str | None = None,
        table: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"limit": str(int(limit))}
        if run_id:
            params["run_id"] = str(run_id)
        if sections:
            params["sections"] = str(sections)
        if table:
            params["table"] = str(table)
        qs = urllib.parse.urlencode(params)
        return dict(self._request_json("GET", f"/v1/reports?{qs}"))

    def describe(
        self,
        *,
        pack: str | None = None,
        regions: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if pack:
            params["pack"] = str(pack)
        if regions:
            params["regions"] = str(regions)
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        return dict(self._request_json("GET", f"/v1/describe{qs}"))

    def add_template(
        self,
        name: str,
        *,
        pack: str | None = None,
        crop: tuple[int, int, int, int] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": str(name)}
        if pack:
            payload["pack"] = str(pack)
        if crop is not None:
            payload["crop"] = list(crop)
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST", "/v1/templates", payload=payload, timeout=effective
            )
        )

    def add_region(
        self,
        name: str,
        rect: tuple[int, int, int, int],
        *,
        pack: str | None = None,
        ocr: bool = False,
        ocr_opts: dict[str, Any] | None = None,
        note: str = "",
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": str(name),
            "rect": list(rect),
            "ocr": bool(ocr),
            "note": str(note),
        }
        if pack:
            payload["pack"] = str(pack)
        if ocr_opts is not None:
            payload["ocr_opts"] = dict(ocr_opts)
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST", "/v1/regions", payload=payload, timeout=effective
            )
        )

    def queue_list(self) -> dict[str, Any]:
        return dict(self._request_json("GET", "/v1/queue"))

    def queue_add(
        self,
        target: str,
        *,
        max_seconds: float,
        allow_input: bool,
        answers: dict[str, Any] | None = None,
        input_policy: str = "fail",
        resume_from: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "action": "add",
            "target": target,
            "max_seconds": float(max_seconds),
            "allow_input": bool(allow_input),
            "input_policy": input_policy,
        }
        if answers is not None:
            payload["answers"] = answers
        if resume_from:
            payload["resume_from"] = resume_from
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json("POST", "/v1/queue", payload=payload, timeout=effective)
        )

    def queue_clear(self, *, timeout_s: float | None = None) -> dict[str, Any]:
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST", "/v1/queue", payload={"action": "clear"}, timeout=effective
            )
        )

    def queue_resume(self, *, timeout_s: float | None = None) -> dict[str, Any]:
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST", "/v1/queue", payload={"action": "resume"}, timeout=effective
            )
        )

    def promote(
        self,
        pack_name: str,
        *,
        version: str = "0.1.0",
        author: str = "local",
        description: str = "",
        kind: str = "task",
        entry_source: str | None = None,
        requires: list[str] | None = None,
        source_pack: str = "_draft",
        overwrite: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "pack_name": pack_name,
            "version": version,
            "author": author,
            "description": description,
            "kind": kind,
            "source_pack": source_pack,
            "overwrite": bool(overwrite),
        }
        if entry_source:
            payload["entry_source"] = entry_source
        if requires:
            payload["requires"] = list(requires)
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST", "/v1/promote", payload=payload, timeout=effective
            )
        )

    def control_command(
        self, action: str, *, timeout_s: float | None = None
    ) -> dict[str, Any]:
        effective = self._resolve_timeout(timeout_s)
        return dict(
            self._request_json(
                "POST",
                "/v1/commands/control",
                payload={"action": action},
                timeout=effective,
            )
        )

    def input_actions(
        self,
        actions: list[dict[str, Any]],
        *,
        allow_input: bool,
        allow_system_buttons: bool = False,
        return_frame: bool | dict[str, Any] = False,
        settle_ms: int = 0,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "actions": actions,
            "allow_input": bool(allow_input),
            "allow_system_buttons": bool(allow_system_buttons),
        }
        rf_settle_ms = 0
        if return_frame:
            payload["return_frame"] = return_frame
            if settle_ms > 0:
                payload["settle_ms"] = int(settle_ms)
            if isinstance(return_frame, dict):
                raw_rf_settle = return_frame.get("settle_ms", 0)
                if isinstance(raw_rf_settle, int) and not isinstance(
                    raw_rf_settle, bool
                ):
                    rf_settle_ms = raw_rf_settle
        needed = estimate_input_actions_timeout_s(
            actions,
            settle_ms=int(settle_ms) if settle_ms > 0 else 0,
            return_frame_settle_ms=rf_settle_ms,
        )
        effective = self._resolve_timeout(timeout_s, needed)
        return dict(
            self._request_json(
                "POST",
                "/v1/input/actions",
                payload=payload,
                timeout=effective,
            )
        )

    def input_posture(
        self,
        *,
        ttl_ms: int,
        allow_input: bool,
        buttons: list[str] | None = None,
        hat: str | int | None = None,
        left_stick: Any = None,
        right_stick: Any = None,
        allow_system_buttons: bool = False,
        return_frame: bool | dict[str, Any] = False,
        settle_ms: int = 0,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ttl_ms": int(ttl_ms),
            "allow_input": bool(allow_input),
            "allow_system_buttons": bool(allow_system_buttons),
        }
        if buttons is not None:
            payload["buttons"] = buttons
        if hat is not None:
            payload["hat"] = hat
        if left_stick is not None:
            payload["left_stick"] = left_stick
        if right_stick is not None:
            payload["right_stick"] = right_stick
        rf_settle_ms = 0
        if return_frame:
            payload["return_frame"] = return_frame
            if settle_ms > 0:
                payload["settle_ms"] = int(settle_ms)
            rf_settle_ms = _extract_rf_settle_ms(return_frame, settle_ms)
        estimated = (
            (rf_settle_ms / 1000.0 + _INPUT_TIMEOUT_MARGIN_S) if return_frame else None
        )
        effective = self._resolve_timeout(timeout_s, estimated)
        return dict(
            self._request_json(
                "POST", "/v1/input/posture", payload=payload, timeout=effective
            )
        )

    def input_hold(
        self,
        *,
        duration_ms: int,
        allow_input: bool,
        buttons: list[str] | None = None,
        hat: str | int | None = None,
        left_stick: Any = None,
        right_stick: Any = None,
        allow_system_buttons: bool = False,
        return_frame: bool | dict[str, Any] = False,
        settle_ms: int = 0,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "duration_ms": int(duration_ms),
            "allow_input": bool(allow_input),
            "allow_system_buttons": bool(allow_system_buttons),
        }
        if buttons is not None:
            payload["buttons"] = buttons
        if hat is not None:
            payload["hat"] = hat
        if left_stick is not None:
            payload["left_stick"] = left_stick
        if right_stick is not None:
            payload["right_stick"] = right_stick
        rf_settle_ms = 0
        if return_frame:
            payload["return_frame"] = return_frame
            if settle_ms > 0:
                payload["settle_ms"] = int(settle_ms)
            rf_settle_ms = _extract_rf_settle_ms(return_frame, settle_ms)
        needed = estimate_input_hold_timeout_s(
            duration_ms, return_frame_settle_ms=rf_settle_ms
        )
        effective = self._resolve_timeout(timeout_s, needed)
        return dict(
            self._request_json(
                "POST", "/v1/input/hold", payload=payload, timeout=effective
            )
        )

    def input_trajectory(
        self,
        waypoints: list[dict[str, Any]],
        *,
        allow_input: bool,
        interpolate: bool = False,
        interval_ms: int = 20,
        allow_system_buttons: bool = False,
        return_frame: bool | dict[str, Any] = False,
        settle_ms: int = 0,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "waypoints": waypoints,
            "allow_input": bool(allow_input),
            "interpolate": bool(interpolate),
            "interval_ms": int(interval_ms),
            "allow_system_buttons": bool(allow_system_buttons),
        }
        rf_settle_ms = 0
        if return_frame:
            payload["return_frame"] = return_frame
            if settle_ms > 0:
                payload["settle_ms"] = int(settle_ms)
            rf_settle_ms = _extract_rf_settle_ms(return_frame, settle_ms)
        needed = estimate_input_trajectory_timeout_s(
            waypoints, return_frame_settle_ms=rf_settle_ms
        )
        effective = self._resolve_timeout(timeout_s, needed)
        return dict(
            self._request_json(
                "POST", "/v1/input/trajectory", payload=payload, timeout=effective
            )
        )

    def input_neutral(
        self,
        *,
        clear_all: bool = False,
        return_frame: bool | dict[str, Any] = False,
        settle_ms: int = 0,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"all": bool(clear_all)}
        rf_settle_ms = 0
        if return_frame:
            payload["return_frame"] = return_frame
            if settle_ms > 0:
                payload["settle_ms"] = int(settle_ms)
            rf_settle_ms = _extract_rf_settle_ms(return_frame, settle_ms)
        estimated = (
            (rf_settle_ms / 1000.0 + _INPUT_TIMEOUT_MARGIN_S) if return_frame else None
        )
        effective = self._resolve_timeout(timeout_s, estimated)
        return dict(
            self._request_json(
                "POST", "/v1/input/neutral", payload=payload, timeout=effective
            )
        )

    # ------------------------------------------------------------------
    # Blockly v2 (/v1/blockly/*)
    # ------------------------------------------------------------------

    def blockly_schema(
        self,
        *,
        scope: str | None = None,
        requires: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if scope:
            params["scope"] = str(scope)
        if requires:
            params["requires"] = ",".join(str(r) for r in requires)
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        return dict(self._request_json("GET", f"/v1/blockly/schema{qs}"))

    def blockly_list(self) -> dict[str, Any]:
        return dict(self._request_json("GET", "/v1/blockly/workspaces"))

    def blockly_get(
        self,
        stem: str,
        *,
        scope: str = "standalone",
        prefer_session: bool = True,
    ) -> dict[str, Any]:
        qs = urllib.parse.urlencode(
            {
                "scope": scope,
                "stem": stem,
                "preferSession": "1" if prefer_session else "0",
            }
        )
        return dict(self._request_json("GET", f"/v1/blockly/workspace?{qs}"))

    def blockly_assets(
        self,
        *,
        pack: str | None = None,
        requires: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if pack:
            params["pack"] = str(pack)
        if requires:
            params["requires"] = ",".join(str(r) for r in requires)
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        return dict(self._request_json("GET", f"/v1/blockly/assets{qs}"))

    def blockly_preview(
        self,
        document: dict[str, Any],
        *,
        debug: bool = False,
    ) -> dict[str, Any]:
        return dict(
            self._request_json(
                "POST",
                "/v1/blockly/preview",
                payload={"document": document, "debug": bool(debug)},
            )
        )

    def blockly_patch(
        self,
        stem: str,
        ops: list[dict[str, Any]],
        base_revision: int,
        *,
        scope: str = "standalone",
        summary: str = "",
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return dict(
            self._request_json(
                "POST",
                "/v1/blockly/patch",
                payload={
                    "scope": scope,
                    "stem": stem,
                    "ops": ops,
                    "baseRevision": int(base_revision),
                    "summary": summary,
                },
                timeout=timeout_s,
            )
        )

    def blockly_save(
        self,
        document: dict[str, Any],
        *,
        force_overwrite_external: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return dict(
            self._request_json(
                "POST",
                "/v1/blockly/save",
                payload={
                    "document": document,
                    "forceOverwriteExternal": bool(force_overwrite_external),
                },
                timeout=timeout_s,
            )
        )

    def blockly_delete(
        self,
        stem: str,
        *,
        scope: str = "standalone",
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        return dict(
            self._request_json(
                "POST",
                "/v1/blockly/delete",
                payload={"scope": scope, "stem": stem},
                timeout=timeout_s,
            )
        )

    def blockly_rename(
        self,
        old_stem: str,
        new_stem: str,
        *,
        old_scope: str = "standalone",
        new_scope: str = "standalone",
        new_name: str | None = None,
        force_overwrite_external: bool = False,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "oldScope": old_scope,
            "oldStem": old_stem,
            "newScope": new_scope,
            "newStem": new_stem,
            "forceOverwriteExternal": bool(force_overwrite_external),
        }
        if new_name is not None:
            payload["newName"] = new_name
        return dict(
            self._request_json(
                "POST", "/v1/blockly/rename", payload=payload, timeout=timeout_s
            )
        )

    def blockly_reload_extensions(
        self, *, timeout_s: float | None = None
    ) -> dict[str, Any]:
        return dict(
            self._request_json(
                "POST",
                "/v1/blockly/extensions/reload",
                payload={},
                timeout=timeout_s,
            )
        )

    def blockly_trial_start(
        self,
        *,
        document: dict[str, Any] | None = None,
        scope: str = "standalone",
        stem: str = "",
        inputs: dict[str, Any] | None = None,
        breakpoints: list[str] | None = None,
        run_to: str = "",
        max_seconds: float = 300.0,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "scope": scope,
            "stem": stem,
            "inputs": dict(inputs) if inputs else {},
            "runTo": run_to,
            "maxSeconds": float(max_seconds),
        }
        if document is not None:
            payload["document"] = document
        if breakpoints is not None:
            payload["breakpoints"] = list(breakpoints)
        return dict(
            self._request_json(
                "POST", "/v1/blockly/trial/start", payload=payload, timeout=timeout_s
            )
        )

    def blockly_trial_control(
        self,
        action: str,
        *,
        run_id: int | None = None,
        breakpoints: list[str] | None = None,
        run_to: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action": action}
        if run_id is not None:
            payload["runId"] = int(run_id)
        if breakpoints is not None:
            payload["breakpoints"] = list(breakpoints)
        if run_to is not None:
            payload["runTo"] = run_to
        return dict(
            self._request_json(
                "POST", "/v1/blockly/trial/control", payload=payload, timeout=timeout_s
            )
        )

    def blockly_trial_status(
        self,
        *,
        run_id: int | None = None,
        since: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, str] = {"since": str(int(since))}
        if run_id is not None:
            params["runId"] = str(int(run_id))
        qs = urllib.parse.urlencode(params)
        return dict(self._request_json("GET", f"/v1/blockly/trial/status?{qs}"))
