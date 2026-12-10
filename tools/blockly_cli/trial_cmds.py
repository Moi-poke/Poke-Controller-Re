"""Trial run & live editor CLI subcommands (trial/live)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from typing import Any

from pokecon.domain import blockly_headless, inputs as input_specs
from pokecon.runtime import blockly_author

from blockly_cli.common import (
    EXIT_CHECK,
    EXIT_OK,
    EXIT_USAGE,
    _app_dir,
    _editor_client,
    _fail,
    _failure_exit,
    _print_errors,
    _print_json,
    _read_json,
)
from blockly_cli.vision_cmds import _write_new

TRIAL_POLL_SECONDS = 0.2
TRIAL_GRACE_SECONDS = 5.0


def _positive_seconds(value: object, label: str) -> float:
    """正の有限秒数を検査する。おかしければ ValueError。"""
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError(f"{label} は正の秒数で書いてください") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"{label} は正の秒数で書いてください")
    return seconds


def _code_digest(code: str) -> str:
    """比較用の要約値。改行はLFへ寄せる（保存層の pySha256 と同じ寄せ方）。"""
    return hashlib.sha256(code.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _merge_logs(logs: list[str], seq: int, raw: object) -> tuple[list[str], int]:
    """状態の logs（[番号, 文] の配列）を差分で取り込む。"""
    if not isinstance(raw, list):
        return logs, seq
    for item in raw:
        if (
            isinstance(item, (list, tuple))
            and len(item) == 2
            and isinstance(item[0], int)
            and isinstance(item[1], str)
        ):
            number, text = item
            if number > seq:
                logs.append(text)
                seq = number
    return logs, seq


def _trial_status(state: dict[str, Any]) -> str:
    """状態を CLI の status へ写す。時間切れは停止より先に見る。"""
    if state.get("timedOut") is True:
        return "timed_out"
    result = state.get("result")
    if result == "完了":
        return "completed"
    if result == "停止":
        return "stopped"
    return "failed"


def _stop_once(client: Any, run_id: int) -> None:
    """自分の runId にだけ停止を1回送る。失敗しても投げない。"""
    try:
        client.control(run_id, "stop")
    except ValueError:
        pass


def _cmd_trial(args: argparse.Namespace) -> int:
    try:
        seconds = _positive_seconds(args.max_seconds, "--max-seconds")
    except ValueError as e:
        return _fail(args, str(e), code=EXIT_USAGE)
    if args.allow_input and not args.expected_sha256:
        return _fail(
            args,
            "--allow-input には --expected-sha256（preview の codeSha256）が必要です",
            code=EXIT_USAGE,
        )
    spec, error = _read_json(args.spec)
    if error is not None:
        sys.stderr.write(error + "\n")
        return EXIT_USAGE
    answers: dict[str, Any] | None = None
    if args.answers:
        loaded, error = _read_json(args.answers)
        if error is not None:
            sys.stderr.write(error + "\n")
            return EXIT_USAGE
        if not isinstance(loaded, dict):
            sys.stderr.write("--answers は key → 値のオブジェクトで書いてください\n")
            return EXIT_USAGE
        answers = loaded
    app_dir = _app_dir(args)
    if args.workspace:
        checked = blockly_author.check_workspace(spec, app_dir)
    else:
        checked = blockly_author.check_spec(spec, app_dir)
    if not checked.ok or checked.workspace is None:
        _print_errors(checked.errors, checked.warnings)
        return _failure_exit(checked.errors)
    generated = blockly_headless.generate_trial(checked.workspace, app_dir)
    if not generated.ok or generated.data is None:
        _print_errors(
            generated.errors or ["試し実行のコードを生成できませんでした"],
            generated.warnings,
        )
        return _failure_exit(generated.errors)
    trial_code = generated.data.get("code")
    if not isinstance(trial_code, str) or not trial_code.strip():
        return _fail(args, "試し実行のコードを生成できませんでした")
    digest = _code_digest(checked.code)
    preview = {
        "status": "preview",
        "codeSha256": digest,
        "code": trial_code,
        "workspace": checked.workspace,
        "server": args.server,
        "maxSeconds": seconds,
    }
    if not args.allow_input:
        if args.json:
            _print_json(preview)
        else:
            sys.stdout.write(trial_code)
            sys.stdout.write(
                f"\n# これはプレビューです（入力は送りません）\n"
                f"# codeSha256: {digest}\n"
                f"# 上限: {seconds:g} 秒 / サーバ: {args.server}\n"
            )
        return EXIT_OK
    expected = str(args.expected_sha256).strip().lower()
    if expected != digest:
        return _fail(
            args,
            "preview の codeSha256 と現在の生成コードが違います。"
            "preview をやり直し、許可したコードを確認してください。",
        )
    return _run_trial(args, trial_code, seconds, digest, answers)


def _run_trial(
    args: argparse.Namespace,
    trial_code: str,
    seconds: float,
    digest: str,
    answers: dict[str, Any] | None = None,
) -> int:
    try:
        client = _editor_client(args.server)
    except ValueError as e:
        return _fail(args, str(e), code=EXIT_USAGE)
    try:
        state = client.state()
    except ValueError as e:
        return _fail(args, str(e))
    capabilities = state.get("capabilities")
    required = {"boundedTrial", "runIdControl"}
    if not isinstance(capabilities, list) or not required <= set(capabilities):
        return _fail(
            args,
            "このエディタは時間上限つき試し実行に対応していません"
            "（本体を更新してから開き直してください）",
        )
    if state.get("available") is not True:
        return _fail(
            args,
            "本体と繋がっていません（保存して本体で実行してください）",
        )
    if state.get("busy") or state.get("otherBusy"):
        return _fail(
            args, "本体で別のコマンドが実行中です（終わってから試してください）"
        )
    trial_specs, spec_errors = input_specs.spec_from_code(trial_code, _app_dir(args))
    if spec_errors:
        return _fail(args, "実行時引数が不正です: " + "; ".join(spec_errors))
    if trial_specs and "inputAnswers" not in set(capabilities):
        return _fail(
            args,
            "このエディタは実行時引数に対応していません"
            "（本体を更新してから開き直してください）",
        )
    try:
        started = client.start_trial(
            trial_code,
            max_seconds=seconds,
            answers=answers,
            input_policy="fail",
        )
    except ValueError as e:
        return _fail(args, f"試し実行を開始できません: {e}")
    if started.get("status") == "input_required":
        required = started.get("inputRequired")
        payload_required: dict[str, Any] = {
            "ok": False,
            "status": "input_required",
            "inputRequired": required if isinstance(required, list) else [],
        }
        if args.json:
            _print_json(payload_required)
        else:
            keys = [
                str(item.get("key", ""))
                for item in payload_required["inputRequired"]
                if isinstance(item, dict)
            ]
            sys.stderr.write(
                "実行時引数が足りません: " + ", ".join(keys) + "\n"
                "`--answers` で値を渡してください\n"
            )
        return EXIT_CHECK
    run_id = started.get("runId")
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0:
        return _fail(
            args,
            "試し実行を開始できません（runId を受け取れませんでした）。"
            "本体側の状態を確認してください。",
        )
    logs: list[str] = []
    seq = 0
    last: dict[str, Any] = {}
    status = "failed"
    deadline = time.monotonic() + seconds + TRIAL_GRACE_SECONDS
    try:
        while True:
            try:
                state = client.state(since=seq)
            except ValueError as e:
                _stop_once(client, run_id)
                return _fail(args, f"試し実行の状態を読めません: {e}")
            if state.get("runId") != run_id:
                status = "superseded"
                break
            logs, seq = _merge_logs(logs, seq, state.get("logs"))
            last = state
            if not state.get("running"):
                status = _trial_status(state)
                break
            if time.monotonic() >= deadline:
                # クライアント側の待ち上限。自分の runId だけを止める。
                _stop_once(client, run_id)
                try:
                    state = client.state(since=seq)
                except ValueError as e:
                    return _fail(args, f"試し実行の状態を読めません: {e}")
                logs, seq = _merge_logs(logs, seq, state.get("logs"))
                last = state
                status = _trial_status(state) if not state.get("running") else "failed"
                break
            time.sleep(TRIAL_POLL_SECONDS)
    except KeyboardInterrupt:
        _stop_once(client, run_id)
        return _fail(args, "試し実行を中断しました（停止を要求しました）")
    payload: dict[str, Any] = {
        "ok": status == "completed",
        "status": status,
        "runId": run_id,
        "result": str(last.get("result", "")),
        "logs": logs,
        "blockId": str(last.get("blockId", "")),
        "error": str(last.get("error", "")),
        "errorBlock": str(last.get("errorBlock", "")),
        "timedOut": bool(last.get("timedOut")),
        "codeSha256": digest,
        "inputs": last.get("inputs", {}),
        "inputSources": last.get("inputSources", {}),
        "inputStatus": str(last.get("inputStatus", "")),
    }
    if args.json:
        _print_json(payload)
    else:
        lines = [f"試し実行: {status}（runId {run_id}）"]
        if payload["result"]:
            lines.append(f"結果: {payload['result']}")
        if payload["error"]:
            lines.append(f"エラー: {payload['error']}")
        if payload["logs"]:
            lines.append("ログ:")
            lines.extend(f"  {text}" for text in payload["logs"])
        stream = sys.stdout if status == "completed" else sys.stderr
        stream.write("\n".join(lines) + "\n")
    return EXIT_OK if status == "completed" else EXIT_CHECK


def _cmd_live(args: argparse.Namespace) -> int:
    """開いているエディタの版を読み、版を指定してパッチを渡す。"""
    try:
        client = _editor_client(args.server)
    except ValueError as e:
        return _fail(args, str(e), code=EXIT_USAGE)
    if args.live_command == "status":
        try:
            payload = client.live_state()
        except ValueError as e:
            return _fail(args, str(e))
        if payload.get("ok") is not True:
            return _fail(args, str(payload.get("message") or "状態を読めません"))
        workspace = payload.get("workspace")
        if args.output and isinstance(workspace, dict):
            text = json.dumps(workspace, ensure_ascii=False, indent=2) + "\n"
            write_error = _write_new(args.output, text.encode("utf-8"))
            if write_error is not None:
                return _fail(args, write_error)
        if args.json:
            _print_json(
                {
                    "ok": True,
                    "revision": payload.get("revision", ""),
                    "dirty": bool(payload.get("dirty")),
                    "workspace": workspace,
                    "output": args.output,
                }
            )
        else:
            sys.stdout.write(
                f"revision: {payload.get('revision', '')}"
                f" / 未保存: {'あり' if payload.get('dirty') else 'なし'}\n"
            )
        return EXIT_OK

    operations, error = _read_json(args.ops)
    if error is not None:
        sys.stderr.write(error + "\n")
        return EXIT_USAGE
    try:
        payload = client.live_patch(operations, args.base_revision)
    except ValueError as e:
        return _fail(args, str(e))
    if payload.get("ok") is True:
        if args.json:
            _print_json(
                {
                    "ok": True,
                    "status": payload.get("status", "applied"),
                    "message": payload.get("message", ""),
                    "revision": payload.get("revision", ""),
                    "workspace": payload.get("workspace"),
                    "changes": payload.get("changes", []),
                    "code": payload.get("code", ""),
                }
            )
        else:
            sys.stdout.write(
                "適用しました（保存はまだです）。"
                f"revision: {payload.get('revision', '')}\n"
            )
        return EXIT_OK
    message = str(payload.get("message") or "適用できませんでした")
    if args.json:
        _print_json(
            {
                "ok": False,
                "status": payload.get("status", "failed"),
                "message": message,
                "revision": payload.get("revision", ""),
                "workspace": payload.get("workspace"),
                "errors": [message],
            }
        )
    else:
        sys.stderr.write(message + "\n")
    return EXIT_CHECK
