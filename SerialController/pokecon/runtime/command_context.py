#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""command_context.py - コマンド実行単位の RunContext（report / state）。

GUI 非依存。`CommandRunner` が実行開始時に生成してコマンドへ注入する。
未注入（単体テスト・直接起動）の場合はインメモリバッファへフォールバックする。
"""

from __future__ import annotations

from typing import Any

from pokecon.domain.run_report import InMemoryReportBuffer, RunSummary
from pokecon.runtime.run_store import RunStore, generate_run_id


class ReportHandle:
    """コマンドスクリプトの `self.report` 公開面。"""

    def __init__(
        self,
        buffer: InMemoryReportBuffer,
        store: RunStore | None = None,
    ) -> None:
        self._buffer = buffer
        self._store = store

    @property
    def run_id(self) -> str:
        return self._buffer.run_id

    def record(self, **kv: Any) -> dict[str, Any]:
        rec = self._buffer.add_record(**kv)
        if self._store is not None:
            self._store.append_record(self._buffer.run_id, rec)
        return rec.to_dict()

    def table(self, name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        clean = self._buffer.set_table(name, rows)
        if self._store is not None:
            self._store.write_table(self._buffer.run_id, name, clean)
        return clean

    def flag(
        self,
        name: str,
        *,
        note: str = "",
        frame: str | None = None,
        **data: Any,
    ) -> dict[str, Any]:
        fl = self._buffer.add_flag(name, note=note, frame=frame, **data)
        if self._store is not None:
            self._store.append_flag(self._buffer.run_id, fl)
        return fl.to_dict()

    def summary(
        self,
        *,
        status: str = "ok",
        reason: str = "",
        error: str = "",
        **metrics: Any,
    ) -> RunSummary:
        summary = self._buffer.finalize(
            status=status, reason=reason, error=error, force=True, **metrics
        )
        if self._store is not None:
            self._store.write_summary(summary)
        return summary

    def finalize_if_missing(
        self,
        *,
        status: str = "ok",
        reason: str = "",
        error: str = "",
    ) -> RunSummary:
        """終了時の finally 保証: 未確定なら summary.json を書き出して確定する。"""
        already = self._buffer.summary_data is not None
        summary = self._buffer.finalize(
            status=status, reason=reason, error=error, force=False
        )
        if not already and self._store is not None:
            self._store.write_summary(summary)
        return summary

    def snapshot(self) -> dict[str, Any]:
        return self._buffer.to_dict()


class StateHandle:
    """コマンドスクリプトの `self.state` 公開面。

    `restore()` は実行時に `resume_from` を明示した場合のみ前回 `checkpoint.json` を返す。
    既定（通常実行・GUI からの単体起動）では常に空 `{}` を返す。
    """

    def __init__(
        self,
        run_id: str,
        *,
        store: RunStore | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> None:
        self._run_id = run_id
        self._store = store
        self._initial: dict[str, Any] = dict(initial_state) if initial_state else {}
        self._latest: dict[str, Any] = dict(self._initial)

    def restore(self) -> dict[str, Any]:
        return dict(self._initial)

    def checkpoint(self, data: dict[str, Any]) -> dict[str, Any]:
        clean = dict(data)
        self._latest = clean
        if self._store is not None:
            self._store.write_checkpoint(self._run_id, clean)
        return dict(clean)

    @property
    def latest(self) -> dict[str, Any]:
        return dict(self._latest)


class RunContext:
    """1 回のコマンド実行に紐づく構造化コンテキスト。"""

    def __init__(
        self,
        *,
        command_name: str = "",
        run_id: str | None = None,
        store: RunStore | None = None,
        resume_from: str | None = None,
    ) -> None:
        self.run_id = run_id or generate_run_id()
        self.command_name = str(command_name)
        self.store = store
        self.resume_from = resume_from
        self._buffer = InMemoryReportBuffer(self.run_id, self.command_name)
        self.report = ReportHandle(self._buffer, store=store)
        initial: dict[str, Any] = {}
        if resume_from and store is not None:
            initial = store.load_checkpoint(resume_from)
        self.state = StateHandle(self.run_id, store=store, initial_state=initial)

    def finalize_if_missing(
        self,
        *,
        status: str = "ok",
        reason: str = "",
        error: str = "",
    ) -> RunSummary:
        return self.report.finalize_if_missing(
            status=status, reason=reason, error=error
        )
