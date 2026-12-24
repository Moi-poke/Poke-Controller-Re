"""control_protocol.py のトークン検証・クエリ検証・ControlLogRing を検証する。"""

from __future__ import annotations

import pytest
from pokecon.domain.control_protocol import (
    ControlLogRing,
    DiscoveryRecord,
    normalize_profile_key,
    parse_frame_query,
    parse_logs_query,
    verify_bearer_token,
)
from pokecon.domain.log_model import LogEntry


def test_normalize_profile_key() -> None:
    assert normalize_profile_key("") == "default"
    assert normalize_profile_key(None) == "default"
    assert normalize_profile_key("switch1") == "switch1"
    assert normalize_profile_key("../../bad") == "bad"


def test_verify_bearer_token() -> None:
    assert verify_bearer_token("Bearer secret-123", "secret-123") is True
    assert verify_bearer_token("bearer secret-123", "secret-123") is True
    assert verify_bearer_token("Bearer wrong", "secret-123") is False
    assert verify_bearer_token("Basic secret-123", "secret-123") is False
    assert verify_bearer_token(None, "secret-123") is False
    assert verify_bearer_token("Bearer ", "secret-123") is False


def test_discovery_record_rejects_non_local_host() -> None:
    raw = {
        "version": 1,
        "pid": 1234,
        "profile": "default",
        "host": "0.0.0.0",
        "port": 50000,
        "token": "abc",
        "mode": "readonly",
        "started_at": "2026-12-24T13:00:00+09:00",
    }
    with pytest.raises(ValueError, match="許可されないホスト"):
        DiscoveryRecord.from_dict(raw)


def test_parse_frame_query_valid_and_invalid() -> None:
    fq = parse_frame_query(
        {
            "format": ["png"],
            "max_width": ["640"],
            "quality": ["90"],
            "crop": ["10,20,110,120"],
        }
    )
    assert fq.fmt == "png"
    assert fq.max_width == 640
    assert fq.quality == 90
    assert fq.crop == (10, 20, 110, 120)

    with pytest.raises(ValueError, match="format"):
        parse_frame_query({"format": ["bmp"]})
    with pytest.raises(ValueError, match="max_width"):
        parse_frame_query({"max_width": ["10"]})
    with pytest.raises(ValueError, match="crop"):
        parse_frame_query({"crop": ["10,20,10,40"]})


def test_parse_logs_query_valid_and_invalid() -> None:
    assert parse_logs_query({"tab": ["problem"], "since": ["5"], "limit": ["50"]}) == (
        "problem",
        5,
        50,
    )
    with pytest.raises(ValueError, match="tab"):
        parse_logs_query({"tab": ["unknown"]})
    with pytest.raises(ValueError, match="since"):
        parse_logs_query({"since": ["-1"]})
    with pytest.raises(ValueError, match="limit"):
        parse_logs_query({"limit": ["99999"]})


def test_control_log_ring_incremental_and_overflow() -> None:
    ring = ControlLogRing(capacity=3)
    s1 = ring.append("main", "line-1")
    s2 = ring.append("main", "line-2")
    s3 = ring.append("main", "line-3")
    assert (s1, s2, s3) == (1, 2, 3)

    first = ring.read("main", since=0, limit=2)
    assert [e["text"] for e in first["entries"]] == ["line-1", "line-2"]
    assert first["next_seq"] == 3
    assert first["dropped"] == 0

    # 2 件追加して line-1, line-2 を押し出す（残りは seq 3, 4, 5）
    ring.append("main", "line-4")
    ring.append("main", "line-5")
    overflow = ring.read("main", since=1, limit=10)
    assert overflow["dropped"] == 1  # seq 2 が欠落
    assert [e["seq"] for e in overflow["entries"]] == [3, 4, 5]


def test_control_log_ring_entry_routing_and_clear() -> None:
    ring = ControlLogRing(capacity=10)
    ring.append_entry(LogEntry(text="通常出力", level="info", pin=False))
    ring.append_entry(LogEntry(text="重大エラー", level="error", pin=True))
    ring.append_entry(LogEntry(text="BTN A", level="input", pin=False), is_input=True)

    assert len(ring.read("main")["entries"]) == 2
    assert [e["text"] for e in ring.read("problem")["entries"]] == ["重大エラー"]
    assert [e["text"] for e in ring.read("input")["entries"]] == ["BTN A"]

    ring.clear("stream")
    assert ring.read("main")["entries"] == []
    assert len(ring.read("problem")["entries"]) == 1
    # seq の単調増加は維持される
    assert ring.append("main", "after-clear") == 3
