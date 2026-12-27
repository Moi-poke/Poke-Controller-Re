#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""server.py - Blockly v2 単一オリジン HTTP + SSE サーバ（Tk 非依存）。

セキュリティ境界:
- `127.0.0.1` のみで待ち受け、Windows では `SO_EXCLUSIVEADDRUSE` を有効化する。
- `Host` / `Origin` ヘッダを自オリジン（`127.0.0.1:<port>` / `localhost:<port>`）に限定する。
- 起動ごとに暗号学的乱数トークンを発行し、`/api/*` は `X-PokeCon-Token` ヘッダ、
  SSE `/api/events` は `?token=` クエリの定数時間比較を必須とする。
"""

from __future__ import annotations

import hmac
import http.server
import json
import mimetypes
import queue
import secrets
import socket
import threading
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger
from pokecon.domain.blockly.patch import PatchOp
from pokecon.domain.blockly.schema import (
    FORMAT_VERSION,
    V1_REJECT_MESSAGE,
    ScopeSpec,
    parse_document,
)
from pokecon.domain.scene_spec import sanitize_pack_name
from pokecon.runtime.blockly import (
    BlocklyService,
    ExternalEditConflictError,
    RecordManager,
    RevisionConflictError,
    TrialManager,
    TrialRunnerBridge,
    record as blockly_record,
    vision as blockly_vision,
)

PREFERRED_PORT = 51793
MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_BODY_BYTES = 16 * 1024 * 1024
SSE_POLL_INTERVAL_S = 0.4
SSE_KEEPALIVE_TICKS = 35  # 0.4s * 35 ≈ 14s

_ALLOWED_VENDOR_BLOCKLY_EXACT = frozenset(
    {
        "blockly_compressed.js",
        "blocks_compressed.js",
        "msg/ja.js",
    }
)

_MIME_OVERRIDES = {
    ".mjs": "application/javascript; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
    ".mp3": "audio/mpeg",
    ".gif": "image/gif",
    ".cur": "application/octet-stream",
}

_TEMPLATE_DESCRIPTIONS: dict[str, str] = {
    "01_button_mash": "Aボタンを 10 回押すいちばん単純な形です。",
    "02_stick_walk": "スティックの向きと倒し量を切り替えて移動します。",
    "03_vision_branch": "画面を待って文字を読み、結果で動きを分けます。",
    "04_inputs_loop": "実行前に周回回数を変えられる設定付きループです。",
}

RUN_CAPABILITIES = [
    "singleOriginToken",
    "liveSessionSync",
    "ssePatchApply",
    "twoTierExtensions",
    "externalPyGuard",
    "visionTools",
    "macroRecord",
    "trialDebugger",
]


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_OVERRIDES:
        return _MIME_OVERRIDES[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _parse_patch_ops(raw_ops: Any) -> list[PatchOp]:
    if not isinstance(raw_ops, list):
        raise ValueError("ops は配列で指定してください。")
    out: list[PatchOp] = []
    for item in raw_ops:
        if not isinstance(item, dict):
            raise ValueError("各 patch op はオブジェクトで指定してください。")
        op_kind = str(item.get("op", "") or "").strip()
        if not op_kind:
            raise ValueError("patch op に 'op' がありません。")
        out.append(
            PatchOp(
                op=op_kind,
                block_id=(
                    str(item["blockId"])
                    if item.get("blockId") is not None
                    else (
                        str(item["block_id"])
                        if item.get("block_id") is not None
                        else None
                    )
                ),
                field=str(item["field"]) if item.get("field") is not None else None,
                value=item.get("value"),
                block=(
                    dict(item["block"]) if isinstance(item.get("block"), dict) else None
                ),
                inputs=(
                    list(item["inputs"])
                    if isinstance(item.get("inputs"), list)
                    else None
                ),
                name=str(item["name"]) if item.get("name") is not None else None,
                tags=(
                    [str(t) for t in item["tags"]]
                    if isinstance(item.get("tags"), list)
                    else None
                ),
            )
        )
    return out


class _ExclusiveThreadingServer(http.server.ThreadingHTTPServer):
    """SO_EXCLUSIVEADDRUSE 付き排他ローカル待ち受け。"""

    allow_reuse_address = False
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[http.server.BaseHTTPRequestHandler],
        *,
        owner: BlocklyServer,
    ) -> None:
        self.owner = owner
        super().__init__(server_address, handler_class)

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class _RequestHandler(http.server.BaseHTTPRequestHandler):
    """Blockly v2 単一オリジン HTTP + SSE ハンドラ。"""

    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        try:
            self.request.settimeout(30.0)
        except OSError:
            pass

    @property
    def _owner(self) -> BlocklyServer:
        srv = self.server
        assert isinstance(srv, _ExclusiveThreadingServer)
        return srv.owner

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug(f"[BlocklyV2] {format % args}")

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        no_store: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if no_store:
            self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", no_store=True)

    def _check_host_and_origin(self) -> bool:
        port = self._owner.port
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = str(self.headers.get("Host", "") or "").strip().lower()
        if not host or host not in allowed_hosts:
            self._send_json(
                403, {"error": "不正な Host ヘッダです。", "code": "forbidden"}
            )
            return False
        fetch_site = str(self.headers.get("Sec-Fetch-Site", "") or "").strip().lower()
        if fetch_site == "cross-site":
            self._send_json(
                403,
                {"error": "クロスサイト要求は拒否されました。", "code": "forbidden"},
            )
            return False
        parsed_path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        if parsed_path.startswith("/api/") and fetch_site not in (
            "",
            "same-origin",
            "none",
        ):
            self._send_json(
                403,
                {
                    "error": "別オリジンからの API 要求は拒否されました。",
                    "code": "forbidden",
                },
            )
            return False
        origin = str(self.headers.get("Origin", "") or "").strip().lower()
        if origin:
            allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            if origin not in allowed_origins:
                self._send_json(
                    403, {"error": "不正な Origin ヘッダです。", "code": "forbidden"}
                )
                return False
        return True

    def _check_token(self, query: dict[str, list[str]], *, allow_query: bool) -> bool:
        expected = self._owner.token
        provided = str(self.headers.get("X-PokeCon-Token", "") or "")
        if allow_query and not provided:
            vals = query.get("token")
            provided = vals[0] if vals else ""
        if not provided or not hmac.compare_digest(provided, expected):
            self._send_json(
                403, {"error": "認証トークンが無効です。", "code": "invalid_token"}
            )
            return False
        return True

    def _read_json_body(
        self, *, max_bytes: int = MAX_BODY_BYTES
    ) -> dict[str, Any] | None:
        raw_len = str(self.headers.get("Content-Length", "0") or "0")
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(400, {"error": "Content-Length が不正です。"})
            return None
        if length < 0 or length > max_bytes:
            self._send_json(413, {"error": "リクエスト本文が大きすぎます。"})
            return None
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": f"JSON を読めません: {exc}"})
            return None
        if not isinstance(data, dict):
            self._send_json(400, {"error": "JSON オブジェクトを送信してください。"})
            return None
        return data

    def _serve_confined_file(self, root: Path, rel_path: str) -> None:
        clean = rel_path.replace("\\", "/")
        if (
            not clean
            or clean.startswith("/")
            or ".." in clean.split("/")
            or ":" in clean
        ):
            self._send_json(403, {"error": "不正なパスです。"})
            return
        try:
            base = root.resolve()
            target = base / clean
            if target.is_symlink():
                self._send_json(403, {"error": "シンボリックリンクは配信できません。"})
                return
            resolved = target.resolve()
            if not resolved.is_relative_to(base) or not resolved.is_file():
                self._send_json(404, {"error": "見つかりません。"})
                return
            data = resolved.read_bytes()
        except OSError:
            self._send_json(404, {"error": "見つかりません。"})
            return
        self._send_bytes(200, data, _guess_mime(resolved))

    def _serve_index(self) -> None:
        idx = self._owner.assets_dir / "index.html"
        if not idx.is_file():
            self._send_json(404, {"error": "index.html が見つかりません。"})
            return
        html = idx.read_text(encoding="utf-8").replace(
            "{{POKECON_TOKEN}}", self._owner.token
        )
        self._send_bytes(
            200,
            html.encode("utf-8"),
            "text/html; charset=utf-8",
            no_store=True,
            extra_headers={
                "Content-Security-Policy": (
                    "default-src 'self'; "
                    "img-src 'self' data: blob:; "
                    "style-src 'self' 'unsafe-inline'; "
                    "frame-ancestors 'none'"
                ),
            },
        )

    def _parse_scope_param(self, raw: str) -> ScopeSpec:
        val = str(raw or "standalone").strip()
        if not val or val == "standalone":
            return ScopeSpec(kind="standalone", pack="")
        pname = val.split(":", 1)[1].strip() if val.startswith("pack:") else val
        return ScopeSpec(
            kind="pack", pack=sanitize_pack_name(pname, allow_empty_as_draft=False)
        )

    def _serve_sse(self, active_key: tuple[str, str, str] | None = None) -> None:
        hub = self._owner.service.live_hub
        try:
            sub_id, q = hub.subscribe(active_key=active_key)
        except RuntimeError as exc:
            self._send_json(429, {"error": str(exc), "code": "too_many_streams"})
            return
        try:
            self.request.settimeout(None)
        except OSError:
            pass
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        stop_ev = self._owner.shutdown_event
        idle_ticks = 0
        try:
            hello = json.dumps(
                {"status": "connected", "subId": sub_id}, ensure_ascii=False
            )
            self.wfile.write(f"event: ready\ndata: {hello}\n\n".encode("utf-8"))
            self.wfile.flush()
            while not stop_ev.is_set():
                try:
                    msg = q.get(timeout=SSE_POLL_INTERVAL_S)
                    idle_ticks = 0
                    ev = str(msg.get("event", "message"))
                    data = json.dumps(msg.get("data", {}), ensure_ascii=False)
                    self.wfile.write(f"event: {ev}\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    idle_ticks += 1
                    if idle_ticks >= SSE_KEEPALIVE_TICKS:
                        idle_ticks = 0
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            hub.unsubscribe(sub_id)

    def _list_templates(self) -> list[dict[str, Any]]:
        tdir = self._owner.assets_dir / "templates"
        if not tdir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for fp in sorted(tdir.glob("*.blockly.json")):
            if not fp.is_file() or fp.is_symlink():
                continue
            try:
                raw = json.loads(fp.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            doc, _ = parse_document(raw)
            if doc is None:
                continue
            tid = fp.name[: -len(".blockly.json")]
            out.append(
                {
                    "id": tid,
                    "title": doc.meta.name or tid,
                    "description": _TEMPLATE_DESCRIPTIONS.get(tid, ""),
                    "inputCount": len(doc.inputs),
                    "document": raw,
                }
            )
        return out

    def _handle_api_get(self, path: str, query: dict[str, list[str]]) -> None:
        svc = self._owner.service
        if path == "/api/events":
            if not self._check_token(query, allow_query=True):
                return
            scope_raw = (query.get("scope") or [""])[0].strip()
            stem_raw = (query.get("stem") or [""])[0].strip()
            active_key: tuple[str, str, str] | None = None
            if stem_raw:
                try:
                    sc = self._parse_scope_param(scope_raw)
                    active_key = (
                        sc.kind,
                        sc.pack if sc.kind == "pack" else "",
                        stem_raw,
                    )
                except ValueError:
                    active_key = None
            self._serve_sse(active_key=active_key)
            return
        if path == "/api/assets/template-image":
            if not self._check_token(query, allow_query=True):
                return
            rel_path = (query.get("path") or [""])[0].strip()
            if not rel_path:
                self._send_json(400, {"error": "path が必要です。"})
                return
            scope_raw = (query.get("scope") or ["standalone"])[0].strip()
            req_raw = (query.get("requires") or [""])[0].strip()
            requires = tuple(r.strip() for r in req_raw.split(",") if r.strip())
            try:
                sc = self._parse_scope_param(scope_raw)
                raw_img, ctype = blockly_vision.load_template_image_bytes(
                    self._owner.app_dir, rel_path, scope=sc, requires=requires
                )
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc), "code": "not_found"})
                return
            except ValueError as exc:
                self._send_json(400, {"error": str(exc), "code": "invalid_path"})
                return
            self._send_bytes(200, raw_img, ctype, no_store=True)
            return
        if not self._check_token(query, allow_query=False):
            return
        if path == "/api/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "version": FORMAT_VERSION,
                    "connected": self._owner.is_connected(),
                    "capabilities": list(RUN_CAPABILITIES),
                },
            )
            return
        if path == "/api/catalog":
            scope_raw = (query.get("scope") or [""])[0].strip()
            req_raw = (query.get("requires") or [""])[0].strip()
            requires = tuple(r.strip() for r in req_raw.split(",") if r.strip())
            if scope_raw:
                try:
                    sc = self._parse_scope_param(scope_raw)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "code": "invalid_scope"})
                    return
                self._send_json(
                    200, svc.extensions.export_catalog(scope=sc, requires=requires)
                )
            else:
                self._send_json(200, svc.extensions.export_catalog())
            return
        if path == "/api/assets":
            pack = (query.get("pack") or [""])[0].strip() or None
            req_raw = (query.get("requires") or [""])[0].strip()
            requires = tuple(r.strip() for r in req_raw.split(",") if r.strip())
            self._send_json(200, svc.list_pack_assets(pack=pack, requires=requires))
            return
        if path == "/api/templates":
            self._send_json(200, {"templates": self._list_templates()})
            return
        if path == "/api/workspaces":
            self._send_json(200, {"workspaces": svc.list_workspaces()})
            return
        if path == "/api/workspace":
            scope = (query.get("scope") or ["standalone"])[0]
            stem = (query.get("stem") or [""])[0]
            prefer = (query.get("preferSession") or ["1"])[0] not in ("0", "false")
            try:
                res = svc.load_workspace(scope, stem, prefer_session=prefer)
            except FileNotFoundError as exc:
                self._send_json(404, {"error": str(exc), "code": "not_found"})
                return
            except ValueError as exc:
                code = (
                    "unsupported_format"
                    if V1_REJECT_MESSAGE in str(exc) or "v1" in str(exc)
                    else "invalid_workspace"
                )
                self._send_json(400, {"error": str(exc), "code": code})
                return
            self._send_json(200, res)
            return
        if path == "/api/frame":
            getter = self._owner.get_frame
            if getter is None:
                self._send_json(
                    404, {"error": "カメラ未接続です。", "code": "no_camera"}
                )
                return
            raw = getter()
            if not raw:
                self._send_json(
                    404, {"error": "最新フレームを取得できません。", "code": "no_frame"}
                )
                return
            ctype = "image/jpeg" if raw[:2] == b"\xff\xd8" else "image/png"
            self._send_bytes(200, raw, ctype, no_store=True)
            return
        if path == "/api/record/status":
            self._send_json(200, self._owner.record_manager.status())
            return
        if path == "/api/trial/status":
            raw_rid = (query.get("runId") or [""])[0].strip()
            raw_since = (query.get("since") or ["0"])[0].strip()
            run_id = int(raw_rid) if (raw_rid.isascii() and raw_rid.isdigit()) else None
            since = (
                int(raw_since) if (raw_since.isascii() and raw_since.isdigit()) else 0
            )
            self._send_json(
                200,
                self._owner.trial_manager.status(run_id=run_id, since=since),
            )
            return
        self._send_json(404, {"error": "不明な API です。"})

    def _resolve_vision_frame(self, payload: dict[str, Any]) -> bytes | str:
        raw_b64 = payload.get("frameBase64")
        if isinstance(raw_b64, str) and raw_b64.strip():
            return raw_b64
        getter = self._owner.get_frame
        if getter is None:
            raise ValueError("カメラ未接続のためフレームを取得できません。")
        raw = getter()
        if not raw:
            raise ValueError("最新フレームを取得できません。")
        return raw

    def _handle_phase4_post(self, path: str, payload: dict[str, Any]) -> bool:
        svc = self._owner.service
        if path == "/api/vision/template/test":
            frame = self._resolve_vision_frame(payload)
            sc = self._parse_scope_param(str(payload.get("scope", "standalone")))
            reqs = (
                [str(r) for r in payload.get("requires", [])]
                if isinstance(payload.get("requires"), list)
                else []
            )
            res = blockly_vision.test_template(
                self._owner.app_dir,
                frame,
                template=str(payload.get("template", "") or ""),
                threshold=payload.get("threshold", 0.8),
                use_gray=bool(payload.get("useGray", False)),
                crop=payload.get("crop"),
                scope=sc,
                requires=reqs,
            )
            self._send_json(200, res)
            return True
        if path == "/api/vision/template/save":
            frame = self._resolve_vision_frame(payload)
            sc = self._parse_scope_param(str(payload.get("scope", "standalone")))
            res = blockly_vision.save_cropped_template(
                self._owner.app_dir,
                frame,
                name=str(payload.get("name", "") or ""),
                crop=payload.get("crop"),
                scope=sc,
            )
            svc.live_hub.publish(
                "assets_changed",
                {"kind": "template", "scope": sc.to_dict(), "name": res["filename"]},
            )
            self._send_json(200, res)
            return True
        if path == "/api/vision/hsv/test":
            frame = self._resolve_vision_frame(payload)
            raw_th = payload.get("threshold")
            res = blockly_vision.test_hsv(
                frame,
                lower=payload.get("lower", [0, 0, 0]),
                upper=payload.get("upper", [179, 255, 255]),
                crop=payload.get("crop"),
                mode=str(payload.get("mode", "mask") or "mask"),
                threshold=0.6 if raw_th is None else raw_th,
            )
            self._send_json(200, res)
            return True
        if path == "/api/vision/ocr/test":
            frame = self._resolve_vision_frame(payload)
            sc = self._parse_scope_param(str(payload.get("scope", "standalone")))
            reqs = (
                [str(r) for r in payload.get("requires", [])]
                if isinstance(payload.get("requires"), list)
                else []
            )
            res = blockly_vision.test_ocr(
                self._owner.app_dir,
                frame,
                crop=payload.get("crop"),
                region=str(payload.get("region", "") or "") or None,
                expect=str(payload.get("expect", "") or ""),
                scope=sc,
                requires=reqs,
                scale=(
                    float(payload["scale"])
                    if payload.get("scale") is not None
                    else None
                ),
                binarize=(
                    bool(payload["binarize"])
                    if payload.get("binarize") is not None
                    else None
                ),
                invert=(
                    bool(payload["invert"])
                    if payload.get("invert") is not None
                    else None
                ),
            )
            self._send_json(200, res)
            return True
        if path == "/api/vision/region/save":
            sc = self._parse_scope_param(str(payload.get("scope", "standalone")))
            pack = (
                sc.pack
                if sc.kind == "pack"
                else str(payload.get("pack", "") or "").strip()
            )
            res = blockly_vision.save_named_region(
                self._owner.app_dir,
                pack=pack,
                name=str(payload.get("name", "") or ""),
                crop=payload.get("crop"),
                ocr=bool(payload.get("ocr", False)),
                note=str(payload.get("note", "") or ""),
            )
            svc.live_hub.publish(
                "assets_changed",
                {"kind": "region", "scope": sc.to_dict(), "name": res["region"]},
            )
            self._send_json(200, res)
            return True
        if path == "/api/record/start":
            if self._owner.trial_manager.is_running():
                self._send_json(
                    409,
                    {
                        "error": "試し実行中は操作を記録できません。先に停止してください。",
                        "code": "trial_busy",
                    },
                )
                return True
            blocked = self._owner.check_record_blocked()
            if blocked:
                self._send_json(409, {"error": blocked, "code": "record_blocked"})
                return True
            transport = (
                self._owner.get_transport()
                if self._owner.get_transport is not None
                else None
            )
            res = self._owner.record_manager.start(
                transport,
                precision_gyro=bool(payload.get("precisionGyro", False)),
                mode=str(payload.get("mode", "blocks") or "blocks"),
                auto_trim=bool(payload.get("autoTrim", True)),
            )
            self._send_json(200, res)
            return True
        if path == "/api/input-track/info":
            res = blockly_record.inspect_input_track(
                self._owner.app_dir,
                str(payload.get("path", "") or ""),
            )
            self._send_json(200, res)
            return True
        if path == "/api/input-track/trim":
            raw_start = payload.get("startMs")
            raw_end = payload.get("endMs")
            res = blockly_record.trim_input_track_file(
                self._owner.app_dir,
                str(payload.get("path", "") or ""),
                start_ms=int(raw_start) if raw_start is not None else None,
                end_ms=int(raw_end) if raw_end is not None else None,
            )
            self._send_json(200, res)
            return True
        if path == "/api/input-track/split":
            raw_split = payload.get("splitMs")
            if raw_split is None:
                self._send_json(400, {"error": "splitMs が必要です。"})
                return True
            res = blockly_record.split_input_track_file(
                self._owner.app_dir,
                str(payload.get("path", "") or ""),
                int(raw_split),
            )
            self._send_json(200, res)
            return True
        if path == "/api/input-track/expand":
            res = blockly_record.expand_input_track_to_blocks(
                self._owner.app_dir,
                str(payload.get("path", "") or ""),
            )
            self._send_json(200, res)
            return True
        if path == "/api/record/stop":
            sc = self._parse_scope_param(str(payload.get("scope", "standalone")))
            insert_mode = str(payload.get("insertMode", "inline") or "inline")
            res = self._owner.record_manager.stop(
                self._owner.app_dir,
                scope=sc,
                insert_mode=insert_mode,
            )
            self._send_json(200, res)
            return True
        if path == "/api/trial/start":
            if self._owner.record_manager.recording:
                self._send_json(
                    409,
                    {
                        "error": "操作の記録中は試し実行できません。先に記録を終了してください。",
                        "code": "recording_busy",
                    },
                )
                return True
            if "document" in payload and isinstance(payload["document"], dict):
                doc, diags = parse_document(payload["document"])
                if doc is None:
                    self._send_json(
                        400,
                        {
                            "error": diags[0].message if diags else "不正な文書です。",
                            "diagnostics": [d.to_dict() for d in diags],
                        },
                    )
                    return True
            else:
                scope_val = payload.get("scope", "standalone")
                stem_val = str(payload.get("stem", "") or "")
                loaded = svc.load_workspace(scope_val, stem_val, prefer_session=True)
                doc, diags = parse_document(loaded["document"])
                if doc is None:
                    self._send_json(
                        400,
                        {"error": "ワークスペースを読み込めません。"},
                    )
                    return True
            raw_bps = payload.get("breakpoints")
            bps = [str(b) for b in raw_bps] if isinstance(raw_bps, list) else None
            res = self._owner.trial_manager.start(
                doc,
                inputs=(
                    payload.get("inputs")
                    if isinstance(payload.get("inputs"), dict)
                    else {}
                ),
                breakpoints=bps,
                run_to=str(payload.get("runTo", "") or ""),
                max_seconds=float(payload.get("maxSeconds", 0.0) or 0.0),
            )
            self._send_json(200, res)
            return True
        if path == "/api/trial/control":
            raw_rid = payload.get("runId")
            run_id = (
                int(raw_rid)
                if isinstance(raw_rid, int) and not isinstance(raw_rid, bool)
                else None
            )
            raw_bps = payload.get("breakpoints")
            bps = [str(b) for b in raw_bps] if isinstance(raw_bps, list) else None
            res = self._owner.trial_manager.control(
                action=str(payload.get("action", "") or ""),
                run_id=run_id,
                breakpoints=bps,
                run_to=(
                    str(payload["runTo"]) if payload.get("runTo") is not None else None
                ),
            )
            self._send_json(200, res)
            return True
        return False

    def _handle_api_post(self, path: str, query: dict[str, list[str]]) -> None:
        if not self._check_token(query, allow_query=False):
            return
        max_b = (
            MAX_UPLOAD_BODY_BYTES if path.startswith("/api/vision/") else MAX_BODY_BYTES
        )
        payload = self._read_json_body(max_bytes=max_b)
        if payload is None:
            return
        svc = self._owner.service
        try:
            if self._handle_phase4_post(path, payload):
                return
            if path == "/api/extensions/reload":
                self._send_json(200, svc.reload_extensions())
                return
            if path == "/api/workspace/preview":
                doc, diags = parse_document(payload.get("document", payload))
                if doc is None:
                    self._send_json(
                        400,
                        {
                            "error": diags[0].message if diags else "不正な文書です。",
                            "diagnostics": [d.to_dict() for d in diags],
                        },
                    )
                    return
                res = svc.generate_preview(doc, debug=bool(payload.get("debug", False)))
                self._send_json(200, res)
                return
            if path == "/api/workspace/save":
                doc, diags = parse_document(payload.get("document", payload))
                if doc is None:
                    self._send_json(
                        400,
                        {
                            "error": diags[0].message if diags else "不正な文書です。",
                            "diagnostics": [d.to_dict() for d in diags],
                        },
                    )
                    return
                force = bool(payload.get("forceOverwriteExternal", False))
                res = svc.save_workspace(doc, force_overwrite_external=force)
                self._owner.notify_commands_changed()
                self._send_json(200, res)
                return
            if path == "/api/workspace/delete":
                scope = payload.get("scope", "standalone")
                stem = str(payload.get("stem", "") or "")
                res = svc.delete_workspace(scope, stem)
                self._owner.notify_commands_changed()
                self._send_json(200, res)
                return
            if path == "/api/session/focus":
                sub_id = str(payload.get("subId", "") or "").strip()
                stem_raw = str(payload.get("stem", "") or "").strip()
                scope_raw = str(payload.get("scope", "standalone") or "standalone")
                active_key: tuple[str, str, str] | None = None
                if stem_raw:
                    sc = self._parse_scope_param(scope_raw)
                    active_key = (
                        sc.kind,
                        sc.pack if sc.kind == "pack" else "",
                        stem_raw,
                    )
                ok = svc.live_hub.set_subscriber_key(sub_id, active_key)
                self._send_json(200, {"status": "ok", "updated": ok})
                return
            if path == "/api/session/sync":
                doc, diags = parse_document(payload.get("document", payload))
                if doc is None:
                    self._send_json(
                        400,
                        {
                            "error": diags[0].message if diags else "不正な文書です。",
                            "diagnostics": [d.to_dict() for d in diags],
                        },
                    )
                    return
                raw_rev = payload.get("baseRevision")
                base_rev = int(raw_rev) if raw_rev is not None else None
                client_id = str(payload.get("clientId", "") or "")
                res = svc.sync_session(doc, base_revision=base_rev, client_id=client_id)
                self._send_json(200, res)
                return
            if path == "/api/workspace/rename":
                res = svc.rename_workspace(
                    payload.get("oldScope", "standalone"),
                    str(payload.get("oldStem", "") or ""),
                    payload.get("newScope", "standalone"),
                    str(payload.get("newStem", "") or ""),
                    new_name=(
                        str(payload["newName"])
                        if payload.get("newName") is not None
                        else None
                    ),
                    force_overwrite_external=bool(
                        payload.get("forceOverwriteExternal", False)
                    ),
                )
                self._owner.notify_commands_changed()
                self._send_json(200, res)
                return
            if path == "/api/workspace/patch":
                scope = payload.get("scope", "standalone")
                stem = str(payload.get("stem", "") or "")
                ops = _parse_patch_ops(payload.get("ops", []))
                base_rev = int(payload.get("baseRevision", 0))
                summary = str(payload.get("summary", "") or "")
                res = svc.patch_workspace(
                    scope, stem, ops, base_revision=base_rev, summary=summary
                )
                if not res.get("dirty"):
                    self._owner.notify_commands_changed()
                self._send_json(200, res)
                return
            self._send_json(404, {"error": "不明な API です。"})
        except ExternalEditConflictError as exc:
            self._send_json(
                409,
                {
                    "error": str(exc),
                    "code": "external_py_modified",
                    "expectedSha256": exc.expected_sha256,
                    "actualSha256": exc.actual_sha256,
                },
            )
        except RevisionConflictError as exc:
            self._send_json(
                409,
                {
                    "error": str(exc),
                    "code": "revision_conflict",
                    "expected": exc.expected,
                    "actual": exc.actual,
                },
            )
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc), "code": "not_found"})
        except RuntimeError as exc:
            self._send_json(409, {"error": str(exc), "code": "conflict"})
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"error": str(exc), "code": "invalid_request"})

    def do_GET(self) -> None:
        if not self._check_host_and_origin():
            return
        parsed = urllib.parse.urlparse(self.path)
        unquoted = urllib.parse.unquote(parsed.path)
        if ".." in unquoted.replace("\\", "/").split("/"):
            self._send_json(403, {"error": "不正なパスです。"})
            return
        query = urllib.parse.parse_qs(parsed.query)
        if unquoted.startswith("/api/"):
            self._handle_api_get(unquoted, query)
            return
        if unquoted in ("/", "/index.html"):
            self._serve_index()
            return
        if unquoted.startswith(("/styles/", "/app/", "/icons/")):
            self._serve_confined_file(self._owner.assets_dir, unquoted.lstrip("/"))
            return
        if unquoted.startswith("/vendor/blockly/"):
            sub = unquoted[len("/vendor/blockly/") :]
            if sub not in _ALLOWED_VENDOR_BLOCKLY_EXACT and not sub.startswith(
                "media/"
            ):
                self._send_json(403, {"error": "許可されていないファイルです。"})
                return
            self._serve_confined_file(
                self._owner.assets_dir / "vendor" / "blockly", sub
            )
            return
        if unquoted == "/vendor/fonts/UDEVGothic-Regular.ttf":
            self._serve_confined_file(
                self._owner.app_dir / "assets" / "fonts", "UDEVGothic-Regular.ttf"
            )
            return
        self._send_json(404, {"error": "見つかりません。"})

    def do_POST(self) -> None:
        if not self._check_host_and_origin():
            return
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path.startswith("/api/"):
            self._handle_api_post(parsed.path, query)
            return
        self._send_json(404, {"error": "見つかりません。"})


class BlocklyServer:
    """Blockly v2 の単一オリジン HTTP + SSE サーバ管理クラス。"""

    def __init__(
        self,
        app_dir: str | Path,
        *,
        service: BlocklyService | None = None,
        trial_manager: TrialManager | None = None,
        record_manager: RecordManager | None = None,
        runner_bridge: TrialRunnerBridge | None = None,
        get_frame: Callable[[], bytes | None] | None = None,
        get_transport: Callable[[], Any] | None = None,
        is_connected: Callable[[], bool] | None = None,
        is_record_blocked: Callable[[], str | None] | None = None,
        on_commands_changed: Callable[[], None] | None = None,
        preferred_port: int = PREFERRED_PORT,
    ) -> None:
        self.app_dir = Path(app_dir)
        self.assets_dir = self.app_dir / "assets" / "blockly"
        self.service = service if service is not None else BlocklyService(self.app_dir)
        self.trial_manager = (
            trial_manager
            if trial_manager is not None
            else TrialManager(
                self.service,
                live_hub=self.service.live_hub,
                runner_bridge=runner_bridge,
            )
        )
        self.record_manager = (
            record_manager
            if record_manager is not None
            else RecordManager(live_hub=self.service.live_hub)
        )
        self.get_frame = get_frame
        self.get_transport = get_transport
        self._is_connected = is_connected
        self._is_record_blocked = is_record_blocked
        self._on_commands_changed = on_commands_changed
        self._preferred_port = preferred_port
        self.token = secrets.token_urlsafe(32)
        self.shutdown_event = threading.Event()
        self._server: _ExclusiveThreadingServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def check_record_blocked(self) -> str | None:
        if self._is_record_blocked is None:
            return None
        try:
            return self._is_record_blocked()
        except Exception as exc:
            logger.debug(f"is_record_blocked 失敗: {exc}")
            return None

    def is_connected(self) -> bool:
        if self._is_connected is None:
            return self.get_frame is not None
        try:
            return bool(self._is_connected())
        except Exception:
            return False

    def notify_commands_changed(self) -> None:
        if self._on_commands_changed is not None:
            try:
                self._on_commands_changed()
            except Exception as exc:
                logger.warning(f"on_commands_changed 通知で例外: {exc}")

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None

    @property
    def url(self) -> str:
        if self.port <= 0:
            return ""
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> str:
        """サーバを起動して URL を返す。既に起動中なら既存 URL を返す。"""
        if self.is_running:
            return self.url
        self.shutdown_event.clear()
        self.service.extensions.reload()
        try:
            srv = _ExclusiveThreadingServer(
                ("127.0.0.1", self._preferred_port), _RequestHandler, owner=self
            )
        except OSError:
            srv = _ExclusiveThreadingServer(
                ("127.0.0.1", 0), _RequestHandler, owner=self
            )
        self._server = srv
        self.port = int(srv.server_address[1])
        self._thread = threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.25},
            daemon=True,
            name="blockly-v2-http",
        )
        self._thread.start()
        logger.info(f"Blockly v2 サーバを起動しました: {self.url}")
        return self.url

    def stop(self) -> None:
        """SSE を含む待ち受けスレッドを安全に停止する。"""
        if self.record_manager.recording:
            self.record_manager.abort()
        self.trial_manager.stop_if_bounded()
        srv = self._server
        thr = self._thread
        self._server = None
        self._thread = None
        self.shutdown_event.set()
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        if thr is not None:
            thr.join(timeout=2.0)
        self.port = 0
