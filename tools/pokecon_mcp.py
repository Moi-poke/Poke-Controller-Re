#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pokecon_mcp.py - Poke-Controller Re: Local Control API の常駐 stdio MCP サーバ。

外部 SDK 依存ゼロ（Python 標準ライブラリのみ）の改行区切り JSON-RPC 2.0 over stdio。
内部で `ControlClient`（HTTP Keep-Alive）をプロファイル単位で保持・再利用するため、
1 手ごとの Python 起動・TCP ハンドシェイクを排除し、低遅延なリアルタイム操作を可能にする。

使い方:
    uv run --frozen python tools/pokecon_mcp.py                 # 読み取り専用ツール（7 本）
    uv run --frozen python tools/pokecon_mcp.py --enable-write  # 直接入力・制御ツールも含む（12 本）
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONTROLLER_DIR = ROOT / "SerialController"
if str(CONTROLLER_DIR) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_DIR))

from pokecon.domain.control_protocol import (  # noqa: E402
    DEFAULT_RETURN_FRAME_QUALITY,
    DEFAULT_RETURN_FRAME_WIDTH,
    normalize_profile_key,
)
from pokecon.runtime.control_client import ControlApiError, ControlClient  # noqa: E402
from pokecon.runtime.control_discovery import list_discoveries  # noqa: E402

SERVER_NAME = "pokecon-ctl"
SERVER_VERSION = "0.1.0"
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")

_PROFILE_PROP: dict[str, Any] = {
    "type": "string",
    "description": "対象プロファイル名（1 件のみ稼働中は省略可）",
}

_RETURN_FRAME_PROPS: dict[str, Any] = {
    "return_frame": {
        "type": ["boolean", "object"],
        "description": "true または {format, max_width, quality, crop, settle_ms, diff_crop, diff_mode} を指定すると操作直後の画像を MCP image ブロックで同時返却する。diff_crop=true では操作前フレームとの差分領域だけを切り出して返し（diff_mode: auto/bbox/primary/tile、AE 変動補正＋遠隔複数領域タイル合成対応）、メタに diff_bbox/diff_regions/diff_tiles/diff_ratio/diff_area_ratio を含める",
    },
    "settle_ms": {
        "type": "integer",
        "minimum": 0,
        "maximum": 2000,
        "description": "return_frame 取得前の待機ミリ秒（既定: 0）",
    },
}

_TIMEOUT_S_PROP: dict[str, Any] = {
    "type": "number",
    "exclusiveMinimum": 0,
    "description": "この操作の応答待ちタイムアウト秒。明示指定時は短縮値も含めそのまま尊重し（省略時は自動見積り）、POST でタイムアウトした場合は再送せず error.details.may_have_executed=true を返す",
}


def _read_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "pokecon_instances",
            "description": "稼働中の Control API インスタンス一覧を取得する。",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_state",
            "description": "接続・カメラ・コマンド実行状態のスナップショットを取得する。",
            "inputSchema": {
                "type": "object",
                "properties": {"profile": _PROFILE_PROP},
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_commands",
            "description": "読込済みコマンド一覧を取得する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "tag": {"type": "string", "description": "タグ絞り込み"},
                    "q": {"type": "string", "description": "名前・ファイル部分一致"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_logs",
            "description": "ログ差分を取得する（main / problem / input）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "tab": {
                        "type": "string",
                        "enum": ["main", "problem", "input"],
                        "default": "main",
                    },
                    "since": {"type": "integer", "minimum": 0, "default": 0},
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1000,
                        "default": 200,
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_frame",
            "description": "Switch キャプチャの最新フレームを画像ブロックとして取得する。diff_crop=true で前回取得フレームとの差分領域のみ返却できる（初回または diff_reset=true で全体ベースライン更新）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "format": {
                        "type": "string",
                        "enum": ["jpeg", "png"],
                        "default": "jpeg",
                    },
                    "max_width": {
                        "type": "integer",
                        "minimum": 32,
                        "maximum": 3840,
                        "default": DEFAULT_RETURN_FRAME_WIDTH,
                    },
                    "quality": {
                        "type": "integer",
                        "minimum": 10,
                        "maximum": 100,
                        "default": DEFAULT_RETURN_FRAME_QUALITY,
                    },
                    "crop": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                        "description": "[x1, y1, x2, y2]",
                    },
                    "diff_crop": {
                        "type": "boolean",
                        "default": False,
                        "description": "true で前回取得フレームとの差分領域だけを切り出して返す（crop とは同時指定不可）",
                    },
                    "diff_reset": {
                        "type": "boolean",
                        "default": False,
                        "description": "true で前回ベースラインを無視し全体フレームで再初期化する",
                    },
                    "diff_mode": {
                        "type": "string",
                        "enum": ["auto", "bbox", "primary", "tile"],
                        "default": "auto",
                        "description": "差分切り出し方式（auto: 遠隔複数領域なら自動タイル合成 / bbox: 単一外接矩形 / primary: 最大クラスタのみ / tile: 複数領域タイル合成）",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_vision_template",
            "description": "最新フレームに対してテンプレート画像照合を行い数値スコア・座標を返す。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "template": {
                        "type": "string",
                        "description": "Template/ からの相対パス",
                    },
                    "threshold": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "default": 0.7,
                    },
                    "use_gray": {"type": "boolean", "default": True},
                    "crop": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                },
                "required": ["template"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_vision_hsv",
            "description": "最新フレーム内の指定 HSV 色範囲の画素割合を判定する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "lower": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 3,
                        "maxItems": 3,
                    },
                    "upper": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 3,
                        "maxItems": 3,
                    },
                    "ratio": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "default": 0.6,
                    },
                    "crop": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                },
                "required": ["lower", "upper"],
                "additionalProperties": False,
            },
        },
    ]


def _write_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "pokecon_input_actions",
            "description": "ボタン・十字キー・左右スティックの短い操作列を低遅延に実行する（source='ai_control'）。return_frame=true で操作直後の画像も同時返却する。各ステップに expect_change=true を付けるとサーバ側で画面変化を検証し、変化がなければ自動リトライして steps 結果（attempts/changed）を返す。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "actions": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 32,
                        "items": {"type": "object"},
                        "description": "[{buttons/press, hat, left_stick, right_stick, duration_ms, wait_ms, expect_change, expect_retries, verify_settle_ms}]",
                    },
                    "allow_input": {
                        "type": "boolean",
                        "description": "必須: true で実行を許可",
                    },
                    "allow_system_buttons": {"type": "boolean", "default": False},
                    "timeout_s": _TIMEOUT_S_PROP,
                    **_RETURN_FRAME_PROPS,
                },
                "required": ["actions", "allow_input"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_input_posture",
            "description": "ttl_ms デッドマンタイマー付きでボタン/十字キー/スティック姿勢を連続保持する（更新途絶で自動解放、省略項目は中立）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "ttl_ms": {"type": "integer", "minimum": 50, "maximum": 5000},
                    "buttons": {"type": "array", "items": {"type": "string"}},
                    "hat": {"type": ["string", "integer", "null"]},
                    "left_stick": {
                        "description": "方向名 / {x,y} / {angle,mag} / null"
                    },
                    "right_stick": {
                        "description": "方向名 / {x,y} / {angle,mag} / null"
                    },
                    "allow_input": {
                        "type": "boolean",
                        "description": "必須: true で実行を許可",
                    },
                    "allow_system_buttons": {"type": "boolean", "default": False},
                    "timeout_s": _TIMEOUT_S_PROP,
                    **_RETURN_FRAME_PROPS,
                },
                "required": ["ttl_ms", "allow_input"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_hold",
            "description": "指定姿勢を最大 60 秒間サーバ側で保持し、内部でデッドマンを自動更新してから解放する。別接続の pokecon_input_neutral で即時中断できる。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "duration_ms": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 60000,
                        "description": "保持時間ミリ秒（1〜60000）",
                    },
                    "buttons": {"type": "array", "items": {"type": "string"}},
                    "hat": {"type": ["string", "integer", "null"]},
                    "left_stick": {
                        "description": "方向名 / {x,y} / {angle,mag} / null"
                    },
                    "right_stick": {
                        "description": "方向名 / {x,y} / {angle,mag} / null"
                    },
                    "allow_input": {
                        "type": "boolean",
                        "description": "必須: true で実行を許可",
                    },
                    "allow_system_buttons": {"type": "boolean", "default": False},
                    "timeout_s": _TIMEOUT_S_PROP,
                    **_RETURN_FRAME_PROPS,
                },
                "required": ["duration_ms", "allow_input"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_input_trajectory",
            "description": "ウェイポイント列（方向/座標/ボタン＋区間時間）をサーバ側で連続再生してから解放する（合計最大 60 秒）。interpolate=true でスティック座標を線形補間でき、別接続の pokecon_input_neutral で即時中断できる。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "waypoints": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 128,
                        "items": {"type": "object"},
                        "description": "[{buttons/press, hat, left_stick, right_stick, duration_ms}]",
                    },
                    "interpolate": {
                        "type": "boolean",
                        "default": False,
                        "description": "true で隣接ウェイポイント間のスティック座標を線形補間する",
                    },
                    "interval_ms": {
                        "type": "integer",
                        "minimum": 8,
                        "maximum": 200,
                        "default": 20,
                        "description": "更新周期ミリ秒（8〜200、既定: 20）",
                    },
                    "allow_input": {
                        "type": "boolean",
                        "description": "必須: true で実行を許可",
                    },
                    "allow_system_buttons": {"type": "boolean", "default": False},
                    "timeout_s": _TIMEOUT_S_PROP,
                    **_RETURN_FRAME_PROPS,
                },
                "required": ["waypoints", "allow_input"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_input_neutral",
            "description": "AI が保持している入力を即時中立・解放する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "all": {"type": "boolean", "default": False},
                    "timeout_s": _TIMEOUT_S_PROP,
                    **_RETURN_FRAME_PROPS,
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_run_command",
            "description": "読込済みコマンドを時間上限（max_seconds）付きで開始する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "target": {"type": "string"},
                    "max_seconds": {"type": "number", "minimum": 0.5, "maximum": 3600},
                    "allow_input": {"type": "boolean"},
                    "answers": {"type": "object"},
                    "input_policy": {
                        "type": "string",
                        "enum": ["fail", "default"],
                        "default": "fail",
                    },
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["target", "max_seconds", "allow_input"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_control_command",
            "description": "実行中コマンドの停止・一時停止・再開・リロードを行う。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "action": {
                        "type": "string",
                        "enum": ["stop", "pause", "resume", "reload"],
                    },
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    ]


def _text_block(payload: Any) -> dict[str, Any]:
    return {"type": "text", "text": json.dumps(payload, ensure_ascii=False)}


def _extract_inline_image_result(data: dict[str, Any]) -> dict[str, Any]:
    """応答内に data['frame'] があれば MCP image ブロックへ分離して返す。"""
    frame = data.get("frame")
    if isinstance(frame, dict) and frame.get("data_base64"):
        b64 = str(frame["data_base64"])
        mime = str(frame.get("mime_type") or f"image/{frame.get('format', 'jpeg')}")
        meta_copy = dict(data)
        meta_copy["frame"] = {k: v for k, v in frame.items() if k != "data_base64"}
        return {
            "content": [
                _text_block(meta_copy),
                {"type": "image", "data": b64, "mimeType": mime},
            ],
            "isError": False,
        }
    return {"content": [_text_block(data)], "isError": False}


class PokeConMcpServer:
    """Keep-Alive ControlClient をキャッシュする最小 stdio MCP サーバ。"""

    def __init__(
        self,
        *,
        app_dir: Path = CONTROLLER_DIR,
        default_profile: str | None = None,
        enable_write: bool = False,
        timeout: float = 5.0,
    ) -> None:
        self._app_dir = Path(app_dir)
        self._default_profile = default_profile
        self._enable_write = bool(enable_write)
        self._timeout = float(timeout)
        self._clients: dict[str, tuple[str, str, ControlClient]] = {}

    def close(self) -> None:
        for _origin, _token, client in self._clients.values():
            client.close()
        self._clients.clear()

    def list_tools(self) -> list[dict[str, Any]]:
        tools = _read_tools()
        if self._enable_write:
            tools.extend(_write_tools())
        return tools

    def _get_client(
        self, profile: str | None, *, refresh: bool = False
    ) -> ControlClient:
        eff_profile = profile if profile else self._default_profile
        cache_key = normalize_profile_key(eff_profile) if eff_profile else "__auto__"
        cached = self._clients.get(cache_key)
        if cached is not None and not refresh:
            return cached[2]

        if cached is not None:
            cached[2].close()
            self._clients.pop(cache_key, None)

        client, rec = ControlClient.from_discovery(
            self._app_dir, profile=eff_profile, timeout=self._timeout
        )
        self._clients[cache_key] = (rec.origin, rec.token, client)
        return client

    def _call_with_client(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        profile = str(args["profile"]) if args.get("profile") else None
        if name == "pokecon_instances":
            recs = list_discoveries(self._app_dir, prune_stale=True)
            return {
                "content": [_text_block([r.to_public_dict() for r in recs])],
                "isError": False,
            }

        readonly_names = {
            "pokecon_state",
            "pokecon_commands",
            "pokecon_logs",
            "pokecon_frame",
            "pokecon_vision_template",
            "pokecon_vision_hsv",
        }
        write_names = {
            "pokecon_input_actions",
            "pokecon_input_posture",
            "pokecon_hold",
            "pokecon_input_trajectory",
            "pokecon_input_neutral",
            "pokecon_run_command",
            "pokecon_control_command",
        }
        if name in write_names and not self._enable_write:
            return {
                "content": [
                    _text_block(
                        {
                            "code": "write_disabled",
                            "message": "書き込み/入力ツールを使うには pokecon_mcp.py を --enable-write 付きで起動してください",
                        }
                    )
                ],
                "isError": True,
            }
        if name not in readonly_names and name not in write_names:
            return {
                "content": [
                    _text_block(
                        {"code": "unknown_tool", "message": f"未知のツール: {name}"}
                    )
                ],
                "isError": True,
            }

        is_readonly = name in readonly_names
        for attempt in range(2 if is_readonly else 1):
            client = self._get_client(profile, refresh=attempt > 0)
            try:
                return self._invoke_tool(client, name, args)
            except ControlApiError as exc:
                if (
                    is_readonly
                    and attempt == 0
                    and exc.code in ("connection_error", "unauthorized")
                ):
                    continue
                if exc.code in ("connection_error", "unauthorized"):
                    # 書き込み時は二重実行を避けて再試行しないが、キャッシュは破棄する
                    eff_profile = profile if profile else self._default_profile
                    cache_key = (
                        normalize_profile_key(eff_profile)
                        if eff_profile
                        else "__auto__"
                    )
                    old = self._clients.pop(cache_key, None)
                    if old is not None:
                        old[2].close()
                err_obj: dict[str, Any] = {"code": exc.code, "message": str(exc)}
                if exc.details:
                    err_obj["details"] = exc.details
                return {"content": [_text_block(err_obj)], "isError": True}
        return {
            "content": [
                _text_block({"code": "failed", "message": "呼出に失敗しました"})
            ],
            "isError": True,
        }

    def _invoke_tool(
        self, client: ControlClient, name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if name == "pokecon_state":
            return {"content": [_text_block(client.state())], "isError": False}
        if name == "pokecon_commands":
            data = client.commands(tag=args.get("tag"), query=args.get("q"))
            return {"content": [_text_block(data)], "isError": False}
        if name == "pokecon_logs":
            data_l = client.logs(
                tab=str(args.get("tab", "main")),
                since=int(args.get("since", 0)),
                limit=int(args.get("limit", 200)),
            )
            return {"content": [_text_block(data_l)], "isError": False}
        if name == "pokecon_frame":
            fmt = str(args.get("format", "jpeg"))
            crop_raw = args.get("crop")
            crop = (
                tuple(int(v) for v in crop_raw)
                if isinstance(crop_raw, list) and len(crop_raw) == 4
                else None
            )
            raw, hdrs = client.frame(
                fmt=fmt,
                max_width=int(args.get("max_width", DEFAULT_RETURN_FRAME_WIDTH)),
                quality=int(args.get("quality", DEFAULT_RETURN_FRAME_QUALITY)),
                crop=crop,
                diff_crop=bool(args.get("diff_crop", False)),
                diff_reset=bool(args.get("diff_reset", False)),
                diff_mode=str(args.get("diff_mode", "auto")),
            )
            mime = hdrs.get("content-type", f"image/{fmt}").split(";", 1)[0].strip()
            cam_opened_raw = hdrs.get("x-camera-opened")
            camera_opened = (
                True
                if cam_opened_raw == "true"
                else (False if cam_opened_raw == "false" else None)
            )
            meta: dict[str, Any] = {
                "format": fmt,
                "mime_type": mime,
                "width": int(hdrs.get("x-frame-width", "0")),
                "height": int(hdrs.get("x-frame-height", "0")),
                "source_width": int(hdrs.get("x-source-width", "0")),
                "source_height": int(hdrs.get("x-source-height", "0")),
                "frame_ts": float(hdrs.get("x-frame-ts", "0")),
                "camera_opened": camera_opened,
                "blank": hdrs.get("x-frame-blank") == "true",
            }
            if "x-diff-crop" in hdrs:
                meta["diff_crop"] = hdrs.get("x-diff-crop") == "true"
                meta["diff_mode"] = hdrs.get("x-diff-mode", "none")
                meta["diff_ratio"] = float(hdrs.get("x-diff-ratio", "0"))
                meta["diff_area_ratio"] = float(hdrs.get("x-diff-area-ratio", "1"))
                raw_bbox = hdrs.get("x-diff-bbox")
                meta["diff_bbox"] = (
                    [int(v) for v in raw_bbox.split(",")] if raw_bbox else None
                )
                raw_regions = hdrs.get("x-diff-regions")
                if raw_regions:
                    try:
                        meta["diff_regions"] = json.loads(raw_regions)
                    except json.JSONDecodeError:
                        meta["diff_regions"] = []
                raw_tiles = hdrs.get("x-diff-tiles")
                if raw_tiles:
                    try:
                        meta["diff_tiles"] = json.loads(raw_tiles)
                    except json.JSONDecodeError:
                        pass
            return {
                "content": [
                    _text_block(meta),
                    {
                        "type": "image",
                        "data": base64.b64encode(raw).decode("ascii"),
                        "mimeType": mime,
                    },
                ],
                "isError": False,
            }
        if name == "pokecon_vision_template":
            res_t = client.vision_eval(
                {
                    "kind": "template",
                    "template": args["template"],
                    "threshold": float(args.get("threshold", 0.7)),
                    "use_gray": bool(args.get("use_gray", True)),
                    "crop": args.get("crop"),
                }
            )
            return {"content": [_text_block(res_t)], "isError": False}
        if name == "pokecon_vision_hsv":
            res_h = client.vision_eval(
                {
                    "kind": "hsv",
                    "lower": args["lower"],
                    "upper": args["upper"],
                    "ratio": float(args.get("ratio", 0.6)),
                    "crop": args.get("crop"),
                }
            )
            return {"content": [_text_block(res_h)], "isError": False}
        raw_timeout_s = args.get("timeout_s")
        timeout_s = (
            float(raw_timeout_s)
            if isinstance(raw_timeout_s, (int, float))
            and not isinstance(raw_timeout_s, bool)
            else None
        )
        if name == "pokecon_input_actions":
            res_a = client.input_actions(
                list(args["actions"]),
                allow_input=bool(args.get("allow_input", False)),
                allow_system_buttons=bool(args.get("allow_system_buttons", False)),
                return_frame=args.get("return_frame", False),
                settle_ms=int(args.get("settle_ms", 0)),
                timeout_s=timeout_s,
            )
            return _extract_inline_image_result(res_a)
        if name == "pokecon_input_posture":
            res_p = client.input_posture(
                ttl_ms=int(args["ttl_ms"]),
                allow_input=bool(args.get("allow_input", False)),
                buttons=args.get("buttons"),
                hat=args.get("hat"),
                left_stick=args.get("left_stick"),
                right_stick=args.get("right_stick"),
                allow_system_buttons=bool(args.get("allow_system_buttons", False)),
                return_frame=args.get("return_frame", False),
                settle_ms=int(args.get("settle_ms", 0)),
                timeout_s=timeout_s,
            )
            return _extract_inline_image_result(res_p)
        if name == "pokecon_hold":
            res_hold = client.input_hold(
                duration_ms=int(args["duration_ms"]),
                allow_input=bool(args.get("allow_input", False)),
                buttons=args.get("buttons"),
                hat=args.get("hat"),
                left_stick=args.get("left_stick"),
                right_stick=args.get("right_stick"),
                allow_system_buttons=bool(args.get("allow_system_buttons", False)),
                return_frame=args.get("return_frame", False),
                settle_ms=int(args.get("settle_ms", 0)),
                timeout_s=timeout_s,
            )
            return _extract_inline_image_result(res_hold)
        if name == "pokecon_input_trajectory":
            res_traj = client.input_trajectory(
                list(args["waypoints"]),
                allow_input=bool(args.get("allow_input", False)),
                interpolate=bool(args.get("interpolate", False)),
                interval_ms=int(args.get("interval_ms", 20)),
                allow_system_buttons=bool(args.get("allow_system_buttons", False)),
                return_frame=args.get("return_frame", False),
                settle_ms=int(args.get("settle_ms", 0)),
                timeout_s=timeout_s,
            )
            return _extract_inline_image_result(res_traj)
        if name == "pokecon_input_neutral":
            res_n = client.input_neutral(
                clear_all=bool(args.get("all", False)),
                return_frame=args.get("return_frame", False),
                settle_ms=int(args.get("settle_ms", 0)),
                timeout_s=timeout_s,
            )
            return _extract_inline_image_result(res_n)
        if name == "pokecon_run_command":
            res_r = client.run_command(
                str(args["target"]),
                max_seconds=float(args["max_seconds"]),
                allow_input=bool(args.get("allow_input", False)),
                answers=args.get("answers"),
                input_policy=str(args.get("input_policy", "fail")),
                timeout_s=timeout_s,
            )
            return {"content": [_text_block(res_r)], "isError": False}
        res_c = client.control_command(str(args["action"]), timeout_s=timeout_s)
        return {"content": [_text_block(res_c)], "isError": False}

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """単一の JSON-RPC 2.0 メッセージを処理する。通知（id なし）は None を返す。"""
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}
        if req_id is None:
            return None

        if method == "initialize":
            requested = (
                str(params.get("protocolVersion", ""))
                if isinstance(params, dict)
                else ""
            )
            proto = (
                requested
                if requested in SUPPORTED_PROTOCOLS
                else DEFAULT_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self.list_tools()},
            }
        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32602,
                        "message": "tools/call requires params.name",
                    },
                }
            tool_name = params["name"]
            tool_args = params.get("arguments") or {}
            if not isinstance(tool_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "arguments must be an object"},
                }
            try:
                result = self._call_with_client(tool_name, tool_args)
            except (ValueError, KeyError, TypeError) as exc:
                result = {
                    "content": [
                        _text_block({"code": "invalid_arguments", "message": str(exc)})
                    ],
                    "isError": True,
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(
        prog="pokecon_mcp.py",
        description="Poke-Controller Re: Local Control API の常駐 stdio MCP サーバ",
    )
    parser.add_argument(
        "--app-dir", default=None, help="アプリディレクトリ（既定: SerialController/）"
    )
    parser.add_argument("--profile", default=None, help="既定のプロファイル名")
    parser.add_argument(
        "--enable-write",
        action="store_true",
        help="リアルタイム入力・コマンド制御ツール（5 本）を公開する",
    )
    parser.add_argument(
        "--timeout", type=float, default=5.0, help="HTTP タイムアウト秒（既定: 5.0）"
    )
    args = parser.parse_args(argv)

    app_dir = Path(args.app_dir).resolve() if args.app_dir else CONTROLLER_DIR
    server = PokeConMcpServer(
        app_dir=app_dir,
        default_profile=args.profile,
        enable_write=bool(args.enable_write),
        timeout=float(args.timeout),
    )
    try:
        for line in sys.stdin:
            text = line.strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue
            if not isinstance(msg, dict):
                continue
            resp = server.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
