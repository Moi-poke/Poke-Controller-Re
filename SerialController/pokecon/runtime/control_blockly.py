#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_blockly.py - Local Control API `/v1/blockly/*` ハンドラ（GUI 非依存）。

`ControlServer`（AI/CLI/MCP 向け）と `:51793` `BlocklyServer`（ブラウザ UI）が
同一の `BlocklyStack`（`singleton.py`）を共有することで、AI パッチや試し実行制御が
開いているブラウザの Working Copy・SSE に即時反映される。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pokecon.domain.blockly.patch import PatchOp
from pokecon.domain.blockly.schema import ScopeSpec, parse_document
from pokecon.domain.control_protocol import ControlOperationError
from pokecon.domain.scene_spec import sanitize_pack_name
from pokecon.runtime.blockly.service import ExternalEditConflictError
from pokecon.runtime.blockly.session import RevisionConflictError
from pokecon.runtime.blockly.singleton import BlocklyStack

#: AI / MCP 経由の試し実行における既定の時間上限（秒）。0 で無制限。
DEFAULT_AI_TRIAL_MAX_SECONDS = 300.0

BLOCKLY_WRITE_ROUTES = frozenset(
    {
        "/v1/blockly/patch",
        "/v1/blockly/save",
        "/v1/blockly/delete",
        "/v1/blockly/rename",
        "/v1/blockly/extensions/reload",
        "/v1/blockly/trial/start",
        "/v1/blockly/trial/control",
    }
)


def _parse_scope(raw: Any) -> ScopeSpec:
    val = str(raw or "standalone").strip()
    if not val or val == "standalone":
        return ScopeSpec(kind="standalone", pack="")
    pname = val.split(":", 1)[1].strip() if val.startswith("pack:") else val
    return ScopeSpec(
        kind="pack", pack=sanitize_pack_name(pname, allow_empty_as_draft=False)
    )


def _parse_patch_ops(raw_ops: Any) -> list[PatchOp]:
    if not isinstance(raw_ops, list):
        raise ValueError("ops は配列で指定してください。")
    out: list[PatchOp] = []
    for item in raw_ops:
        if not isinstance(item, dict):
            raise ValueError("各 patch op はオブジェクトで指定してください。")
        op_kind = str(item.get("op", "") or "").strip()
        if not op_kind:
            raise ValueError("patch op に 'op' がありません。")
        out.append(
            PatchOp(
                op=op_kind,
                block_id=(
                    str(item["blockId"])
                    if item.get("blockId") is not None
                    else (
                        str(item["block_id"])
                        if item.get("block_id") is not None
                        else None
                    )
                ),
                field=str(item["field"]) if item.get("field") is not None else None,
                value=item.get("value"),
                block=(
                    dict(item["block"]) if isinstance(item.get("block"), dict) else None
                ),
                inputs=(
                    list(item["inputs"])
                    if isinstance(item.get("inputs"), list)
                    else None
                ),
                name=str(item["name"]) if item.get("name") is not None else None,
                tags=(
                    [str(t) for t in item["tags"]]
                    if isinstance(item.get("tags"), list)
                    else None
                ),
            )
        )
    return out


def _notify_reload(write_provider: Any) -> None:
    for attr in ("reload_commands", "on_commands_changed"):
        fn = getattr(write_provider, attr, None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass
            return


def handle_blockly_get(
    stack: BlocklyStack,
    route: str,
    params: dict[str, list[str]],
) -> dict[str, Any]:
    """Level 0（読み取り専用）GET `/v1/blockly/*` を処理して data dict を返す。"""
    svc = stack.service
    if route == "/v1/blockly/schema":
        scope_raw = (params.get("scope") or [""])[0].strip()
        req_raw = (params.get("requires") or [""])[0].strip()
        requires = tuple(r.strip() for r in req_raw.split(",") if r.strip())
        if scope_raw:
            try:
                parsed_scope = _parse_scope(scope_raw)
            except (ValueError, TypeError) as exc:
                raise ControlOperationError(
                    "invalid_request", str(exc), status=400
                ) from exc
            return dict(
                svc.extensions.export_catalog(scope=parsed_scope, requires=requires)
            )
        return dict(svc.extensions.export_catalog())
    if route == "/v1/blockly/workspaces":
        return {"workspaces": svc.list_workspaces()}
    if route == "/v1/blockly/workspace":
        scope = (params.get("scope") or ["standalone"])[0]
        stem = (params.get("stem") or [""])[0]
        prefer = (params.get("preferSession") or ["1"])[0] not in ("0", "false")
        try:
            return dict(svc.load_workspace(scope, stem, prefer_session=prefer))
        except FileNotFoundError as exc:
            raise ControlOperationError("not_found", str(exc), status=404) from exc
        except (ValueError, TypeError) as exc:
            raise ControlOperationError(
                "invalid_request", str(exc), status=400
            ) from exc
    if route == "/v1/blockly/assets":
        pack = (params.get("pack") or [""])[0].strip() or None
        req_raw = (params.get("requires") or [""])[0].strip()
        requires = tuple(r.strip() for r in req_raw.split(",") if r.strip())
        return dict(svc.list_pack_assets(pack=pack, requires=requires))
    if route == "/v1/blockly/trial/status":
        raw_rid = (params.get("runId") or [""])[0].strip()
        raw_since = (params.get("since") or ["0"])[0].strip()
        run_id = int(raw_rid) if (raw_rid.isascii() and raw_rid.isdigit()) else None
        since = int(raw_since) if (raw_since.isascii() and raw_since.isdigit()) else 0
        return dict(stack.trial_manager.status(run_id=run_id, since=since))
    raise ControlOperationError(
        "not_found", f"未対応のエンドポイントです: {route}", status=404
    )


def handle_blockly_preview(
    stack: BlocklyStack,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Level 0（副作用なし）POST `/v1/blockly/preview` を処理する。"""
    doc, diags = parse_document(payload.get("document", payload))
    if doc is None:
        raise ControlOperationError(
            "invalid_document",
            diags[0].message if diags else "不正な文書です。",
            status=400,
            details={"diagnostics": [d.to_dict() for d in diags]},
        )
    return dict(
        stack.service.generate_preview(doc, debug=bool(payload.get("debug", False)))
    )


def handle_blockly_write(
    stack: BlocklyStack,
    route: str,
    payload: dict[str, Any],
    *,
    write_provider: Any,
    on_changed: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Level 1（書き込み・実行制御）POST `/v1/blockly/*` を処理する。"""
    svc = stack.service
    try:
        if route == "/v1/blockly/patch":
            scope = payload.get("scope", "standalone")
            stem = str(payload.get("stem", "") or "")
            ops = _parse_patch_ops(payload.get("ops", []))
            base_rev = int(payload.get("baseRevision", 0))
            summary = str(payload.get("summary", "") or "")
            res = svc.patch_workspace(
                scope, stem, ops, base_revision=base_rev, summary=summary
            )
            if not res.get("dirty"):
                if on_changed is not None:
                    on_changed()
                else:
                    _notify_reload(write_provider)
            return dict(res)
        if route == "/v1/blockly/save":
            doc, diags = parse_document(payload.get("document", payload))
            if doc is None:
                raise ControlOperationError(
                    "invalid_document",
                    diags[0].message if diags else "不正な文書です。",
                    status=400,
                    details={"diagnostics": [d.to_dict() for d in diags]},
                )
            res = svc.save_workspace(
                doc,
                force_overwrite_external=bool(
                    payload.get("forceOverwriteExternal", False)
                ),
            )
            if on_changed is not None:
                on_changed()
            else:
                _notify_reload(write_provider)
            return dict(res)
        if route == "/v1/blockly/delete":
            res = svc.delete_workspace(
                payload.get("scope", "standalone"),
                str(payload.get("stem", "") or ""),
            )
            if on_changed is not None:
                on_changed()
            else:
                _notify_reload(write_provider)
            return dict(res)
        if route == "/v1/blockly/rename":
            res = svc.rename_workspace(
                payload.get("oldScope", "standalone"),
                str(payload.get("oldStem", "") or ""),
                payload.get("newScope", "standalone"),
                str(payload.get("newStem", "") or ""),
                new_name=(
                    str(payload["newName"])
                    if payload.get("newName") is not None
                    else None
                ),
                force_overwrite_external=bool(
                    payload.get("forceOverwriteExternal", False)
                ),
            )
            if on_changed is not None:
                on_changed()
            else:
                _notify_reload(write_provider)
            return dict(res)
        if route == "/v1/blockly/extensions/reload":
            return dict(svc.reload_extensions())
        if route == "/v1/blockly/trial/start":
            if stack.record_manager.recording:
                raise ControlOperationError(
                    "recording_busy",
                    "操作の記録中は試し実行できません。先に記録を終了してください。",
                    status=409,
                )
            if "document" in payload and isinstance(payload["document"], dict):
                doc, diags = parse_document(payload["document"])
                if doc is None:
                    raise ControlOperationError(
                        "invalid_document",
                        diags[0].message if diags else "不正な文書です。",
                        status=400,
                        details={"diagnostics": [d.to_dict() for d in diags]},
                    )
            else:
                loaded = svc.load_workspace(
                    payload.get("scope", "standalone"),
                    str(payload.get("stem", "") or ""),
                    prefer_session=True,
                )
                doc, _ = parse_document(loaded["document"])
                if doc is None:
                    raise ControlOperationError(
                        "invalid_document",
                        "ワークスペースを読み込めません。",
                        status=400,
                    )
            raw_bps = payload.get("breakpoints")
            bps = [str(b) for b in raw_bps] if isinstance(raw_bps, list) else None
            # AI/MCP 起点は既定 300 秒（0 指定時のみ無制限）
            raw_ms = payload.get("maxSeconds", DEFAULT_AI_TRIAL_MAX_SECONDS)
            max_seconds = (
                DEFAULT_AI_TRIAL_MAX_SECONDS if raw_ms is None else float(raw_ms)
            )
            return dict(
                stack.trial_manager.start(
                    doc,
                    inputs=(
                        payload.get("inputs")
                        if isinstance(payload.get("inputs"), dict)
                        else {}
                    ),
                    breakpoints=bps,
                    run_to=str(payload.get("runTo", "") or ""),
                    max_seconds=max_seconds,
                )
            )
        if route == "/v1/blockly/trial/control":
            raw_rid = payload.get("runId")
            run_id = (
                int(raw_rid)
                if isinstance(raw_rid, int) and not isinstance(raw_rid, bool)
                else None
            )
            raw_bps = payload.get("breakpoints")
            bps = [str(b) for b in raw_bps] if isinstance(raw_bps, list) else None
            return dict(
                stack.trial_manager.control(
                    action=str(payload.get("action", "") or ""),
                    run_id=run_id,
                    breakpoints=bps,
                    run_to=(
                        str(payload["runTo"])
                        if payload.get("runTo") is not None
                        else None
                    ),
                )
            )
    except ControlOperationError:
        raise
    except ExternalEditConflictError as exc:
        raise ControlOperationError(
            "external_py_modified",
            str(exc),
            status=409,
            details={
                "expectedSha256": exc.expected_sha256,
                "actualSha256": exc.actual_sha256,
            },
        ) from exc
    except RevisionConflictError as exc:
        raise ControlOperationError(
            "revision_conflict",
            str(exc),
            status=409,
            details={"expected": exc.expected, "actual": exc.actual},
        ) from exc
    except FileNotFoundError as exc:
        raise ControlOperationError("not_found", str(exc), status=404) from exc
    except RuntimeError as exc:
        raise ControlOperationError("conflict", str(exc), status=409) from exc
    except (ValueError, TypeError) as exc:
        raise ControlOperationError("invalid_request", str(exc), status=400) from exc
    raise ControlOperationError(
        "not_found", f"未対応のエンドポイントです: {route}", status=404
    )
