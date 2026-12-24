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
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain.control_protocol import (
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
    parse_frame_query,
    parse_input_actions_payload,
    parse_input_hold_payload,
    parse_input_neutral_payload,
    parse_input_posture_payload,
    parse_input_trajectory_payload,
    parse_logs_query,
    parse_run_payload,
    verify_bearer_token,
)
from pokecon.runtime import blockly_color, blockly_match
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

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_error_json(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        err: dict[str, Any] = {"code": code, "message": message}
        if details:
            err["details"] = details
        self._send_json(status, {"ok": False, "error": err})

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
        frame, frame_ts = self._owner._provider.get_latest_frame()
        if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
            self._send_error_json(
                404,
                "no_frame",
                "最新フレームを取得できません（カメラ未接続または停止中）",
            )
            return
        raw, ctype, w, h, src_w, src_h = _encode_frame(
            frame,
            fmt=fq.fmt,
            max_width=fq.max_width,
            quality=fq.quality,
            crop=fq.crop,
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
            elif route == "/v1/frame":
                self._handle_frame(params)
            else:
                self._send_error_json(
                    404, "not_found", f"未対応のエンドポイントです: {route}"
                )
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
        )
        if route != "/v1/vision/eval" and route not in write_routes:
            self._send_error_json(
                404, "not_found", f"未対応のエンドポイントです: {route}"
            )
            return
        payload = self._read_json_body()
        if payload is None:
            return
        owner = self._owner
        try:
            if route == "/v1/vision/eval":
                status, resp_body = _eval_vision(owner._provider, payload)
                self._send_json(status, resp_body)
                return
            wp = owner._write_provider
            if wp is None:
                self._send_error_json(
                    403,
                    "mode_readonly",
                    "読み取り専用モード（--control-api）では実行できません（--control-api-write で起動してください）",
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
            self._send_json(200, {"ok": True, "data": data})
        except ControlOperationError as exc:
            self._send_error_json(exc.status, exc.code, str(exc), details=exc.details)
        except ValueError as exc:
            self._send_error_json(400, "invalid_request", str(exc))
        except (BrokenPipeError, ConnectionResetError):
            logger.debug(f"control_api POST {route}: クライアントが切断されました")
        except Exception as exc:
            logger.exception(f"control_api POST {route} で例外: {exc}")
            self._send_error_json(500, "internal_error", "内部エラーが発生しました")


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
    req_n = parse_input_neutral_payload(payload)
    return wp.input_neutral(req_n), req_n.return_frame


_EXPECT_PIXEL_DELTA = 16
_EXPECT_CHANGED_FRACTION = 0.002
_DIFF_PIXEL_DELTA = 16
_DIFF_MIN_RATIO = 0.0005
_DIFF_MAX_AREA_RATIO = 0.85
_DIFF_PAD = 24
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


def _diff_bbox(
    before: Any, after: Any
) -> tuple[tuple[int, int, int, int] | None, float]:
    """2フレームの差分領域（pad付き・ソース座標）と変化率を返す。"""
    if (
        before is None
        or not isinstance(before, np.ndarray)
        or not isinstance(after, np.ndarray)
        or before.shape != after.shape
        or before.size == 0
    ):
        return None, 0.0

    def _gray(arr: np.ndarray) -> np.ndarray:
        if arr.ndim == 3:
            return arr.mean(axis=2)
        return arr.astype(np.float32)

    diff = np.abs(_gray(before) - _gray(after))
    mask = diff > _DIFF_PIXEL_DELTA
    ratio = float(mask.mean())
    if ratio < _DIFF_MIN_RATIO:
        return None, ratio
    ys, xs = np.nonzero(mask)
    h, w = int(mask.shape[0]), int(mask.shape[1])
    x1 = max(0, int(xs.min()) - _DIFF_PAD)
    y1 = max(0, int(ys.min()) - _DIFF_PAD)
    x2 = min(w, int(xs.max()) + 1 + _DIFF_PAD)
    y2 = min(h, int(ys.max()) + 1 + _DIFF_PAD)
    if ((x2 - x1) * (y2 - y1)) / float(w * h) > _DIFF_MAX_AREA_RATIO:
        return None, ratio
    return (x1, y1, x2, y2), ratio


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

    diff_crop 指定時は baseline_frame との差分領域だけを切り出して返す。
    """
    if spec.settle_ms > 0:
        time.sleep(spec.settle_ms / 1000.0)
    frame, frame_ts, _seq = read_frame_with_seq(provider, copy=True)
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    crop = spec.crop
    diff_bbox: tuple[int, int, int, int] | None = None
    diff_ratio = 0.0
    if spec.diff_crop:
        diff_bbox, diff_ratio = _diff_bbox(baseline_frame, frame)
        if diff_bbox is not None:
            crop = diff_bbox
    raw, ctype, w, h, src_w, src_h = _encode_frame(
        frame,
        fmt=spec.fmt,
        max_width=spec.max_width,
        quality=spec.quality,
        crop=crop,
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
    if spec.diff_crop:
        result["diff_crop"] = diff_bbox is not None
        result["diff_ratio"] = diff_ratio
        result["diff_bbox"] = list(diff_bbox) if diff_bbox is not None else None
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
        template = str(payload.get("template", "")).strip()
        threshold = payload.get("threshold", 0.7)
        use_gray = bool(payload.get("use_gray", True))
        crop = payload.get("crop", None)
        res = blockly_match.match_template(
            provider.get_app_dir(),
            frame,
            template=template,
            threshold=threshold,
            use_gray=use_gray,
            crop=crop,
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
                "matched": res.matched,
                "score": res.score,
                "count": res.count,
                "rect": res.rect,
                "message": res.message,
                "frame_ts": frame_ts,
            },
        }

    if kind == "hsv":
        lower = payload.get("lower")
        upper = payload.get("upper")
        crop = payload.get("crop", None)
        try:
            ratio_limit = blockly_match.parse_threshold(payload.get("ratio", 0.6))
        except ValueError as exc:
            return 400, {
                "ok": False,
                "error": {"code": "invalid_request", "message": str(exc)},
            }
        ratio, err = blockly_color.ratio_on_png(frame, lower, upper, crop)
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
            "message": "kind は template / hsv / gemini のいずれかを指定してください",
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
    ) -> None:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError(
                "ControlServer は localhost（127.0.0.1）のみバインドできます"
            )
        self._provider = provider
        self._write_provider = write_provider
        self._mode = (
            CONTROL_MODE_READWRITE
            if write_provider is not None
            else CONTROL_MODE_READONLY
        )
        self._base_dir = Path(base_dir)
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
        self._atexit_registered = False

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
