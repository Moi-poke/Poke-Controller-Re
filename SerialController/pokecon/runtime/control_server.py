#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_server.py - オプトイン Local Control API HTTP サーバ（読み取り専用・GUI 非依存）。

`127.0.0.1` のみで待ち受け（`SO_EXCLUSIVEADDRUSE`）、全リクエストで
Bearer トークン検証と `Origin` ヘッダ拒否を行う。
アプリ本体との接続は `ControlReadProvider` Protocol で DI 分離する。
"""

from __future__ import annotations

import atexit
import base64
import datetime
import http.server
import json
import os
import secrets
import socket
import threading
import time
import urllib.parse
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.control_protocol import (
    AI_CONTROL_SOURCE,
    CONTROL_LOG_RING,
    CONTROL_MODE_DIRECT_INPUT,
    CONTROL_MODE_READONLY,
    CONTROL_MODE_READWRITE,
    EXPECT_RECHECK_SETTLE_MS,
    EXPECT_RETRY_BACKOFF_MS,
    MAX_CONTROL_BODY_BYTES,
    PROTOCOL_VERSION,
    ControlOperationError,
    ControlReadProvider,
    ControlWriteProvider,
    DiscoveryRecord,
    FrameReturnSpec,
    InputActionsRequest,
    normalize_profile_key,
    parse_control_payload,
    parse_describe_query,
    parse_frame_query,
    parse_input_actions_payload,
    parse_input_hold_payload,
    parse_input_neutral_payload,
    parse_input_posture_payload,
    parse_input_trajectory_payload,
    parse_logs_query,
    parse_promote_payload,
    parse_queue_payload,
    parse_region_add_payload,
    parse_reports_query,
    parse_run_payload,
    parse_template_add_payload,
    parse_wait_query,
    verify_bearer_token,
)
from pokecon.runtime import control_blockly, vision_helpers
from pokecon.runtime.blockly.singleton import BlocklyStack, get_shared_blockly_stack
from pokecon.runtime.control_discovery import remove_discovery, write_discovery


class _ExclusiveControlServer(http.server.ThreadingHTTPServer):
    """Windows でのポート重複 bind を防ぐ排他 ThreadingHTTPServer。"""

    allow_reuse_address = False
    daemon_threads = True
    owner: ControlServer

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class _ControlRequestHandler(http.server.BaseHTTPRequestHandler):
    """Local Control API の HTTP ハンドラ（ControlServer.start の複雑度を抑えるため分離）。"""

    protocol_version = "HTTP/1.1"
    server: _ExclusiveControlServer

    @property
    def _owner(self) -> ControlServer:
        return self.server.owner

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("control_api: {}", format % args)

    def _resolve_request_id(self) -> str:
        raw = self.headers.get("X-Request-Id", "").strip()
        if raw and len(raw) <= 64 and all(32 <= ord(ch) < 127 for ch in raw):
            return raw
        return uuid.uuid4().hex[:12]

    def _send_json(
        self,
        status: int,
        body: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if request_id:
            self.send_header("X-Request-Id", request_id)
        self.end_headers()
        self.wfile.write(raw)

    def _send_error_json(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if details:
            err["details"] = details
        self._send_json(status, {"ok": False, "error": err}, request_id=request_id)

    def _authorize(self) -> bool:
        if self.headers.get("Origin") is not None:
            self._send_error_json(
                403,
                "forbidden_origin",
                "Origin ヘッダ付きリクエストは許可されていません",
            )
            return False
        auth = self.headers.get("Authorization")
        if not verify_bearer_token(auth, self._owner._token):
            self._send_error_json(
                401,
                "unauthorized",
                "認証トークンが無効または不足しています",
            )
            return False
        return True

    def _handle_frame(self, params: dict[str, list[str]]) -> None:
        fq = parse_frame_query(params)
        frame, frame_ts, _seq = read_frame_with_seq(self._owner._provider, copy=True)
        if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
            self._send_error_json(
                404,
                "no_frame",
                "最新フレームを取得できません（カメラ未接続または停止中）",
            )
            return

        src_h, src_w = int(frame.shape[0]), int(frame.shape[1])
        cur_gray = _to_gray_u8(frame)
        prev_gray = self._owner.swap_last_frame_gray(cur_gray)
        img_to_encode = frame
        crop_arg = fq.crop
        diff_meta: dict[str, Any] | None = None
        if fq.diff_crop:
            if fq.diff_reset or prev_gray is None or prev_gray.shape != cur_gray.shape:
                diff_meta = {
                    "diff_crop": False,
                    "diff_mode": "baseline",
                    "diff_bbox": None,
                    "diff_regions": [],
                    "diff_ratio": 0.0,
                    "diff_area_ratio": 1.0,
                }
            else:
                img_to_encode, diff_meta = _compute_diff_image(
                    prev_gray, frame, cur_gray, mode=fq.diff_mode
                )
                crop_arg = None

        raw, ctype, w, h, _enc_sw, _enc_sh = _encode_frame(
            img_to_encode,
            fmt=fq.fmt,
            max_width=fq.max_width,
            quality=fq.quality,
            crop=crop_arg,
        )
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Width", str(w))
        self.send_header("X-Frame-Height", str(h))
        self.send_header("X-Source-Width", str(src_w))
        self.send_header("X-Source-Height", str(src_h))
        self.send_header("X-Frame-Ts", f"{frame_ts:.6f}")
        if diff_meta is not None:
            self.send_header(
                "X-Diff-Crop", "true" if diff_meta["diff_crop"] else "false"
            )
            self.send_header("X-Diff-Mode", str(diff_meta["diff_mode"]))
            self.send_header("X-Diff-Ratio", f"{diff_meta['diff_ratio']:.6f}")
            self.send_header("X-Diff-Area-Ratio", f"{diff_meta['diff_area_ratio']:.6f}")
            if diff_meta.get("diff_bbox") is not None:
                self.send_header(
                    "X-Diff-Bbox",
                    ",".join(str(v) for v in diff_meta["diff_bbox"]),
                )
            self.send_header(
                "X-Diff-Regions",
                json.dumps(diff_meta.get("diff_regions", []), separators=(",", ":")),
            )
            if "diff_tiles" in diff_meta:
                scaled_tiles = _scale_diff_tiles(
                    diff_meta["diff_tiles"],
                    int(img_to_encode.shape[1]),
                    w,
                )
                self.send_header(
                    "X-Diff-Tiles",
                    json.dumps(scaled_tiles, separators=(",", ":")),
                )
        source_meta = _frame_source_meta(self._owner._provider, frame)
        self.send_header(
            "X-Camera-Opened",
            "unknown"
            if source_meta["camera_opened"] is None
            else ("true" if source_meta["camera_opened"] else "false"),
        )
        self.send_header("X-Frame-Blank", "true" if source_meta["blank"] else "false")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_error_json(400, "invalid_request", "Content-Length が不正です")
            return None
        if length < 0 or length > MAX_CONTROL_BODY_BYTES:
            self._send_error_json(
                413, "payload_too_large", "リクエスト本文が大きすぎます"
            )
            return None
        try:
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON オブジェクトを指定してください")
            return payload
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self._send_error_json(400, "invalid_json", f"JSON 本文が不正です: {exc}")
            return None

    def do_GET(self) -> None:
        if not self._authorize():
            return
        parsed = urllib.parse.urlsplit(self.path)
        route = parsed.path
        params = urllib.parse.parse_qs(parsed.query)
        owner = self._owner
        try:
            if route == "/v1/health":
                uptime = max(0.0, time.monotonic() - owner._started_monotonic)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "version": PROTOCOL_VERSION,
                            "profile": owner._profile_key,
                            "pid": os.getpid(),
                            "mode": owner._mode,
                            "uptime_s": round(uptime, 3),
                        },
                    },
                )
            elif route == "/v1/state":
                self._send_json(200, {"ok": True, "data": owner._provider.get_state()})
            elif route == "/v1/commands":
                tag = params.get("tag", [""])[0].strip() or None
                query = params.get("q", [""])[0].strip() or None
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": owner._provider.list_commands(tag=tag, query=query),
                    },
                )
            elif route == "/v1/logs":
                tab, since, limit = parse_logs_query(params)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": owner._provider.get_logs(
                            tab=tab, since=since, limit=limit
                        ),
                    },
                )
            elif route == "/v1/requests":
                req_id_q = params.get("id", [""])[0].strip() or None
                self._send_json(
                    200,
                    {"ok": True, "data": owner.get_request_status(req_id_q)},
                )
            elif route == "/v1/wait":
                job_id, cursor, kinds, timeout_s = parse_wait_query(params)
                wait_fn = getattr(owner._provider, "wait_events", None)
                if not callable(wait_fn):
                    wait_data: dict[str, Any] = {
                        "matched": False,
                        "timed_out": True,
                        "overflow": False,
                        "cursor": cursor,
                        "events": [],
                    }
                else:
                    wait_data = dict(
                        wait_fn(
                            job_id=job_id,
                            cursor=cursor,
                            kinds=kinds,
                            timeout_s=timeout_s,
                        )
                    )
                self._send_json(200, {"ok": True, "data": wait_data})
            elif route == "/v1/reports":
                run_id, sections, table_name, limit = parse_reports_query(params)
                rep_fn = getattr(owner._provider, "get_report", None)
                if not callable(rep_fn):
                    rep_data: dict[str, Any] = {"runs": []}
                else:
                    rep_data = dict(
                        rep_fn(
                            run_id=run_id,
                            sections=sections,
                            table_name=table_name,
                            limit=limit,
                        )
                    )
                self._send_json(200, {"ok": True, "data": rep_data})
            elif route == "/v1/describe":
                pack, regions = parse_describe_query(params)
                desc_fn = getattr(owner._provider, "describe", None)
                if callable(desc_fn):
                    desc_data = dict(desc_fn(pack=pack, regions=regions))
                else:
                    from pokecon.runtime.scene_evaluator import describe_frame

                    fr, fts, _fseq = read_frame_with_seq(owner._provider, copy=True)
                    if fr is None:
                        raise ControlOperationError(
                            "no_frame",
                            "最新フレームを取得できません（カメラ未接続または停止中）",
                            status=404,
                        )
                    desc_data = describe_frame(
                        fr,
                        frame_ts=fts,
                        app_dir=owner._base_dir,
                        pack=pack,
                        include_regions=regions,
                    )
                self._send_json(200, {"ok": True, "data": desc_data})
            elif route == "/v1/queue":
                q_fn = getattr(owner._provider, "queue_list", None)
                q_data = (
                    dict(q_fn())
                    if callable(q_fn)
                    else {"paused": False, "pause_reason": "", "count": 0, "items": []}
                )
                self._send_json(200, {"ok": True, "data": q_data})
            elif route == "/v1/frame":
                self._handle_frame(params)
            elif route.startswith("/v1/blockly/"):
                data = control_blockly.handle_blockly_get(
                    owner.blockly_stack, route, params
                )
                self._send_json(200, {"ok": True, "data": data})
            else:
                self._send_error_json(
                    404, "not_found", f"未対応のエンドポイントです: {route}"
                )
        except ControlOperationError as exc:
            self._send_error_json(exc.status, exc.code, str(exc), details=exc.details)
        except ValueError as exc:
            self._send_error_json(400, "invalid_request", str(exc))
        except (BrokenPipeError, ConnectionResetError):
            logger.debug(f"control_api GET {route}: クライアントが切断されました")
        except Exception as exc:
            logger.exception(f"control_api GET {route} で例外: {exc}")
            self._send_error_json(500, "internal_error", "内部エラーが発生しました")

    def do_POST(self) -> None:
        if not self._authorize():
            return
        route = urllib.parse.urlsplit(self.path).path
        write_routes = (
            "/v1/commands/run",
            "/v1/commands/control",
            "/v1/input/actions",
            "/v1/input/posture",
            "/v1/input/hold",
            "/v1/input/trajectory",
            "/v1/input/neutral",
            "/v1/logs/write",
            "/v1/templates",
            "/v1/regions",
            "/v1/queue",
            "/v1/promote",
            *control_blockly.BLOCKLY_WRITE_ROUTES,
        )
        if (
            route not in ("/v1/vision/eval", "/v1/blockly/preview")
            and route not in write_routes
        ):
            self._send_error_json(
                404, "not_found", f"未対応のエンドポイントです: {route}"
            )
            return
        req_id = self._resolve_request_id()
        payload = self._read_json_body()
        if payload is None:
            return
        owner = self._owner
        t0 = time.monotonic()
        is_write = route in write_routes
        if is_write:
            owner.record_request_start(req_id, route)
        try:
            if route == "/v1/vision/eval":
                status, resp_body = _eval_vision(owner._provider, payload)
                self._send_json(status, resp_body, request_id=req_id)
                return
            if route == "/v1/blockly/preview":
                data = control_blockly.handle_blockly_preview(
                    owner.blockly_stack, payload
                )
                self._send_json(200, {"ok": True, "data": data}, request_id=req_id)
                return
            wp = owner._write_provider
            if wp is None:
                owner.record_request_finish(
                    req_id,
                    status="error",
                    http_status=403,
                    error_code="mode_readonly",
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
                self._send_error_json(
                    403,
                    "mode_readonly",
                    "読み取り専用モード（--control-api）では実行できません（--control-api-write で起動してください）",
                    request_id=req_id,
                )
                return
            if route in control_blockly.BLOCKLY_WRITE_ROUTES:
                data = control_blockly.handle_blockly_write(
                    owner.blockly_stack,
                    route,
                    payload,
                    write_provider=wp,
                )
                owner.record_request_finish(
                    req_id,
                    status="ok",
                    http_status=200,
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
                self._send_json(200, {"ok": True, "data": data}, request_id=req_id)
                return
            direct_input_routes = (
                "/v1/input/actions",
                "/v1/input/posture",
                "/v1/input/hold",
                "/v1/input/trajectory",
            )
            if route in direct_input_routes and not owner._allow_direct_input:
                owner.record_request_finish(
                    req_id,
                    status="error",
                    http_status=403,
                    error_code="mode_direct_input_disabled",
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
                self._send_error_json(
                    403,
                    "mode_direct_input_disabled",
                    "直接入力は無効です。通常は run_command を使ってください。直接入力が本当に必要な場合のみ --control-api-direct-input を付与して起動してください。",
                    request_id=req_id,
                )
                return
            if (
                route == "/v1/input/neutral"
                and bool(payload.get("all", False))
                and not owner._allow_direct_input
            ):
                owner.record_request_finish(
                    req_id,
                    status="error",
                    http_status=403,
                    error_code="mode_direct_input_disabled",
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
                self._send_error_json(
                    403,
                    "mode_direct_input_disabled",
                    "all=true による全所有者強制解放は --control-api-direct-input 時のみ許可されます。",
                    request_id=req_id,
                )
                return
            diff_baseline = None
            if _payload_wants_diff_crop(payload):
                diff_baseline, _, _ = read_frame_with_seq(owner._provider, copy=True)
            data, rf = _dispatch_write_route(route, wp, payload, owner._provider)
            if rf is not None:
                data["frame"] = _capture_frame_inline(
                    owner._provider, rf, diff_baseline
                )
            data["request_id"] = req_id
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            req_status = str(data.get("status") or "ok")
            owner.record_request_finish(
                req_id,
                status=req_status,
                http_status=200,
                elapsed_ms=elapsed_ms,
            )
            if route != "/v1/logs/write":
                CONTROL_LOG_RING.append(
                    "input",
                    f"[{AI_CONTROL_SOURCE}] req={req_id} {route} status={req_status} ({elapsed_ms:.1f}ms)",
                    level="input",
                )
            logger.info(
                f"control_api POST {route} req={req_id} status={req_status} elapsed={elapsed_ms:.1f}ms"
            )
            self._send_json(200, {"ok": True, "data": data}, request_id=req_id)
        except ControlOperationError as exc:
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            if is_write:
                owner.record_request_finish(
                    req_id,
                    status="error",
                    http_status=exc.status,
                    error_code=exc.code,
                    elapsed_ms=elapsed_ms,
                )
            logger.warning(
                f"control_api POST {route} req={req_id} error={exc.code} status={exc.status} elapsed={elapsed_ms:.1f}ms"
            )
            self._send_error_json(
                exc.status,
                exc.code,
                str(exc),
                details=exc.details,
                request_id=req_id,
            )
        except ValueError as exc:
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            if is_write:
                owner.record_request_finish(
                    req_id,
                    status="error",
                    http_status=400,
                    error_code="invalid_request",
                    elapsed_ms=elapsed_ms,
                )
            self._send_error_json(400, "invalid_request", str(exc), request_id=req_id)
        except (BrokenPipeError, ConnectionResetError):
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            if is_write:
                owner.record_request_finish(
                    req_id,
                    status="disconnected",
                    http_status=0,
                    error_code="connection_error",
                    elapsed_ms=elapsed_ms,
                )
            logger.debug(
                f"control_api POST {route} req={req_id}: クライアントが切断されました"
            )
        except Exception as exc:
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            if is_write:
                owner.record_request_finish(
                    req_id,
                    status="error",
                    http_status=500,
                    error_code="internal_error",
                    elapsed_ms=elapsed_ms,
                )
            logger.exception(f"control_api POST {route} req={req_id} で例外: {exc}")
            self._send_error_json(
                500, "internal_error", "内部エラーが発生しました", request_id=req_id
            )


def _dispatch_write_route(
    route: str,
    wp: ControlWriteProvider,
    payload: dict[str, Any],
    reader: ControlReadProvider | None = None,
) -> tuple[dict[str, Any], FrameReturnSpec | None]:
    """書き込み・リアルタイム入力ルートを検証して provider へ委譲する。"""
    if route == "/v1/commands/run":
        return wp.run_command(parse_run_payload(payload)), None
    if route == "/v1/commands/control":
        return wp.control_command(parse_control_payload(payload)), None
    if route == "/v1/input/actions":
        req_a = parse_input_actions_payload(payload)
        if any(step.expect_change for step in req_a.steps) and not bool(
            getattr(wp, "supports_step_verify", False)
        ):
            return _dispatch_actions_verified(wp, reader, req_a), req_a.return_frame
        return wp.input_actions(req_a), req_a.return_frame
    if route == "/v1/input/posture":
        req_p = parse_input_posture_payload(payload)
        return wp.set_input_posture(req_p), req_p.return_frame
    if route == "/v1/input/hold":
        req_h = parse_input_hold_payload(payload)
        return wp.input_hold(req_h), req_h.return_frame
    if route == "/v1/input/trajectory":
        req_t = parse_input_trajectory_payload(payload)
        return wp.input_trajectory(req_t), req_t.return_frame
    if route == "/v1/promote":
        prom_args = parse_promote_payload(payload)
        prom_fn = getattr(wp, "promote", None)
        if callable(prom_fn):
            return dict(prom_fn(prom_args)), None
        if reader is None:
            raise ControlOperationError(
                "not_supported", "パック昇格に対応していません", status=501
            )
        from pokecon.runtime.pack_promote import promote_pack

        return dict(promote_pack(reader.get_app_dir(), **prom_args)), None
    if route == "/v1/queue":
        q_op = getattr(wp, "queue_op", None)
        if not callable(q_op):
            raise ControlOperationError(
                "not_supported",
                "このインスタンスはジョブキュー操作に対応していません",
                status=501,
            )
        return dict(q_op(parse_queue_payload(payload))), None
    if route == "/v1/logs/write":
        write_fn = getattr(wp, "write_log", None)
        if not callable(write_fn):
            raise ControlOperationError(
                "not_supported",
                "このインスタンスはログ書き込みに対応していません",
                status=501,
            )
        message = str(payload.get("message", ""))
        level = str(payload.get("level", "info")).strip().lower() or "info"
        return dict(write_fn(message, level=level, source=AI_CONTROL_SOURCE)), None
    if route == "/v1/templates":
        t_pack, t_name, t_crop = parse_template_add_payload(payload)
        add_tpl = getattr(wp, "add_template", None)
        if callable(add_tpl):
            return dict(add_tpl(pack=t_pack, name=t_name, crop=t_crop)), None
        if reader is None:
            raise ControlOperationError(
                "not_supported", "テンプレート保存に対応していません", status=501
            )
        from pokecon.runtime.scene_evaluator import save_template

        fr, _fts, _fseq = read_frame_with_seq(reader, copy=True)
        if fr is None:
            raise ControlOperationError(
                "no_frame",
                "最新フレームを取得できません（カメラ未接続または停止中）",
                status=404,
            )
        return (
            save_template(
                reader.get_app_dir(), pack=t_pack, name=t_name, frame=fr, crop=t_crop
            ),
            None,
        )
    if route == "/v1/regions":
        r_args = parse_region_add_payload(payload)
        add_reg = getattr(wp, "add_region", None)
        if callable(add_reg):
            return dict(add_reg(**r_args)), None
        if reader is None:
            raise ControlOperationError(
                "not_supported", "領域保存に対応していません", status=501
            )
        from pokecon.domain.scene_spec import parse_ocr_opts_dict
        from pokecon.runtime.scene_evaluator import save_region

        raw_opts = r_args.get("ocr_opts")
        parsed_opts = parse_ocr_opts_dict(raw_opts) if raw_opts is not None else None
        return (
            save_region(
                reader.get_app_dir(),
                pack=r_args["pack"],
                name=r_args["name"],
                rect=r_args["rect"],
                ocr=r_args["ocr"],
                ocr_opts=parsed_opts,
                note=r_args["note"],
            ),
            None,
        )
    req_n = parse_input_neutral_payload(payload)
    return wp.input_neutral(req_n), req_n.return_frame


_EXPECT_PIXEL_DELTA = 16
_EXPECT_CHANGED_FRACTION = 0.002
_DIFF_PIXEL_DELTA = 16
_DIFF_MIN_RATIO = 0.0005
_DIFF_MAX_AREA_RATIO = 0.85
_DIFF_AUTO_TILE_TRIGGER_RATIO = 0.40
_DIFF_MAX_AE_SHIFT = 35.0
_DIFF_MAX_ADAPTIVE_THRESHOLD = 64.0
_DIFF_PAD = 24
_DIFF_TILE_GAP = 4
_DIFF_MAX_REGIONS = 4
_DIFF_MIN_COMPONENT_PIXELS = 4
_SIGNATURE_STRIDE = 4


def _payload_wants_diff_crop(payload: dict[str, Any]) -> bool:
    """検証前の素読み判定（本検証は parse_frame_return が行う）。"""
    rf = payload.get("return_frame")
    return isinstance(rf, dict) and rf.get("diff_crop") is True


def frame_gray_small(frame: Any) -> np.ndarray | None:
    """検証用に間引いたグレースケール小画像を作る（常に新規配列・不正フレームは None）。"""
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    arr = frame[::_SIGNATURE_STRIDE, ::_SIGNATURE_STRIDE]
    if arr.ndim == 3:
        arr = arr.mean(axis=2)
    elif arr.ndim != 2:
        return None
    return arr.astype(np.float32)


def read_frame_with_seq(
    provider: ControlReadProvider | None, *, copy: bool = False
) -> tuple[Any | None, float, int | None]:
    """provider からフレーム・時刻・任意世代番号を取得する（copy=True で共有メモリ上書きを防ぐ）。"""
    if provider is None:
        return None, 0.0, None
    fn = getattr(provider, "get_latest_frame_with_seq", None)
    if callable(fn):
        try:
            frame, ts, seq = fn(copy=copy)
        except TypeError:
            try:
                frame, ts, seq = fn()
                if copy and isinstance(frame, np.ndarray):
                    frame = frame.copy()
            except Exception:
                return None, 0.0, None
        except Exception:
            return None, 0.0, None
        return frame, float(ts), int(seq) if seq is not None else None
    try:
        frame, ts = provider.get_latest_frame()
    except Exception:
        return None, 0.0, None
    if copy and isinstance(frame, np.ndarray):
        frame = frame.copy()
    return frame, float(ts), None


def wait_for_new_frame(
    provider: ControlReadProvider | None,
    after_seq: int | None,
    timeout_s: float,
) -> tuple[Any | None, float, int | None]:
    """after_seq より新しいフレーム世代の公開を最大 timeout_s 秒待って返す。"""
    if provider is None:
        return None, 0.0, None
    timeout = max(0.0, float(timeout_s))
    if after_seq is None:
        if timeout > 0.0:
            time.sleep(timeout)
        return read_frame_with_seq(provider, copy=True)
    wait_fn = getattr(provider, "wait_for_frame", None)
    if callable(wait_fn) and timeout > 0.0:
        try:
            res = wait_fn(after_seq, timeout)
            if isinstance(res, tuple) and len(res) == 3:
                frame, ts, seq = res
                return frame, float(ts), int(seq) if seq is not None else None
        except Exception:
            pass
        return read_frame_with_seq(provider, copy=True)
    if timeout > 0.0:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame, ts, seq = read_frame_with_seq(provider, copy=False)
            if seq is not None and seq != after_seq:
                if isinstance(frame, np.ndarray):
                    frame = frame.copy()
                return frame, ts, seq
            remain = deadline - time.monotonic()
            if remain <= 0.0:
                break
            time.sleep(min(0.008, remain))
    return read_frame_with_seq(provider, copy=True)


def wait_for_signature_change(
    provider: ControlReadProvider | None,
    before_sig: np.ndarray,
    last_seq: int | None,
    timeout_s: float,
    *,
    check_immediate: bool = False,
    abort_event: threading.Event | None = None,
) -> tuple[bool, int | None, bool]:
    """timeout_s 秒以内に before_sig から変化したフレームが届くか待つ。

    戻り値: (changed, latest_seq, saw_new_frame)
    フレーム世代番号（frame_seq）対応の provider では新フレームごとに署名比較し、
    旧フレームのまま無変化と誤判定して早期終了しない。
    abort_event がセットされた場合は即座に中断して戻る。
    """
    if provider is None:
        return False, last_seq, False
    if abort_event is not None and abort_event.is_set():
        return False, last_seq, False
    cur_seq = last_seq
    saw_new_frame = False
    if check_immediate:
        frame, _ts, seq = read_frame_with_seq(provider, copy=True)
        if seq is not None and last_seq is not None and seq != last_seq:
            saw_new_frame = True
            cur_seq = seq
        sig = frame_gray_small(frame)
        if sig is not None and signature_changed(before_sig, sig):
            return True, cur_seq, saw_new_frame

    timeout = max(0.0, float(timeout_s))
    if timeout <= 0.0:
        return False, cur_seq, saw_new_frame

    if cur_seq is None:
        if abort_event is not None:
            if abort_event.wait(timeout):
                return False, cur_seq, False
        else:
            time.sleep(timeout)
        frame, _ts, seq = read_frame_with_seq(provider, copy=True)
        sig = frame_gray_small(frame)
        changed = sig is not None and signature_changed(before_sig, sig)
        return changed, seq, False

    deadline = time.monotonic() + timeout
    while True:
        if abort_event is not None and abort_event.is_set():
            return False, cur_seq, saw_new_frame
        remain = deadline - time.monotonic()
        if remain <= 0.0:
            break
        wait_slice = min(remain, 0.025) if abort_event is not None else remain
        t_iter = time.monotonic()
        prev_seq = cur_seq
        frame, _ts, new_seq = wait_for_new_frame(provider, prev_seq, wait_slice)
        if new_seq is not None and new_seq != prev_seq:
            saw_new_frame = True
            cur_seq = new_seq
        sig = frame_gray_small(frame)
        if sig is not None and signature_changed(before_sig, sig):
            return True, cur_seq, saw_new_frame
        if abort_event is not None and abort_event.is_set():
            return False, cur_seq, saw_new_frame
        if new_seq is None or new_seq == prev_seq:
            elapsed = time.monotonic() - t_iter
            left = deadline - time.monotonic()
            if elapsed < 0.002 and left > 0.0:
                pause = min(0.005, left)
                if abort_event is not None:
                    if abort_event.wait(pause):
                        return False, cur_seq, saw_new_frame
                else:
                    time.sleep(pause)
            elif left <= 0.0:
                break
    return False, cur_seq, saw_new_frame


def signature_changed(before: np.ndarray, after: np.ndarray) -> bool:
    """画素差が閾値を超えた画素の割合で画面変化を判定する。"""
    if before.shape != after.shape:
        return True
    diff = np.abs(before - after)
    return float((diff > _EXPECT_PIXEL_DELTA).mean()) >= _EXPECT_CHANGED_FRACTION


def _dispatch_actions_verified(
    wp: ControlWriteProvider,
    reader: ControlReadProvider | None,
    req: InputActionsRequest,
) -> dict[str, Any]:
    """supports_step_verify 非対応の write provider 向け後方互換フォールバック検証ループ。"""
    t0 = time.monotonic()
    step_results: list[dict[str, Any]] = []
    posture: dict[str, Any] = {}
    for idx, step in enumerate(req.steps):
        single = InputActionsRequest(
            steps=(step,),
            allow_system_buttons=req.allow_system_buttons,
            return_frame=None,
        )
        if not step.expect_change or reader is None:
            data = wp.input_actions(single)
            posture = data.get("posture", posture)
            step_results.append(
                {
                    "index": idx,
                    "expect_change": bool(step.expect_change),
                    "attempts": 1,
                    "changed": None,
                }
            )
            continue
        base_frame, _ts, cur_seq = read_frame_with_seq(reader, copy=True)
        before = frame_gray_small(base_frame)
        attempts = 0
        changed: bool | None = None
        while True:
            attempts += 1
            data = wp.input_actions(single)
            posture = data.get("posture", posture)
            if before is None:
                changed = None
                break
            hit, cur_seq, saw_new = wait_for_signature_change(
                reader,
                before,
                cur_seq,
                step.verify_settle_ms / 1000.0,
            )
            changed = hit
            if changed:
                break
            if attempts <= step.expect_retries or (cur_seq is not None and not saw_new):
                hit_re, cur_seq, _saw_re = wait_for_signature_change(
                    reader,
                    before,
                    cur_seq,
                    EXPECT_RECHECK_SETTLE_MS / 1000.0,
                    check_immediate=True,
                )
                if hit_re:
                    changed = True
                    break
            if attempts > step.expect_retries:
                break
            time.sleep(EXPECT_RETRY_BACKOFF_MS * attempts / 1000.0)
            fresh_frame, _ts, fresh_seq = read_frame_with_seq(reader, copy=True)
            fresh_sig = frame_gray_small(fresh_frame)
            if fresh_sig is not None and signature_changed(before, fresh_sig):
                changed = True
                break
            if fresh_seq is not None:
                cur_seq = fresh_seq
        step_results.append(
            {
                "index": idx,
                "expect_change": True,
                "attempts": attempts,
                "changed": changed,
            }
        )
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    return {
        "status": "ok",
        "source": "ai_control",
        "steps_executed": len(req.steps),
        "elapsed_ms": elapsed_ms,
        "posture": posture,
        "steps": step_results,
    }


def _to_gray_u8(frame: np.ndarray) -> np.ndarray:
    """BGR / グレースケール配列を 2 次元 uint8 グレースケールへ変換する。"""
    if frame.ndim == 3 and frame.shape[2] >= 3:
        return np.asarray(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), dtype=np.uint8)
    if frame.ndim == 3:
        return np.asarray(frame.mean(axis=2), dtype=np.uint8)
    return np.asarray(frame, dtype=np.uint8)


def _merge_overlapping_regions(
    regions: list[tuple[int, int, int, int, int]],
) -> list[tuple[int, int, int, int, int]]:
    """重なり合うパディング済み矩形 (x1, y1, x2, y2, active_px) を統合する。"""
    items = list(regions)
    merged = True
    while merged:
        merged = False
        out: list[tuple[int, int, int, int, int]] = []
        for cur in items:
            cx1, cy1, cx2, cy2, cpx = cur
            placed = False
            for idx, existing in enumerate(out):
                ex1, ey1, ex2, ey2, epx = existing
                if cx1 <= ex2 and cx2 >= ex1 and cy1 <= ey2 and cy2 >= ey1:
                    out[idx] = (
                        min(cx1, ex1),
                        min(cy1, ey1),
                        max(cx2, ex2),
                        max(cy2, ey2),
                        cpx + epx,
                    )
                    placed = True
                    merged = True
                    break
            if not placed:
                out.append(cur)
        items = out
    items.sort(key=lambda r: r[4], reverse=True)
    return items


def _pack_diff_tiles(
    frame: np.ndarray,
    regions: list[tuple[int, int, int, int, int]],
    gap: int = _DIFF_TILE_GAP,
) -> tuple[np.ndarray, list[dict[str, list[int]]]]:
    """複数領域を面積最小になる配置（横並び / 縦並び / 2 列グリッド）で 1 枚に合成する。"""
    boxes = [(r[0], r[1], r[2], r[3]) for r in regions]
    sizes = [(x2 - x1, y2 - y1) for x1, y1, x2, y2 in boxes]

    candidates: list[tuple[int, int, list[tuple[int, int]]]] = []
    # 横一列
    hw = sum(bw for bw, _bh in sizes) + gap * (len(sizes) - 1)
    hh = max(bh for _bw, bh in sizes)
    hpos: list[tuple[int, int]] = []
    cur_x = 0
    for bw, _bh in sizes:
        hpos.append((cur_x, 0))
        cur_x += bw + gap
    candidates.append((hw, hh, hpos))

    # 縦一列
    vw = max(bw for bw, _bh in sizes)
    vh = sum(bh for _bw, bh in sizes) + gap * (len(sizes) - 1)
    vpos: list[tuple[int, int]] = []
    cur_y = 0
    for _bw, bh in sizes:
        vpos.append((0, cur_y))
        cur_y += bh + gap
    candidates.append((vw, vh, vpos))

    # 3 領域以上なら 2 列グリッドも候補にする
    if len(sizes) >= 3:
        rows = [sizes[i : i + 2] for i in range(0, len(sizes), 2)]
        col_w0 = max(row[0][0] for row in rows)
        col_w1 = max(row[1][0] for row in rows if len(row) > 1)
        gw = col_w0 + gap + col_w1
        gh = sum(max(bh for _bw, bh in row) for row in rows) + gap * (len(rows) - 1)
        gpos: list[tuple[int, int]] = []
        ry = 0
        for row in rows:
            gpos.append((0, ry))
            if len(row) > 1:
                gpos.append((col_w0 + gap, ry))
            ry += max(bh for _bw, bh in row) + gap
        candidates.append((gw, gh, gpos))

    canvas_w, canvas_h, positions = min(candidates, key=lambda c: c[0] * c[1])
    if frame.ndim == 3:
        canvas = np.zeros((canvas_h, canvas_w, frame.shape[2]), dtype=frame.dtype)
    else:
        canvas = np.zeros((canvas_h, canvas_w), dtype=frame.dtype)

    tiles: list[dict[str, list[int]]] = []
    for (x1, y1, x2, y2), (dx, dy) in zip(boxes, positions, strict=True):
        bh = y2 - y1
        bw = x2 - x1
        canvas[dy : dy + bh, dx : dx + bw] = frame[y1:y2, x1:x2]
        tiles.append({"src": [x1, y1, x2, y2], "dst": [dx, dy, dx + bw, dy + bh]})
    return canvas, tiles


def _scale_diff_tiles(
    tiles: list[dict[str, list[int]]], canvas_w: int, out_w: int
) -> list[dict[str, list[int]]]:
    if canvas_w <= 0 or out_w == canvas_w:
        return tiles
    scale = out_w / float(canvas_w)
    scaled: list[dict[str, list[int]]] = []
    for entry in tiles:
        dx1, dy1, dx2, dy2 = entry["dst"]
        scaled.append(
            {
                "src": list(entry["src"]),
                "dst": [
                    int(round(dx1 * scale)),
                    int(round(dy1 * scale)),
                    int(round(dx2 * scale)),
                    int(round(dy2 * scale)),
                ],
            }
        )
    return scaled


def _compute_diff_image(
    before: Any,
    after_frame: np.ndarray,
    after_gray: np.ndarray | None = None,
    *,
    mode: str = "auto",
) -> tuple[np.ndarray, dict[str, Any]]:
    """2 フレームの差分から AE 補正・連結成分クラスタリング・タイル合成を適用した画像とメタを返す。"""
    h, w = int(after_frame.shape[0]), int(after_frame.shape[1])
    total_px = float(max(1, h * w))
    fallback_meta: dict[str, Any] = {
        "diff_crop": False,
        "diff_mode": "none",
        "diff_bbox": None,
        "diff_regions": [],
        "diff_ratio": 0.0,
        "diff_area_ratio": 1.0,
        "diff_ae_shift": 0.0,
        "diff_threshold": float(_DIFF_PIXEL_DELTA),
    }
    if before is None or not isinstance(before, np.ndarray) or before.size == 0:
        return after_frame, fallback_meta
    before_gray = before if before.ndim == 2 else _to_gray_u8(before)
    cur_gray = after_gray if after_gray is not None else _to_gray_u8(after_frame)
    if before_gray.shape != cur_gray.shape:
        return after_frame, fallback_meta

    # AE 等の画面全体の明るさ変動（±35 以内）は符号付き中央値シフトで相殺する
    signed = cur_gray.astype(np.float32) - before_gray.astype(np.float32)
    raw_shift = float(np.median(signed))
    ae_shift = raw_shift if abs(raw_shift) <= _DIFF_MAX_AE_SHIFT else 0.0
    diff_mag = np.abs(signed - ae_shift)
    mad = float(np.median(diff_mag))
    threshold = float(
        max(_DIFF_PIXEL_DELTA, min(_DIFF_MAX_ADAPTIVE_THRESHOLD, mad * 3.0 + 8.0))
    )

    mask = (diff_mag > threshold).astype(np.uint8)
    ratio = float(mask.mean())
    fallback_meta["diff_ratio"] = ratio
    fallback_meta["diff_ae_shift"] = round(ae_shift, 2)
    fallback_meta["diff_threshold"] = round(threshold, 2)
    if ratio < _DIFF_MIN_RATIO:
        return after_frame, fallback_meta

    min_comp_area = max(_DIFF_MIN_COMPONENT_PIXELS, min(24, int(total_px * 0.00003)))
    num_labels, _labels, stats, _centroids = cv2.connectedComponentsWithStats(
        mask, connectivity=8
    )
    raw_regions: list[tuple[int, int, int, int, int]] = []
    for lbl in range(1, int(num_labels)):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        if area < min_comp_area:
            continue
        rx = int(stats[lbl, cv2.CC_STAT_LEFT])
        ry = int(stats[lbl, cv2.CC_STAT_TOP])
        rw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        rh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        raw_regions.append(
            (
                max(0, rx - _DIFF_PAD),
                max(0, ry - _DIFF_PAD),
                min(w, rx + rw + _DIFF_PAD),
                min(h, ry + rh + _DIFF_PAD),
                area,
            )
        )
    if not raw_regions:
        return after_frame, fallback_meta

    regions = _merge_overlapping_regions(raw_regions)
    ux1 = min(r[0] for r in regions)
    uy1 = min(r[1] for r in regions)
    ux2 = max(r[2] for r in regions)
    uy2 = max(r[3] for r in regions)
    union_area_ratio = ((ux2 - ux1) * (uy2 - uy1)) / total_px

    def _single_crop(
        box: tuple[int, int, int, int], chosen_mode: str
    ) -> tuple[np.ndarray, dict[str, Any]]:
        bx1, by1, bx2, by2 = box
        area_ratio = ((bx2 - bx1) * (by2 - by1)) / total_px
        meta = dict(fallback_meta)
        meta.update(
            {
                "diff_crop": True,
                "diff_mode": chosen_mode,
                "diff_bbox": [bx1, by1, bx2, by2],
                "diff_regions": [[bx1, by1, bx2, by2]],
                "diff_area_ratio": round(area_ratio, 6),
            }
        )
        return after_frame[by1:by2, bx1:bx2], meta

    if mode == "bbox":
        if union_area_ratio > _DIFF_MAX_AREA_RATIO:
            return after_frame, fallback_meta
        return _single_crop((ux1, uy1, ux2, uy2), "bbox")

    if mode == "primary":
        top = regions[0]
        top_ratio = ((top[2] - top[0]) * (top[3] - top[1])) / total_px
        if top_ratio > _DIFF_MAX_AREA_RATIO:
            return after_frame, fallback_meta
        return _single_crop((top[0], top[1], top[2], top[3]), "primary")

    want_tile = mode == "tile" or (
        mode == "auto"
        and len(regions) >= 2
        and union_area_ratio > _DIFF_AUTO_TILE_TRIGGER_RATIO
    )
    if want_tile:
        selected = regions[:_DIFF_MAX_REGIONS]
        if len(selected) == 1:
            only = selected[0]
            only_ratio = ((only[2] - only[0]) * (only[3] - only[1])) / total_px
            if only_ratio <= _DIFF_MAX_AREA_RATIO:
                return _single_crop((only[0], only[1], only[2], only[3]), "bbox")
            return after_frame, fallback_meta
        canvas, tiles = _pack_diff_tiles(after_frame, selected)
        canvas_ratio = (int(canvas.shape[0]) * int(canvas.shape[1])) / total_px
        if canvas_ratio <= _DIFF_MAX_AREA_RATIO and (
            mode == "tile" or canvas_ratio < union_area_ratio
        ):
            meta = dict(fallback_meta)
            meta.update(
                {
                    "diff_crop": True,
                    "diff_mode": "tile",
                    "diff_bbox": [ux1, uy1, ux2, uy2],
                    "diff_regions": [[r[0], r[1], r[2], r[3]] for r in selected],
                    "diff_tiles": tiles,
                    "diff_area_ratio": round(canvas_ratio, 6),
                }
            )
            return canvas, meta

    if union_area_ratio <= _DIFF_MAX_AREA_RATIO:
        return _single_crop((ux1, uy1, ux2, uy2), "bbox")
    return after_frame, fallback_meta


def _diff_bbox(
    before: Any, after: Any
) -> tuple[tuple[int, int, int, int] | None, float]:
    """互換ヘルパ: 2 フレームの単一差分矩形（pad 付き）と変化率を返す。"""
    if (
        before is None
        or not isinstance(before, np.ndarray)
        or not isinstance(after, np.ndarray)
        or before.shape != after.shape
        or before.size == 0
    ):
        return None, 0.0
    _img, meta = _compute_diff_image(before, after, mode="bbox")
    bbox_list = meta.get("diff_bbox")
    bbox = (
        (bbox_list[0], bbox_list[1], bbox_list[2], bbox_list[3])
        if isinstance(bbox_list, list) and len(bbox_list) == 4
        else None
    )
    return bbox, float(meta.get("diff_ratio", 0.0))


def _frame_source_meta(provider: ControlReadProvider, frame: Any) -> dict[str, Any]:
    """フレームの出所識別メタ（カメラ接続有無と全面黒フレームか）を返す。

    プロセス版カメラは初フレーム前に共有メモリの黒画像を返すため、
    画素だけでは実画面と区別できない。接続状態と併せて返すことで
    エージェント側が「未取得の黒」と「信号なしの黒」を判別できる。
    """
    opened: bool | None = None
    try:
        state = provider.get_state()
        cam = state.get("camera") if isinstance(state, dict) else None
        if isinstance(cam, dict) and isinstance(cam.get("opened"), bool):
            opened = cam["opened"]
    except Exception:
        opened = None
    blank = bool(isinstance(frame, np.ndarray) and frame.size > 0 and not np.any(frame))
    return {"camera_opened": opened, "blank": blank}


def _capture_frame_inline(
    provider: ControlReadProvider,
    spec: FrameReturnSpec,
    baseline_frame: Any = None,
) -> dict[str, Any] | None:
    """settle_ms 待機後に最新フレームを取得し、base64 画像辞書へ変換する（未取得時は None）。

    diff_crop 指定時は baseline_frame との差分領域（連結成分・タイル合成・AE 補正対応）だけを返す。
    """
    if spec.settle_ms > 0:
        time.sleep(spec.settle_ms / 1000.0)
    frame, frame_ts, _seq = read_frame_with_seq(provider, copy=True)
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    src_h, src_w = int(frame.shape[0]), int(frame.shape[1])
    img_to_encode = frame
    crop_arg = spec.crop
    diff_meta: dict[str, Any] | None = None
    if spec.diff_crop:
        img_to_encode, diff_meta = _compute_diff_image(
            baseline_frame, frame, mode=spec.diff_mode
        )
        crop_arg = None
    raw, ctype, w, h, _enc_sw, _enc_sh = _encode_frame(
        img_to_encode,
        fmt=spec.fmt,
        max_width=spec.max_width,
        quality=spec.quality,
        crop=crop_arg,
    )
    result: dict[str, Any] = {
        "format": spec.fmt,
        "mime_type": ctype,
        "width": w,
        "height": h,
        "source_width": src_w,
        "source_height": src_h,
        "frame_ts": frame_ts,
        "data_base64": base64.b64encode(raw).decode("ascii"),
    }
    if diff_meta is not None:
        result.update(diff_meta)
        if "diff_tiles" in diff_meta:
            result["diff_tiles"] = _scale_diff_tiles(
                diff_meta["diff_tiles"],
                int(img_to_encode.shape[1]),
                w,
            )
    result.update(_frame_source_meta(provider, frame))
    return result


def _encode_frame(
    frame: np.ndarray,
    *,
    fmt: str,
    max_width: int | None,
    quality: int,
    crop: tuple[int, int, int, int] | None,
) -> tuple[bytes, str, int, int, int, int]:
    """BGR ndarray を crop / resize / encode し、(bytes, content_type, w, h, src_w, src_h) を返す。"""
    src_h, src_w = int(frame.shape[0]), int(frame.shape[1])
    img = frame
    if crop is not None:
        x1, y1, x2, y2 = crop
        if x2 > src_w or y2 > src_h:
            raise ValueError(
                f"crop ({x1},{y1},{x2},{y2}) がフレーム解像度 ({src_w}x{src_h}) の範囲外です"
            )
        img = img[y1:y2, x1:x2]

    cur_h, cur_w = int(img.shape[0]), int(img.shape[1])
    if max_width is not None and cur_w > max_width:
        scale = max_width / float(cur_w)
        new_h = max(1, int(round(cur_h * scale)))
        img = cv2.resize(img, (max_width, new_h), interpolation=cv2.INTER_AREA)
        cur_h, cur_w = int(img.shape[0]), int(img.shape[1])

    if fmt == "png":
        ok, buf = cv2.imencode(".png", img)
        ctype = "image/png"
    else:
        ok, buf = cv2.imencode(
            ".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
        )
        ctype = "image/jpeg"
    if not ok:
        raise ValueError("フレームのエンコードに失敗しました")
    return bytes(buf), ctype, cur_w, cur_h, src_w, src_h


def _eval_vision(
    provider: ControlReadProvider,
    payload: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """POST /v1/vision/eval を既存認識器へ委譲して結果辞書を返す。"""
    frame, frame_ts = provider.get_latest_frame()
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return 404, {
            "ok": False,
            "error": {
                "code": "no_frame",
                "message": "最新フレームを取得できません（カメラ未接続または停止中）",
            },
        }

    kind = str(payload.get("kind", "")).strip().lower()
    if kind == "template":
        from pokecon.runtime.scene_evaluator import (
            match_template_result_in_roots,
            resolve_pack_roots,
        )

        template = str(payload.get("template", "")).strip()
        try:
            threshold = vision_helpers.parse_threshold(payload.get("threshold", 0.7))
        except ValueError as exc:
            return 400, {
                "ok": False,
                "error": {"code": "invalid_request", "message": str(exc)},
            }
        use_gray = bool(payload.get("use_gray", True))
        crop = payload.get("crop", None)
        pack_arg = str(payload.get("pack", "") or "").strip() or None
        crop_tuple = (
            (int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3]))
            if isinstance(crop, list) and len(crop) == 4
            else None
        )
        roots = resolve_pack_roots(provider.get_app_dir(), pack=pack_arg)
        res = match_template_result_in_roots(
            template,
            frame,
            app_dir=provider.get_app_dir(),
            pack_roots=roots,
            threshold=threshold,
            use_gray=use_gray,
            crop=crop_tuple,
        )
        if res.status != "ok":
            return 400, {
                "ok": False,
                "error": {"code": "vision_error", "message": res.message},
            }
        return 200, {
            "ok": True,
            "data": {
                "kind": "template",
                "template": template,
                "matched": bool(res.matched),
                "score": float(res.score),
                "count": int(res.count),
                "rect": res.rect,
                "message": res.message,
                "frame_ts": frame_ts,
            },
        }

    if kind == "template_multi":
        from pokecon.runtime.scene_evaluator import (
            match_template_result_in_roots,
            resolve_pack_roots,
        )

        raw_templates = payload.get("templates")
        if not isinstance(raw_templates, list) or not raw_templates:
            return 400, {
                "ok": False,
                "error": {
                    "code": "invalid_request",
                    "message": "templates に 1 件以上の相対パス配列を指定してください",
                },
            }
        if len(raw_templates) > 20:
            return 400, {
                "ok": False,
                "error": {
                    "code": "invalid_request",
                    "message": "templates は最大 20 件までです",
                },
            }
        try:
            threshold = vision_helpers.parse_threshold(payload.get("threshold", 0.7))
        except ValueError as exc:
            return 400, {
                "ok": False,
                "error": {"code": "invalid_request", "message": str(exc)},
            }
        use_gray = bool(payload.get("use_gray", True))
        crop = payload.get("crop", None)
        pack_arg = str(payload.get("pack", "") or "").strip() or None
        crop_tuple = (
            (int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3]))
            if isinstance(crop, list) and len(crop) == 4
            else None
        )
        roots = resolve_pack_roots(provider.get_app_dir(), pack=pack_arg)
        results: list[dict[str, Any]] = []
        matched_templates: list[str] = []
        best: dict[str, Any] | None = None
        for item in raw_templates:
            tmpl = str(item).strip()
            if not tmpl:
                continue
            res = match_template_result_in_roots(
                tmpl,
                frame,
                app_dir=provider.get_app_dir(),
                pack_roots=roots,
                threshold=threshold,
                use_gray=use_gray,
                crop=crop_tuple,
            )
            ok_st = res.status == "ok"
            entry = {
                "template": tmpl,
                "status": res.status,
                "matched": bool(res.matched) if ok_st else False,
                "score": float(res.score) if ok_st else 0.0,
                "count": int(res.count) if ok_st else 0,
                "rect": res.rect if ok_st else None,
                "message": res.message,
            }
            results.append(entry)
            if entry["matched"]:
                matched_templates.append(tmpl)
            if ok_st and (best is None or entry["score"] > float(best["score"])):
                best = entry
        return 200, {
            "ok": True,
            "data": {
                "kind": "template_multi",
                "any_matched": bool(matched_templates),
                "matched_templates": matched_templates,
                "best": best,
                "results": results,
                "frame_ts": frame_ts,
            },
        }

    if kind == "hsv":
        lower = payload.get("lower")
        upper = payload.get("upper")
        crop = payload.get("crop", None)
        try:
            ratio_limit = vision_helpers.parse_threshold(payload.get("ratio", 0.6))
        except ValueError as exc:
            return 400, {
                "ok": False,
                "error": {"code": "invalid_request", "message": str(exc)},
            }
        ratio, err = vision_helpers.ratio_on_png(frame, lower, upper, crop)
        if err is not None:
            return 400, {
                "ok": False,
                "error": {"code": "vision_error", "message": err},
            }
        return 200, {
            "ok": True,
            "data": {
                "kind": "hsv",
                "ratio": ratio,
                "threshold": ratio_limit,
                "matched": ratio >= ratio_limit,
                "frame_ts": frame_ts,
            },
        }

    if kind == "gemini":
        return _eval_gemini(frame, frame_ts, payload)

    return 400, {
        "ok": False,
        "error": {
            "code": "invalid_request",
            "message": "kind は template / template_multi / hsv / gemini のいずれかを指定してください",
        },
    }


def _eval_gemini(
    frame: np.ndarray,
    frame_ts: float,
    payload: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Gemini Decision 1 による単発画面判定（遅延 import）。"""
    from pokecon.domain import gemini_decision

    mode = str(payload.get("mode", "yes_no")).strip().lower()
    question = str(payload.get("question", "")).strip()
    if not question:
        return 400, {
            "ok": False,
            "error": {
                "code": "invalid_request",
                "message": "question を指定してください",
            },
        }
    resolution = str(payload.get("resolution", gemini_decision.DEFAULT_RESOLUTION))
    try:
        decider = gemini_decision.GeminiDecider()
        if mode == "yes_no":
            threshold = float(payload.get("threshold", 0.5))
            ans = decider.decide_yes_no(
                frame, question, threshold=threshold, resolution=resolution
            )
            data: dict[str, Any] = {
                "kind": "gemini",
                "mode": "yes_no",
                "passed": ans.passed,
                "probability": ans.probability,
                "confidence": ans.confidence,
                "threshold": ans.threshold,
                "frame_ts": frame_ts,
            }
        elif mode == "choice":
            choices = payload.get("choices")
            if not isinstance(choices, list) or not choices:
                return 400, {
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": "choice モードでは choices 配列を指定してください",
                    },
                }
            min_conf = float(payload.get("min_confidence", 0.0))
            ans_c = decider.decide_choice(
                frame,
                question,
                [str(c) for c in choices],
                min_confidence=min_conf,
                resolution=resolution,
            )
            data = {
                "kind": "gemini",
                "mode": "choice",
                "choice": ans_c.choice,
                "top_choice": ans_c.top_choice,
                "confidence": ans_c.confidence,
                "probabilities": ans_c.probabilities,
                "frame_ts": frame_ts,
            }
        elif mode == "score":
            legend = payload.get("legend")
            if not isinstance(legend, dict) or not legend:
                return 400, {
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": "score モードでは legend オブジェクトを指定してください",
                    },
                }
            ans_s = decider.decide_score(
                frame,
                question,
                {str(k): str(v) for k, v in legend.items()},
                resolution=resolution,
            )
            data = {
                "kind": "gemini",
                "mode": "score",
                "score": ans_s.score,
                "confidence": ans_s.confidence,
                "probabilities": ans_s.probabilities,
                "frame_ts": frame_ts,
            }
        else:
            return 400, {
                "ok": False,
                "error": {
                    "code": "invalid_request",
                    "message": "mode は yes_no / choice / score のいずれかを指定してください",
                },
            }
        return 200, {"ok": True, "data": data}
    except Exception as exc:
        return 502, {
            "ok": False,
            "error": {"code": "gemini_error", "message": str(exc)},
        }


class ControlServer:
    """オプトイン Local Control API サーバ（読み取り専用）。"""

    def __init__(
        self,
        provider: ControlReadProvider,
        *,
        base_dir: str | Path,
        profile: str = "",
        host: str = "127.0.0.1",
        port: int = 0,
        token: str | None = None,
        write_discovery_file: bool = True,
        write_provider: ControlWriteProvider | None = None,
        allow_direct_input: bool | None = None,
        blockly_stack: BlocklyStack | None = None,
    ) -> None:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError(
                "ControlServer は localhost（127.0.0.1）のみバインドできます"
            )
        self._provider = provider
        self._write_provider = write_provider
        # 累積階層: Level 2 (allow_direct_input=True) ⊃ Level 1 (write_provider!=None) ⊃ Level 0
        self._allow_direct_input = bool(allow_direct_input) and (
            write_provider is not None
        )
        if write_provider is None:
            self._mode = CONTROL_MODE_READONLY
        elif self._allow_direct_input:
            self._mode = CONTROL_MODE_DIRECT_INPUT
        else:
            self._mode = CONTROL_MODE_READWRITE
        self._base_dir = Path(base_dir)
        self._blockly_stack = blockly_stack
        self._profile_key = normalize_profile_key(profile)
        self._host = host
        self._port = int(port)
        self._token = token if token else secrets.token_urlsafe(32)
        self._write_discovery_file = bool(write_discovery_file)

        self._server: _ExclusiveControlServer | None = None
        self._thread: threading.Thread | None = None
        self._record: DiscoveryRecord | None = None
        self._started_monotonic: float = 0.0
        self._lock = threading.Lock()
        self._diff_lock = threading.Lock()
        self._last_frame_gray: np.ndarray | None = None
        self._request_lock = threading.Lock()
        self._request_log: deque[dict[str, Any]] = deque(maxlen=64)
        self._atexit_registered = False

    def record_request_start(self, req_id: str, route: str) -> None:
        with self._request_lock:
            self._request_log.append(
                {
                    "request_id": req_id,
                    "route": route,
                    "status": "running",
                    "http_status": None,
                    "error_code": None,
                    "started_at": time.time(),
                    "elapsed_ms": None,
                }
            )

    def record_request_finish(
        self,
        req_id: str,
        *,
        status: str,
        http_status: int,
        error_code: str | None = None,
        elapsed_ms: float | None = None,
    ) -> None:
        with self._request_lock:
            for rec in reversed(self._request_log):
                if rec["request_id"] == req_id:
                    rec["status"] = status
                    rec["http_status"] = int(http_status)
                    rec["error_code"] = error_code
                    rec["elapsed_ms"] = elapsed_ms
                    rec["finished_at"] = time.time()
                    return

    def get_request_status(self, req_id: str | None = None) -> dict[str, Any]:
        with self._request_lock:
            if req_id:
                for rec in reversed(self._request_log):
                    if rec["request_id"] == req_id:
                        return {"found": True, "request": dict(rec)}
                return {"found": False, "request_id": req_id, "request": None}
            return {"requests": [dict(r) for r in reversed(self._request_log)]}

    def swap_last_frame_gray(self, cur_gray: np.ndarray) -> np.ndarray | None:
        """前回 GET /v1/frame 返却時のグレースケール画像を返し、現在フレームで原子的に更新する。"""
        with self._diff_lock:
            prev = self._last_frame_gray
            self._last_frame_gray = cur_gray.copy()
            return prev

    @property
    def blockly_stack(self) -> BlocklyStack:
        if self._blockly_stack is None:
            self._blockly_stack = get_shared_blockly_stack(self._base_dir)
        return self._blockly_stack

    @property
    def record(self) -> DiscoveryRecord | None:
        return self._record

    @property
    def is_running(self) -> bool:
        return self._server is not None

    def start(self) -> DiscoveryRecord:
        with self._lock:
            if self._server is not None and self._record is not None:
                return self._record

            server = _ExclusiveControlServer(
                (self._host, self._port), _ControlRequestHandler
            )
            server.owner = self
            bound_port = int(server.server_address[1])
            self._started_monotonic = time.monotonic()
            started_at = (
                datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            )
            rec = DiscoveryRecord(
                version=PROTOCOL_VERSION,
                pid=os.getpid(),
                profile=self._profile_key,
                host=self._host,
                port=bound_port,
                token=self._token,
                mode=self._mode,
                started_at=started_at,
            )

            if self._write_discovery_file:
                write_discovery(self._base_dir, rec)
                if not self._atexit_registered:
                    atexit.register(remove_discovery, self._base_dir, self._profile_key)
                    self._atexit_registered = True

            thread = threading.Thread(
                target=server.serve_forever,
                name=f"pokecon-control-api-{self._profile_key}",
                daemon=True,
            )
            thread.start()
            self._server = server
            self._thread = thread
            self._record = rec
            logger.info(
                f"Local Control API を開始しました: {rec.origin} (profile={rec.profile}, mode={rec.mode})"
            )
            return rec

    def stop(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._record = None

        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        if self._write_discovery_file:
            remove_discovery(self._base_dir, self._profile_key)
