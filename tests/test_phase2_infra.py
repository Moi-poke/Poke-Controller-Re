"""Phase 2 横断インフラ（bounded_queue / json_store / Transport Protocol / UiInbox）の単体検証。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from pokecon.domain import json_store
from pokecon.domain.bounded_queue import DropOldestQueue
from pokecon.domain.transport.base import (
    BCON_STATE,
    BconProtocol,
    RawSerialCapable,
    TextRxCapable,
    is_bcon_transport,
)
from pokecon.ui import LogPane


def test_drop_oldest_queue_in_domain_and_reexported() -> None:
    assert LogPane.DropOldestQueue is DropOldestQueue
    q = DropOldestQueue(maxsize=2)
    q.put("a")
    q.put("b")
    q.put("c")
    assert q.take_dropped() == 1
    assert q.take_dropped() == 0
    assert q.get_nowait() == "b"
    assert q.get_nowait() == "c"


def test_json_store_atomic_save_cleans_temp_on_error(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "data.json"
    json_store.save_json_atomic(target, {"ok": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}

    with pytest.raises(TypeError):
        json_store.save_json_atomic(target, {"bad": object()})
    # 失敗時に一時ファイルが残らないこと、元ファイルが壊れないこと。
    assert list(target.parent.glob("*.tmp")) == []
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}


def test_json_store_quarantine_and_profile_path(tmp_path: Path) -> None:
    assert json_store.profile_path("Commands/x.json", "") == "Commands/x.json"
    assert (
        json_store.profile_path("Commands/x.json", "switch1")
        == "Commands/x.switch1.json"
    )
    broken = tmp_path / "broken.json"
    broken.write_text("{bad", encoding="utf-8")
    moved = json_store.quarantine_corrupt(broken)
    assert moved and os.path.isfile(moved)
    assert not broken.exists()


def test_transport_protocols_and_is_bcon_transport() -> None:
    class DummyBcon:
        capability = BCON_STATE

        def send_config(self, type_: int, payload: bytes) -> bool:
            _ = (type_, payload)
            return True

        def request_status(self, timeout: float = 1.0) -> Any:
            _ = timeout
            return None

    dummy = DummyBcon()
    assert isinstance(dummy, BconProtocol)
    assert is_bcon_transport(dummy) is True
    assert is_bcon_transport(None) is False
    assert not isinstance(dummy, RawSerialCapable)
    assert not isinstance(dummy, TextRxCapable)


def test_transport_wire_tap_without_monkey_patching() -> None:
    from pokecon.domain.transport.base import Transport

    class DummyTransport(Transport):
        def __init__(self) -> None:
            self.sent: list[str] = []

        def send_row(self, row: str, measure_perf: bool = True) -> None:
            _ = measure_perf
            self.sent.append(row)

    tr = DummyTransport()
    recorded: list[tuple[float, str]] = []
    tr.set_wire_tap(lambda ts, row: recorded.append((ts, row)))
    # インスタンス __dict__ に send_row を生やさないこと。
    assert "send_row" not in tr.__dict__
    tr.send_row("A 1")
    tr.send_row("A 0")
    assert tr.sent == ["A 1", "A 0"]
    assert [r for _, r in recorded] == ["A 1", "A 0"]

    tr.set_wire_tap(None)
    tr.send_row("B 1")
    assert len(recorded) == 2


def test_config_schema_complete_missing_preserves_behavior() -> None:
    import configparser

    from pokecon.domain import config

    parser = configparser.ConfigParser()
    parser.optionxform = str  # type: ignore[method-assign,assignment]
    parser["General Setting"] = {
        "fps": "999",
        "renderer": "invalid",
        "is_show_realtime": "maybe",
    }
    parser["IMU"] = {
        "source": "unknown",
        "mouse_dpi": "1",
        "gyro_bias": "bad",
    }
    changed = config.complete_missing(parser, legacy_arrangement=True)
    assert parser["General Setting"]["fps"] == "60"
    assert parser["General Setting"]["renderer"] == "auto"
    assert parser["General Setting"]["is_show_realtime"] == "True"
    assert parser["Window"]["arrangement"] == "log_right"
    assert parser["IMU"]["source"] == "hid"
    assert parser["IMU"]["mouse_dpi"] == "800"
    assert parser["IMU"]["gyro_bias"] == "0.0,0.0,0.0"
    assert "General Setting.fps" in changed
    assert "IMU.gyro_bias" in changed
