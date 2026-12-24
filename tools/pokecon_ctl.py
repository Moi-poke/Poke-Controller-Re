#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pokecon_ctl.py - Poke-Controller Re: Local Control API の統一 CLI。

起動中の本体（`--control-api` 付き）に対して、状態・コマンド一覧・ログ差分・
最新フレーム・画像認識評価を機械可読 JSON で取得する。

終了コード:
  0: 成功
  1: 実行・通信・API エラー
  2: 引数・使い方エラー
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONTROLLER_DIR = ROOT / "SerialController"
if str(CONTROLLER_DIR) not in sys.path:
    sys.path.insert(0, str(CONTROLLER_DIR))

from pokecon.domain.control_protocol import VALID_LOG_TABS  # noqa: E402
from pokecon.runtime.control_client import ControlApiError, ControlClient  # noqa: E402
from pokecon.runtime.control_discovery import list_discoveries  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


def _configure_utf8_stdio() -> None:
    """Windows の既定コードページ（cp932 等）でも JSON/日本語出力が化けないよう UTF-8 へ揃える。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


def _app_dir(args: argparse.Namespace) -> Path:
    raw = getattr(args, "app_dir", None)
    return Path(raw).resolve() if raw else CONTROLLER_DIR


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        if payload.get("ok") is True:
            sys.stdout.write(
                json.dumps(payload.get("data"), ensure_ascii=False, indent=2) + "\n"
            )
        else:
            err = payload.get("error") or {}
            sys.stderr.write(
                f"エラー ({err.get('code', 'error')}): {err.get('message', '')}\n"
            )


def _emit_error(
    code: str, message: str, as_json: bool, exit_code: int = EXIT_ERROR
) -> int:
    _emit({"ok": False, "error": {"code": code, "message": message}}, as_json=as_json)
    return exit_code


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--app-dir",
        default=None,
        help="アプリのディレクトリ（既定: SerialController/）",
    )
    common.add_argument(
        "--profile",
        default=None,
        help="対象プロファイル名（1 件のみ稼働中は省略可）",
    )
    common.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="HTTP タイムアウト秒（既定: 5.0）",
    )
    common.add_argument(
        "--json",
        action="store_true",
        help="結果を統一 JSON エンベロープで標準出力へ出す",
    )

    parser = argparse.ArgumentParser(
        prog="pokecon_ctl.py",
        description="Poke-Controller Re: Local Control API クライアント CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "instances", parents=[common], help="稼働中の Control API インスタンス一覧"
    )
    sub.add_parser("health", parents=[common], help="疎通・稼働時間確認")
    sub.add_parser(
        "state", parents=[common], help="接続・カメラ・実行状態のスナップショット取得"
    )

    cmds = sub.add_parser(
        "commands", parents=[common], help="読込済みコマンド一覧を取得"
    )
    cmds.add_argument("--tag", default=None, help="タグで絞り込む")
    cmds.add_argument("--q", default=None, help="名前・ファイルの部分一致で絞り込む")

    logs = sub.add_parser("logs", parents=[common], help="ログ差分を取得")
    logs.add_argument(
        "--tab",
        choices=list(VALID_LOG_TABS),
        default="main",
        help="ログタブ（main / problem / input）",
    )
    logs.add_argument(
        "--since", type=int, default=0, help="この seq より新しい行のみ取得"
    )
    logs.add_argument("--limit", type=int, default=200, help="最大取得行数（1〜1000）")

    frame = sub.add_parser(
        "frame", parents=[common], help="最新フレームを画像ファイルへ保存"
    )
    frame.add_argument("--out", required=True, help="保存先ファイルパス")
    frame.add_argument(
        "--format",
        dest="fmt",
        choices=["jpeg", "png"],
        default="jpeg",
        help="保存形式（既定: jpeg）",
    )
    frame.add_argument(
        "--max-width", type=int, default=None, help="縮小時の最大幅（px）"
    )
    frame.add_argument("--quality", type=int, default=85, help="JPEG 品質（10〜100）")
    frame.add_argument(
        "--crop",
        nargs=4,
        type=int,
        default=None,
        metavar=("X1", "Y1", "X2", "Y2"),
        help="切り抜き矩形（実画素 x1 y1 x2 y2）",
    )

    vision = sub.add_parser(
        "vision", parents=[common], help="最新フレームに対する認識評価"
    )
    vsub = vision.add_subparsers(dest="vision_kind", required=True)

    v_tpl = vsub.add_parser("template", parents=[common], help="テンプレート照合")
    v_tpl.add_argument("--template", required=True, help="Template/ からの相対パス")
    v_tpl.add_argument(
        "--threshold", type=float, default=0.7, help="一致しきい値（0〜1）"
    )
    v_tpl.add_argument("--no-gray", dest="use_gray", action="store_false", default=True)
    v_tpl.add_argument(
        "--crop", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2")
    )

    v_hsv = vsub.add_parser("hsv", parents=[common], help="HSV 色割合判定")
    v_hsv.add_argument(
        "--lower", nargs=3, type=int, required=True, metavar=("H", "S", "V")
    )
    v_hsv.add_argument(
        "--upper", nargs=3, type=int, required=True, metavar=("H", "S", "V")
    )
    v_hsv.add_argument(
        "--ratio", type=float, default=0.6, help="一致しきい値割合（0〜1）"
    )
    v_hsv.add_argument(
        "--crop", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2")
    )

    v_gem = vsub.add_parser(
        "gemini", parents=[common], help="Gemini Decision 1 画面判定"
    )
    v_gem.add_argument(
        "--mode", choices=["yes_no", "choice", "score"], default="yes_no"
    )
    v_gem.add_argument("--question", required=True, help="判定質問文")
    v_gem.add_argument("--threshold", type=float, default=0.5, help="yes_no のしきい値")
    v_gem.add_argument(
        "--choices", nargs="+", default=None, help="choice モードの選択肢"
    )
    v_gem.add_argument(
        "--resolution", default="low", help="画像解像度（low/medium/high/ultra_high）"
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
        return code

    as_json = bool(args.json)
    app_dir = _app_dir(args)

    if args.command == "instances":
        records = list_discoveries(app_dir, prune_stale=True)
        _emit(
            {"ok": True, "data": [r.to_public_dict() for r in records]},
            as_json=as_json,
        )
        return EXIT_OK

    try:
        client, rec = ControlClient.from_discovery(
            app_dir, profile=args.profile, timeout=float(args.timeout)
        )
    except ValueError as exc:
        return _emit_error("discovery_failed", str(exc), as_json=as_json)

    try:
        if args.command == "health":
            data: Any = client.health()
        elif args.command == "state":
            data = client.state()
        elif args.command == "commands":
            data = client.commands(tag=args.tag, query=args.q)
        elif args.command == "logs":
            data = client.logs(tab=args.tab, since=args.since, limit=args.limit)
        elif args.command == "frame":
            crop_tuple = tuple(args.crop) if args.crop is not None else None
            raw, hdrs = client.frame(
                fmt=args.fmt,
                max_width=args.max_width,
                quality=args.quality,
                crop=crop_tuple,
            )
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw)
            data = {
                "profile": rec.profile,
                "out": str(out_path),
                "bytes": len(raw),
                "format": args.fmt,
                "width": int(hdrs.get("x-frame-width", "0")),
                "height": int(hdrs.get("x-frame-height", "0")),
                "source_width": int(hdrs.get("x-source-width", "0")),
                "source_height": int(hdrs.get("x-source-height", "0")),
                "frame_ts": float(hdrs.get("x-frame-ts", "0")),
            }
        elif args.command == "vision":
            if args.vision_kind == "template":
                payload: dict[str, Any] = {
                    "kind": "template",
                    "template": args.template,
                    "threshold": args.threshold,
                    "use_gray": bool(args.use_gray),
                    "crop": list(args.crop) if args.crop is not None else None,
                }
            elif args.vision_kind == "hsv":
                payload = {
                    "kind": "hsv",
                    "lower": list(args.lower),
                    "upper": list(args.upper),
                    "ratio": args.ratio,
                    "crop": list(args.crop) if args.crop is not None else None,
                }
            else:
                payload = {
                    "kind": "gemini",
                    "mode": args.mode,
                    "question": args.question,
                    "threshold": args.threshold,
                    "choices": args.choices,
                    "resolution": args.resolution,
                }
            data = client.vision_eval(payload)
        else:
            return _emit_error(
                "unknown_command",
                f"未対応コマンド: {args.command}",
                as_json=as_json,
                exit_code=EXIT_USAGE,
            )
    except ControlApiError as exc:
        return _emit_error(exc.code, str(exc), as_json=as_json)
    except OSError as exc:
        return _emit_error(
            "io_error", f"ファイル書き出しに失敗しました: {exc}", as_json=as_json
        )

    _emit({"ok": True, "data": data}, as_json=as_json)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
