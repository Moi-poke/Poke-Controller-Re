#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_store.py と RunContext の単体テスト（checkpoint 明示再開・GC・保持上限）。"""

from __future__ import annotations

from pathlib import Path

from pokecon.domain.run_report import RunFlag
from pokecon.runtime.command_context import RunContext
from pokecon.runtime.run_store import RunStore


def test_run_store_explicit_resume_and_frame_cap(tmp_path: Path) -> None:
    store = RunStore(tmp_path, max_runs=5, max_keep_frames=2)

    # 1 回目: checkpoint 保存 & フレーム上限確認
    ctx1 = RunContext(command_name="TestCmd", run_id="20261225-000001-a", store=store)
    assert ctx1.state.restore() == {}
    ctx1.state.checkpoint({"hatched": 5})
    ctx1.report.record(step=1)
    assert store.save_frame_bytes(ctx1.run_id, "f1", b"abc") is not None
    assert store.save_frame_bytes(ctx1.run_id, "f2", b"def") is not None
    assert store.save_frame_bytes(ctx1.run_id, "f3", b"ghi") is None
    ctx1.finalize_if_missing(status="ok")

    # 2 回目（resume_from なし）: 既定で空 dict を返す
    ctx2 = RunContext(command_name="TestCmd", run_id="20261225-000002-b", store=store)
    assert ctx2.state.restore() == {}

    # 3 回目（resume_from 明示）: 前回 checkpoint を引き継ぐ
    ctx3 = RunContext(
        command_name="TestCmd",
        run_id="20261225-000003-c",
        store=store,
        resume_from=ctx1.run_id,
    )
    assert ctx3.state.restore() == {"hatched": 5}

    rep = store.read_report(ctx1.run_id, sections=("summary", "records", "frames"))
    assert rep is not None
    assert rep["summary"]["status"] == "ok"
    assert len(rep["records"]) == 1
    assert rep["frames"] == ["frames/001_f1.jpg", "frames/002_f2.jpg"]
    assert Path(rep["run_dir"]).is_dir()


def test_run_store_gc_protects_flagged_runs(tmp_path: Path) -> None:
    store = RunStore(tmp_path, max_runs=2, max_keep_frames=5)
    ctx_flag = RunContext(
        command_name="Keep", run_id="20261225-000001-flag", store=store
    )
    store.append_flag(ctx_flag.run_id, RunFlag(name="important", ts=1.0))
    ctx_flag.finalize_if_missing(status="ok")

    ctx_old = RunContext(command_name="Old", run_id="20261225-000002-old", store=store)
    ctx_old.finalize_if_missing(status="ok")

    ctx_new = RunContext(command_name="New", run_id="20261225-000003-new", store=store)
    ctx_new.finalize_if_missing(status="ok")

    # flag 付きランは残り、flag なしの最古ランが削除される
    assert store.run_dir(ctx_flag.run_id).is_dir()
    assert not store.run_dir(ctx_old.run_id).is_dir()
    assert store.run_dir(ctx_new.run_id).is_dir()


def test_run_store_rejects_traversal_and_protects_latest_when_flagged_exceeds_max(
    tmp_path: Path,
) -> None:
    import pytest

    store = RunStore(tmp_path, max_runs=1, max_keep_frames=5)
    for bad in ("../evil", "D:relative", "CON", "bad/name", "a\\b"):
        with pytest.raises(ValueError):
            store.run_dir(bad)
    with pytest.raises(ValueError):
        store.read_report("latest", table_name="../secret")

    # flag 付き保護ランが max_runs(1) を超えて蓄積しても、完了直後の最新ランは消されない
    for i in range(2):
        cf = RunContext(command_name="F", run_id=f"20261225-00000{i}-fl", store=store)
        store.append_flag(cf.run_id, RunFlag(name="keep", ts=float(i)))
        cf.finalize_if_missing(status="ok")
    latest = RunContext(command_name="Cur", run_id="20261225-000099-cur", store=store)
    latest.finalize_if_missing(status="ok")
    assert store.run_dir(latest.run_id).is_dir()

    # 破損 JSONL 行が混ざっても後続の正常レコードを読める
    rp = store.run_dir(latest.run_id) / "records.jsonl"
    rp.write_text(
        '{"ts":1,"data":{"ok":1}}\n{corrupt\n{"ts":2,"data":{"ok":2}}\n',
        encoding="utf-8",
    )
    rep = store.read_report(latest.run_id, sections=("records",))
    assert rep is not None
    assert len(rep["records"]) == 2
