"""/grill-me 合意変更（Phase 1〜3）の単体・契約回帰テスト。"""

from __future__ import annotations

import tkinter as tk

import pytest
from pokecon.domain import inputs
from pokecon.ui.shell.chrome import RightDockShell, StatusBar
from pokecon.ui.shell.tokens import palette_for


def _new_hidden_root() -> tk.Tk:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk が使えません: {exc}")
    root.withdraw()
    return root


def test_bcon_player_number_decodes_official_1p_to_8p() -> None:
    import pokecon.domain.transport.bcon  # noqa: F401
    from pokecon.domain.bcon_status import decode_player_number

    expected = {
        0b0001: 1,
        0b0011: 2,
        0b0111: 3,
        0b1111: 4,
        0b1001: 5,
        0b0101: 6,
        0b1101: 7,
        0b0110: 8,
    }
    for bits, num in expected.items():
        assert decode_player_number(bits) == num
    assert decode_player_number(0b0000) is None
    assert decode_player_number(0b1000) is None


def test_bcon_link_active_detects_bt_timeout_and_wired_state() -> None:
    import pokecon.domain.transport.bcon  # noqa: F401
    from pokecon.domain.bcon_status import (
        STATUS_FLAG_BT_CONNECTED,
        STATUS_FLAG_USB_MOUNTED,
        STATUS_FLAG_WIRED,
        is_bcon_link_active,
    )

    # BT モードで bit6 が落ちていたら排他タイムアウト／切断として扱う
    assert is_bcon_link_active(0x00) is False
    assert is_bcon_link_active(STATUS_FLAG_BT_CONNECTED) is True
    # 有線モードは USB マウントまたは Switch 準備 OK で有効
    assert is_bcon_link_active(STATUS_FLAG_WIRED) is False
    assert is_bcon_link_active(STATUS_FLAG_WIRED | STATUS_FLAG_USB_MOUNTED) is True
    # STATUS 未受信は従来互換で True
    assert is_bcon_link_active(None) is True


def test_inputs_supports_float_bool_and_str_kinds() -> None:
    specs, errors = inputs.parse_spec(
        [
            {"key": "ratio", "kind": "float", "min": 0.0, "max": 1.0, "default": 0.5},
            {"key": "verbose", "kind": "bool", "default": True},
            {"key": "note", "kind": "str", "max_length": 10, "default": "hi"},
        ]
    )
    assert errors == []
    assert [s.kind for s in specs] == ["float", "bool", "str"]
    res = inputs.resolve(
        specs,
        answers={"ratio": "0.25", "verbose": "off", "note": "ok"},
        policy="fail",
        app_dir=None,
    )
    assert res.ok
    assert res.values == {"ratio": 0.25, "verbose": False, "note": "ok"}

    bad = inputs.resolve(
        specs,
        answers={"ratio": "2.0", "verbose": True, "note": "x" * 20},
        policy="fail",
        app_dir=None,
    )
    assert not bad.ok
    assert len(bad.errors) == 2


def test_status_bar_bcon_lamps_and_command_tab_label() -> None:
    import pokecon.domain.transport.bcon  # noqa: F401
    from pokecon.domain.bcon_status import decode_player_lamp, decode_player_number

    root = _new_hidden_root()
    try:
        pal = palette_for("light")
        sb = StatusBar(root, pal)
        sb.set_bcon_lamps(decode_player_lamp(0b1001), decode_player_number(0b1001))
        assert sb.sb_bcon_led.cget("text") == "●○○● 5P"
        sb.set_bcon_lamps((False, False, False, False), None)
        assert sb.sb_bcon_led.cget("text") == "○○○○"
        sb.set_bcon_lamps(None, None)
        assert sb.sb_bcon_led.cget("text") == ""

        dock = RightDockShell(root, pal)
        assert dock.tab_btns["run"].cget("text") == "▶ コマンド"
    finally:
        root.destroy()
