"""Workspace authoring CLI subcommands (catalog/check/build/patch/render)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pokecon.domain import blockly_headless, inputs as input_specs
from pokecon.runtime import blockly_author, blockly_save, blockly_templates

from blockly_cli.common import (
    EXIT_CHECK,
    EXIT_OK,
    EXIT_USAGE,
    _app_dir,
    _fail,
    _fail_list,
    _failure_exit,
    _node_missing,
    _print_errors,
    _print_json,
    _read_json,
    _revision_problem,
)
from blockly_cli.vision_cmds import _write_new


def _cmd_catalog(args: argparse.Namespace) -> int:
    app_dir = _app_dir(args)
    result = blockly_headless.catalog(app_dir)
    if not result.ok or result.data is None:
        _print_errors(result.errors or ["カタログを取得できませんでした"], [])
        return _failure_exit(result.errors)
    if args.format == "markdown":
        templates = blockly_templates.list_image_templates(app_dir)
        text = blockly_author.catalog_markdown(result.data, templates)
    else:
        text = json.dumps(result.data, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        target = Path(args.output)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8", newline="\n") as fp:
                fp.write(text)
        except OSError as e:
            sys.stderr.write(f"書き出せません: {target}（{e}）\n")
            return EXIT_CHECK
        sys.stderr.write(f"書き出しました: {target}\n")
    else:
        sys.stdout.write(text)
    return EXIT_OK


def _input_declaration(code: str, app_dir: str | Path) -> tuple[Any, list[str]]:
    """生成コードの `POKECON_INPUTS` を読み、宣言と異常を返す。"""
    raw, errors = input_specs.raw_spec_from_code(code)
    if errors:
        return None, errors
    if raw is None:
        return [], []
    _, errors = input_specs.parse_spec(raw, app_dir)
    return raw, errors


def _cmd_check(args: argparse.Namespace) -> int:
    spec, error = _read_json(args.spec)
    if error is not None:
        sys.stderr.write(error + "\n")
        return EXIT_USAGE
    app_dir = _app_dir(args)
    if args.workspace:
        result = blockly_author.check_workspace(spec, app_dir)
    else:
        result = blockly_author.check_spec(spec, app_dir)
    raw_inputs, input_errors = _input_declaration(result.code, app_dir)
    errors = list(result.errors) + input_errors
    if args.json:
        _print_json(
            {
                "ok": result.ok and not input_errors,
                "errors": errors,
                "warnings": result.warnings,
                "stem": result.stem,
                "workspace": result.workspace,
                "workspaceSha256": (
                    blockly_author.workspace_digest(result.workspace)
                    if args.workspace and result.workspace is not None
                    else None
                ),
                "code": result.code,
                "inputs": raw_inputs,
            }
        )
    elif result.ok and not input_errors:
        sys.stdout.write(
            "検査に通りました" + (f": {result.stem}" if result.stem else "") + "\n"
        )
        for warning in result.warnings:
            sys.stderr.write(f"注意: {warning}\n")
    else:
        _print_errors(errors, result.warnings)
    return EXIT_OK if result.ok and not input_errors else _failure_exit(errors)


def _cmd_build(args: argparse.Namespace) -> int:
    spec, error = _read_json(args.spec)
    if error is not None:
        sys.stderr.write(error + "\n")
        return EXIT_USAGE
    app_dir = _app_dir(args)
    if not args.workspace and args.expect_current_sha256 is not None:
        sys.stderr.write(
            "--expect-current-sha256 は --workspace の保存でだけ使えます\n"
        )
        return EXIT_USAGE
    if args.workspace:
        return _build_workspace_command(args, spec, app_dir)
    if args.write:
        stem = args.stem
        if (
            stem is None
            and isinstance(spec, dict)
            and isinstance(spec.get("stem"), str)
        ):
            stem = spec["stem"]
        if not isinstance(stem, str) or not stem.strip():
            sys.stderr.write(
                "保存名（stem）を書いてください（仕様の stem か --stem）\n"
            )
            return EXIT_USAGE
        result = blockly_author.save_spec(spec, app_dir, stem)
        if args.json:
            _print_json(
                {
                    "ok": result.status == "saved",
                    "status": result.status,
                    "message": result.message,
                    "py": result.py_rel,
                    "json": result.json_rel,
                    "errors": result.errors,
                    "warnings": result.warnings,
                }
            )
        else:
            stream = sys.stdout if result.status == "saved" else sys.stderr
            stream.write(result.message + "\n")
        return EXIT_OK if result.status == "saved" else _failure_exit(result.errors)

    catalog = blockly_headless.catalog(app_dir)
    if not catalog.ok or catalog.data is None:
        _print_errors(catalog.errors or ["カタログを取得できませんでした"], [])
        return _failure_exit(catalog.errors)
    built = blockly_author.build_workspace(spec, catalog.data)
    if not built.ok or built.workspace is None:
        _print_errors(built.errors, [*catalog.warnings, *built.warnings])
        return EXIT_CHECK
    if args.json:
        _print_json(
            {
                "ok": True,
                "workspace": built.workspace,
                "warnings": [*catalog.warnings, *built.warnings],
            }
        )
    else:
        sys.stdout.write(
            json.dumps(built.workspace, ensure_ascii=False, indent=2) + "\n"
        )
    return EXIT_OK


def _build_workspace_command(
    args: argparse.Namespace, workspace_json: Any, app_dir: Path
) -> int:
    """既存 workspace を検査し、必要ならそのまま保存する（構造を保つ）。"""
    checked = blockly_author.check_workspace(workspace_json, app_dir)
    if not checked.ok or checked.workspace is None:
        _print_errors(checked.errors, checked.warnings)
        return _failure_exit(checked.errors)
    if not args.write:
        if args.json:
            _print_json(
                {
                    "ok": True,
                    "workspace": checked.workspace,
                    "workspaceSha256": blockly_author.workspace_digest(
                        checked.workspace
                    ),
                    "code": checked.code,
                    "warnings": checked.warnings,
                }
            )
        else:
            sys.stdout.write(
                json.dumps(checked.workspace, ensure_ascii=False, indent=2) + "\n"
            )
        return EXIT_OK
    stem = args.stem
    if not isinstance(stem, str) or not stem.strip():
        sys.stderr.write(
            "保存名（--stem）を書いてください（workspace には stem がありません）\n"
        )
        return EXIT_USAGE
    revision = _revision_problem(args, app_dir, stem, require_existing=False)
    if revision is not None:
        code, message = revision
        return _fail(args, message, code=code)
    if not args.overwrite_external:
        existing = blockly_save.load_blockly(app_dir, stem)
        if existing.status == "ok" and existing.external_edit:
            message = (
                f"{stem}.py は保存時の内容から変わっています（手編集の可能性）。"
                "取り込み方をユーザーへ確認し、明示の許可があるときだけ "
                "--overwrite-external を付けてください。"
            )
            if args.json:
                _print_json(
                    {
                        "ok": False,
                        "status": "failed",
                        "message": message,
                        "errors": [message],
                    }
                )
            else:
                sys.stderr.write(message + "\n")
            return EXIT_CHECK
    result = blockly_author.save_workspace(
        checked.workspace, app_dir, stem, checked=checked
    )
    if args.json:
        _print_json(
            {
                "ok": result.status == "saved",
                "status": result.status,
                "message": result.message,
                "py": result.py_rel,
                "json": result.json_rel,
                "workspaceSha256": blockly_author.workspace_digest(checked.workspace),
                "errors": result.errors,
                "warnings": result.warnings,
            }
        )
    else:
        stream = sys.stdout if result.status == "saved" else sys.stderr
        stream.write(result.message + "\n")
    return EXIT_OK if result.status == "saved" else _failure_exit(result.errors)


def _cmd_patch(args: argparse.Namespace) -> int:
    """既存workspaceを検証つきで部分編集し、必要なら保存する。"""
    if args.dry_run and (args.write or args.output):
        return _fail(
            args,
            "--dry-run は --write / --output と一緒に使えません",
            code=EXIT_USAGE,
        )
    if args.write and args.output:
        return _fail(args, "--write と --output は同時に使えません", code=EXIT_USAGE)
    if args.write and not (isinstance(args.stem, str) and args.stem.strip()):
        return _fail(
            args,
            "保存名（--stem）を書いてください",
            code=EXIT_USAGE,
        )
    if args.expect_current_sha256 is not None and not args.write:
        return _fail(
            args,
            "--expect-current-sha256 は --write と一緒に使ってください",
            code=EXIT_USAGE,
        )
    workspace, error = _read_json(args.workspace)
    if error is not None:
        sys.stderr.write(error + "\n")
        return EXIT_USAGE
    operations, error = _read_json(args.ops)
    if error is not None:
        sys.stderr.write(error + "\n")
        return EXIT_USAGE
    app_dir = _app_dir(args)
    catalog = blockly_headless.catalog(app_dir)
    if not catalog.ok or catalog.data is None:
        errors = catalog.errors or ["カタログを取得できませんでした"]
        return _fail_list(args, errors, code=_failure_exit(errors))
    patched = blockly_author.patch_workspace(workspace, operations, catalog.data)
    if not patched.ok or patched.workspace is None:
        return _fail_list(args, patched.errors or ["操作を適用できませんでした"])
    checked = blockly_author.check_workspace(
        patched.workspace, app_dir, catalog=catalog.data
    )
    if not checked.ok or checked.workspace is None:
        return _fail_list(
            args,
            checked.errors or ["検査に通りませんでした"],
            checked.warnings,
            code=(EXIT_USAGE if _node_missing(checked.errors) else EXIT_CHECK),
        )
    digest = blockly_author.workspace_digest(checked.workspace)
    payload: dict[str, Any] = {
        "ok": True,
        "status": "patched",
        "message": f"{len(patched.changes)} 件の操作を適用しました",
        "workspace": checked.workspace,
        "workspaceSha256": digest,
        "code": checked.code,
        "changes": patched.changes,
        "warnings": [*catalog.warnings, *checked.warnings],
    }
    if args.write:
        revision = _revision_problem(args, app_dir, args.stem, require_existing=True)
        if revision is not None:
            code, message = revision
            return _fail(args, message, code=code)
        if not args.overwrite_external:
            existing = blockly_save.load_blockly(app_dir, args.stem)
            if existing.status == "ok" and existing.external_edit:
                return _fail(
                    args,
                    f"{args.stem}.py は保存時の内容から変わっています（手編集の可能性）。"
                    "取り込み方をユーザーへ確認し、明示の許可があるときだけ "
                    "--overwrite-external を付けてください。",
                )
        result = blockly_author.save_workspace(
            checked.workspace, app_dir, args.stem, checked=checked
        )
        payload.update(
            {
                "ok": result.status == "saved",
                "status": result.status,
                "message": result.message,
                "py": result.py_rel,
                "json": result.json_rel,
                "errors": result.errors,
            }
        )
        if args.json:
            _print_json(payload)
        else:
            stream = sys.stdout if result.status == "saved" else sys.stderr
            stream.write(result.message + "\n")
        return EXIT_OK if result.status == "saved" else _failure_exit(result.errors)
    if args.output:
        text = json.dumps(checked.workspace, ensure_ascii=False, indent=2) + "\n"
        write_error = _write_new(args.output, text.encode("utf-8"))
        if write_error is not None:
            return _fail(args, write_error)
        payload.update(
            {"status": "written", "message": f"書き出しました: {args.output}"}
        )
        if args.json:
            _print_json(payload)
        else:
            sys.stdout.write(payload["message"] + "\n")
        return EXIT_OK
    if args.dry_run or args.json:
        if args.dry_run:
            payload["status"] = "dry_run"
            payload["message"] = (
                f"dry-run: {len(patched.changes)} 件の操作を適用できます"
                "（書き込みません）"
            )
        _print_json(payload)
        return EXIT_OK
    sys.stdout.write(json.dumps(checked.workspace, ensure_ascii=False, indent=2) + "\n")
    return EXIT_OK


def _cmd_render(args: argparse.Namespace) -> int:
    workspace, error = _read_json(args.workspace)
    if error is not None:
        sys.stderr.write(error + "\n")
        return EXIT_USAGE
    result = blockly_author.render_workspace(workspace, _app_dir(args))
    raw_inputs, input_errors = _input_declaration(result.code, _app_dir(args))
    errors = list(result.errors) + input_errors
    if args.json:
        _print_json(
            {
                "ok": result.ok and not input_errors,
                "code": result.code,
                "errors": errors,
                "warnings": result.warnings,
                "inputs": raw_inputs,
            }
        )
    elif result.ok and not input_errors:
        sys.stdout.write(result.code)
    else:
        _print_errors(errors, result.warnings)
    return EXIT_OK if result.ok and not input_errors else _failure_exit(errors)
