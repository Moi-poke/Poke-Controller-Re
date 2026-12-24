#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Blockly authoring CLI entrypoint (catalog / check / build / patch / render / vision / trial / live)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
CONTROLLER_DIR = ROOT / "SerialController"
for _p in (str(CONTROLLER_DIR), str(TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from blockly_cli.common import EXIT_CHECK, EXIT_OK, EXIT_USAGE  # noqa: E402, F401
from blockly_cli.trial_cmds import _cmd_live, _cmd_trial  # noqa: E402
from blockly_cli.vision_cmds import (  # noqa: E402
    _cmd_color,
    _cmd_frame,
    _cmd_match,
    _cmd_template,
)
from blockly_cli.workspace_cmds import (  # noqa: E402
    _cmd_build,
    _cmd_catalog,
    _cmd_check,
    _cmd_patch,
    _cmd_render,
)


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--app-dir",
        default=None,
        help="アプリのディレクトリ（既定: リポジトリの SerialController/）",
    )
    parser = argparse.ArgumentParser(
        prog="blockly_agent.py",
        description="Blockly のコンパクト仕様から保存物を作る",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    catalog = sub.add_parser(
        "catalog",
        parents=[common],
        help="ブロックの fields / inputs 一覧を出す",
    )
    catalog.add_argument(
        "--format",
        choices=["json", "markdown"],
        default="json",
        help="出力形式（既定: json）",
    )
    catalog.add_argument(
        "--output",
        default=None,
        help="書き出すパス（省略時は標準出力）",
    )

    check = sub.add_parser(
        "check", parents=[common], help="仕様を組み立てて保存前検査を通す"
    )
    check.add_argument(
        "spec", help="コンパクト仕様、または --workspace 時の workspace JSON"
    )
    check.add_argument(
        "--workspace",
        action="store_true",
        help="位置引数を保存済み workspace JSON として検査する（仕様へ逆変換しない）",
    )
    check.add_argument("--json", action="store_true", help="結果を JSON で出す")

    build = sub.add_parser(
        "build", parents=[common], help="仕様から workspace JSON を作る"
    )
    build.add_argument(
        "spec", help="コンパクト仕様、または --workspace 時の workspace JSON"
    )
    build.add_argument(
        "--workspace",
        action="store_true",
        help="位置引数を保存済み workspace JSON として扱う（ID・配置を保持する）",
    )
    build.add_argument(
        "--write",
        action="store_true",
        help="検査後に .py / .blockly.json の対を保存する",
    )
    build.add_argument("--stem", default=None, help="保存名（仕様の stem を上書き）")
    build.add_argument(
        "--overwrite-external",
        action="store_true",
        help="手編集を検出した .py を上書きする（ユーザーの明示許可時だけ）",
    )
    build.add_argument(
        "--expect-current-sha256",
        default=None,
        help="保存済みworkspaceの要約値。違えば上書きしない（同時編集の検出）",
    )
    build.add_argument("--json", action="store_true", help="結果を JSON で出す")

    patch = sub.add_parser(
        "patch",
        parents=[common],
        help="既存workspaceを検証つきで部分編集する",
    )
    patch.add_argument("workspace", help="Blockly の workspace JSON ファイル")
    patch.add_argument(
        "--ops", required=True, help="操作の JSON ファイル（operations 配列）"
    )
    patch.add_argument(
        "--output", default=None, help="編集後workspaceの書き出し先（新規のみ）"
    )
    patch.add_argument(
        "--write",
        action="store_true",
        help="検査後に .py / .blockly.json の対を保存する",
    )
    patch.add_argument("--stem", default=None, help="保存名（--write では必須）")
    patch.add_argument(
        "--expect-current-sha256",
        default=None,
        help="保存済みworkspaceの要約値。違えば上書きしない（同時編集の検出）",
    )
    patch.add_argument(
        "--dry-run", action="store_true", help="書き込まずに結果だけ返す"
    )
    patch.add_argument(
        "--overwrite-external",
        action="store_true",
        help="手編集を検出した .py を上書きする（ユーザーの明示許可時だけ）",
    )
    patch.add_argument("--json", action="store_true", help="結果を JSON で出す")

    live = sub.add_parser(
        "live", help="開いているエディタとライブ編集する（保存はしない）"
    )
    live_sub = live.add_subparsers(dest="live_command", required=True)
    live_status = live_sub.add_parser("status", help="いまのworkspaceと版を読む")
    live_status.add_argument(
        "--server", required=True, help="エディタの接続先（http://127.0.0.1:<port>）"
    )
    live_status.add_argument(
        "--output", default=None, help="workspace をファイルへ書き出す"
    )
    live_status.add_argument("--json", action="store_true", help="結果を JSON で出す")
    live_patch = live_sub.add_parser(
        "patch", help="版を指定してパッチを渡す（保存はしない）"
    )
    live_patch.add_argument(
        "--server", required=True, help="エディタの接続先（http://127.0.0.1:<port>）"
    )
    live_patch.add_argument(
        "--ops", required=True, help="操作の JSON ファイル（operations 配列）"
    )
    live_patch.add_argument(
        "--base-revision", required=True, help="読んだときの revision"
    )
    live_patch.add_argument("--json", action="store_true", help="結果を JSON で出す")

    render = sub.add_parser(
        "render", parents=[common], help="workspace JSON から Python を生成する"
    )
    render.add_argument("workspace", help="Blockly の workspace JSON ファイル")
    render.add_argument("--json", action="store_true", help="結果を JSON で出す")

    trial = sub.add_parser(
        "trial",
        parents=[common],
        help="時間上限つきの試し実行（既定はプレビューだけ）",
    )
    trial.add_argument(
        "spec", help="コンパクト仕様、または --workspace 時の workspace JSON"
    )
    trial.add_argument(
        "--workspace",
        action="store_true",
        help="位置引数を保存済み workspace JSON として扱う",
    )
    trial.add_argument(
        "--server",
        required=True,
        help="エディタの接続先（http://127.0.0.1:<port>）",
    )
    trial.add_argument(
        "--max-seconds",
        type=float,
        required=True,
        help="試し実行の上限秒数（正の有限値）",
    )
    trial.add_argument(
        "--allow-input",
        action="store_true",
        help="ユーザーの許可がある場合だけ本体へ入力送信する",
    )
    trial.add_argument(
        "--expected-sha256",
        default=None,
        help="許可したコードの digest（preview の codeSha256）",
    )
    trial.add_argument(
        "--answers",
        default=None,
        help="実行時引数の JSON ファイル（key → 値）",
    )
    trial.add_argument("--json", action="store_true", help="結果を JSON で出す")

    frame = sub.add_parser(
        "frame",
        parents=[common],
        help="エディタの /frame 画像を1枚保存する",
    )
    frame.add_argument(
        "--server",
        required=True,
        help="エディタの接続先（http://127.0.0.1:<port>）",
    )
    frame.add_argument("--output", required=True, help="保存先 PNG パス")
    frame.add_argument("--json", action="store_true", help="結果を JSON で出す")

    template = sub.add_parser(
        "template",
        parents=[common],
        help="画像からテンプレートを切り出して Template/blockly に保存する",
    )
    template.add_argument("--image", required=True, help="元画像（PNG など）")
    template.add_argument(
        "--name",
        required=True,
        help="保存名（Template/blockly/<名>.png。重複時は _2 を付ける）",
    )
    template.add_argument(
        "--rect",
        nargs=4,
        type=int,
        required=True,
        metavar=("X1", "Y1", "X2", "Y2"),
        help="切出し矩形（実画素。X1<X2 / Y1<Y2）",
    )
    template.add_argument("--json", action="store_true", help="結果を JSON で出す")

    match = sub.add_parser(
        "match",
        parents=[common],
        help="画像内でテンプレートを照合する",
    )
    match.add_argument("--image", required=True, help="照合する画像")
    match.add_argument(
        "--template",
        required=True,
        help="Template/ からの相対名（例: blockly/x.png）",
    )
    match.add_argument(
        "--threshold",
        type=float,
        default=0.7,
        help="一致のしきい値（既定: 0.7）",
    )
    match.add_argument(
        "--gray",
        dest="use_gray",
        action="store_true",
        default=True,
        help="グレースケールで照合する（既定）",
    )
    match.add_argument(
        "--no-gray",
        dest="use_gray",
        action="store_false",
        help="色のまま照合する",
    )
    match.add_argument(
        "--crop",
        nargs=4,
        type=int,
        default=None,
        metavar=("X1", "Y1", "X2", "Y2"),
        help="検索範囲（実画素。省略時は全体）",
    )
    match.add_argument("--preview", default=None, help="確認用 PNG の書き出し先")
    match.add_argument("--json", action="store_true", help="結果を JSON で出す")

    color = sub.add_parser(
        "color",
        parents=[common],
        help="画像内の色の割合を測る",
    )
    color.add_argument("--image", required=True, help="測る画像")
    color.add_argument(
        "--lower",
        nargs=3,
        type=int,
        required=True,
        metavar=("H", "S", "V"),
        help="HSV の下限（H は 0〜179）",
    )
    color.add_argument(
        "--upper",
        nargs=3,
        type=int,
        required=True,
        metavar=("H", "S", "V"),
        help="HSV の上限（H は 0〜179）",
    )
    color.add_argument(
        "--ratio",
        type=float,
        default=0.6,
        help="一致とみなす割合（既定: 0.6）",
    )
    color.add_argument(
        "--crop",
        nargs=4,
        type=int,
        default=None,
        metavar=("X1", "Y1", "X2", "Y2"),
        help="測る範囲（実画素。省略時は全体）",
    )
    color.add_argument("--preview", default=None, help="確認用 PNG の書き出し先")
    color.add_argument("--json", action="store_true", help="結果を JSON で出す")

    return parser


def _configure_utf8_stdio() -> None:
    """Windows の既定コードページ（cp932 等）でも JSON/日本語出力が化けないよう UTF-8 へ揃える。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    args = _build_parser().parse_args(argv)
    if args.command == "catalog":
        return _cmd_catalog(args)
    if args.command == "check":
        return _cmd_check(args)
    if args.command == "build":
        return _cmd_build(args)
    if args.command == "render":
        return _cmd_render(args)
    if args.command == "patch":
        return _cmd_patch(args)
    if args.command == "live":
        return _cmd_live(args)
    if args.command == "trial":
        return _cmd_trial(args)
    if args.command == "frame":
        return _cmd_frame(args)
    if args.command == "template":
        return _cmd_template(args)
    if args.command == "match":
        return _cmd_match(args)
    if args.command == "color":
        return _cmd_color(args)
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
