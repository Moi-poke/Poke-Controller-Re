#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""service.py - Blockly v2 ワークスペース統合サービス（GUI 非依存）。

単独（`Commands/PythonCommands/`）と Pack（`Packs/<pack>/commands/`）の
一覧・読込・保存・削除・コード生成・AI パッチ適用・拡張リロード・パック資産一覧を
単一サービスで提供する。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from loguru import logger
from pokecon.domain import pack_manifest
from pokecon.domain.blockly.codegen import generate_python
from pokecon.domain.blockly.patch import apply_patch
from pokecon.domain.blockly.schema import (
    FORMAT_VERSION,
    V1_REJECT_MESSAGE,
    BlocklyDocument,
    Diagnostic,
    ScopeSpec,
    document_to_dict,
    parse_document,
)
from pokecon.domain.blockly.validator import (
    validate_document,
    validate_generated_code,
    validate_stem,
)
from pokecon.domain.scene_spec import PACKS_DIRNAME, sanitize_pack_name
from pokecon.runtime import command_registry
from pokecon.runtime.blockly.extensions import ExtensionRegistry
from pokecon.runtime.blockly.live_hub import LiveHub
from pokecon.runtime.blockly.session import SessionKey, SessionStore
from pokecon.runtime.scene_evaluator import (
    load_regions,
    load_scenes,
    resolve_pack_roots,
)
from pokecon.runtime.watch_runner import load_watch_rules

_BLOCKLY_SUFFIX = ".blockly.json"
_UNKNOWN_BLOCK_CODE = "unknown_extension_block"


class ExternalEditConflictError(ValueError):
    """`.py` が外部で直接編集されており、確認なしの上書きを拒否した時の例外。"""

    def __init__(
        self,
        *,
        path: Path,
        expected_sha256: str,
        actual_sha256: str,
    ) -> None:
        super().__init__(
            "`.py` が外部で直接編集されています。Blockly から保存すると上書きされます。"
        )
        self.path = path
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    return _sha256_bytes(path.read_bytes())


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_b2_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _scope_key(scope: ScopeSpec, stem: str) -> SessionKey:
    return (scope.kind, scope.pack if scope.kind == "pack" else "", stem)


def _normalize_scope(scope: ScopeSpec | str | None) -> ScopeSpec:
    if isinstance(scope, ScopeSpec):
        if scope.kind == "pack":
            safe_pack = sanitize_pack_name(scope.pack, allow_empty_as_draft=False)
            return ScopeSpec(kind="pack", pack=safe_pack)
        return ScopeSpec(kind="standalone", pack="")
    raw = str(scope or "standalone").strip()
    if not raw or raw == "standalone":
        return ScopeSpec(kind="standalone", pack="")
    if raw.startswith("pack:"):
        pack_name = raw.split(":", 1)[1].strip()
        safe_pack = sanitize_pack_name(pack_name, allow_empty_as_draft=False)
        return ScopeSpec(kind="pack", pack=safe_pack)
    safe_pack = sanitize_pack_name(raw, allow_empty_as_draft=False)
    return ScopeSpec(kind="pack", pack=safe_pack)


def _dedupe_diagnostics(diags: Sequence[Diagnostic]) -> list[Diagnostic]:
    """同一内容の診断（level/code/message/block_id）を順序維持で重複除去する。"""
    seen: set[tuple[str, str, str, str | None]] = set()
    unique: list[Diagnostic] = []
    for d in diags:
        key = (d.level, d.code, d.message, d.block_id)
        if key in seen:
            continue
        seen.add(key)
        unique.append(d)
    return unique


class BlocklyService:
    """Blockly v2 の保存・読込・検証・コード生成・AI パッチ統括サービス。"""

    def __init__(
        self,
        app_dir: str | Path,
        *,
        extensions: ExtensionRegistry | None = None,
        sessions: SessionStore | None = None,
        live_hub: LiveHub | None = None,
    ) -> None:
        self._app_dir = Path(app_dir)
        self._io_lock = threading.RLock()
        self.live_hub = live_hub if live_hub is not None else LiveHub()
        self.extensions = (
            extensions if extensions is not None else ExtensionRegistry(self._app_dir)
        )
        self.sessions = (
            sessions if sessions is not None else SessionStore(live_hub=self.live_hub)
        )

    @property
    def app_dir(self) -> Path:
        return self._app_dir

    def _resolve_dir(self, scope: ScopeSpec) -> Path:
        if scope.kind == "pack":
            safe_pack = sanitize_pack_name(scope.pack, allow_empty_as_draft=False)
            packs_root = (self._app_dir / PACKS_DIRNAME).resolve()
            target = (packs_root / safe_pack / "commands").resolve()
            if not target.is_relative_to(packs_root):
                raise ValueError(f"不正なパック保存先です: {scope.pack!r}")
            return target
        base = (self._app_dir / "Commands" / "PythonCommands").resolve()
        return base

    def _resolve_paths(self, scope: ScopeSpec, stem: str) -> tuple[Path, Path]:
        clean_stem = str(stem or "").strip()
        stem_diags = validate_stem(clean_stem)
        if stem_diags:
            raise ValueError(stem_diags[0].message)
        folder = self._resolve_dir(scope)
        json_path = folder / f"{clean_stem}{_BLOCKLY_SUFFIX}"
        py_path = folder / f"{clean_stem}.py"
        for p in (json_path, py_path):
            if p.is_symlink():
                raise ValueError(f"シンボリックリンクは扱えません: {p.name}")
            if not p.resolve().is_relative_to(folder):
                raise ValueError(f"許可されたディレクトリ外のパスです: {p.name}")
        return json_path, py_path

    def _sync_pack_manifest_command(self, scope: ScopeSpec, stem: str) -> None:
        if scope.kind != "pack":
            return
        pack_dir = self._app_dir / PACKS_DIRNAME / scope.pack
        if not pack_dir.is_dir():
            raise ValueError(f"保存先パックが見つかりません: {scope.pack}")
        mf_path = pack_dir / pack_manifest.MANIFEST_FILENAME
        if not mf_path.is_file() or mf_path.is_symlink():
            return
        try:
            data = json.loads(mf_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning(f"pokecon.json を更新できません: {mf_path} ({exc})")
            return
        if not isinstance(data, dict):
            return
        cmd_rel = f"{stem}.py"
        raw_cmds = data.get("commands")
        if isinstance(raw_cmds, list):
            cmds = [str(c) for c in raw_cmds if str(c).strip()]
        else:
            # 旧 entry のみを持つ manifest は既存コマンドを消失させないよう引き継ぐ
            cmds = []
            old_entry = str(data.get("entry", "") or "").strip()
            if old_entry:
                cmds.append(old_entry)
        changed = False
        if cmd_rel not in cmds:
            cmds.append(cmd_rel)
            changed = True
        if data.get("commands") != cmds:
            data["commands"] = cmds
            changed = True
        if "entry" in data and not data["entry"]:
            data.pop("entry", None)
            changed = True
        if changed:
            _atomic_write_text(
                mf_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            )

    def _remove_pack_manifest_command(self, scope: ScopeSpec, stem: str) -> None:
        if scope.kind != "pack":
            return
        mf_path = (
            self._app_dir / PACKS_DIRNAME / scope.pack / pack_manifest.MANIFEST_FILENAME
        )
        if not mf_path.is_file() or mf_path.is_symlink():
            return
        try:
            data = json.loads(mf_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        cmd_rel = f"{stem}.py"
        raw_cmds = data.get("commands")
        if isinstance(raw_cmds, list) and cmd_rel in raw_cmds:
            data["commands"] = [c for c in raw_cmds if c != cmd_rel]
            _atomic_write_text(
                mf_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            )

    def _inspect_entry(self, fp: Path, scope: ScopeSpec) -> dict[str, Any]:
        stem = fp.name[: -len(_BLOCKLY_SUFFIX)]
        entry: dict[str, Any] = {
            "stem": stem,
            "name": stem,
            "scope": scope.to_dict(),
            "format": None,
            "legacyV1": False,
            "tags": [],
        }
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            entry["error"] = f"読込失敗: {exc}"
            return entry
        if not isinstance(raw, dict):
            entry["error"] = "JSON オブジェクトではありません"
            return entry
        fmt = raw.get("format")
        entry["format"] = fmt
        if fmt != FORMAT_VERSION:
            entry["legacyV1"] = True
            entry["name"] = str(raw.get("name", "") or stem)
            return entry
        meta = raw.get("meta")
        if isinstance(meta, dict):
            entry["name"] = str(meta.get("name", "") or stem)
            raw_tags = meta.get("tags")
            if isinstance(raw_tags, list):
                entry["tags"] = [str(t) for t in raw_tags]
        return entry

    def list_workspaces(self) -> list[dict[str, Any]]:
        """単独および全 Packs 配下の `.blockly.json` 一覧を返す（v1 もクラッシュしない）。"""
        items: list[dict[str, Any]] = []
        standalone_dir = self._app_dir / "Commands" / "PythonCommands"
        if standalone_dir.is_dir():
            for fp in sorted(standalone_dir.glob(f"*{_BLOCKLY_SUFFIX}")):
                if fp.is_file() and not fp.is_symlink():
                    items.append(self._inspect_entry(fp, ScopeSpec("standalone", "")))
        packs_dir = self._app_dir / PACKS_DIRNAME
        if packs_dir.is_dir():
            for pdir in sorted(
                p for p in packs_dir.iterdir() if p.is_dir() and not p.is_symlink()
            ):
                if pdir.name.startswith("."):
                    continue
                cmd_dir = pdir / "commands"
                if not cmd_dir.is_dir() or cmd_dir.is_symlink():
                    continue
                scope = ScopeSpec("pack", pdir.name)
                for fp in sorted(cmd_dir.glob(f"*{_BLOCKLY_SUFFIX}")):
                    if fp.is_file() and not fp.is_symlink():
                        items.append(self._inspect_entry(fp, scope))
        return items

    def _build_response(
        self,
        doc: BlocklyDocument,
        *,
        revision: int = 1,
        dirty: bool = False,
        external_py_modified: bool = False,
        ai_history: Sequence[dict[str, Any]] = (),
        debug: bool = False,
    ) -> dict[str, Any]:
        ext_map = self.extensions.get_extensions_for(doc.meta.scope, doc.meta.requires)
        gen = generate_python(doc, extensions=ext_map, debug=debug)
        doc_diags = validate_document(doc, extensions=ext_map)
        code_diags = (
            validate_generated_code(gen.code, allow_debug_step=debug)
            if gen.code
            else []
        )
        all_diags = _dedupe_diagnostics([*doc_diags, *gen.diagnostics, *code_diags])
        return {
            "format": FORMAT_VERSION,
            "meta": doc.meta.to_dict(),
            "inputs": list(doc.inputs),
            "workspace": doc.workspace,
            "document": document_to_dict(doc),
            "code": gen.code,
            "codeMap": {str(k): v for k, v in gen.code_map.items()},
            "baseClass": gen.base_class,
            "diagnostics": [d.to_dict() for d in all_diags],
            "revision": revision,
            "dirty": dirty,
            "externalPyModified": external_py_modified,
            "aiHistory": list(ai_history),
        }

    def generate_preview(
        self,
        doc: BlocklyDocument,
        *,
        debug: bool = False,
    ) -> dict[str, Any]:
        """保存なしで Python コード生成と診断を実行する。"""
        return self._build_response(doc, debug=debug)

    def load_workspace(
        self,
        scope: ScopeSpec | str | None,
        stem: str,
        *,
        prefer_session: bool = True,
    ) -> dict[str, Any]:
        """ワークスペースを読み込む（セッションが開いていれば Working Copy を優先）。"""
        norm_scope = _normalize_scope(scope)
        clean_stem = str(stem or "").strip()
        key = _scope_key(norm_scope, clean_stem)
        if prefer_session:
            existing = self.sessions.get(key)
            if existing is not None:
                _, cached_py_path = self._resolve_paths(norm_scope, clean_stem)
                actual_sha = _sha256_file(cached_py_path)
                ext_now = bool(
                    existing.document.meta.py_sha256
                    and actual_sha
                    and actual_sha != existing.document.meta.py_sha256
                )
                existing.external_py_modified = ext_now
                return self._build_response(
                    existing.document,
                    revision=existing.revision,
                    dirty=existing.dirty,
                    external_py_modified=ext_now,
                    ai_history=[h.to_dict() for h in existing.ai_history],
                )

        json_path, py_path = self._resolve_paths(norm_scope, clean_stem)
        if not json_path.is_file():
            raise FileNotFoundError(f"ワークスペースが見つかりません: {json_path.name}")
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("format") != FORMAT_VERSION:
            raise ValueError(V1_REJECT_MESSAGE)
        doc, diags = parse_document(raw)
        if doc is None:
            msg = diags[0].message if diags else "ワークスペースを読めません。"
            raise ValueError(msg)

        actual_sha = _sha256_file(py_path)
        ext_modified = bool(
            doc.meta.py_sha256 and actual_sha and actual_sha != doc.meta.py_sha256
        )
        sess = self.sessions.open_or_get(
            key,
            doc,
            external_py_modified=ext_modified,
            replace_existing=not prefer_session,
        )
        return self._build_response(
            sess.document,
            revision=sess.revision,
            dirty=sess.dirty,
            external_py_modified=sess.external_py_modified,
            ai_history=[h.to_dict() for h in sess.ai_history],
        )

    def sync_session(
        self,
        doc: BlocklyDocument,
        *,
        base_revision: int | None = None,
        client_id: str = "",
    ) -> dict[str, Any]:
        """ブラウザ側の編集・Ctrl+Z/Y をセッション状態へ反映する。"""
        scope = _normalize_scope(doc.meta.scope)
        key = _scope_key(scope, doc.meta.stem)
        sess = self.sessions.sync_from_browser(
            key, doc, base_revision=base_revision, client_id=client_id
        )
        return {
            "status": "ok",
            "scope": scope.to_dict(),
            "stem": doc.meta.stem,
            "revision": sess.revision,
            "dirty": sess.dirty,
        }

    def save_workspace(
        self,
        doc: BlocklyDocument,
        *,
        force_overwrite_external: bool = False,
    ) -> dict[str, Any]:
        """ワークスペースを原子的に保存する。

        `unknown_extension_block` のみの場合は `.blockly.json` のみを無損失保存し
        `pyWritten=False` と警告を返す。外部 `.py` 手編集検知時は
        `force_overwrite_external=True` が無い限り `ExternalEditConflictError`。
        """
        scope = _normalize_scope(doc.meta.scope)
        stem = doc.meta.stem
        with self._io_lock:
            return self._save_workspace_locked(
                doc,
                scope=scope,
                stem=stem,
                force_overwrite_external=force_overwrite_external,
            )

    def _save_workspace_locked(
        self,
        doc: BlocklyDocument,
        *,
        scope: ScopeSpec,
        stem: str,
        force_overwrite_external: bool,
    ) -> dict[str, Any]:
        json_path, py_path = self._resolve_paths(scope, stem)
        if scope.kind == "pack":
            pack_dir = self._app_dir / PACKS_DIRNAME / scope.pack
            if not pack_dir.is_dir():
                raise ValueError(f"保存先パックが見つかりません: {scope.pack}")

        ext_map = self.extensions.get_extensions_for(scope, doc.meta.requires)
        doc_diags = validate_document(doc, extensions=ext_map)
        gen = generate_python(doc, extensions=ext_map, debug=False)
        code_diags = validate_generated_code(gen.code, allow_debug_step=False)
        all_diags = _dedupe_diagnostics([*doc_diags, *gen.diagnostics, *code_diags])

        errors = [d for d in all_diags if d.level == "error"]
        only_unknown_ext = bool(errors) and all(
            d.code == _UNKNOWN_BLOCK_CODE for d in errors
        )
        if errors and not only_unknown_ext:
            raise ValueError(
                "検証エラーのため保存できません:\n- "
                + "\n- ".join(
                    d.message for d in errors if d.code != _UNKNOWN_BLOCK_CODE
                )
            )

        py_written = False
        warnings: list[Diagnostic] = [d for d in all_diags if d.level == "warn"]
        new_sha = doc.meta.py_sha256

        if only_unknown_ext:
            warnings.append(
                Diagnostic(
                    "warn",
                    "saved_json_only_unknown_extension",
                    "未導入の拡張ブロックがあるため `.blockly.json` のみ無損失保存しました（`.py` は更新していません）。",
                )
            )
            saved_doc = replace(doc, meta=replace(doc.meta, scope=scope))
            _atomic_write_text(
                json_path,
                json.dumps(document_to_dict(saved_doc), ensure_ascii=False, indent=2)
                + "\n",
            )
        else:
            existing_sha = _sha256_file(py_path)
            if (
                existing_sha
                and doc.meta.py_sha256
                and existing_sha != doc.meta.py_sha256
                and not force_overwrite_external
            ):
                raise ExternalEditConflictError(
                    path=py_path,
                    expected_sha256=doc.meta.py_sha256,
                    actual_sha256=existing_sha,
                )
            new_sha = _sha256_bytes(gen.code.encode("utf-8"))
            saved_doc = replace(
                doc, meta=replace(doc.meta, scope=scope, py_sha256=new_sha)
            )
            _atomic_write_text(py_path, gen.code)
            _atomic_write_text(
                json_path,
                json.dumps(document_to_dict(saved_doc), ensure_ascii=False, indent=2)
                + "\n",
            )
            self._sync_pack_manifest_command(scope, stem)
            py_written = True

        key = _scope_key(scope, stem)
        sess = self.sessions.mark_saved(key, saved_doc, py_sha256=new_sha)
        return {
            "status": "ok",
            "scope": scope.to_dict(),
            "stem": stem,
            "jsonPath": str(json_path),
            "pyPath": str(py_path),
            "pyWritten": py_written,
            "pySha256": new_sha,
            "revision": sess.revision,
            "dirty": sess.dirty,
            "diagnostics": [d.to_dict() for d in warnings],
            "code": gen.code if py_written else "",
        }

    def delete_workspace(
        self, scope: ScopeSpec | str | None, stem: str
    ) -> dict[str, Any]:
        """`.blockly.json` と `.py` を削除し、編集セッションも破棄する。"""
        norm_scope = _normalize_scope(scope)
        clean_stem = str(stem or "").strip()
        with self._io_lock:
            json_path, py_path = self._resolve_paths(norm_scope, clean_stem)
            removed: list[str] = []
            for target in (json_path, py_path):
                if target.is_file():
                    target.unlink()
                    removed.append(str(target))
            self._remove_pack_manifest_command(norm_scope, clean_stem)
            self.sessions.evict(_scope_key(norm_scope, clean_stem))
        return {
            "status": "ok",
            "scope": norm_scope.to_dict(),
            "stem": clean_stem,
            "removed": removed,
        }

    def rename_workspace(
        self,
        old_scope: ScopeSpec | str | None,
        old_stem: str,
        new_scope: ScopeSpec | str | None,
        new_stem: str,
        *,
        new_name: str | None = None,
        force_overwrite_external: bool = False,
    ) -> dict[str, Any]:
        """ワークスペースをリネーム／移動し、旧ファイルと旧セッションを破棄する。"""
        src_scope = _normalize_scope(old_scope)
        dst_scope = _normalize_scope(new_scope)
        src_stem = str(old_stem or "").strip()
        dst_stem = str(new_stem or "").strip()

        with self._io_lock:
            loaded = self.load_workspace(src_scope, src_stem, prefer_session=True)
            src_doc, diags = parse_document(loaded["document"])
            if src_doc is None:
                msg = diags[0].message if diags else "元の文書を読めません。"
                raise ValueError(msg)

            _, src_py_path = self._resolve_paths(src_scope, src_stem)
            src_actual_sha = _sha256_file(src_py_path)
            if (
                src_py_path.is_file()
                and src_doc.meta.py_sha256
                and src_actual_sha
                and src_actual_sha != src_doc.meta.py_sha256
                and not force_overwrite_external
            ):
                raise ExternalEditConflictError(
                    path=src_py_path,
                    expected_sha256=src_doc.meta.py_sha256,
                    actual_sha256=src_actual_sha,
                )

            same_location = src_scope == dst_scope and src_stem == dst_stem
            updated_name = (
                str(new_name).strip()
                if new_name is not None and str(new_name).strip()
                else src_doc.meta.name
            )
            new_meta = replace(
                src_doc.meta,
                scope=dst_scope,
                stem=dst_stem,
                name=updated_name,
                py_sha256=src_doc.meta.py_sha256 if same_location else "",
            )
            moved_doc = replace(src_doc, meta=new_meta)
            saved = self.save_workspace(
                moved_doc, force_overwrite_external=force_overwrite_external
            )
            if not same_location:
                self.delete_workspace(src_scope, src_stem)
            return saved

    def patch_workspace(
        self,
        scope: ScopeSpec | str | None,
        stem: str,
        ops: Sequence[Any],
        *,
        base_revision: int,
        summary: str = "",
    ) -> dict[str, Any]:
        """差分パッチを適用する。

        ブラウザ接続中または未保存編集セッションがある場合はセッションのみ更新し
        SSE で `patch_applied` を配信する（ディスクを無断上書きしない）。
        未接続・クリーンな場合は検証の上でディスクへ保存する。
        """
        norm_scope = _normalize_scope(scope)
        clean_stem = str(stem or "").strip()
        key = _scope_key(norm_scope, clean_stem)
        # 先に最新状態を取得（セッション未作成ならディスクからロード）
        loaded = self.load_workspace(norm_scope, clean_stem, prefer_session=True)
        sess = self.sessions.get(key)
        assert sess is not None

        current_doc = sess.document
        ext_map = self.extensions.get_extensions_for(
            current_doc.meta.scope, current_doc.meta.requires
        )
        patch_res = apply_patch(current_doc, list(ops), extensions=ext_map)
        if not patch_res.ok or patch_res.document is None:
            errs = [d.message for d in patch_res.diagnostics if d.level == "error"]
            raise ValueError(
                "パッチ適用に失敗しました:\n- " + "\n- ".join(errs or ["不明なエラー"])
            )

        updated_doc = replace(
            patch_res.document,
            meta=replace(patch_res.document.meta, updated_by="ai"),
        )
        applied_dicts = [op.to_dict() for op in ops]
        inverse_dicts = [op.to_dict() for op in patch_res.inverse_ops]
        updated_sess, entry = self.sessions.record_ai_patch(
            key,
            updated_doc,
            base_revision=base_revision,
            inverse_ops=inverse_dicts,
            applied_ops=applied_dicts,
            affected_block_ids=list(patch_res.affected_block_ids),
            summary=summary,
        )

        # 対象ワークスペースを開いている購読者がいる時だけディスク保存を保留する
        browser_connected = self.live_hub.has_subscriber_for(key)
        saved_to_disk = False
        if not browser_connected and not bool(loaded.get("dirty", False)):
            save_res = self.save_workspace(updated_doc, force_overwrite_external=False)
            saved_to_disk = bool(save_res.get("pyWritten", False))

        resp = self._build_response(
            updated_sess.document,
            revision=updated_sess.revision,
            dirty=updated_sess.dirty,
            external_py_modified=updated_sess.external_py_modified,
            ai_history=[h.to_dict() for h in updated_sess.ai_history],
        )
        resp["patch"] = entry.to_dict()
        resp["savedToDisk"] = saved_to_disk
        return resp

    def reload_extensions(self) -> dict[str, Any]:
        """2 層拡張ブロックを再読込し、SSE でブラウザへ通知する。"""
        report = self.extensions.reload()
        payload = {
            "loadedIds": list(report.loaded_ids),
            "errors": list(report.errors),
        }
        self.live_hub.publish("extension_reloaded", payload)
        return payload

    def list_pack_assets(
        self,
        *,
        pack: str | None = None,
        requires: Sequence[str] = (),
    ) -> dict[str, Any]:
        """UI ドロップダウン用に scenes / regions / templates / watch / commands を返す。"""
        roots = resolve_pack_roots(
            self._app_dir,
            active_pack=pack,
            requires=requires,
        )
        scenes = [
            {"value": s.name, "label": s.name, "note": s.note}
            for s in load_scenes(roots)
        ]
        regions = [
            {"value": name, "label": name, "note": spec.note, "rect": list(spec.rect)}
            for name, spec in sorted(load_regions(roots).items())
        ]
        watch = [{"value": r.name, "label": r.name} for r in load_watch_rules(roots)]
        templates: list[dict[str, str]] = []
        seen_tpl: set[str] = set()
        for root in roots:
            tdir = root / "templates"
            if not tdir.is_dir():
                continue
            for fp in sorted(tdir.rglob("*")):
                if (
                    fp.is_file()
                    and not fp.is_symlink()
                    and fp.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}
                ):
                    rel = fp.relative_to(tdir).as_posix()
                    if rel not in seen_tpl:
                        seen_tpl.add(rel)
                        templates.append({"value": rel, "label": rel})
        global_tpl = self._app_dir / "Template" / "blockly"
        if global_tpl.is_dir():
            for fp in sorted(global_tpl.rglob("*")):
                if (
                    fp.is_file()
                    and not fp.is_symlink()
                    and fp.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}
                ):
                    rel = "blockly/" + fp.relative_to(global_tpl).as_posix()
                    if rel not in seen_tpl:
                        seen_tpl.add(rel)
                        templates.append({"value": rel, "label": rel})
        commands = [
            {"value": name, "label": name}
            for name in command_registry.list_command_names()
        ]
        return {
            "scenes": scenes,
            "regions": regions,
            "templates": templates,
            "watch": watch,
            "commands": commands,
        }
