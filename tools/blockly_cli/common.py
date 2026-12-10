"""Shared helpers and exit codes for tools/blockly_agent.py."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pokecon.domain import blockly_headless
from pokecon.runtime import blockly_author, blockly_save

ROOT = Path(__file__).resolve().parent.parent.parent
CONTROLLER_DIR = ROOT / "SerialController"

EXIT_OK = 0
EXIT_CHECK = 1
EXIT_USAGE = 2


def _app_dir(args: argparse.Namespace) -> Path:
    value = getattr(args, "app_dir", None)
    return Path(value).resolve() if value else CONTROLLER_DIR


def _read_json(path: str) -> tuple[Any | None, str | None]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")), None
    except OSError as e:
        return None, f"ファイルを読めません: {path}（{e}）"
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return None, f"JSON を読めません: {path}（{e}）"


def _print_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _print_errors(errors: list[str], warnings: list[str]) -> None:
    for warning in warnings:
        sys.stderr.write(f"注意: {warning}\n")
    for error in errors:
        sys.stderr.write(f"- {error}\n")


def _node_missing(errors: list[str]) -> bool:
    return any(blockly_headless.NODE_MISSING_MESSAGE in error for error in errors)


def _failure_exit(errors: list[str]) -> int:
    return EXIT_USAGE if _node_missing(errors) else EXIT_CHECK


def _revision_problem(
    args: argparse.Namespace,
    app_dir: Path,
    stem: str,
    *,
    require_existing: bool,
) -> tuple[int, str] | None:
    """保存済みworkspaceの版が期待と違えば (終了コード, 理由) を返す。

    `--expect-current-sha256` があるときだけ見る。`require_existing` は
    patch のように「既存の続き」を前提にする場合に使う。
    """
    expected = getattr(args, "expect_current_sha256", None)
    if expected is None:
        return None
    value = str(expected).strip().lower()
    if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
        return (EXIT_USAGE, "--expect-current-sha256 は64桁の16進で書いてください")
    current = blockly_save.load_blockly(app_dir, stem)
    if current.status != "ok":
        if require_existing:
            return (
                EXIT_CHECK,
                f"{stem} の保存物がありません（新規保存するなら "
                "--expect-current-sha256 を外してください）",
            )
        return (
            EXIT_CHECK,
            f"{stem} の保存物がありません（--expect-current-sha256 を外すか、"
            "既存名を確認してください）",
        )
    try:
        workspace = json.loads(current.workspace_json)
        actual = blockly_author.workspace_digest(workspace)
    except (json.JSONDecodeError, ValueError) as e:
        return (EXIT_CHECK, f"保存物のworkspaceを読めません: {e}")
    if actual != value:
        return (
            EXIT_CHECK,
            f"{stem} の保存物が変わっています（保存済み {actual} / 期待 {value}）。"
            "最新のworkspaceを読み直してからやり直してください。",
        )
    return None


def _editor_client(origin: str) -> Any:
    """エディタへ繋ぐ薄いクライアントを作る。重い import をここへ閉じ込める。"""
    from pokecon.runtime.blockly_agent_client import EditorClient

    return EditorClient(origin)


def _fail(args: argparse.Namespace, message: str, *, code: int = EXIT_CHECK) -> int:
    """失敗を出して終了コードを返す。--json なら整形 JSON、無ければ stderr。"""
    if getattr(args, "json", False):
        _print_json({"ok": False, "message": message, "errors": [message]})
    else:
        sys.stderr.write(message + "\n")
    return code


def _fail_list(
    args: argparse.Namespace,
    errors: list[str],
    warnings: list[str] | None = None,
    *,
    code: int = EXIT_CHECK,
) -> int:
    """一覧の失敗を、--json なら機械可読で、無ければ stderr で返す。"""
    if getattr(args, "json", False):
        _print_json(
            {
                "ok": False,
                "message": errors[0] if errors else "失敗しました",
                "errors": errors,
            }
        )
    else:
        _print_errors(errors, warnings or [])
    return code
