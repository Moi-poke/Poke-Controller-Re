#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""session.py - Blockly v2 ライブ編集セッション（Working Copy + revision 同期）。"""

from __future__ import annotations

import copy
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from pokecon.domain.blockly.schema import BlocklyDocument, document_to_dict
from pokecon.runtime.blockly.live_hub import LiveHub

SessionKey = tuple[str, str, str]  # (scope_kind, pack, stem)


class RevisionConflictError(ValueError):
    """`baseRevision` が現在のセッション revision と一致しない時の競合例外。"""

    def __init__(self, *, expected: int, actual: int) -> None:
        super().__init__(
            f"編集内容が更新されています（指定 revision={expected}, 現在={actual}）。"
            "最新状態を読み直してください。"
        )
        self.expected = expected
        self.actual = actual


@dataclass(frozen=True, slots=True)
class AiPatchEntry:
    """AI パッチ適用履歴 1 件。"""

    patch_id: str
    summary: str
    revision: int
    inverse_ops: tuple[dict[str, Any], ...]
    affected_block_ids: tuple[str, ...]
    created_at: float
    applied_ops: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "patchId": self.patch_id,
            "summary": self.summary,
            "revision": self.revision,
            "ops": copy.deepcopy(list(self.applied_ops)),
            "inverseOps": copy.deepcopy(list(self.inverse_ops)),
            "affectedBlockIds": list(self.affected_block_ids),
            "createdAt": self.created_at,
        }


@dataclass
class EditSession:
    """1 ワークスペース分のライブ編集セッション。"""

    key: SessionKey
    document: BlocklyDocument
    revision: int = 1
    dirty: bool = False
    external_py_modified: bool = False
    ai_history: list[AiPatchEntry] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)


class SessionStore:
    """全開中ワークスペースのライブ編集セッション管理。"""

    def __init__(
        self,
        live_hub: LiveHub | None = None,
        *,
        max_history: int = 50,
    ) -> None:
        self._lock = threading.RLock()
        self._live_hub = live_hub
        self._max_history = max(1, int(max_history))
        self._sessions: dict[SessionKey, EditSession] = {}

    @staticmethod
    def _key_dict(key: SessionKey) -> dict[str, str]:
        return {"kind": key[0], "pack": key[1], "stem": key[2]}

    def get(self, key: SessionKey) -> EditSession | None:
        with self._lock:
            return self._sessions.get(key)

    def open_or_get(
        self,
        key: SessionKey,
        doc: BlocklyDocument,
        *,
        external_py_modified: bool = False,
        replace_existing: bool = False,
    ) -> EditSession:
        with self._lock:
            existing = self._sessions.get(key)
            if existing is not None and not replace_existing:
                return existing
            sess = EditSession(
                key=key,
                document=doc,
                revision=(existing.revision + 1) if existing is not None else 1,
                dirty=False,
                external_py_modified=external_py_modified,
            )
            self._sessions[key] = sess
            return sess

    def sync_from_browser(
        self,
        key: SessionKey,
        doc: BlocklyDocument,
        *,
        base_revision: int | None = None,
        client_id: str = "",
    ) -> EditSession:
        """ブラウザ側の編集・Ctrl+Z/Y をセッションへ同期し revision を進める。"""
        with self._lock:
            existing = self._sessions.get(key)
            if existing is None:
                sess = EditSession(
                    key=key,
                    document=doc,
                    revision=1,
                    dirty=True,
                )
                self._sessions[key] = sess
            else:
                if base_revision is not None and base_revision != existing.revision:
                    raise RevisionConflictError(
                        expected=base_revision, actual=existing.revision
                    )
                existing.document = doc
                existing.revision += 1
                existing.dirty = True
                existing.updated_at = time.time()
                sess = existing
            rev = sess.revision
            doc_dict = document_to_dict(sess.document)
        if self._live_hub is not None:
            self._live_hub.publish(
                "session_synced",
                {
                    "scope": self._key_dict(key),
                    "revision": rev,
                    "dirty": True,
                    "clientId": str(client_id or ""),
                    "document": doc_dict,
                },
            )
        return sess

    def record_ai_patch(
        self,
        key: SessionKey,
        new_doc: BlocklyDocument,
        *,
        base_revision: int,
        inverse_ops: list[dict[str, Any]],
        affected_block_ids: list[str],
        applied_ops: list[dict[str, Any]] | None = None,
        summary: str = "",
    ) -> tuple[EditSession, AiPatchEntry]:
        """AI パッチをセッションへ適用し、履歴記録と SSE 配信を行う。"""
        with self._lock:
            existing = self._sessions.get(key)
            if existing is None:
                raise RevisionConflictError(expected=base_revision, actual=0)
            if base_revision != existing.revision:
                raise RevisionConflictError(
                    expected=base_revision, actual=existing.revision
                )
            existing.document = new_doc
            existing.revision += 1
            existing.dirty = True
            existing.updated_at = time.time()
            entry = AiPatchEntry(
                patch_id=uuid.uuid4().hex[:12],
                summary=str(summary or "AI による変更"),
                revision=existing.revision,
                inverse_ops=tuple(copy.deepcopy(op) for op in inverse_ops),
                affected_block_ids=tuple(affected_block_ids),
                created_at=existing.updated_at,
                applied_ops=tuple(copy.deepcopy(op) for op in (applied_ops or ())),
            )
            existing.ai_history.append(entry)
            if len(existing.ai_history) > self._max_history:
                del existing.ai_history[: -self._max_history]
            doc_dict = document_to_dict(new_doc)
            rev = existing.revision
            entry_dict = entry.to_dict()
            sess = existing
        if self._live_hub is not None:
            self._live_hub.publish(
                "patch_applied",
                {
                    "scope": self._key_dict(key),
                    "revision": rev,
                    "patch": entry_dict,
                    "document": doc_dict,
                },
            )
        return sess, entry

    def mark_saved(
        self,
        key: SessionKey,
        saved_doc: BlocklyDocument,
        *,
        py_sha256: str = "",
    ) -> EditSession:
        """明示保存完了後に revision を進めて dirty / 外部編集警告をクリアする。"""
        with self._lock:
            existing = self._sessions.get(key)
            if existing is None:
                sess = EditSession(
                    key=key,
                    document=saved_doc,
                    revision=1,
                    dirty=False,
                    external_py_modified=False,
                )
                self._sessions[key] = sess
            else:
                existing.document = saved_doc
                existing.revision += 1
                existing.dirty = False
                existing.external_py_modified = False
                existing.updated_at = time.time()
                sess = existing
            rev = sess.revision
        if self._live_hub is not None:
            self._live_hub.publish(
                "session_saved",
                {
                    "scope": self._key_dict(key),
                    "revision": rev,
                    "pySha256": py_sha256 or saved_doc.meta.py_sha256,
                },
            )
        return sess

    def evict(self, key: SessionKey) -> bool:
        """セッションを破棄する。存在していたら True。"""
        with self._lock:
            return self._sessions.pop(key, None) is not None
