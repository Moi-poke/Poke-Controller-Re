"""Unit tests for build_window_title and AppController."""

from __future__ import annotations

from pokecon.app.app_controller import build_window_title
from pokecon.domain.connection_state import ConnectionSnapshot


def test_build_window_title_formats_disconnected_and_profile() -> None:
    # Given: 未接続・プロファイル switch1
    snap = ConnectionSnapshot(phase="disconnected", opened=False, port_name="")
    # When: タイトルを生成する
    title = build_window_title(
        "Poke-Controller Re:",
        "v4.0.2",
        profile="switch1",
        snapshot=snap,
        selected_port="COM3",
        running_command="",
        paused=False,
        stop_waited_ms=0,
    )
    # Then: プロファイル -> 選択ポート(状態) -> アプリ名の順になる
    assert title == "[switch1] COM3(未接続) - Poke-Controller Re: v4.0.2"


def test_build_window_title_shows_running_paused_and_stop_wait() -> None:
    # Given: 接続済み・長いコマンド名・一時停止・停止待ち 3 秒
    snap = ConnectionSnapshot(phase="ready", opened=True, port_name="COM9")
    # When
    title = build_window_title(
        "Poke-Controller Re:",
        "v4.0.2",
        profile="",
        snapshot=snap,
        selected_port="COM3",
        running_command="A" * 25,
        paused=True,
        stop_waited_ms=3500,
        command_max=20,
    )
    # Then: 開いているポート名を優先し、コマンド名を省略してマークを付ける
    expected_cmd = "A" * 19 + "…"
    assert (
        title
        == f"COM9(接続済み) ⏸{expected_cmd} ⏳停止待ち 3秒 - Poke-Controller Re: v4.0.2"
    )


def test_build_window_title_distinguishes_failed_phase_by_opened() -> None:
    # Given: failed でポートが開いている場合と開いていない場合
    closed_fail = ConnectionSnapshot(phase="failed", opened=False, port_name="")
    opened_fail = ConnectionSnapshot(phase="failed", opened=True, port_name="COM5")
    # When / Then
    assert "接続失敗" in build_window_title(
        "App",
        "v1",
        profile="",
        snapshot=closed_fail,
        selected_port="COM5",
        running_command="",
        paused=False,
        stop_waited_ms=0,
    )
    assert "HELLO 失敗" in build_window_title(
        "App",
        "v1",
        profile="",
        snapshot=opened_fail,
        selected_port="",
        running_command="",
        paused=False,
        stop_waited_ms=0,
    )
