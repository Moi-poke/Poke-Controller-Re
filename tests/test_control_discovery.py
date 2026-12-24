"""control_discovery.py の原子的書込・stale PID 掃除・複数プロファイル解決を検証する。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pokecon.domain.control_protocol import DiscoveryRecord
from pokecon.runtime import control_discovery


def _make_record(profile: str, pid: int, port: int = 55001) -> DiscoveryRecord:
    return DiscoveryRecord(
        version=1,
        pid=pid,
        profile=profile,
        host="127.0.0.1",
        port=port,
        token=f"tok-{profile}",
        mode="readonly",
        started_at="2026-12-24T13:30:00+09:00",
    )


def test_write_read_and_remove_discovery_with_non_ascii_dir(tmp_path: Path) -> None:
    base = tmp_path / "日本語アプリ"
    rec = _make_record("switch1", os.getpid(), port=55111)
    path = control_discovery.write_discovery(base, rec)
    assert path.is_file()
    loaded = control_discovery.read_discovery(path)
    assert loaded == rec

    control_discovery.remove_discovery(base, "switch1")
    assert not path.exists()


def test_prune_stale_pid_and_resolve_single_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alive_pid = os.getpid()
    dead_pid = 999999
    monkeypatch.setattr(
        control_discovery,
        "is_pid_alive",
        lambda pid: pid == alive_pid,
    )

    control_discovery.write_discovery(
        tmp_path, _make_record("dead_one", dead_pid, 55101)
    )
    control_discovery.write_discovery(
        tmp_path, _make_record("live_one", alive_pid, 55102)
    )

    active = control_discovery.list_discoveries(tmp_path, prune_stale=True)
    assert [r.profile for r in active] == ["live_one"]
    assert not control_discovery.discovery_path(tmp_path, "dead_one").exists()

    resolved = control_discovery.resolve_discovery(tmp_path, profile=None)
    assert resolved.profile == "live_one"


def test_resolve_multiple_instances_requires_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(control_discovery, "is_pid_alive", lambda _pid: True)
    control_discovery.write_discovery(tmp_path, _make_record("switch1", 1001, 55201))
    control_discovery.write_discovery(tmp_path, _make_record("switch2", 1002, 55202))

    with pytest.raises(ValueError, match="--profile"):
        control_discovery.resolve_discovery(tmp_path, profile=None)

    chosen = control_discovery.resolve_discovery(tmp_path, profile="switch2")
    assert chosen.port == 55202
