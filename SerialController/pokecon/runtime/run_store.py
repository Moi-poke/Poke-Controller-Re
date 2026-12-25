#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_store.py - runs/<run_id>/ の永続化・checkpoint・GC（Tk 非依存）。

Windows で読み取りと `os.replace` が競合した際の `PermissionError` を
短いリトライで吸収し、`records.jsonl` は追記で書き込む。
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger
from pokecon.domain.run_report import (
    VALID_REPORT_SECTIONS,
    RunFlag,
    RunRecord,
    RunSummary,
    format_summary_text,
    sanitize_run_id,
    sanitize_table_name,
)

RUNS_DIRNAME = "runs"
DEFAULT_MAX_KEEP_FRAMES = 50
DEFAULT_MAX_RUNS = 50
_REPLACE_RETRIES = 4
_REPLACE_RETRY_S = 0.03


def generate_run_id() -> str:
    """衝突しにくい時系列 run_id を発行する。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _atomic_write_text(path: Path, text: str) -> None:
    """一時ファイル経由で原子的に書き込む（Windows 共有違反時は短リトライ）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_run_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        last_exc: OSError | None = None
        for attempt in range(_REPLACE_RETRIES):
            try:
                os.replace(tmp_name, path)
                return
            except PermissionError as exc:
                last_exc = exc
                if attempt + 1 < _REPLACE_RETRIES:
                    time.sleep(_REPLACE_RETRY_S * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class RunStore:
    """runs/<run_id>/ を管理するストア。"""

    def __init__(
        self,
        base_dir: str | Path,
        *,
        max_runs: int = DEFAULT_MAX_RUNS,
        max_keep_frames: int = DEFAULT_MAX_KEEP_FRAMES,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.runs_root = self.base_dir / RUNS_DIRNAME
        self.max_runs = max(1, int(max_runs))
        self.max_keep_frames = max(0, int(max_keep_frames))
        self._lock = threading.Lock()

    def run_dir(self, run_id: str) -> Path:
        safe = sanitize_run_id(run_id, allow_latest=False)
        root_resolved = self.runs_root.resolve()
        target = (self.runs_root / safe).resolve()
        if not target.is_relative_to(root_resolved) or target == root_resolved:
            raise ValueError(f"不正な run_id です: {run_id!r}")
        return target

    def ensure_run_dir(self, run_id: str) -> Path:
        target = self.run_dir(run_id)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def append_record(self, run_id: str, record: RunRecord) -> None:
        target = self.ensure_run_dir(run_id) / "records.jsonl"
        line = json.dumps(record.to_dict(), ensure_ascii=False) + "\n"
        with self._lock:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line)

    def write_table(self, run_id: str, name: str, rows: list[dict[str, Any]]) -> Path:
        safe_name = "".join(
            ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in name
        )
        safe_name = safe_name or "table"
        target = self.ensure_run_dir(run_id) / "tables" / f"{safe_name}.json"
        _atomic_write_text(target, json.dumps(rows, ensure_ascii=False, indent=2))
        return target

    def append_flag(self, run_id: str, flag: RunFlag) -> None:
        target = self.ensure_run_dir(run_id) / "flags.jsonl"
        line = json.dumps(flag.to_dict(), ensure_ascii=False) + "\n"
        with self._lock:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line)

    def save_frame_bytes(
        self, run_id: str, name: str, data: bytes, *, ext: str = ".jpg"
    ) -> str | None:
        """証拠フレームを上限枚数内で保存し、run_dir からの相対パスを返す。"""
        if self.max_keep_frames <= 0:
            return None
        safe = (
            "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in name)
            or "frame"
        )
        with self._lock:
            frames_dir = self.ensure_run_dir(run_id) / "frames"
            frames_dir.mkdir(parents=True, exist_ok=True)
            existing = list(frames_dir.iterdir())
            if len(existing) >= self.max_keep_frames:
                logger.debug(
                    f"run_store: run={run_id} のフレーム保存上限 ({self.max_keep_frames}) に達しました"
                )
                return None
            max_idx = 0
            for fp in existing:
                prefix = fp.name.split("_", 1)[0]
                if prefix.isdigit():
                    max_idx = max(max_idx, int(prefix))
            fname = f"{max_idx + 1:03d}_{safe}{ext}"
            target = frames_dir / fname
            target.write_bytes(data)
        return f"frames/{fname}"

    def write_checkpoint(self, run_id: str, data: dict[str, Any]) -> None:
        target = self.ensure_run_dir(run_id) / "checkpoint.json"
        _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2))

    def load_checkpoint(self, run_id: str) -> dict[str, Any]:
        """指定 run_id（または 'latest'）の checkpoint.json を読む。無ければ {}。"""
        try:
            checked = sanitize_run_id(run_id, allow_latest=True)
        except ValueError:
            logger.warning(f"不正な resume_from を拒否しました: {run_id!r}")
            return {}
        target_id = checked
        if checked == "latest":
            latest = self.latest_run_id()
            if not latest:
                return {}
            target_id = latest
        path = self.run_dir(target_id) / "checkpoint.json"
        if not path.is_file():
            return {}
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            return dict(parsed) if isinstance(parsed, dict) else {}
        except (OSError, json.JSONDecodeError, ValueError):
            logger.warning(f"checkpoint を読めませんでした: {path}")
            return {}

    def write_summary(self, summary: RunSummary) -> None:
        target = self.ensure_run_dir(summary.run_id) / "summary.json"
        _atomic_write_text(
            target, json.dumps(summary.to_dict(), ensure_ascii=False, indent=2)
        )
        self.purge_old_runs(exclude_run_id=summary.run_id)

    def list_runs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        if not self.runs_root.is_dir():
            return []
        dirs = sorted(
            (d for d in self.runs_root.iterdir() if d.is_dir()),
            key=lambda p: p.name,
            reverse=True,
        )
        items: list[dict[str, Any]] = []
        for d in dirs[: max(1, int(limit))]:
            sum_path = d / "summary.json"
            if sum_path.is_file():
                try:
                    data = json.loads(sum_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        items.append(data)
                        continue
                except (OSError, json.JSONDecodeError):
                    pass
            items.append({"run_id": d.name, "status": "unknown"})
        return items

    def latest_run_id(self) -> str | None:
        if not self.runs_root.is_dir():
            return None
        dirs = sorted(
            (d for d in self.runs_root.iterdir() if d.is_dir()),
            key=lambda p: p.name,
            reverse=True,
        )
        return dirs[0].name if dirs else None

    def _read_jsonl_tolerant(self, path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            logger.warning(f"run_store: JSONL 読込失敗: {path} ({exc})")
            return []
        items: list[dict[str, Any]] = []
        for idx, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    items.append(parsed)
            except json.JSONDecodeError as exc:
                logger.warning(
                    f"run_store: 破損した JSONL 行をスキップ: {path}:{idx} ({exc})"
                )
        return items

    def read_report(
        self,
        run_id: str,
        *,
        sections: tuple[str, ...] | None = None,
        table_name: str | None = None,
        max_records: int = 200,
    ) -> dict[str, Any] | None:
        checked = sanitize_run_id(run_id, allow_latest=True)
        safe_table = sanitize_table_name(table_name) if table_name else None
        target_id = self.latest_run_id() if checked == "latest" else checked
        if not target_id:
            return None
        rdir = self.run_dir(target_id)
        if not rdir.is_dir():
            return None
        wanted = set(sections or VALID_REPORT_SECTIONS)
        out: dict[str, Any] = {"run_id": target_id}
        if "summary" in wanted:
            sp = rdir / "summary.json"
            if sp.is_file():
                try:
                    summary = json.loads(sp.read_text(encoding="utf-8"))
                    if isinstance(summary, dict):
                        out["summary"] = summary
                        out["summary_text"] = format_summary_text(summary)
                except (OSError, json.JSONDecodeError):
                    pass
        if "records" in wanted:
            recs = self._read_jsonl_tolerant(rdir / "records.jsonl")
            out["records"] = recs[-max(1, int(max_records)) :]
        if "flags" in wanted:
            out["flags"] = self._read_jsonl_tolerant(rdir / "flags.jsonl")
        if "tables" in wanted:
            tdir = rdir / "tables"
            tables: dict[str, Any] = {}
            if tdir.is_dir():
                for tf in sorted(tdir.glob("*.json")):
                    if safe_table and tf.stem != safe_table:
                        continue
                    try:
                        tables[tf.stem] = json.loads(tf.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        pass
            out["tables"] = tables
        if "frames" in wanted:
            fdir = rdir / "frames"
            out["run_dir"] = str(rdir)
            out["frames"] = (
                [
                    f"frames/{p.name}"
                    for p in sorted(fdir.iterdir())
                    if p.is_file() and not p.is_symlink()
                ]
                if fdir.is_dir()
                else []
            )
        return out

    def purge_old_runs(self, *, exclude_run_id: str | None = None) -> int:
        """max_runs を超えた古いランを削除する（flag 付き・実行中・最新ラン・symlink は保護）。"""
        if not self.runs_root.is_dir():
            return 0
        dirs = sorted(
            (d for d in self.runs_root.iterdir() if d.is_dir() and not d.is_symlink()),
            key=lambda p: p.name,
        )
        # 完了済みラン総数（flag 付き含む）で超過数を求め、flag 付き・実行中・exclude_run_id は削除しない
        completed = [d for d in dirs if (d / "summary.json").is_file()]
        excess = len(completed) - self.max_runs
        if excess <= 0:
            return 0
        removed = 0
        for d in completed:
            if removed >= excess:
                break
            if exclude_run_id and d.name == exclude_run_id:
                continue
            flags_path = d / "flags.jsonl"
            if flags_path.is_file() and flags_path.stat().st_size > 0:
                continue
            try:
                if d.is_symlink():
                    continue
                shutil.rmtree(d)
                removed += 1
            except OSError as exc:
                logger.debug(f"run_store: 古いラン削除をスキップ: {d} ({exc})")
        return removed
