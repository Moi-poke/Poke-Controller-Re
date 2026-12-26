#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pokecon_mcp.py - Poke-Controller Re: Local Control API の常駐 stdio MCP サーバ。

外部 SDK 依存ゼロ（Python 標準ライブラリのみ）の改行区切り JSON-RPC 2.0 over stdio。
内部で `ControlClient`（HTTP Keep-Alive）をプロファイル単位で保持・再利用するため、
1 手ごとの Python 起動・TCP ハンドシェイクを排除し、低遅延なリアルタイム操作を可能にする。

使い方:
    uv run --frozen python tools/pokecon_mcp.py                         # Level 0: 読み取り専用（14 本）
    uv run --frozen python tools/pokecon_mcp.py --enable-write          # Level 1: +ジョブ実行・キュー・再開・制御・資産登録・promote・ログ書込・中立解放（24 本）
    uv run --frozen python tools/pokecon_mcp.py --enable-direct-input   # Level 2: +直接入力（28 本、Level 1 を自動包含）
    uv run --frozen python tools/pokecon_mcp.py --enable-gemini         # 外部 API（Gemini Decision 2）を明示有効化（+1 本）
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import os
import sys
import threading
import time
from datetime import datetime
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
            "description": "[read] 稼働中の Control API インスタンス一覧を取得する。",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_state",
            "description": "[read] 接続・カメラ・コマンド実行状態のスナップショットを取得する。",
            "inputSchema": {
                "type": "object",
                "properties": {"profile": _PROFILE_PROP},
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_commands",
            "description": "[read] 読込済みコマンド一覧を取得する。",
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
            "description": "[read] ログ差分を取得する（main / problem / input）。",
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
            "name": "pokecon_request_status",
            "description": "[read] 書き込み POST の完了状態（running / ok / error / interrupted）を request_id で照会する（timeout / connection_error 後の反映確認用）。id 省略で直近履歴を返す。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "id": {
                        "type": "string",
                        "description": "エラー details.request_id または応答 request_id（省略で直近一覧）",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_wait",
            "description": "[read] ジョブ状態イベント（running / finished / stopped / error / timeout）を最大 30 秒待つ。時間切れ時は timed_out=true と次回 cursor を返す。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "job_id": {
                        "type": "string",
                        "description": "待機対象の job_id（run_command 応答で取得）",
                    },
                    "cursor": {
                        "type": "integer",
                        "minimum": 0,
                        "default": 0,
                        "description": "この cursor より後のイベントを待つ",
                    },
                    "on": {
                        "type": "string",
                        "description": "カンマ区切りイベント種別（例: finished,stopped,error,timeout）",
                    },
                    "timeout_s": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 30.0,
                        "default": 25.0,
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_report",
            "description": "[read] runs/<run_id>/ の構造化レポート（または一覧）を取得する。run_id 省略時は直近ラン一覧を返す。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "run_id": {
                        "type": "string",
                        "description": "対象 run_id または 'latest'（省略時は一覧）",
                    },
                    "sections": {
                        "type": "string",
                        "description": "取得セクション（カンマ区切り: summary,records,tables,flags）",
                    },
                    "table": {
                        "type": "string",
                        "description": "tables 取得時のテーブル名フィルタ",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "default": 20,
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_queue_list",
            "description": "[read] メモリ上ジョブキューの一覧と一時停止状態を取得する。",
            "inputSchema": {
                "type": "object",
                "properties": {"profile": _PROFILE_PROP},
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_describe",
            "description": "[read] 最新フレームを scenes.yaml / regions.yaml / Windows OCR で構造化テキスト要約する（画像ゼロ）。解決順: 明示 pack → 所属パック → requires → _draft。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "pack": {
                        "type": "string",
                        "description": "優先参照するパック名（省略時は _draft）",
                    },
                    "regions": {
                        "type": "string",
                        "description": "追加で OCR 抽出する領域名（カンマ区切り）",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_frame",
            "description": "[read] Switch キャプチャの最新フレームを画像ブロックとして取得する。diff_crop=true で前回取得フレームとの差分領域のみ返却できる（初回または diff_reset=true で全体ベースライン更新）。",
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
            "description": "[read] 最新フレームに対してテンプレート画像照合を行い数値スコア・座標を返す。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "template": {
                        "type": "string",
                        "description": "Template/ からの相対パス",
                    },
                    "pack": {
                        "type": "string",
                        "description": "探索優先パック名（省略時は実行中パック→_draft）",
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
            "name": "pokecon_vision_template_multi",
            "description": "[read] 最新フレームに対して複数テンプレート画像を一括照合し、個別スコア・一致一覧・最高スコアを返す。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "pack": {
                        "type": "string",
                        "description": "探索優先パック名（省略時は実行中パック→_draft）",
                    },
                    "templates": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "description": "Template/ からの相対パス配列",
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
                "required": ["templates"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_vision_hsv",
            "description": "[read] 最新フレーム内の指定 HSV 色範囲の画素割合を判定する。",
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
        {
            "name": "pokecon_replay",
            "description": "[read] 連番静止画ディレクトリまたは動画ファイル（.mp4 等）に対して scenes / regions / watch / M7 スコア分布を Switch なしで検証する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "frames_dir": {
                        "type": "string",
                        "description": "連番 PNG/JPG が入ったディレクトリパス、または動画ファイル（.mp4 等）のパス",
                    },
                    "pack": {
                        "type": "string",
                        "description": "優先参照パック名（省略時は _draft）",
                    },
                    "fps": {
                        "type": "number",
                        "default": 2.0,
                        "description": "動画ファイル入力時のサンプリング FPS（既定 2.0）",
                    },
                    "start_s": {
                        "type": "number",
                        "default": 0.0,
                        "description": "動画ファイル入力時の開始秒（既定 0.0）",
                    },
                    "duration_s": {
                        "type": "number",
                        "description": "動画ファイル入力時の抽出秒数（省略時は末尾まで）",
                    },
                    "max_frames": {
                        "type": "integer",
                        "default": 300,
                        "description": "読み込む最大フレーム数（既定 300）",
                    },
                },
                "required": ["frames_dir"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_record_frames",
            "description": "[read] 実行中アプリの実カメラ画面を指定秒数・FPS で連番画像に保存する（そのまま pokecon_replay へ渡せる）。Switch 操作は行わない。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "out_dir": {
                        "type": "string",
                        "description": "保存先ディレクトリ（省略時は SerialController/Captures/replay_<日時>）",
                    },
                    "duration_s": {
                        "type": "number",
                        "default": 5.0,
                        "description": "録画秒数（0.1〜60.0、既定 5.0）",
                    },
                    "fps": {
                        "type": "number",
                        "default": 2.0,
                        "description": "取得 FPS（0.1〜10.0、既定 2.0）",
                    },
                    "max_frames": {
                        "type": "integer",
                        "default": 120,
                        "description": "最大フレーム数（1〜300、既定 120）",
                    },
                    "fmt": {
                        "type": "string",
                        "enum": ["png", "jpeg"],
                        "default": "png",
                        "description": "保存形式（既定 png）",
                    },
                    "max_width": {
                        "type": "integer",
                        "description": "リサイズ上限幅（px、省略時は原寸）",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_blockly_read",
            "description": "[read] Blockly ワークスペース・スキーマ・資産・プレビュー・試し実行状態を取得する（action: schema / list / get / preview / assets / trial_status）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "action": {
                        "type": "string",
                        "enum": [
                            "schema",
                            "list",
                            "get",
                            "preview",
                            "assets",
                            "trial_status",
                        ],
                    },
                    "scope": {"type": "string"},
                    "stem": {"type": "string"},
                    "requires": {"type": "array", "items": {"type": "string"}},
                    "pack": {"type": "string"},
                    "prefer_session": {"type": "boolean", "default": True},
                    "document": {"type": "object"},
                    "debug": {"type": "boolean", "default": False},
                    "run_id": {"type": "integer", "minimum": 1},
                    "since": {"type": "integer", "minimum": 0, "default": 0},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    ]


def _gemini_tools() -> list[dict[str, Any]]:
    """オプトイン（--enable-gemini）: 外部クラウド送信・課金を伴う Gemini 判定ツール。"""
    return [
        {
            "name": "pokecon_vision_gemini",
            "description": "[read/external] Gemini Decision 2（gemini-decision-2）で最新フレームを較正確率判定する（--enable-gemini 必須・自動リトライ無効）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "mode": {
                        "type": "string",
                        "enum": ["yes_no", "choice", "score"],
                        "default": "yes_no",
                    },
                    "question": {"type": "string", "description": "判定質問"},
                    "threshold": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "default": 0.5,
                    },
                    "choices": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "choice モードの選択肢配列",
                    },
                    "min_confidence": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "default": 0.0,
                    },
                    "legend": {
                        "type": "object",
                        "description": "score モードの段階定義 {スコア: 説明}",
                    },
                    "resolution": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "ultra_high"],
                        "default": "low",
                    },
                    "crop": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                    "timeout_s": {
                        "type": "number",
                        "minimum": 1.0,
                        "maximum": 120.0,
                        "default": 30.0,
                    },
                },
                "required": ["question"],
                "additionalProperties": False,
            },
        },
    ]


def _write_tools() -> list[dict[str, Any]]:
    """Level 1（--enable-write）: ジョブ実行・制御・ログ書込・安全中立解放。"""
    return [
        {
            "name": "pokecon_input_neutral",
            "description": "[write] AI が保持している入力を即時中立・解放する（安全解除のため Level 1 でも許可。all=true は Level 2 限定）。",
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
            "name": "pokecon_log_write",
            "description": "[write] Poke-Controller Re: のログエリア（LogPane.sub_log_queue → 結果欄＋時系列欄＋CONTROL_LOG_RING）へ進捗・メモを書き込む。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "message": {"type": "string", "description": "書き込むメッセージ"},
                    "level": {
                        "type": "string",
                        "enum": ["info", "result", "warning", "error"],
                        "default": "info",
                    },
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["message"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_run_command",
            "description": "[write] 読込済みコマンドを時間上限（max_seconds）付きで開始する。応答に job_id と初期 cursor を返す。",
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
                    "resume_from": {
                        "type": "string",
                        "description": "前回 checkpoint.json を引き継ぐ run_id または 'latest'（省略時は新規開始）",
                    },
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["target", "max_seconds", "allow_input"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_template_add",
            "description": "[write] 最新フレーム（または crop）を Packs/<pack or _draft>/Template/<pack or _draft>/<name>.png へ登録する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "pack": {
                        "type": "string",
                        "description": "保存先パック名（省略時は _draft）",
                    },
                    "name": {
                        "type": "string",
                        "description": "テンプレート名（英数字・_・-）",
                    },
                    "crop": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                        "description": "[x1, y1, x2, y2]",
                    },
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["name"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_region_add",
            "description": "[write] 名前付き領域（1280x720 基準 rect と任意 OCR 前処理）を Packs/<pack or _draft>/regions.yaml へ登録する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "pack": {
                        "type": "string",
                        "description": "保存先パック名（省略時は _draft）",
                    },
                    "name": {
                        "type": "string",
                        "description": "領域名（英数字・_・-）",
                    },
                    "rect": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                        "description": "1280x720 基準の [x1, y1, x2, y2]",
                    },
                    "ocr": {"type": "boolean", "default": False},
                    "ocr_opts": {
                        "type": "object",
                        "description": "{scale, pad, binarize, invert, strip_spaces, lang}",
                    },
                    "note": {"type": "string"},
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["name", "rect"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_queue_add",
            "description": "[write] ジョブキューへコマンドを追加する。",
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
                    "resume_from": {"type": "string"},
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["target", "max_seconds", "allow_input"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_queue_clear",
            "description": "[write] メモリ上ジョブキューの未実行ジョブを消去する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_queue_resume",
            "description": "[write] 異常・手動停止で一時停止したメモリ上ジョブキューを再開する。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_promote",
            "description": "[write] 実験中資産（既定 Packs/_draft/）と任意スクリプトを Packs/<pack_name>/（format: 1）へ昇格する。既存パック上書きは overwrite=true 必須。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "pack_name": {"type": "string", "description": "昇格先パック名"},
                    "version": {"type": "string", "default": "0.1.0"},
                    "author": {"type": "string", "default": "local"},
                    "description": {"type": "string", "default": ""},
                    "kind": {
                        "type": "string",
                        "enum": ["core", "task", "script"],
                        "default": "task",
                    },
                    "entry_source": {
                        "type": "string",
                        "description": "Commands/PythonCommands/ または source_pack 配下の相対/絶対パス（core では省略可）",
                    },
                    "requires": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "source_pack": {"type": "string", "default": "_draft"},
                    "overwrite": {"type": "boolean", "default": False},
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["pack_name"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_control_command",
            "description": "[write] 実行中コマンドの停止・一時停止・再開・リロードを行う。",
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
        {
            "name": "pokecon_blockly_patch",
            "description": "[write] Blockly ワークスペースへ差分パッチ・保存・削除・リネーム・拡張再読込を実行する（action: patch / save / delete / rename / reload_extensions）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "action": {
                        "type": "string",
                        "enum": [
                            "patch",
                            "save",
                            "delete",
                            "rename",
                            "reload_extensions",
                        ],
                    },
                    "scope": {"type": "string", "default": "standalone"},
                    "stem": {"type": "string"},
                    "ops": {"type": "array", "items": {"type": "object"}},
                    "base_revision": {"type": "integer", "minimum": 0},
                    "summary": {"type": "string"},
                    "document": {"type": "object"},
                    "force_overwrite_external": {"type": "boolean", "default": False},
                    "new_scope": {"type": "string"},
                    "new_stem": {"type": "string"},
                    "new_name": {"type": "string"},
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pokecon_blockly_trial",
            "description": "[write] Blockly の試し実行を開始・制御・状態確認する（既定 max_seconds=300、0 で無制限）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": _PROFILE_PROP,
                    "action": {
                        "type": "string",
                        "enum": ["start", "control", "status"],
                    },
                    "scope": {"type": "string", "default": "standalone"},
                    "stem": {"type": "string"},
                    "document": {"type": "object"},
                    "inputs": {"type": "object"},
                    "breakpoints": {"type": "array", "items": {"type": "string"}},
                    "run_to": {"type": "string"},
                    "max_seconds": {
                        "type": "number",
                        "minimum": 0,
                        "default": 300,
                    },
                    "run_id": {"type": "integer", "minimum": 1},
                    "control_action": {
                        "type": "string",
                        "enum": [
                            "pause",
                            "resume",
                            "step",
                            "stop",
                            "breakpoints",
                            "run_to",
                        ],
                    },
                    "since": {"type": "integer", "minimum": 0, "default": 0},
                    "timeout_s": _TIMEOUT_S_PROP,
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    ]


def _direct_input_tools() -> list[dict[str, Any]]:
    """Level 2（--enable-direct-input）: 直接コントローラ入力（偵察・分類 D 用）。"""
    return [
        {
            "name": "pokecon_input_actions",
            "description": "[direct-input] ボタン・十字キー・左右スティックの短い操作列を低遅延に実行する（source='ai_control'）。return_frame=true で操作直後の画像も同時返却する。各ステップに expect_change=true を付けるとサーバ側で画面変化を検証し、変化がなければ自動リトライして steps 結果（attempts/changed）を返す。",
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
            "description": "[direct-input] ttl_ms デッドマンタイマー付きでボタン/十字キー/スティック姿勢を連続保持する（更新途絶で自動解放、省略項目は中立）。",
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
            "description": "[direct-input] 指定姿勢を最大 60 秒間サーバ側で保持し、内部でデッドマンを自動更新してから解放する。別接続の pokecon_input_neutral で即時中断できる。",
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
            "description": "[direct-input] ウェイポイント列（方向/座標/ボタン＋区間時間）をサーバ側で連続再生してから解放する（合計最大 60 秒）。interpolate=true でスティック座標を線形補間でき、別接続の pokecon_input_neutral で即時中断できる。",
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
        enable_direct_input: bool = False,
        enable_gemini: bool = False,
        timeout: float = 5.0,
        log_file: str | None = None,
    ) -> None:
        self._app_dir = Path(app_dir)
        self._default_profile = default_profile
        # 累積階層: Level 2 (--enable-direct-input) ⊃ Level 1 (--enable-write) ⊃ Level 0
        self._enable_direct_input = bool(enable_direct_input)
        self._enable_write = bool(enable_write or enable_direct_input)
        self._enable_gemini = bool(enable_gemini)
        self._timeout = float(timeout)
        self._log_file = (
            log_file if log_file is not None else os.environ.get("POKECON_MCP_LOG")
        )
        self._clients: dict[str, tuple[str, str, ControlClient]] = {}
        self._clients_lock = threading.Lock()
        self._trace_lock = threading.Lock()

    def _emit_trace(
        self,
        *,
        tool: str,
        elapsed_ms: float,
        is_error: bool,
        error_code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        target = (self._log_file or "").strip()
        if not target:
            return
        rec: dict[str, Any] = {
            "ts": round(time.time(), 3),
            "tool": tool,
            "elapsed_ms": round(elapsed_ms, 2),
            "is_error": is_error,
        }
        if error_code:
            rec["error_code"] = error_code
        if request_id:
            rec["request_id"] = request_id
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        try:
            with self._trace_lock:
                if target.lower() == "stderr":
                    sys.stderr.write(line)
                    sys.stderr.flush()
                else:
                    p = Path(target)
                    p.parent.mkdir(parents=True, exist_ok=True)
                    with p.open("a", encoding="utf-8") as fh:
                        fh.write(line)
        except OSError:
            pass

    def close(self) -> None:
        with self._clients_lock:
            for _origin, _token, client in self._clients.values():
                client.close()
            self._clients.clear()

    def list_tools(self) -> list[dict[str, Any]]:
        tools = _read_tools()
        if self._enable_gemini:
            tools.extend(_gemini_tools())
        if self._enable_write:
            tools.extend(_write_tools())
        if self._enable_direct_input:
            tools.extend(_direct_input_tools())
        return tools

    def _get_client(
        self, profile: str | None, *, refresh: bool = False
    ) -> ControlClient:
        eff_profile = profile if profile else self._default_profile
        cache_key = normalize_profile_key(eff_profile) if eff_profile else "__auto__"
        with self._clients_lock:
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

    def _extract_req_id(self, res: dict[str, Any]) -> str | None:
        for block in res.get("content") or ():
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            try:
                parsed_meta = json.loads(str(block.get("text", "")))
                if isinstance(parsed_meta, dict) and parsed_meta.get("request_id"):
                    return str(parsed_meta["request_id"])
            except (json.JSONDecodeError, TypeError):
                continue
        return None

    def _run_offline_replay(self, args: dict[str, Any]) -> dict[str, Any]:
        from pokecon.runtime.replay import evaluate_replay_frames, load_replay_source

        frames_dir = str(args.get("frames_dir", "") or "").strip()
        if not frames_dir:
            return {
                "content": [
                    _text_block(
                        {"code": "invalid_request", "message": "frames_dir は必須です"}
                    )
                ],
                "isError": True,
            }
        try:
            fps_arg = float(args.get("fps", 2.0))
            start_arg = float(args.get("start_s", 0.0))
            duration_raw = args.get("duration_s")
            duration_arg = float(duration_raw) if duration_raw is not None else None
            max_frames_raw = args.get("max_frames", 300)
            max_frames_arg = int(max_frames_raw) if max_frames_raw is not None else None
            loaded = load_replay_source(
                frames_dir,
                fps=fps_arg,
                start_s=start_arg,
                duration_s=duration_arg,
                max_frames=max_frames_arg,
            )
            pack_arg = str(args["pack"]).strip() if args.get("pack") else None
            res_rep = evaluate_replay_frames(
                loaded, app_dir=self._app_dir, pack=pack_arg
            )
            return {"content": [_text_block(res_rep)], "isError": False}
        except Exception as exc:
            return {
                "content": [_text_block({"code": "replay_error", "message": str(exc)})],
                "isError": True,
            }

    def _call_with_client(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        profile = str(args["profile"]) if args.get("profile") else None
        if name == "pokecon_instances":
            recs = list_discoveries(self._app_dir, prune_stale=True)
            return {
                "content": [_text_block([r.to_public_dict() for r in recs])],
                "isError": False,
            }

        if name == "pokecon_replay":
            t0_r = time.monotonic()
            rep_res = self._run_offline_replay(args)
            self._emit_trace(
                tool=name,
                elapsed_ms=(time.monotonic() - t0_r) * 1000.0,
                is_error=bool(rep_res.get("isError")),
            )
            return rep_res

        readonly_names = {
            "pokecon_state",
            "pokecon_commands",
            "pokecon_logs",
            "pokecon_request_status",
            "pokecon_wait",
            "pokecon_report",
            "pokecon_queue_list",
            "pokecon_describe",
            "pokecon_frame",
            "pokecon_record_frames",
            "pokecon_vision_template",
            "pokecon_vision_template_multi",
            "pokecon_vision_hsv",
            "pokecon_blockly_read",
        }
        gemini_names = {"pokecon_vision_gemini"}
        write_names = {
            "pokecon_input_neutral",
            "pokecon_log_write",
            "pokecon_template_add",
            "pokecon_region_add",
            "pokecon_queue_add",
            "pokecon_queue_clear",
            "pokecon_queue_resume",
            "pokecon_promote",
            "pokecon_run_command",
            "pokecon_control_command",
            "pokecon_blockly_patch",
            "pokecon_blockly_trial",
        }
        direct_input_names = {
            "pokecon_input_actions",
            "pokecon_input_posture",
            "pokecon_hold",
            "pokecon_input_trajectory",
        }
        if name in gemini_names and not self._enable_gemini:
            return {
                "content": [
                    _text_block(
                        {
                            "code": "gemini_disabled",
                            "message": "外部 API（Gemini Decision 2）は無効です。利用する場合は pokecon_mcp.py に --enable-gemini を付与してください。",
                        }
                    )
                ],
                "isError": True,
            }
        if (
            name == "pokecon_input_neutral"
            and bool(args.get("all", False))
            and not self._enable_direct_input
        ):
            return {
                "content": [
                    _text_block(
                        {
                            "code": "direct_input_disabled",
                            "message": "all=true による全所有者強制解放は --enable-direct-input 時のみ許可されます。Level 1 では all=false を使用してください。",
                        }
                    )
                ],
                "isError": True,
            }
        if name in direct_input_names and not self._enable_direct_input:
            return {
                "content": [
                    _text_block(
                        {
                            "code": "direct_input_disabled",
                            "message": "直接入力は無効です。通常は pokecon_run_command を使ってください。直接入力が本当に必要な場合のみ pokecon_mcp.py に --enable-direct-input を付与してください。",
                        }
                    )
                ],
                "isError": True,
            }
        if name in write_names and not self._enable_write:
            return {
                "content": [
                    _text_block(
                        {
                            "code": "write_disabled",
                            "message": "書き込み/ジョブ制御ツールを使うには pokecon_mcp.py を --enable-write 付きで起動してください",
                        }
                    )
                ],
                "isError": True,
            }
        if (
            name not in readonly_names
            and name not in gemini_names
            and name not in write_names
            and name not in direct_input_names
        ):
            return {
                "content": [
                    _text_block(
                        {"code": "unknown_tool", "message": f"未知のツール: {name}"}
                    )
                ],
                "isError": True,
            }

        # 外部課金 API（gemini）は二重課金防止のため自動リトライしない
        is_retryable_read = name in readonly_names
        t0 = time.monotonic()
        for attempt in range(2 if is_retryable_read else 1):
            try:
                client = self._get_client(profile, refresh=attempt > 0)
                res = self._invoke_tool(client, name, args)
                req_id = self._extract_req_id(res)
                self._emit_trace(
                    tool=name,
                    elapsed_ms=(time.monotonic() - t0) * 1000.0,
                    is_error=bool(res.get("isError")),
                    request_id=req_id,
                )
                return res
            except ControlApiError as exc:
                if (
                    is_retryable_read
                    and attempt == 0
                    and exc.code in ("connection_error", "unauthorized")
                ):
                    continue
                if exc.code in ("connection_error", "unauthorized"):
                    eff_profile = profile if profile else self._default_profile
                    cache_key = (
                        normalize_profile_key(eff_profile)
                        if eff_profile
                        else "__auto__"
                    )
                    with self._clients_lock:
                        old = self._clients.pop(cache_key, None)
                    if old is not None:
                        old[2].close()
                err_obj: dict[str, Any] = {"code": exc.code, "message": str(exc)}
                if exc.details:
                    err_obj["details"] = exc.details
                self._emit_trace(
                    tool=name,
                    elapsed_ms=(time.monotonic() - t0) * 1000.0,
                    is_error=True,
                    error_code=exc.code,
                    request_id=(
                        str(exc.details["request_id"])
                        if exc.details and exc.details.get("request_id")
                        else None
                    ),
                )
                return {"content": [_text_block(err_obj)], "isError": True}
        return {
            "content": [
                _text_block({"code": "failed", "message": "呼出に失敗しました"})
            ],
            "isError": True,
        }

    def _invoke_read_simple(
        self, client: ControlClient, name: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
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
        if name == "pokecon_request_status":
            req_id_arg = str(args["id"]).strip() if args.get("id") else None
            return {
                "content": [_text_block(client.requests(request_id=req_id_arg))],
                "isError": False,
            }
        if name == "pokecon_wait":
            data_w = client.wait(
                job_id=str(args["job_id"]).strip() if args.get("job_id") else None,
                cursor=int(args.get("cursor", 0)),
                on=str(args["on"]).strip() if args.get("on") else None,
                timeout_s=float(args.get("timeout_s", 25.0)),
            )
            return {"content": [_text_block(data_w)], "isError": False}
        if name == "pokecon_report":
            data_rep = client.report(
                run_id=str(args["run_id"]).strip() if args.get("run_id") else None,
                sections=str(args["sections"]).strip()
                if args.get("sections")
                else None,
                table=str(args["table"]).strip() if args.get("table") else None,
                limit=int(args.get("limit", 20)),
            )
            return {"content": [_text_block(data_rep)], "isError": False}
        if name == "pokecon_queue_list":
            return {"content": [_text_block(client.queue_list())], "isError": False}
        if name == "pokecon_describe":
            data_desc = client.describe(
                pack=str(args["pack"]).strip() if args.get("pack") else None,
                regions=str(args["regions"]).strip() if args.get("regions") else None,
            )
            return {"content": [_text_block(data_desc)], "isError": False}
        if name == "pokecon_record_frames":
            from pokecon.runtime.replay import record_frames_from_getter

            duration_s = float(args.get("duration_s", 5.0))
            if not (0.1 <= duration_s <= 60.0):
                return {
                    "content": [
                        _text_block(
                            {
                                "code": "invalid_request",
                                "message": "duration_s は 0.1〜60.0 秒の範囲で指定してください",
                            }
                        )
                    ],
                    "isError": True,
                }
            max_frames = int(args.get("max_frames", 120))
            if not (1 <= max_frames <= 300):
                return {
                    "content": [
                        _text_block(
                            {
                                "code": "invalid_request",
                                "message": "max_frames は 1〜300 の範囲で指定してください",
                            }
                        )
                    ],
                    "isError": True,
                }
            fps = float(args.get("fps", 2.0))
            fmt = str(args.get("fmt", "png"))
            max_width_raw = args.get("max_width")
            max_width = int(max_width_raw) if max_width_raw is not None else None
            out_raw = str(args.get("out_dir", "") or "").strip()
            out_dir = (
                Path(out_raw)
                if out_raw
                else self._app_dir
                / "Captures"
                / f"replay_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            )

            def _fetch_frame() -> bytes:
                raw, _hdrs = client.frame(fmt=fmt, max_width=max_width)
                return raw

            rec_res = record_frames_from_getter(
                _fetch_frame,
                out_dir,
                duration_s=duration_s,
                fps=fps,
                max_frames=max_frames,
                fmt=fmt,
            )
            return {"content": [_text_block(rec_res)], "isError": False}
        return None

    def _invoke_vision_tool(
        self, client: ControlClient, name: str, args: dict[str, Any]
    ) -> dict[str, Any] | None:
        if name == "pokecon_vision_template":
            t_payload: dict[str, Any] = {
                "kind": "template",
                "template": args["template"],
                "threshold": float(args.get("threshold", 0.7)),
                "use_gray": bool(args.get("use_gray", True)),
                "crop": args.get("crop"),
            }
            if args.get("pack"):
                t_payload["pack"] = str(args["pack"]).strip()
            return {
                "content": [_text_block(client.vision_eval(t_payload))],
                "isError": False,
            }
        if name == "pokecon_vision_template_multi":
            tm_payload: dict[str, Any] = {
                "kind": "template_multi",
                "templates": list(args["templates"]),
                "threshold": float(args.get("threshold", 0.7)),
                "use_gray": bool(args.get("use_gray", True)),
                "crop": args.get("crop"),
            }
            if args.get("pack"):
                tm_payload["pack"] = str(args["pack"]).strip()
            return {
                "content": [_text_block(client.vision_eval(tm_payload))],
                "isError": False,
            }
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
        if name == "pokecon_vision_gemini":
            g_payload: dict[str, Any] = {
                "kind": "gemini",
                "mode": str(args.get("mode", "yes_no")),
                "question": str(args["question"]),
                "resolution": str(args.get("resolution", "low")),
            }
            for opt_key, cast_fn in (
                ("threshold", float),
                ("choices", list),
                ("min_confidence", float),
                ("legend", dict),
            ):
                if opt_key in args:
                    g_payload[opt_key] = cast_fn(args[opt_key])
            if args.get("crop") is not None:
                g_payload["crop"] = args["crop"]
            res_g = client.vision_eval(
                g_payload, timeout_s=float(args.get("timeout_s", 30.0))
            )
            return {"content": [_text_block(res_g)], "isError": False}
        if name == "pokecon_blockly_read":
            act = str(args["action"])
            if act == "schema":
                return {
                    "content": [
                        _text_block(
                            client.blockly_schema(
                                scope=args.get("scope"),
                                requires=args.get("requires"),
                            )
                        )
                    ],
                    "isError": False,
                }
            if act == "list":
                return {
                    "content": [_text_block(client.blockly_list())],
                    "isError": False,
                }
            if act == "get":
                return {
                    "content": [
                        _text_block(
                            client.blockly_get(
                                str(args["stem"]),
                                scope=str(args.get("scope", "standalone")),
                                prefer_session=bool(args.get("prefer_session", True)),
                            )
                        )
                    ],
                    "isError": False,
                }
            if act == "assets":
                return {
                    "content": [
                        _text_block(
                            client.blockly_assets(
                                pack=args.get("pack"),
                                requires=args.get("requires"),
                            )
                        )
                    ],
                    "isError": False,
                }
            if act == "preview":
                return {
                    "content": [
                        _text_block(
                            client.blockly_preview(
                                dict(args["document"]),
                                debug=bool(args.get("debug", False)),
                            )
                        )
                    ],
                    "isError": False,
                }
            return {
                "content": [
                    _text_block(
                        client.blockly_trial_status(
                            run_id=args.get("run_id"),
                            since=int(args.get("since", 0)),
                        )
                    )
                ],
                "isError": False,
            }
        return None

    def _invoke_tool(
        self, client: ControlClient, name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        simple = self._invoke_read_simple(client, name, args)
        if simple is not None:
            return simple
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
        vis_res = self._invoke_vision_tool(client, name, args)
        if vis_res is not None:
            return vis_res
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
        if name == "pokecon_log_write":
            res_lw = client.write_log(
                str(args["message"]),
                level=str(args.get("level", "info")),
                timeout_s=timeout_s,
            )
            return {"content": [_text_block(res_lw)], "isError": False}
        if name == "pokecon_template_add":
            crop_raw_t = args.get("crop")
            crop_t = (
                tuple(int(v) for v in crop_raw_t)
                if isinstance(crop_raw_t, list) and len(crop_raw_t) == 4
                else None
            )
            res_ta = client.add_template(
                str(args["name"]),
                pack=str(args["pack"]).strip() if args.get("pack") else None,
                crop=crop_t,
                timeout_s=timeout_s,
            )
            return {"content": [_text_block(res_ta)], "isError": False}
        if name == "pokecon_region_add":
            rect_raw_r = args["rect"]
            rect_r = (
                int(rect_raw_r[0]),
                int(rect_raw_r[1]),
                int(rect_raw_r[2]),
                int(rect_raw_r[3]),
            )
            res_ra = client.add_region(
                str(args["name"]),
                rect_r,
                pack=str(args["pack"]).strip() if args.get("pack") else None,
                ocr=bool(args.get("ocr", False)),
                ocr_opts=dict(args["ocr_opts"])
                if isinstance(args.get("ocr_opts"), dict)
                else None,
                note=str(args.get("note", "") or ""),
                timeout_s=timeout_s,
            )
            return {"content": [_text_block(res_ra)], "isError": False}
        if name == "pokecon_queue_add":
            res_qa = client.queue_add(
                str(args["target"]),
                max_seconds=float(args["max_seconds"]),
                allow_input=bool(args.get("allow_input", False)),
                answers=args.get("answers"),
                input_policy=str(args.get("input_policy", "fail")),
                resume_from=str(args["resume_from"]).strip()
                if args.get("resume_from")
                else None,
                timeout_s=timeout_s,
            )
            return {"content": [_text_block(res_qa)], "isError": False}
        if name == "pokecon_queue_clear":
            return {
                "content": [_text_block(client.queue_clear(timeout_s=timeout_s))],
                "isError": False,
            }
        if name == "pokecon_queue_resume":
            return {
                "content": [_text_block(client.queue_resume(timeout_s=timeout_s))],
                "isError": False,
            }
        if name == "pokecon_promote":
            res_pr = client.promote(
                str(args["pack_name"]),
                version=str(args.get("version", "0.1.0")),
                author=str(args.get("author", "local")),
                description=str(args.get("description", "")),
                kind=str(args.get("kind", "task")),
                entry_source=str(args["entry_source"]).strip()
                if args.get("entry_source")
                else None,
                requires=list(args["requires"])
                if isinstance(args.get("requires"), list)
                else None,
                source_pack=str(args.get("source_pack", "_draft")),
                overwrite=bool(args.get("overwrite", False)),
                timeout_s=timeout_s,
            )
            return {"content": [_text_block(res_pr)], "isError": False}
        if name == "pokecon_run_command":
            res_r = client.run_command(
                str(args["target"]),
                max_seconds=float(args["max_seconds"]),
                allow_input=bool(args.get("allow_input", False)),
                answers=args.get("answers"),
                input_policy=str(args.get("input_policy", "fail")),
                resume_from=str(args["resume_from"]).strip()
                if args.get("resume_from")
                else None,
                timeout_s=timeout_s,
            )
            return {"content": [_text_block(res_r)], "isError": False}
        if name == "pokecon_blockly_patch":
            act_p = str(args["action"])
            if act_p == "patch":
                return {
                    "content": [
                        _text_block(
                            client.blockly_patch(
                                str(args["stem"]),
                                list(args.get("ops", [])),
                                int(args.get("base_revision", 0)),
                                scope=str(args.get("scope", "standalone")),
                                summary=str(args.get("summary", "") or ""),
                                timeout_s=timeout_s,
                            )
                        )
                    ],
                    "isError": False,
                }
            if act_p == "save":
                return {
                    "content": [
                        _text_block(
                            client.blockly_save(
                                dict(args["document"]),
                                force_overwrite_external=bool(
                                    args.get("force_overwrite_external", False)
                                ),
                                timeout_s=timeout_s,
                            )
                        )
                    ],
                    "isError": False,
                }
            if act_p == "delete":
                return {
                    "content": [
                        _text_block(
                            client.blockly_delete(
                                str(args["stem"]),
                                scope=str(args.get("scope", "standalone")),
                                timeout_s=timeout_s,
                            )
                        )
                    ],
                    "isError": False,
                }
            if act_p == "rename":
                return {
                    "content": [
                        _text_block(
                            client.blockly_rename(
                                str(args["stem"]),
                                str(args["new_stem"]),
                                old_scope=str(args.get("scope", "standalone")),
                                new_scope=str(
                                    args.get("new_scope")
                                    or args.get("scope", "standalone")
                                ),
                                new_name=args.get("new_name"),
                                force_overwrite_external=bool(
                                    args.get("force_overwrite_external", False)
                                ),
                                timeout_s=timeout_s,
                            )
                        )
                    ],
                    "isError": False,
                }
            return {
                "content": [
                    _text_block(client.blockly_reload_extensions(timeout_s=timeout_s))
                ],
                "isError": False,
            }
        if name == "pokecon_blockly_trial":
            act_t = str(args["action"])
            if act_t == "status":
                return {
                    "content": [
                        _text_block(
                            client.blockly_trial_status(
                                run_id=args.get("run_id"),
                                since=int(args.get("since", 0)),
                            )
                        )
                    ],
                    "isError": False,
                }
            if act_t == "control":
                return {
                    "content": [
                        _text_block(
                            client.blockly_trial_control(
                                str(args.get("control_action", "stop")),
                                run_id=args.get("run_id"),
                                breakpoints=args.get("breakpoints"),
                                run_to=args.get("run_to"),
                                timeout_s=timeout_s,
                            )
                        )
                    ],
                    "isError": False,
                }
            return {
                "content": [
                    _text_block(
                        client.blockly_trial_start(
                            document=args.get("document"),
                            scope=str(args.get("scope", "standalone")),
                            stem=str(args.get("stem", "") or ""),
                            inputs=args.get("inputs"),
                            breakpoints=args.get("breakpoints"),
                            run_to=str(args.get("run_to", "") or ""),
                            max_seconds=float(args.get("max_seconds", 300.0)),
                            timeout_s=timeout_s,
                        )
                    )
                ],
                "isError": False,
            }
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
        help="Level 1: ジョブ実行・キュー・再開・制御・資産登録・promote・ログ書込・中立解放ツール（10 本）を公開する",
    )
    parser.add_argument(
        "--enable-direct-input",
        action="store_true",
        help="Level 2: 直接リアルタイム入力ツール（4 本）も公開する（Level 1 を自動包含）",
    )
    parser.add_argument(
        "--enable-gemini",
        action="store_true",
        help="外部クラウド送信・課金を伴う pokecon_vision_gemini を明示有効化する",
    )
    parser.add_argument(
        "--timeout", type=float, default=5.0, help="HTTP タイムアウト秒（既定: 5.0）"
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="MCP ツール呼び出しトレース JSONL の出力先（stderr 指定可、POKECON_MCP_LOG でも指定可）",
    )
    args = parser.parse_args(argv)

    app_dir = Path(args.app_dir).resolve() if args.app_dir else CONTROLLER_DIR
    server = PokeConMcpServer(
        app_dir=app_dir,
        default_profile=args.profile,
        enable_write=bool(args.enable_write),
        enable_direct_input=bool(args.enable_direct_input),
        enable_gemini=bool(args.enable_gemini),
        timeout=float(args.timeout),
        log_file=args.log_file,
    )
    stdout_lock = threading.Lock()

    def _write_json_line(obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with stdout_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def _dispatch_msg(message: dict[str, Any]) -> None:
        resp = server.handle_message(message)
        if resp is not None:
            _write_json_line(resp)

    try:
        # hold / trajectory / wait 実行中でも緊急 stop / neutral をブロックしないよう並行ディスパッチする
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="pokecon-mcp"
        ) as pool:
            for line in sys.stdin:
                text = line.strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError as exc:
                    _write_json_line(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": f"Parse error: {exc}"},
                        }
                    )
                    continue
                if not isinstance(msg, dict):
                    continue
                pool.submit(_dispatch_msg, msg)
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
