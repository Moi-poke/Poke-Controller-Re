#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_report.py - ジョブ実行レポートの純粋データ型と整形（Tk / I/O 非依存）。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

#: レポート取得 API の既定セクション。
VALID_REPORT_SECTIONS: tuple[str, ...] = ("summary", "records", "tables", "flags")


@dataclass(frozen=True, slots=True)
class RunRecord:
    """1 件の構造化記録行（record）。"""

    ts: float
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"ts": self.ts, "data": dict(self.data)}


@dataclass(frozen=True, slots=True)
class RunFlag:
    """注目点（異常・マイルストーン等）の印。証拠フレームの相対パスを持てる。"""

    name: str
    ts: float
    note: str = ""
    frame: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "ts": self.ts,
            "note": self.note,
            "frame": self.frame,
        }
        if self.data:
            out["data"] = dict(self.data)
        return out


@dataclass(frozen=True, slots=True)
class RunSummary:
    """実行終了時に確定する要約（summary.json）。"""

    run_id: str
    command: str
    status: str
    started_at: float
    finished_at: float
    reason: str = ""
    error: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    record_count: int = 0
    flag_count: int = 0
    table_names: tuple[str, ...] = ()

    @property
    def elapsed_s(self) -> float:
        return max(0.0, round(self.finished_at - self.started_at, 3))

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "command": self.command,
            "status": self.status,
            "reason": self.reason,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_s": self.elapsed_s,
            "metrics": dict(self.metrics),
            "record_count": self.record_count,
            "flag_count": self.flag_count,
            "table_names": list(self.table_names),
        }


def format_summary_text(summary: dict[str, Any]) -> str:
    """summary 辞書を AI 向けの簡潔なテキスト（1〜3 行）へ整形する。"""
    run_id = summary.get("run_id", "")
    cmd = summary.get("command", "")
    status = summary.get("status", "unknown")
    elapsed = summary.get("elapsed_s", 0.0)
    reason = summary.get("reason", "")
    head = f"run={run_id} command={cmd} status={status} elapsed={elapsed}s"
    if reason:
        head += f" reason={reason}"
    metrics = summary.get("metrics") or {}
    lines = [head]
    if isinstance(metrics, dict) and metrics:
        kv = " ".join(f"{k}={v}" for k, v in metrics.items())
        lines.append(f"metrics: {kv}")
    err = summary.get("error") or ""
    if err:
        lines.append(f"error: {err}")
    return "\n".join(lines)


class InMemoryReportBuffer:
    """実行中のレポート蓄積バッファ（テスト・単体実行時のフォールバック兼用）。"""

    def __init__(self, run_id: str, command: str = "") -> None:
        self.run_id = run_id
        self.command = command
        self.started_at = time.time()
        self.records: list[RunRecord] = []
        self.tables: dict[str, list[dict[str, Any]]] = {}
        self.flags: list[RunFlag] = []
        self.summary_data: RunSummary | None = None

    def add_record(self, **kv: Any) -> RunRecord:
        rec = RunRecord(ts=time.time(), data=dict(kv))
        self.records.append(rec)
        return rec

    def set_table(self, name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        clean = [dict(r) for r in rows]
        self.tables[str(name)] = clean
        return clean

    def add_flag(
        self,
        name: str,
        *,
        note: str = "",
        frame: str | None = None,
        **data: Any,
    ) -> RunFlag:
        fl = RunFlag(
            name=str(name), ts=time.time(), note=str(note), frame=frame, data=dict(data)
        )
        self.flags.append(fl)
        return fl

    def finalize(
        self,
        *,
        status: str = "ok",
        reason: str = "",
        error: str = "",
        force: bool = False,
        **metrics: Any,
    ) -> RunSummary:
        """summary を確定する。force=False かつ確定済みなら既存値を返す（finally 保護用）。"""
        if self.summary_data is not None and not force:
            return self.summary_data
        merged_metrics = (
            dict(self.summary_data.metrics) if self.summary_data is not None else {}
        )
        merged_metrics.update(metrics)
        summary = RunSummary(
            run_id=self.run_id,
            command=self.command,
            status=str(status),
            started_at=self.started_at,
            finished_at=time.time(),
            reason=str(reason),
            error=str(error),
            metrics=merged_metrics,
            record_count=len(self.records),
            flag_count=len(self.flags),
            table_names=tuple(sorted(self.tables.keys())),
        )
        self.summary_data = summary
        return summary

    def to_dict(self, sections: tuple[str, ...] | None = None) -> dict[str, Any]:
        wanted = set(sections or VALID_REPORT_SECTIONS)
        out: dict[str, Any] = {"run_id": self.run_id}
        if "summary" in wanted and self.summary_data is not None:
            out["summary"] = self.summary_data.to_dict()
        if "records" in wanted:
            out["records"] = [r.to_dict() for r in self.records]
        if "tables" in wanted:
            out["tables"] = {k: list(v) for k, v in self.tables.items()}
        if "flags" in wanted:
            out["flags"] = [f.to_dict() for f in self.flags]
        return out
