#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_report.py の単体テスト。"""

from __future__ import annotations

from pokecon.domain.run_report import InMemoryReportBuffer, format_summary_text


def test_report_buffer_collects_records_tables_flags_and_summary() -> None:
    buf = InMemoryReportBuffer("20261225-000001-abc123", command="EggTest")
    buf.add_record(hatched=1, shiny=False)
    buf.set_table("eggs", [{"idx": 1, "shiny": False}])
    buf.add_flag("milestone", note="10 個達成", frame="frames/001_m.jpg")
    summary = buf.finalize(status="ok", hatched=1)
    assert summary.record_count == 1
    assert summary.flag_count == 1
    assert summary.table_names == ("eggs",)

    # force=False では既に確定済みの summary を上書きしない（finally 保護）
    summary2 = buf.finalize(status="stopped", reason="late", force=False)
    assert summary2.status == "ok"

    snap = buf.to_dict(sections=("summary", "flags"))
    assert "summary" in snap
    assert "flags" in snap
    assert "records" not in snap
    txt = format_summary_text(snap["summary"])
    assert "status=ok" in txt
    assert "hatched=1" in txt
