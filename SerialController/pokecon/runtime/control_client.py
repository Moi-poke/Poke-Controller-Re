#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_client.py - Local Control API 向けの標準ライブラリ HTTP クライアント（GUI 非依存）。

`blockly_agent_client.py` と同様に `urllib.request` のみを使い、
リダイレクト禁止・localhost 限定・Bearer トークン付与で安全に通信する。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from pokecon.domain.control_protocol import DiscoveryRecord
from pokecon.runtime.control_discovery import resolve_discovery

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """localhost の外へ出るリダイレクトを追わない。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ControlApiError(RuntimeError):
    """Control API 呼び出しの失敗（HTTP エラー・通信失敗・JSON 不正）。"""

    def __init__(
        self, message: str, *, code: str = "request_failed", status: int = 0
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _validate_origin(origin: str) -> str:
    text = str(origin).strip()
    parts = urllib.parse.urlsplit(text)
    if parts.scheme.lower() != "http":
        raise ValueError("origin は http://127.0.0.1:<port> の形式で指定してください")
    host = (parts.hostname or "").lower()
    if host not in LOCAL_HOSTS:
        raise ValueError("接続先は localhost（127.0.0.1 / localhost）のみ許可されます")
    if parts.port is None:
        raise ValueError("ポート番号が必要です")
    return f"http://{host}:{parts.port}"


class ControlClient:
    """Local Control API の同期クライアント。"""

    def __init__(self, origin: str, token: str, *, timeout: float = 5.0) -> None:
        self.origin = _validate_origin(origin)
        self.token = str(token).strip()
        if not self.token:
            raise ValueError("token が空です")
        self.timeout = float(timeout)
        if self.timeout <= 0:
            raise ValueError("timeout は正の秒数で指定してください")
        self._opener = urllib.request.build_opener(_NoRedirect)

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
        }
        if extra:
            headers.update(extra)
        return headers

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        req = urllib.request.Request(
            self.origin + path,
            data=body,
            method=method,
            headers=self._headers(extra_headers),
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ControlApiError(
                        "応答サイズが上限を超えました", code="response_too_large"
                    )
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return raw, hdrs
        except urllib.error.HTTPError as exc:
            err_raw = exc.read(MAX_RESPONSE_BYTES)
            err_code = "http_error"
            err_msg = f"HTTP {exc.code}"
            try:
                parsed = json.loads(err_raw.decode("utf-8", errors="replace"))
                err_obj = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(err_obj, dict):
                    err_code = str(err_obj.get("code") or err_code)
                    err_msg = str(err_obj.get("message") or err_msg)
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass
            raise ControlApiError(
                err_msg, code=err_code, status=int(exc.code)
            ) from None
        except urllib.error.URLError as exc:
            raise ControlApiError(
                f"Control API へ接続できません: {exc.reason}",
                code="connection_error",
            ) from None
        except OSError as exc:
            raise ControlApiError(
                f"通信に失敗しました: {exc}",
                code="io_error",
            ) from None

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        body: bytes | None = None
        extra: dict[str, str] | None = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            extra = {"Content-Type": "application/json"}
        raw, _ = self._request_raw(method, path, body=body, extra_headers=extra)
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
            raise ControlApiError(msg, code=code)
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

    def frame(
        self,
        *,
        fmt: str = "jpeg",
        max_width: int | None = None,
        quality: int = 85,
        crop: tuple[int, int, int, int] | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        params: dict[str, str] = {"format": fmt, "quality": str(quality)}
        if max_width is not None:
            params["max_width"] = str(max_width)
        if crop is not None:
            params["crop"] = ",".join(str(v) for v in crop)
        qs = urllib.parse.urlencode(params)
        return self._request_raw(
            "GET",
            f"/v1/frame?{qs}",
            extra_headers={"Accept": "image/*"},
        )

    def vision_eval(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(self._request_json("POST", "/v1/vision/eval", payload=payload))
