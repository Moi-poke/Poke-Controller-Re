"""control_protocol.py のトークン検証・クエリ検証・ControlLogRing を検証する。"""

from __future__ import annotations

import pytest
from pokecon.domain.Keys import Button, Hat
from pokecon.domain.control_protocol import (
    STICK_CENTER,
    ControlLogRing,
    ControlOperationError,
    DiscoveryRecord,
    normalize_profile_key,
    parse_control_payload,
    parse_frame_query,
    parse_frame_return,
    parse_input_actions_payload,
    parse_input_hold_payload,
    parse_input_neutral_payload,
    parse_input_posture_payload,
    parse_input_trajectory_payload,
    parse_logs_query,
    parse_run_payload,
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


def test_parse_run_payload_valid_and_name_alias() -> None:
    req = parse_run_payload(
        {
            "target": "A連打",
            "max_seconds": 30,
            "allow_input": True,
            "answers": {"count": 5},
            "input_policy": "default",
        }
    )
    assert req.target == "A連打"
    assert req.max_seconds == 30.0
    assert req.answers == {"count": 5}
    assert req.input_policy == "default"

    # name 別名と answers/input_policy 省略時の既定値
    req_alias = parse_run_payload(
        {"name": "HatchEggs", "max_seconds": 1.5, "allow_input": True}
    )
    assert req_alias.target == "HatchEggs"
    assert req_alias.answers == {}
    assert req_alias.input_policy == "fail"


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ({"target": "A連打", "max_seconds": 10}, "input_not_allowed"),
        (
            {"target": "A連打", "max_seconds": 10, "allow_input": False},
            "input_not_allowed",
        ),
        ({"max_seconds": 10, "allow_input": True}, "invalid_request"),
        ({"target": "   ", "max_seconds": 10, "allow_input": True}, "invalid_request"),
        ({"target": "A連打", "allow_input": True}, "invalid_request"),
        (
            {"target": "A連打", "max_seconds": True, "allow_input": True},
            "invalid_request",
        ),
        (
            {"target": "A連打", "max_seconds": 0.1, "allow_input": True},
            "invalid_request",
        ),
        (
            {"target": "A連打", "max_seconds": 9999, "allow_input": True},
            "invalid_request",
        ),
        (
            {"target": "A連打", "max_seconds": float("nan"), "allow_input": True},
            "invalid_request",
        ),
        (
            {
                "target": "A連打",
                "max_seconds": 10,
                "allow_input": True,
                "answers": ["not-a-dict"],
            },
            "invalid_request",
        ),
        (
            {
                "target": "A連打",
                "max_seconds": 10,
                "allow_input": True,
                "input_policy": "dialog",
            },
            "invalid_request",
        ),
    ],
)
def test_parse_run_payload_rejects_invalid(
    payload: dict[str, object], expected_code: str
) -> None:
    with pytest.raises(ControlOperationError) as exc_info:
        parse_run_payload(payload)
    assert exc_info.value.code == expected_code
    assert exc_info.value.status == 400


def test_parse_control_payload_valid_and_invalid() -> None:
    for action in ("stop", "pause", "resume", "reload"):
        assert parse_control_payload({"action": action.upper()}) == action

    with pytest.raises(ControlOperationError) as exc_info:
        parse_control_payload({"action": "reboot"})
    assert exc_info.value.code == "invalid_request"
    assert exc_info.value.status == 400


def test_parse_input_actions_valid_and_defaults() -> None:
    req = parse_input_actions_payload(
        {
            "allow_input": True,
            "actions": [
                {"press": "a,b", "hat": "up", "left_stick": "UP"},
                {
                    "buttons": ["ZR"],
                    "right_stick": {"angle": 0, "mag": 0.5},
                    "duration_ms": 120,
                    "wait_ms": 50,
                },
                {"wait_ms": 100},
            ],
            "return_frame": {"format": "png", "max_width": 320, "settle_ms": 40},
        }
    )
    assert len(req.steps) == 3
    assert req.steps[0].buttons == (Button.A, Button.B)
    assert req.steps[0].hat == Hat.TOP
    assert req.steps[0].left_stick == (128, 255)
    assert req.steps[0].duration_ms == 80  # 入力あり・省略時既定
    assert req.steps[1].buttons == (Button.ZR,)
    assert req.steps[1].right_stick is not None
    assert req.steps[1].right_stick[0] > STICK_CENTER
    assert req.steps[1].duration_ms == 120
    assert req.steps[1].wait_ms == 50
    assert req.steps[2].buttons == ()
    assert req.steps[2].duration_ms == 0
    assert req.steps[2].wait_ms == 100
    assert req.return_frame is not None
    assert req.return_frame.fmt == "png"
    assert req.return_frame.max_width == 320
    assert req.return_frame.settle_ms == 40


def test_parse_input_actions_guards_and_system_buttons() -> None:
    # allow_input 必須
    with pytest.raises(ControlOperationError) as exc_allow:
        parse_input_actions_payload({"actions": [{"press": "A"}]})
    assert exc_allow.value.code == "input_not_allowed"
    assert exc_allow.value.status == 400

    # HOME / CAPTURE は既定で 403 forbidden_button
    with pytest.raises(ControlOperationError) as exc_sys:
        parse_input_actions_payload(
            {"allow_input": True, "actions": [{"buttons": ["HOME"]}]}
        )
    assert exc_sys.value.code == "forbidden_button"
    assert exc_sys.value.status == 403

    # allow_system_buttons: True なら許可
    ok_sys = parse_input_actions_payload(
        {
            "allow_input": True,
            "allow_system_buttons": True,
            "actions": [{"buttons": ["CAPTURE"], "duration_ms": 50}],
        }
    )
    assert ok_sys.steps[0].buttons == (Button.CAPTURE,)

    # 合計時間上限（10000ms）超過
    with pytest.raises(ControlOperationError) as exc_tot:
        parse_input_actions_payload(
            {
                "allow_input": True,
                "actions": [
                    {"buttons": ["A"], "duration_ms": 5000, "wait_ms": 5000},
                    {"wait_ms": 1},
                ],
            }
        )
    assert exc_tot.value.code == "invalid_request"

    # 未知ボタン・空配列
    with pytest.raises(ControlOperationError):
        parse_input_actions_payload({"allow_input": True, "actions": []})
    with pytest.raises(ControlOperationError):
        parse_input_actions_payload(
            {"allow_input": True, "actions": [{"buttons": ["INVALID_BTN"]}]}
        )


def test_parse_input_actions_expect_change() -> None:
    req = parse_input_actions_payload(
        {
            "allow_input": True,
            "actions": [
                {"press": "A", "expect_change": True},
                {
                    "press": "B",
                    "expect_change": True,
                    "expect_retries": 2,
                    "verify_settle_ms": 100,
                },
                {"press": "X"},
            ],
        }
    )
    assert req.steps[0].expect_change is True
    assert req.steps[0].expect_retries == 1  # 既定
    assert req.steps[0].verify_settle_ms == 350  # 既定
    assert req.steps[1].expect_retries == 2
    assert req.steps[1].verify_settle_ms == 100
    assert req.steps[2].expect_change is False
    assert req.steps[2].expect_retries == 0

    # expect_change には入力が必要（待機のみのステップは不可）
    with pytest.raises(ControlOperationError) as exc_wait:
        parse_input_actions_payload(
            {
                "allow_input": True,
                "actions": [{"wait_ms": 100, "expect_change": True}],
            }
        )
    assert exc_wait.value.code == "invalid_request"

    # expect_change 無しで retries/settle の単独指定は不可
    with pytest.raises(ControlOperationError):
        parse_input_actions_payload(
            {
                "allow_input": True,
                "actions": [{"press": "A", "expect_retries": 1}],
            }
        )

    # 型・範囲検証
    with pytest.raises(ControlOperationError):
        parse_input_actions_payload(
            {
                "allow_input": True,
                "actions": [{"press": "A", "expect_change": "yes"}],
            }
        )
    with pytest.raises(ControlOperationError):
        parse_input_actions_payload(
            {
                "allow_input": True,
                "actions": [{"press": "A", "expect_change": True, "expect_retries": 4}],
            }
        )


def test_parse_frame_return_diff_crop() -> None:
    spec = parse_frame_return({"return_frame": {"diff_crop": True}})
    assert spec is not None
    assert spec.diff_crop is True

    spec_plain = parse_frame_return({"return_frame": True})
    assert spec_plain is not None
    assert spec_plain.diff_crop is False

    # crop との同時指定は不可
    with pytest.raises(ControlOperationError) as exc_crop:
        parse_frame_return(
            {"return_frame": {"diff_crop": True, "crop": [0, 0, 10, 10]}}
        )
    assert exc_crop.value.code == "invalid_request"

    with pytest.raises(ControlOperationError):
        parse_frame_return({"return_frame": {"diff_crop": "yes"}})


def test_parse_input_posture_and_neutral() -> None:
    pos = parse_input_posture_payload(
        {
            "allow_input": True,
            "ttl_ms": 400,
            "buttons": ["A", "ZL"],
            "hat": 2,
            "left_stick": {"x": 200, "y": 50},
            "return_frame": True,
            "settle_ms": 30,
        }
    )
    assert pos.ttl_ms == 400
    assert pos.buttons == (Button.A, Button.ZL)
    assert pos.hat == Hat.RIGHT
    assert pos.left_stick == (200, 50)
    assert pos.right_stick == (STICK_CENTER, STICK_CENTER)
    assert pos.return_frame is not None
    assert pos.return_frame.settle_ms == 30

    # ttl_ms 範囲外・欠落
    with pytest.raises(ControlOperationError):
        parse_input_posture_payload({"allow_input": True, "ttl_ms": 10})
    with pytest.raises(ControlOperationError):
        parse_input_posture_payload({"allow_input": True, "ttl_ms": 6000})
    with pytest.raises(ControlOperationError):
        parse_input_posture_payload({"allow_input": True})

    # neutral は allow_input 不要
    neu = parse_input_neutral_payload({"all": True, "return_frame": True})
    assert neu.clear_all is True
    assert neu.return_frame is not None


def test_parse_input_hold_and_trajectory() -> None:
    hold = parse_input_hold_payload(
        {
            "allow_input": True,
            "duration_ms": 12000,
            "buttons": ["B"],
            "left_stick": "UP",
            "return_frame": True,
        }
    )
    assert hold.duration_ms == 12000
    assert hold.buttons == (Button.B,)
    assert hold.left_stick == (128, 255)
    assert hold.right_stick == (STICK_CENTER, STICK_CENTER)
    assert hold.return_frame is not None

    with pytest.raises(ControlOperationError) as exc_hold_allow:
        parse_input_hold_payload({"duration_ms": 1000, "buttons": ["A"]})
    assert exc_hold_allow.value.code == "input_not_allowed"

    with pytest.raises(ControlOperationError) as exc_hold_sys:
        parse_input_hold_payload(
            {"allow_input": True, "duration_ms": 500, "buttons": ["HOME"]}
        )
    assert exc_hold_sys.value.code == "forbidden_button"
    assert exc_hold_sys.value.status == 403

    with pytest.raises(ControlOperationError):
        parse_input_hold_payload({"allow_input": True, "duration_ms": 0})
    with pytest.raises(ControlOperationError):
        parse_input_hold_payload({"allow_input": True, "duration_ms": 60001})

    traj = parse_input_trajectory_payload(
        {
            "allow_input": True,
            "interpolate": True,
            "interval_ms": 16,
            "waypoints": [
                {"left_stick": "UP", "duration_ms": 200},
                {"left_stick": "RIGHT", "duration_ms": 200, "buttons": ["B"]},
                {"left_stick": "CENTER", "duration_ms": 100},
            ],
        }
    )
    assert traj.interpolate is True
    assert traj.interval_ms == 16
    assert len(traj.waypoints) == 3
    assert traj.waypoints[0].left_stick == (128, 255)
    assert traj.waypoints[1].buttons == (Button.B,)
    assert traj.waypoints[2].duration_ms == 100

    with pytest.raises(ControlOperationError):
        parse_input_trajectory_payload({"allow_input": True, "waypoints": []})
    with pytest.raises(ControlOperationError):
        parse_input_trajectory_payload(
            {"allow_input": True, "waypoints": [{"left_stick": "UP", "duration_ms": 0}]}
        )
    with pytest.raises(ControlOperationError):
        parse_input_trajectory_payload(
            {
                "allow_input": True,
                "waypoints": [{"left_stick": "UP", "duration_ms": 100}],
                "interval_ms": 4,
            }
        )
    with pytest.raises(ControlOperationError) as exc_traj_sys:
        parse_input_trajectory_payload(
            {
                "allow_input": True,
                "waypoints": [{"buttons": ["CAPTURE"], "duration_ms": 100}],
            }
        )
    assert exc_traj_sys.value.code == "forbidden_button"
    assert exc_traj_sys.value.status == 403
    assert parse_frame_return({"return_frame": False}) is None


def test_parse_frame_query_and_return_diff_options() -> None:
    fq = parse_frame_query(
        {"diff_crop": ["1"], "diff_reset": ["true"], "diff_mode": ["tile"]}
    )
    assert fq.diff_crop is True
    assert fq.diff_reset is True
    assert fq.diff_mode == "tile"

    with pytest.raises(ValueError):
        parse_frame_query({"diff_crop": ["1"], "crop": ["0,0,10,10"]})
    with pytest.raises(ValueError):
        parse_frame_query({"diff_mode": ["unknown"]})
    with pytest.raises(ValueError):
        parse_frame_query({"diff_crop": ["maybe"]})

    rf = parse_frame_return(
        {"return_frame": {"diff_crop": True, "diff_mode": "primary"}}
    )
    assert rf is not None
    assert rf.diff_crop is True
    assert rf.diff_mode == "primary"

    with pytest.raises(ControlOperationError) as exc_dm:
        parse_frame_return({"return_frame": {"diff_crop": True, "diff_mode": "bad"}})
    assert exc_dm.value.code == "invalid_request"


def test_parse_stick_diagonal_and_cardinal_are_symmetric() -> None:
    req = parse_input_actions_payload(
        {
            "allow_input": True,
            "actions": [
                {"left_stick": "RIGHT"},
                {"left_stick": "LEFT"},
                {"left_stick": "UP"},
                {"left_stick": "DOWN"},
                {"left_stick": "UP_RIGHT"},
                {"left_stick": "DOWN_LEFT"},
                {"left_stick": {"angle": 45, "mag": 0.0}},
            ],
        }
    )
    assert req.steps[0].left_stick == (255, 128)
    assert req.steps[1].left_stick == (0, 128)
    assert req.steps[2].left_stick == (128, 255)
    assert req.steps[3].left_stick == (128, 0)
    assert req.steps[4].left_stick == (218, 218)
    assert req.steps[5].left_stick == (37, 37)
    assert req.steps[6].left_stick == (128, 128)
