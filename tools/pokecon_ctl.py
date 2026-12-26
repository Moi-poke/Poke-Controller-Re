#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pokecon_ctl.py - Poke-Controller Re: Local Control API の統一 CLI。

起動中の本体（`--control-api` / `--control-api-write`）に対して、状態・コマンド一覧・
ログ差分・最新フレーム・画像認識評価・コマンド実行/制御・直接リアルタイム入力を行う。

終了コード:
  0: 成功
  1: 実行・通信・API エラー
  2: 引数・使い方エラー
"""

from __future__ import annotations

import argparse
import base64
import importlib
import json
import platform
import sys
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
    VALID_CONTROL_ACTIONS,
    VALID_DIFF_MODES,
    VALID_INPUT_POLICIES,
    VALID_LOG_TABS,
)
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
    code: str,
    message: str,
    as_json: bool,
    exit_code: int = EXIT_ERROR,
    *,
    details: dict[str, Any] | None = None,
) -> int:
    err: dict[str, Any] = {"code": code, "message": message}
    if details:
        err["details"] = details
    _emit({"ok": False, "error": err}, as_json=as_json)
    return exit_code


def _parse_stick_arg(raw: str | None) -> Any:
    """CLI スティック指定（'UP' / 'x,y' / 'angle:mag' / 'angle'）を API 形式へ変換する。"""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if "," in text:
        parts = [p.strip() for p in text.split(",")]
        if len(parts) != 2:
            raise ValueError(
                "スティック座標は x,y 形式で指定してください（例: 128,255）"
            )
        return {"x": int(parts[0]), "y": int(parts[1])}
    if ":" in text:
        parts = [p.strip() for p in text.split(":")]
        if len(parts) != 2:
            raise ValueError("角度指定は angle:mag 形式にしてください（例: 90:1.0）")
        return {"angle": float(parts[0]), "mag": float(parts[1])}
    try:
        return {"angle": float(text), "mag": 1.0}
    except ValueError:
        return text.upper()


def _parse_csv_buttons(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    return [p.strip().upper() for p in raw.split(",") if p.strip()]


def _add_return_frame_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--return-frame",
        action="store_true",
        help="操作直後の最新フレームも応答へ含める",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="--return-frame 時の画像保存先（指定時は base64 を省いてファイルへ保存）",
    )
    parser.add_argument(
        "--format",
        dest="fmt",
        choices=["jpeg", "png"],
        default="jpeg",
        help="--return-frame 時の画像形式（既定: jpeg）",
    )
    parser.add_argument(
        "--max-width",
        type=int,
        default=DEFAULT_RETURN_FRAME_WIDTH,
        help=f"--return-frame 時の最大幅 px（既定: {DEFAULT_RETURN_FRAME_WIDTH}）",
    )
    parser.add_argument(
        "--quality",
        type=int,
        default=DEFAULT_RETURN_FRAME_QUALITY,
        help=f"--return-frame 時の JPEG 品質（既定: {DEFAULT_RETURN_FRAME_QUALITY}）",
    )
    parser.add_argument(
        "--settle-ms",
        type=int,
        default=0,
        help="--return-frame 撮影前の待機ミリ秒（既定: 0）",
    )
    parser.add_argument(
        "--return-frame-diff-crop",
        action="store_true",
        help="操作前フレームとの差分領域だけを切り出して撮影する",
    )
    parser.add_argument(
        "--return-frame-diff-mode",
        choices=list(VALID_DIFF_MODES),
        default="auto",
        help="差分切り出し方式（auto / bbox / primary / tile、既定: auto）",
    )


def _return_frame_spec(args: argparse.Namespace) -> bool | dict[str, Any]:
    if not getattr(args, "return_frame", False):
        return False
    spec: dict[str, Any] = {
        "format": args.fmt,
        "max_width": args.max_width,
        "quality": args.quality,
        "settle_ms": args.settle_ms,
    }
    if getattr(args, "return_frame_diff_crop", False):
        spec["diff_crop"] = True
        diff_mode = getattr(args, "return_frame_diff_mode", "auto")
        if diff_mode and diff_mode != "auto":
            spec["diff_mode"] = diff_mode
    return spec


def _save_inline_frame_if_needed(data: Any, out_raw: str | None) -> None:
    if not out_raw or not isinstance(data, dict):
        return
    frame = data.get("frame")
    if not isinstance(frame, dict) or not frame.get("data_base64"):
        return
    raw_bytes = base64.b64decode(str(frame["data_base64"]))
    out_path = Path(out_raw)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw_bytes)
    frame_meta = {k: v for k, v in frame.items() if k != "data_base64"}
    frame_meta["out"] = str(out_path)
    frame_meta["bytes"] = len(raw_bytes)
    data["frame"] = frame_meta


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
        default=None,
        help="HTTP タイムアウト秒（明示時は短縮値も尊重・省略時は既定 5.0 秒または自動見積り）",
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
    sub.add_parser(
        "doctor",
        parents=[common],
        help="環境・発見ファイル・Control API 応答速度・カメラ/シリアル接続を一括診断する",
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
    frame.add_argument(
        "--diff-crop",
        action="store_true",
        help="前回フレームとの差分領域だけを切り出して保存する（--crop と同時指定不可）",
    )
    frame.add_argument(
        "--diff-reset",
        action="store_true",
        help="前回ベースラインを無視し全体フレームで再初期化する",
    )
    frame.add_argument(
        "--diff-mode",
        choices=list(VALID_DIFF_MODES),
        default="auto",
        help="差分切り出し方式（auto / bbox / primary / tile、既定: auto）",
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

    run_p = sub.add_parser(
        "run",
        parents=[common],
        help="コマンドを時間上限つきで開始する（--control-api-write 必須）",
    )
    run_p.add_argument(
        "target", help="コマンドの表示名（NAME）・クラス名・相対ファイルパスのいずれか"
    )
    run_p.add_argument(
        "--max-seconds",
        type=float,
        required=True,
        help="自動停止までの上限秒数（0.5〜3600）",
    )
    run_p.add_argument(
        "--allow-input",
        action="store_true",
        help="実機へ操作が送られ得るコマンド実行への明示同意フラグ（必須）",
    )
    run_p.add_argument(
        "--answers",
        default=None,
        help='POKECON_INPUTS の実行時引数 JSON ファイルパス（{"key": 値}）',
    )
    run_p.add_argument(
        "--input-policy",
        choices=list(VALID_INPUT_POLICIES),
        default="fail",
        help="未指定の POKECON_INPUTS の扱い（既定: fail / default で既定値採用）",
    )
    run_p.add_argument(
        "--resume-from",
        default=None,
        help="前回 checkpoint.json を引き継ぐ run_id または 'latest'（省略時は新規開始）",
    )

    wait_p = sub.add_parser(
        "wait",
        parents=[common],
        help="ジョブ状態イベントを最大 30 秒待つ（時間切れ時は timed_out=true）",
    )
    wait_p.add_argument("--job-id", default=None, help="待機対象の job_id")
    wait_p.add_argument("--cursor", type=int, default=0, help="開始 cursor")
    wait_p.add_argument(
        "--on",
        default=None,
        help="カンマ区切りイベント種別（例: finished,stopped,error,timeout）",
    )
    wait_p.add_argument(
        "--wait-timeout",
        "--timeout-s",
        dest="wait_timeout",
        type=float,
        default=25.0,
        help="待機上限秒（0〜30、既定: 25）",
    )

    rep_p = sub.add_parser(
        "report",
        parents=[common],
        help="runs/<run_id>/ の構造化レポートまたは直近一覧を取得する",
    )
    rep_p.add_argument(
        "--run-id",
        default=None,
        help="対象 run_id または 'latest'（省略時は一覧）",
    )
    rep_p.add_argument(
        "--sections",
        default=None,
        help="カンマ区切りセクション（summary,records,tables,flags,frames）",
    )
    rep_p.add_argument("--table", default=None, help="テーブル名フィルタ")
    rep_p.add_argument("--limit", type=int, default=20, help="一覧上限件数")

    desc_p = sub.add_parser(
        "describe",
        parents=[common],
        help="最新フレームを scenes/regions/Windows OCR で構造化テキスト要約する",
    )
    desc_p.add_argument(
        "--pack", default=None, help="優先参照パック（省略時は _draft）"
    )
    desc_p.add_argument(
        "--regions", default=None, help="追加で OCR 抽出する領域名（カンマ区切り）"
    )

    tpl_add_p = sub.add_parser(
        "template-add",
        parents=[common],
        help="最新フレーム（または crop）を Packs/<pack or _draft>/Template/ へ登録する",
    )
    tpl_add_p.add_argument("name", help="テンプレート名")
    tpl_add_p.add_argument("--pack", default=None, help="保存先パック名")
    tpl_add_p.add_argument(
        "--crop", nargs=4, type=int, default=None, metavar=("X1", "Y1", "X2", "Y2")
    )

    reg_add_p = sub.add_parser(
        "region-add",
        parents=[common],
        help="領域定義（1280x720 基準 rect）を Packs/<pack or _draft>/regions.yaml へ登録する",
    )
    reg_add_p.add_argument("name", help="領域名")
    reg_add_p.add_argument(
        "--rect", nargs=4, type=int, required=True, metavar=("X1", "Y1", "X2", "Y2")
    )
    reg_add_p.add_argument("--pack", default=None, help="保存先パック名")
    reg_add_p.add_argument("--ocr", action="store_true", help="describe 時に OCR する")
    reg_add_p.add_argument(
        "--ocr-scale",
        type=float,
        default=None,
        help="OCR 拡大倍率（既定 2.0、上限 4.0）",
    )
    reg_add_p.add_argument(
        "--ocr-pad",
        type=int,
        default=None,
        help="OCR 余白ピクセル（既定 16、上限 128）",
    )
    reg_add_p.add_argument(
        "--ocr-binarize", action="store_true", help="OCR 前に大津二値化を行う"
    )
    reg_add_p.add_argument(
        "--ocr-invert", action="store_true", help="OCR 前に白黒反転を行う"
    )
    reg_add_p.add_argument(
        "--no-strip-spaces", action="store_true", help="OCR 出力の空白除去を無効化"
    )
    reg_add_p.add_argument("--ocr-lang", default=None, help="OCR 言語タグ（既定 ja）")
    reg_add_p.add_argument("--note", default="", help="メモ")

    q_p = sub.add_parser("queue", help="メモリ上ジョブキューを操作する")
    qsub = q_p.add_subparsers(dest="queue_action", required=True)
    qsub.add_parser("list", parents=[common], help="キュー一覧を表示")
    qsub.add_parser("clear", parents=[common], help="未実行ジョブを消去")
    qsub.add_parser("resume", parents=[common], help="一時停止したキューを再開")
    qadd = qsub.add_parser("add", parents=[common], help="ジョブをキューへ追加")
    qadd.add_argument("target", help="コマンド名・クラス名・相対パス")
    qadd.add_argument("--max-seconds", type=float, required=True)
    qadd.add_argument("--allow-input", action="store_true")
    qadd.add_argument(
        "--answers", default=None, help="POKECON_INPUTS 回答 JSON ファイル"
    )
    qadd.add_argument("--input-policy", choices=["fail", "default"], default="fail")
    qadd.add_argument("--resume-from", default=None)

    prom_p = sub.add_parser(
        "promote",
        parents=[common],
        help="_draft 資産と任意スクリプトを Packs/<pack_name>/（format: 1）へ昇格する",
    )
    prom_p.add_argument("pack_name", help="昇格先パック名")
    prom_p.add_argument("--version", default="0.1.0")
    prom_p.add_argument("--author", default="local")
    prom_p.add_argument("--description", default="")
    prom_p.add_argument("--kind", choices=["core", "task", "script"], default="task")
    prom_p.add_argument("--entry-source", default=None)
    prom_p.add_argument("--requires", nargs="*", default=None)
    prom_p.add_argument("--source-pack", default="_draft")
    prom_p.add_argument(
        "--overwrite", action="store_true", help="既存パックを上書き許可"
    )

    rep_play_p = sub.add_parser(
        "replay",
        help="静止画連番または動画ファイル（.mp4 等）を Switch なしで検証する（モード A: 認識/M7、モード B: --command 指定）",
    )
    rep_play_p.add_argument(
        "frames_dir",
        help="連番 PNG/JPG が入ったディレクトリ、または動画ファイル（.mp4 等）のパス",
    )
    rep_play_p.add_argument("--pack", default=None, help="優先参照パック名")
    rep_play_p.add_argument(
        "--app-dir", default=None, help="アプリディレクトリ（既定: SerialController/）"
    )
    rep_play_p.add_argument(
        "--fps",
        type=float,
        default=2.0,
        help="動画ファイル入力時のサンプリング FPS（既定: 2.0）",
    )
    rep_play_p.add_argument(
        "--start",
        type=float,
        default=0.0,
        help="動画ファイル入力時の開始秒（既定: 0.0）",
    )
    rep_play_p.add_argument(
        "--duration",
        type=float,
        default=None,
        help="動画ファイル入力時の抽出秒数（省略時は末尾まで）",
    )
    rep_play_p.add_argument(
        "--max-frames",
        type=int,
        default=300,
        help="読み込む最大フレーム数（既定: 300）",
    )
    rep_play_p.add_argument(
        "--command",
        dest="target_command",
        default=None,
        help="モード B: リプレイするモジュール:クラス（例: Commands.PythonCommands.MyCmd:MyCmd）",
    )
    rep_play_p.add_argument("--json", action="store_true", help="JSON で出力")

    rec_frames_p = sub.add_parser(
        "record-frames",
        parents=[common],
        help="実行中アプリの実カメラ画面を連番画像で保存する（そのまま replay へ渡せる）",
    )
    rec_frames_p.add_argument(
        "--out",
        default=None,
        help="保存先ディレクトリ（省略時: SerialController/Captures/replay_<日時>）",
    )
    rec_frames_p.add_argument(
        "--duration",
        type=float,
        default=5.0,
        help="録画秒数（0.1〜300.0、既定: 5.0）",
    )
    rec_frames_p.add_argument(
        "--fps",
        type=float,
        default=2.0,
        help="取得 FPS（0.1〜10.0、既定: 2.0）",
    )
    rec_frames_p.add_argument(
        "--max-frames",
        type=int,
        default=120,
        help="最大フレーム数（1〜600、既定: 120）",
    )
    rec_frames_p.add_argument(
        "--fmt",
        choices=["png", "jpeg"],
        default="png",
        help="保存形式（既定: png）",
    )
    rec_frames_p.add_argument(
        "--max-width",
        type=int,
        default=None,
        help="リサイズ上限幅（px、省略時は原寸）",
    )

    ctrl_p = sub.add_parser(
        "control",
        parents=[common],
        help="実行中コマンドの停止・一時停止・再開・再ロード（--control-api-write 必須）",
    )
    ctrl_p.add_argument(
        "action",
        choices=list(VALID_CONTROL_ACTIONS),
        help="操作種別（stop / pause / resume / reload）",
    )

    inp_p = sub.add_parser(
        "input",
        parents=[common],
        help="直接リアルタイム操作（単発/連続アクション送信・--control-api-write 必須）",
    )
    inp_p.add_argument(
        "--press", default=None, help="同時押しボタン（カンマ区切り 例: A,B）"
    )
    inp_p.add_argument(
        "--hat",
        default=None,
        help="十字キー（TOP / BTM / LEFT / RIGHT / CENTER / 0..8）",
    )
    inp_p.add_argument(
        "--left-stick",
        default=None,
        help="左スティック（UP / x,y / angle:mag 例: 90:0.8）",
    )
    inp_p.add_argument(
        "--right-stick",
        default=None,
        help="右スティック（UP / x,y / angle:mag）",
    )
    inp_p.add_argument(
        "--duration-ms", type=int, default=80, help="押下ミリ秒（既定: 80）"
    )
    inp_p.add_argument(
        "--wait-ms", type=int, default=0, help="解放後の待機ミリ秒（既定: 0）"
    )
    inp_p.add_argument(
        "--expect-change",
        action="store_true",
        help="サーバ側で画面変化を検証し、なければ自動リトライする",
    )
    inp_p.add_argument(
        "--expect-retries",
        type=int,
        default=None,
        help="expect_change 時のリトライ回数（既定: 1）",
    )
    inp_p.add_argument(
        "--verify-settle-ms",
        type=int,
        default=None,
        help="expect_change 時の検証前待機ミリ秒（既定: 350）",
    )
    inp_p.add_argument(
        "--actions-json", default=None, help="アクション配列 JSON 文字列"
    )
    inp_p.add_argument(
        "--actions-file", default=None, help="アクション配列 JSON ファイル"
    )
    inp_p.add_argument(
        "--allow-input",
        action="store_true",
        help="実機への直接入力送信への明示同意フラグ（必須）",
    )
    inp_p.add_argument(
        "--allow-system-buttons",
        action="store_true",
        help="HOME / CAPTURE ボタンの送信を明示許可する",
    )
    _add_return_frame_args(inp_p)

    pos_p = sub.add_parser(
        "posture",
        parents=[common],
        help="デッドマンタイマー付きリアルタイム姿勢保持（--control-api-write 必須）",
    )
    pos_p.add_argument(
        "--ttl-ms", type=int, required=True, help="自動中立までのミリ秒（50〜5000）"
    )
    pos_p.add_argument(
        "--buttons", default=None, help="保持するボタン（カンマ区切り 例: A,ZL）"
    )
    pos_p.add_argument("--hat", default=None, help="十字キー（TOP / CENTER / 0..8 等）")
    pos_p.add_argument(
        "--left-stick", default=None, help="左スティック（UP / x,y / angle:mag）"
    )
    pos_p.add_argument(
        "--right-stick", default=None, help="右スティック（UP / x,y / angle:mag）"
    )
    pos_p.add_argument(
        "--allow-input",
        action="store_true",
        help="実機への直接入力送信への明示同意フラグ（必須）",
    )
    pos_p.add_argument(
        "--allow-system-buttons",
        action="store_true",
        help="HOME / CAPTURE ボタンの送信を明示許可する",
    )
    _add_return_frame_args(pos_p)

    hold_p = sub.add_parser(
        "hold",
        parents=[common],
        help="指定姿勢を最大 60 秒間サーバ側で保持してから解放（neutral で即時中断可）",
    )
    hold_p.add_argument(
        "--duration-ms",
        type=int,
        required=True,
        help="保持時間ミリ秒（1〜60000）",
    )
    hold_p.add_argument(
        "--buttons", default=None, help="保持するボタン（カンマ区切り 例: A,B）"
    )
    hold_p.add_argument(
        "--hat", default=None, help="十字キー（TOP / CENTER / 0..8 等）"
    )
    hold_p.add_argument(
        "--left-stick", default=None, help="左スティック（UP / x,y / angle:mag）"
    )
    hold_p.add_argument(
        "--right-stick", default=None, help="右スティック（UP / x,y / angle:mag）"
    )
    hold_p.add_argument(
        "--allow-input",
        action="store_true",
        help="実機への直接入力送信への明示同意フラグ（必須）",
    )
    hold_p.add_argument(
        "--allow-system-buttons",
        action="store_true",
        help="HOME / CAPTURE ボタンの送信を明示許可する",
    )
    _add_return_frame_args(hold_p)

    traj_p = sub.add_parser(
        "trajectory",
        parents=[common],
        help="ウェイポイント列をサーバ側で連続再生してから解放（neutral で即時中断可）",
    )
    traj_p.add_argument(
        "--waypoints-json", default=None, help="ウェイポイント配列 JSON 文字列"
    )
    traj_p.add_argument(
        "--waypoints-file", default=None, help="ウェイポイント配列 JSON ファイル"
    )
    traj_p.add_argument(
        "--interpolate",
        action="store_true",
        help="隣接ウェイポイント間のスティック座標を線形補間する",
    )
    traj_p.add_argument(
        "--interval-ms",
        type=int,
        default=20,
        help="補間・更新の周期ミリ秒（8〜200、既定: 20）",
    )
    traj_p.add_argument(
        "--allow-input",
        action="store_true",
        help="実機への直接入力送信への明示同意フラグ（必須）",
    )
    traj_p.add_argument(
        "--allow-system-buttons",
        action="store_true",
        help="HOME / CAPTURE ボタンの送信を明示許可する",
    )
    _add_return_frame_args(traj_p)

    neu_p = sub.add_parser(
        "neutral",
        parents=[common],
        help="AI の保持入力を即時中立・解放する（--control-api-write 必須）",
    )
    neu_p.add_argument(
        "--all",
        dest="clear_all",
        action="store_true",
        help="ai_control だけでなく全所有者の押下を中立化する",
    )
    _add_return_frame_args(neu_p)

    blk_p = sub.add_parser("blockly", help="Blockly ワークスペース・試し実行操作")
    bsub = blk_p.add_subparsers(dest="blockly_cmd", required=True)
    bs_schema = bsub.add_parser("schema", parents=[common], help="ブロック定義一覧")
    bs_schema.add_argument("--scope", default="")
    bs_schema.add_argument("--requires", default="")
    bsub.add_parser("list", parents=[common], help="ワークスペース一覧")
    bs_get = bsub.add_parser("get", parents=[common], help="ワークスペース読込")
    bs_get.add_argument("stem")
    bs_get.add_argument("--scope", default="standalone")
    bs_get.add_argument(
        "--disk", action="store_true", help="セッションを無視してディスクから読む"
    )
    bs_assets = bsub.add_parser("assets", parents=[common], help="Pack 資産一覧")
    bs_assets.add_argument("--pack", default="")
    bs_assets.add_argument("--requires", default="")
    bs_prev = bsub.add_parser(
        "preview", parents=[common], help="コード生成・診断プレビュー"
    )
    bs_prev.add_argument("--file", required=True)
    bs_prev.add_argument("--debug", action="store_true")
    bs_patch = bsub.add_parser("patch", parents=[common], help="差分パッチ適用")
    bs_patch.add_argument("stem")
    bs_patch.add_argument("--scope", default="standalone")
    bs_patch.add_argument("--base-rev", type=int, required=True)
    bs_patch.add_argument("--ops-file", required=True)
    bs_patch.add_argument("--summary", default="")
    bs_save = bsub.add_parser("save", parents=[common], help="ワークスペース保存")
    bs_save.add_argument("--file", required=True)
    bs_save.add_argument("--force", action="store_true")
    bs_del = bsub.add_parser("delete", parents=[common], help="ワークスペース削除")
    bs_del.add_argument("stem")
    bs_del.add_argument("--scope", default="standalone")
    bs_ren = bsub.add_parser("rename", parents=[common], help="名前・保存先変更")
    bs_ren.add_argument("old_stem")
    bs_ren.add_argument("new_stem")
    bs_ren.add_argument("--old-scope", default="standalone")
    bs_ren.add_argument("--new-scope", default="standalone")
    bs_ren.add_argument("--new-name", default=None)
    bsub.add_parser("reload-extensions", parents=[common], help="拡張ブロック再読込")
    bs_trial = bsub.add_parser("trial", help="試し実行制御")
    tsub = bs_trial.add_subparsers(dest="trial_cmd", required=True)
    bt_start = tsub.add_parser("start", parents=[common], help="試し実行開始")
    bt_start.add_argument("--stem", default="")
    bt_start.add_argument("--file", default="")
    bt_start.add_argument("--scope", default="standalone")
    bt_start.add_argument("--max-seconds", type=float, default=300.0)
    bt_start.add_argument("--run-to", default="")
    bt_status = tsub.add_parser("status", parents=[common], help="試し実行状態")
    bt_status.add_argument("--run-id", type=int, default=None)
    bt_status.add_argument("--since", type=int, default=0)
    bt_ctrl = tsub.add_parser("control", parents=[common], help="試し実行制御")
    bt_ctrl.add_argument(
        "action",
        choices=["pause", "resume", "step", "stop", "breakpoints", "run_to"],
    )
    bt_ctrl.add_argument("--run-id", type=int, default=None)
    bt_ctrl.add_argument("--run-to", default=None)

    return parser


def _build_actions_from_args(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.actions_file is not None:
        raw_text = Path(args.actions_file).read_text(encoding="utf-8")
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict) and isinstance(parsed.get("actions"), list):
            return list(parsed["actions"])
        if isinstance(parsed, list):
            return list(parsed)
        raise ValueError(
            'actions ファイルは JSON 配列または {"actions": [...]} にしてください'
        )
    if args.actions_json is not None:
        parsed = json.loads(args.actions_json)
        if not isinstance(parsed, list):
            raise ValueError("--actions-json は JSON 配列にしてください")
        return list(parsed)

    step: dict[str, Any] = {
        "duration_ms": int(args.duration_ms),
        "wait_ms": int(args.wait_ms),
    }
    buttons = _parse_csv_buttons(args.press)
    if buttons:
        step["buttons"] = buttons
    if args.hat is not None:
        step["hat"] = int(args.hat) if args.hat.isdigit() else args.hat.upper()
    if args.left_stick is not None:
        step["left_stick"] = _parse_stick_arg(args.left_stick)
    if args.right_stick is not None:
        step["right_stick"] = _parse_stick_arg(args.right_stick)
    if getattr(args, "expect_change", False):
        step["expect_change"] = True
        if args.expect_retries is not None:
            step["expect_retries"] = int(args.expect_retries)
        if args.verify_settle_ms is not None:
            step["verify_settle_ms"] = int(args.verify_settle_ms)
    return [step]


def _dispatch_read_meta(
    client: ControlClient, args: argparse.Namespace
) -> tuple[bool, Any]:
    """読み取り・資産登録系の単純ディスパッチ（_dispatch の複雑度を抑えるため分離）。"""
    cmd = args.command
    if cmd == "health":
        return True, client.health()
    if cmd == "state":
        return True, client.state()
    if cmd == "commands":
        return True, client.commands(tag=args.tag, query=args.q)
    if cmd == "logs":
        return True, client.logs(tab=args.tab, since=args.since, limit=args.limit)
    if cmd == "wait":
        return True, client.wait(
            job_id=args.job_id,
            cursor=args.cursor,
            on=args.on,
            timeout_s=args.wait_timeout,
        )
    if cmd == "report":
        return True, client.report(
            run_id=args.run_id,
            sections=args.sections,
            table=args.table,
            limit=args.limit,
        )
    if cmd == "describe":
        return True, client.describe(pack=args.pack, regions=args.regions)
    if cmd == "template-add":
        crop_t = tuple(args.crop) if args.crop is not None else None
        return True, client.add_template(args.name, pack=args.pack, crop=crop_t)
    if cmd == "region-add":
        ocr_opts: dict[str, Any] | None = None
        if (
            args.ocr_scale is not None
            or args.ocr_pad is not None
            or args.ocr_binarize
            or args.ocr_invert
            or args.no_strip_spaces
            or args.ocr_lang is not None
        ):
            ocr_opts = {}
            if args.ocr_scale is not None:
                ocr_opts["scale"] = float(args.ocr_scale)
            if args.ocr_pad is not None:
                ocr_opts["pad"] = int(args.ocr_pad)
            if args.ocr_binarize:
                ocr_opts["binarize"] = True
            if args.ocr_invert:
                ocr_opts["invert"] = True
            if args.no_strip_spaces:
                ocr_opts["strip_spaces"] = False
            if args.ocr_lang is not None:
                ocr_opts["lang"] = str(args.ocr_lang)
        return True, client.add_region(
            args.name,
            tuple(args.rect),
            pack=args.pack,
            ocr=bool(args.ocr),
            ocr_opts=ocr_opts,
            note=args.note,
        )
    if cmd == "queue":
        if args.queue_action == "list":
            return True, client.queue_list()
        if args.queue_action == "clear":
            return True, client.queue_clear()
        if args.queue_action == "resume":
            return True, client.queue_resume()
        if not args.allow_input:
            raise ValueError("queue add には --allow-input が必要です")
        answers: dict[str, Any] | None = None
        if args.answers:
            answers = json.loads(Path(args.answers).read_text(encoding="utf-8"))
        return True, client.queue_add(
            args.target,
            max_seconds=args.max_seconds,
            allow_input=True,
            answers=answers,
            input_policy=args.input_policy,
            resume_from=args.resume_from,
        )
    if cmd == "promote":
        return True, client.promote(
            args.pack_name,
            version=args.version,
            author=args.author,
            description=args.description,
            kind=args.kind,
            entry_source=args.entry_source,
            requires=args.requires,
            source_pack=args.source_pack,
            overwrite=bool(args.overwrite),
        )
    return False, None


def _dispatch(client: ControlClient, rec_profile: str, args: argparse.Namespace) -> Any:
    handled, meta_res = _dispatch_read_meta(client, args)
    if handled:
        return meta_res
    if args.command == "frame":
        crop_tuple = tuple(args.crop) if args.crop is not None else None
        raw, hdrs = client.frame(
            fmt=args.fmt,
            max_width=args.max_width,
            quality=args.quality,
            crop=crop_tuple,
            diff_crop=bool(args.diff_crop),
            diff_reset=bool(args.diff_reset),
            diff_mode=args.diff_mode,
        )
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        frame_info: dict[str, Any] = {
            "profile": rec_profile,
            "out": str(out_path),
            "bytes": len(raw),
            "format": args.fmt,
            "width": int(hdrs.get("x-frame-width", "0")),
            "height": int(hdrs.get("x-frame-height", "0")),
            "source_width": int(hdrs.get("x-source-width", "0")),
            "source_height": int(hdrs.get("x-source-height", "0")),
            "frame_ts": float(hdrs.get("x-frame-ts", "0")),
        }
        if "x-diff-crop" in hdrs:
            frame_info["diff_crop"] = hdrs.get("x-diff-crop") == "true"
            frame_info["diff_mode"] = hdrs.get("x-diff-mode", "none")
            frame_info["diff_ratio"] = float(hdrs.get("x-diff-ratio", "0"))
            frame_info["diff_area_ratio"] = float(hdrs.get("x-diff-area-ratio", "1"))
            raw_bbox = hdrs.get("x-diff-bbox")
            frame_info["diff_bbox"] = (
                [int(v) for v in raw_bbox.split(",")] if raw_bbox else None
            )
            raw_regions = hdrs.get("x-diff-regions")
            if raw_regions:
                try:
                    frame_info["diff_regions"] = json.loads(raw_regions)
                except json.JSONDecodeError:
                    frame_info["diff_regions"] = []
            raw_tiles = hdrs.get("x-diff-tiles")
            if raw_tiles:
                try:
                    frame_info["diff_tiles"] = json.loads(raw_tiles)
                except json.JSONDecodeError:
                    pass
        return frame_info
    if args.command == "record-frames":
        from pokecon.runtime.replay import record_frames_from_getter

        app_dir = _app_dir(args)
        out_dir = (
            Path(args.out)
            if args.out
            else app_dir
            / "Captures"
            / f"replay_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        )

        def _fetch_frame() -> bytes:
            raw, _hdrs = client.frame(
                fmt=args.fmt,
                max_width=args.max_width,
            )
            return raw

        rec_res = record_frames_from_getter(
            _fetch_frame,
            out_dir,
            duration_s=float(args.duration),
            fps=float(args.fps),
            max_frames=int(args.max_frames),
            fmt=str(args.fmt),
        )
        rec_res["profile"] = rec_profile
        return rec_res
    if args.command == "vision":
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
        return client.vision_eval(payload)
    if args.command == "run":
        answers_dict: dict[str, Any] | None = None
        if args.answers is not None:
            raw_ans = json.loads(Path(args.answers).read_text(encoding="utf-8"))
            if not isinstance(raw_ans, dict):
                raise ValueError("answers ファイルは JSON オブジェクトにしてください")
            answers_dict = raw_ans
        explicit_timeout: float | None = (
            float(args.timeout) if args.timeout is not None else None
        )
        return client.run_command(
            args.target,
            max_seconds=args.max_seconds,
            allow_input=True,
            answers=answers_dict,
            input_policy=args.input_policy,
            resume_from=args.resume_from,
            timeout_s=explicit_timeout,
        )
    explicit_timeout_w: float | None = (
        float(args.timeout) if args.timeout is not None else None
    )
    if args.command == "control":
        return client.control_command(args.action, timeout_s=explicit_timeout_w)
    if args.command == "input":
        actions = _build_actions_from_args(args)
        data = client.input_actions(
            actions,
            allow_input=True,
            allow_system_buttons=bool(args.allow_system_buttons),
            return_frame=_return_frame_spec(args),
            timeout_s=explicit_timeout_w,
        )
        _save_inline_frame_if_needed(data, args.out)
        return data
    if args.command == "posture":
        hat_val: str | int | None = None
        if args.hat is not None:
            hat_val = int(args.hat) if args.hat.isdigit() else args.hat.upper()
        data = client.input_posture(
            ttl_ms=args.ttl_ms,
            allow_input=True,
            buttons=_parse_csv_buttons(args.buttons),
            hat=hat_val,
            left_stick=_parse_stick_arg(args.left_stick),
            right_stick=_parse_stick_arg(args.right_stick),
            allow_system_buttons=bool(args.allow_system_buttons),
            return_frame=_return_frame_spec(args),
            timeout_s=explicit_timeout_w,
        )
        _save_inline_frame_if_needed(data, args.out)
        return data
    if args.command == "hold":
        hat_val_h: str | int | None = None
        if args.hat is not None:
            hat_val_h = int(args.hat) if args.hat.isdigit() else args.hat.upper()
        data = client.input_hold(
            duration_ms=args.duration_ms,
            allow_input=True,
            buttons=_parse_csv_buttons(args.buttons),
            hat=hat_val_h,
            left_stick=_parse_stick_arg(args.left_stick),
            right_stick=_parse_stick_arg(args.right_stick),
            allow_system_buttons=bool(args.allow_system_buttons),
            return_frame=_return_frame_spec(args),
            timeout_s=explicit_timeout_w,
        )
        _save_inline_frame_if_needed(data, args.out)
        return data
    if args.command == "trajectory":
        if args.waypoints_file is not None:
            raw_wp = json.loads(Path(args.waypoints_file).read_text(encoding="utf-8"))
            waypoints = (
                list(raw_wp["waypoints"])
                if isinstance(raw_wp, dict)
                and isinstance(raw_wp.get("waypoints"), list)
                else list(raw_wp)
            )
        elif args.waypoints_json is not None:
            parsed_wp = json.loads(args.waypoints_json)
            if not isinstance(parsed_wp, list):
                raise ValueError("--waypoints-json は JSON 配列にしてください")
            waypoints = list(parsed_wp)
        else:
            raise ValueError(
                "--waypoints-json または --waypoints-file を指定してください"
            )
        data = client.input_trajectory(
            waypoints,
            allow_input=True,
            interpolate=bool(args.interpolate),
            interval_ms=int(args.interval_ms),
            allow_system_buttons=bool(args.allow_system_buttons),
            return_frame=_return_frame_spec(args),
            timeout_s=explicit_timeout_w,
        )
        _save_inline_frame_if_needed(data, args.out)
        return data
    if args.command == "neutral":
        data = client.input_neutral(
            clear_all=bool(args.clear_all),
            return_frame=_return_frame_spec(args),
            timeout_s=explicit_timeout_w,
        )
        _save_inline_frame_if_needed(data, args.out)
        return data
    if args.command == "blockly":
        return _dispatch_blockly(client, args)
    raise LookupError(f"未対応コマンド: {args.command}")


def _dispatch_blockly(client: ControlClient, args: argparse.Namespace) -> Any:
    sub = args.blockly_cmd
    if sub == "schema":
        reqs = [r.strip() for r in str(args.requires).split(",") if r.strip()]
        return client.blockly_schema(scope=args.scope or None, requires=reqs or None)
    if sub == "list":
        return client.blockly_list()
    if sub == "get":
        return client.blockly_get(
            args.stem, scope=args.scope, prefer_session=not args.disk
        )
    if sub == "assets":
        reqs = [r.strip() for r in str(args.requires).split(",") if r.strip()]
        return client.blockly_assets(pack=args.pack or None, requires=reqs or None)
    if sub == "preview":
        doc = json.loads(Path(args.file).read_text(encoding="utf-8"))
        return client.blockly_preview(doc, debug=bool(args.debug))
    if sub == "patch":
        ops = json.loads(Path(args.ops_file).read_text(encoding="utf-8"))
        return client.blockly_patch(
            args.stem,
            ops,
            args.base_rev,
            scope=args.scope,
            summary=args.summary,
        )
    if sub == "save":
        doc = json.loads(Path(args.file).read_text(encoding="utf-8"))
        return client.blockly_save(doc, force_overwrite_external=bool(args.force))
    if sub == "delete":
        return client.blockly_delete(args.stem, scope=args.scope)
    if sub == "rename":
        return client.blockly_rename(
            args.old_stem,
            args.new_stem,
            old_scope=args.old_scope,
            new_scope=args.new_scope,
            new_name=args.new_name,
        )
    if sub == "reload-extensions":
        return client.blockly_reload_extensions()
    if sub == "trial":
        tcmd = args.trial_cmd
        if tcmd == "status":
            return client.blockly_trial_status(run_id=args.run_id, since=args.since)
        if tcmd == "control":
            return client.blockly_trial_control(
                args.action, run_id=args.run_id, run_to=args.run_to
            )
        doc_t = (
            json.loads(Path(args.file).read_text(encoding="utf-8"))
            if args.file
            else None
        )
        return client.blockly_trial_start(
            document=doc_t,
            scope=args.scope,
            stem=args.stem,
            run_to=args.run_to,
            max_seconds=float(args.max_seconds),
        )
    raise LookupError(f"未対応 blockly サブコマンド: {sub}")


def _probe_dependency(mod_name: str) -> dict[str, Any]:
    try:
        mod = importlib.import_module(mod_name)
        ver = str(getattr(mod, "__version__", "") or "installed")
        return {"name": mod_name, "ok": True, "version": ver}
    except Exception as exc:
        return {"name": mod_name, "ok": False, "error": str(exc)}


def _run_doctor(
    app_dir: Path,
    *,
    profile: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """環境・発見ファイル・Local Control API・カメラ/シリアル状態を一括診断する。"""
    checks: list[dict[str, str]] = []

    py_ver = sys.version.split()[0]
    os_info = platform.platform()
    app_exists = app_dir.is_dir()
    checks.append(
        {
            "name": "environment",
            "status": "ok" if app_exists else "fail",
            "detail": (
                f"Python {py_ver} / {os_info} / app_dir={app_dir}"
                if app_exists
                else f"app_dir が見つかりません: {app_dir}"
            ),
        }
    )

    deps = [_probe_dependency(m) for m in ("cv2", "numpy", "PIL", "serial")]
    missing_deps = [d["name"] for d in deps if not d["ok"]]
    dep_summary = ", ".join(
        f"{d['name']}={d['version']}" if d["ok"] else f"{d['name']}=MISSING"
        for d in deps
    )
    checks.append(
        {
            "name": "dependencies",
            "status": "ok" if not missing_deps else "fail",
            "detail": dep_summary,
        }
    )

    records = list_discoveries(app_dir, prune_stale=True) if app_exists else []
    inst_list = [r.to_public_dict() for r in records]
    api_info: dict[str, Any] | None = None

    if not records:
        checks.append(
            {
                "name": "instances",
                "status": "warn",
                "detail": "稼働中の Control API インスタンスがありません（--control-api 付きで本体を起動すると接続診断できます）",
            }
        )
    else:
        checks.append(
            {
                "name": "instances",
                "status": "ok",
                "detail": f"{len(records)} 件稼働中 ("
                + ", ".join(str(r.profile) for r in records)
                + ")",
            }
        )
        try:
            client, rec = ControlClient.from_discovery(
                app_dir, profile=profile, timeout=timeout
            )
            with client:
                t0 = time.monotonic()
                health = client.health()
                latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
                state = client.state()
            mode = str(health.get("mode") or state.get("mode") or "unknown")
            api_info = {
                "profile": rec.profile,
                "origin": rec.origin,
                "latency_ms": latency_ms,
                "mode": mode,
                "health": health,
                "state": state,
            }
            checks.append(
                {
                    "name": "control_api",
                    "status": "ok",
                    "detail": f"profile={rec.profile} mode={mode} latency={latency_ms}ms",
                }
            )

            cam = state.get("camera") if isinstance(state, dict) else None
            if isinstance(cam, dict):
                cam_ok = bool(cam.get("opened", cam.get("connected", False)))
                cam_w = cam.get("width")
                cam_h = cam.get("height")
                cam_res = f"{cam_w}x{cam_h}" if cam_w and cam_h else "サイズ不明"
                checks.append(
                    {
                        "name": "camera",
                        "status": "ok" if cam_ok else "warn",
                        "detail": f"{'接続中' if cam_ok else '未接続'} ({cam_res})",
                    }
                )

            ser = state.get("serial") if isinstance(state, dict) else None
            if isinstance(ser, dict):
                ser_ok = bool(ser.get("opened", ser.get("connected", False)))
                port = ser.get("port") or ser.get("com_port") or "-"
                checks.append(
                    {
                        "name": "serial",
                        "status": "ok" if ser_ok else "warn",
                        "detail": f"{'接続中' if ser_ok else '未接続'} (port={port})",
                    }
                )
        except Exception as exc:
            checks.append(
                {
                    "name": "control_api",
                    "status": "fail",
                    "detail": f"接続・診断に失敗: {exc}",
                }
            )

    statuses = {c["status"] for c in checks}
    overall = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "ok")
    return {
        "overall": overall,
        "python": py_ver,
        "platform": os_info,
        "app_dir": str(app_dir),
        "dependencies": deps,
        "instances": inst_list,
        "control_api": api_info,
        "checks": checks,
    }


def _format_doctor_report(report: dict[str, Any]) -> str:
    tag_map = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
    lines = [
        f"Poke-Controller Re: doctor (overall: {str(report.get('overall', '')).upper()})"
    ]
    for chk in report.get("checks") or ():
        tag = tag_map.get(str(chk.get("status", "")), "INFO")
        lines.append(f"  [{tag}] {chk.get('name', '')}: {chk.get('detail', '')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE

    as_json = bool(args.json)
    app_dir = _app_dir(args)

    if args.command == "replay":
        import importlib

        from pokecon.runtime.replay import (
            evaluate_replay_frames,
            load_replay_source,
            replay_command,
        )

        try:
            loaded = load_replay_source(
                args.frames_dir,
                fps=float(args.fps),
                start_s=float(args.start),
                duration_s=args.duration,
                max_frames=int(args.max_frames)
                if args.max_frames is not None
                else None,
            )
            mod_cls = getattr(args, "target_command", None)
            if mod_cls:
                if ":" not in str(mod_cls):
                    raise ValueError(
                        "--command は 'モジュール:クラス' 形式で指定してください"
                    )
                if str(app_dir) not in sys.path:
                    sys.path.insert(0, str(app_dir))
                mod_name, cls_name = str(mod_cls).split(":", 1)
                mod = importlib.import_module(mod_name)
                cls_obj = getattr(mod, cls_name)
                res_rep = replay_command(
                    cls_obj,
                    [img for _n, img in loaded],
                    app_dir=app_dir,
                    pack=args.pack,
                )
            else:
                res_rep = evaluate_replay_frames(
                    loaded, app_dir=app_dir, pack=args.pack
                )
            _emit({"ok": True, "data": res_rep}, as_json=as_json)
            return 0
        except Exception as exc:
            _emit(
                {
                    "ok": False,
                    "error": {"code": "replay_failed", "message": str(exc)},
                },
                as_json=as_json,
            )
            return 1

    if args.command == "doctor":
        timeout_s = 5.0 if args.timeout is None else float(args.timeout)
        report = _run_doctor(app_dir, profile=args.profile, timeout=timeout_s)
        if as_json:
            _emit({"ok": True, "data": report}, as_json=True)
        else:
            sys.stdout.write(_format_doctor_report(report) + "\n")
        return EXIT_ERROR if report.get("overall") == "fail" else EXIT_OK

    if args.command == "instances":
        records = list_discoveries(app_dir, prune_stale=True)
        _emit(
            {"ok": True, "data": [r.to_public_dict() for r in records]},
            as_json=as_json,
        )
        return EXIT_OK

    if (
        args.command in ("run", "input", "posture", "hold", "trajectory")
        and not args.allow_input
    ):
        return _emit_error(
            "input_not_allowed",
            "実行・直接入力には --allow-input の明示指定が必要です",
            as_json=as_json,
        )

    try:
        client_timeout = 5.0 if args.timeout is None else float(args.timeout)
        client, rec = ControlClient.from_discovery(
            app_dir, profile=args.profile, timeout=client_timeout
        )
    except ValueError as exc:
        return _emit_error("discovery_failed", str(exc), as_json=as_json)

    try:
        with client:
            data = _dispatch(client, rec.profile, args)
    except ControlApiError as exc:
        return _emit_error(exc.code, str(exc), as_json=as_json, details=exc.details)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        code = "invalid_answers_file" if args.command == "run" else "invalid_input"
        return _emit_error(code, str(exc), as_json=as_json, exit_code=EXIT_USAGE)
    except LookupError as exc:
        return _emit_error(
            "unknown_command", str(exc), as_json=as_json, exit_code=EXIT_USAGE
        )
    except OSError as exc:
        return _emit_error(
            "io_error", f"ファイル入出力に失敗しました: {exc}", as_json=as_json
        )

    _emit({"ok": True, "data": data}, as_json=as_json)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
