"""launcher.py の Control API 起動オプション・永続化・CLI・GUI の回帰テスト."""

from __future__ import annotations

import json
import os
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pokecon.app import launcher


def _write_settings(root: Path, profile: str, com: str = "COM3") -> Path:
    path = root / (f"settings.{profile}.ini" if profile else "settings.ini")
    path.write_text(
        f"[General Setting]\ncom_port_name = {com}\ncamera_id = 0\nfps = 60\n",
        encoding="utf-8",
    )
    return path


def _make_fake_proc(pid: int = 24680) -> Any:
    class FakeProc:
        def __init__(self, proc_pid: int) -> None:
            self.pid = proc_pid

        def poll(self) -> None:
            return None

    return FakeProc(pid)


def _create_hidden_tk_root() -> tk.Tk:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.fail(f"Tk の初期化に失敗しました: {exc}")
    root.withdraw()
    return root


def test_normalize_control_api_mode_and_cli_args_cover_all_modes() -> None:
    """Given 4 つの正規モードと不正値、When 正規化と CLI 引数変換を行うと、Then 仕様どおりの値を返す。"""
    assert launcher.normalize_control_api_mode("off") == "off"
    assert launcher.normalize_control_api_mode("readonly") == "readonly"
    assert launcher.normalize_control_api_mode("READWRITE") == "readwrite"
    assert launcher.normalize_control_api_mode(" direct_input ") == "direct_input"
    assert launcher.normalize_control_api_mode("invalid") == "off"
    assert launcher.normalize_control_api_mode(None) == "off"

    assert launcher.control_api_cli_args("off") == []
    assert launcher.control_api_cli_args("readonly") == ["--control-api"]
    assert launcher.control_api_cli_args("readwrite") == ["--control-api-write"]
    assert launcher.control_api_cli_args("direct_input") == [
        "--control-api-direct-input"
    ]
    assert launcher.control_api_cli_args("unknown") == []


def test_launcher_prefs_roundtrip_atomic_save_and_off_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given 一時 APP_DIR、When プロファイル別モードを保存・off 化・削除すると、Then 原子的保存とキー整理が行われる。"""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    replace_calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replace_calls.append((os.fspath(src), os.fspath(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)

    assert launcher.get_profile_control_api_mode("") == "off"
    assert launcher.set_profile_control_api_mode("", "readwrite") is True
    assert launcher.set_profile_control_api_mode("switch1", "direct_input") is True
    assert replace_calls, "os.replace が呼ばれていない（非原子保存）"

    raw = json.loads(Path(launcher.prefs_path()).read_text(encoding="utf-8"))
    assert raw["profiles"] == {"default": "readwrite", "switch1": "direct_input"}
    assert launcher.get_profile_control_api_mode("") == "readwrite"
    assert launcher.get_profile_control_api_mode("switch1") == "direct_input"

    # off へ戻したプロファイルは JSON から取り除かれる
    assert launcher.set_profile_control_api_mode("", "off") is True
    raw_after_off = json.loads(Path(launcher.prefs_path()).read_text(encoding="utf-8"))
    assert raw_after_off["profiles"] == {"switch1": "direct_input"}

    launcher.delete_profile_prefs("switch1")
    raw_after_del = json.loads(Path(launcher.prefs_path()).read_text(encoding="utf-8"))
    assert raw_after_del["profiles"] == {}


def test_load_launcher_prefs_survives_corrupt_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given 破損した launcher_prefs.json、When 読み込むと、Then 例外を出さず空辞書を返す。"""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    prefs_file = Path(launcher.prefs_path())
    prefs_file.parent.mkdir(parents=True, exist_ok=True)
    prefs_file.write_text("{broken json", encoding="utf-8")

    assert launcher.load_launcher_prefs() == {}
    assert launcher.get_profile_control_api_mode("switch1") == "off"

    # 存在しないファイルに対する削除も安全に完了する
    prefs_file.unlink()
    launcher.delete_profile_prefs("switch1")
    assert not prefs_file.exists()


@pytest.mark.parametrize(
    ("mode", "expected_flags"),
    [
        ("off", []),
        ("readonly", ["--control-api"]),
        ("readwrite", ["--control-api-write"]),
        ("direct_input", ["--control-api-direct-input"]),
    ],
)
def test_launch_passes_expected_control_api_flag(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
    expected_flags: list[str],
) -> None:
    """Given 各 Control API モード、When launch() を呼ぶと、Then Window.py に正しいフラグだけを渡す。"""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "WINDOW_SCRIPT", str(tmp_path / "Window.py"))
    (tmp_path / "Window.py").write_text("# dummy\n", encoding="utf-8")
    monkeypatch.setattr(launcher, "STARTUP_GRACE_SEC", 0.0)
    captured: list[list[str]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        captured.append(list(cmd))
        return _make_fake_proc(31415)

    monkeypatch.setattr(launcher.subprocess, "Popen", fake_popen)

    pid = launcher.launch("switch1", control_api_mode=mode)
    assert pid == 31415
    assert len(captured) == 1
    cmd = captured[0]
    assert "--profile" in cmd
    assert "switch1" in cmd
    for flag in (
        "--control-api",
        "--control-api-write",
        "--control-api-direct-input",
    ):
        assert (flag in cmd) == (flag in expected_flags)


def test_main_uses_saved_pref_and_supports_one_shot_cli_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given 記憶値が direct_input のプロファイル、When CLI で起動すると、Then 記憶値継承・1回上書き・競合拒否が効く。"""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "cleanup_boot_logs", lambda: None)
    monkeypatch.setattr(launcher, "running_pid", lambda _profile: 0)
    launcher.set_profile_control_api_mode("switch1", "direct_input")

    calls: list[tuple[str, bool, str]] = []

    def fake_launch(
        profile: str, force: bool = False, control_api_mode: str = "off"
    ) -> int:
        calls.append((profile, force, control_api_mode))
        return 11111

    monkeypatch.setattr(launcher, "launch", fake_launch)

    assert launcher.main(["--profile", "switch1"]) == 0
    assert launcher.main(["--profile", "switch1", "--control-api"]) == 0
    assert launcher.main(["--profile", "switch1", "--no-control-api"]) == 0

    assert calls == [
        ("switch1", False, "direct_input"),
        ("switch1", False, "readonly"),
        ("switch1", False, "off"),
    ]
    # 1 回限りの CLI 指定は保存済みプリファレンスを書き換えない
    assert launcher.get_profile_control_api_mode("switch1") == "direct_input"

    with pytest.raises(SystemExit) as exc_info:
        launcher.main(["--profile", "switch1", "--no-control-api", "--control-api"])
    assert exc_info.value.code == 2


def test_main_list_prints_api_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Given プロファイルと記憶値、When --list を実行すると、Then api=<mode> が出力される。"""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "SETTING_GLOB", str(tmp_path / "settings*.ini"))
    monkeypatch.setattr(launcher, "cleanup_boot_logs", lambda: None)
    monkeypatch.setattr(launcher, "running_pid", lambda _profile: 0)
    _write_settings(tmp_path, "")
    _write_settings(tmp_path, "switch1", com="COM5")
    launcher.set_profile_control_api_mode("switch1", "readwrite")

    rc = launcher.main(["--list"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "api=off" in out
    assert "api=readwrite" in out


def test_running_control_api_mode_checks_matching_pid_without_deleting_stale(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given ディスカバリ JSON、When PID 一致/不一致で照会すると、Then 一致時のみモードを返しファイルを削除しない。"""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    disc_dir = tmp_path / ".runtime"
    disc_dir.mkdir(parents=True, exist_ok=True)
    disc_file = disc_dir / "control.switch1.json"
    disc_file.write_text(
        json.dumps(
            {
                "version": 1,
                "pid": 5555,
                "profile": "switch1",
                "host": "127.0.0.1",
                "port": 61234,
                "token": "tok",
                "mode": "readwrite",
                "started_at": "2026-12-26T12:00:00+09:00",
            }
        ),
        encoding="utf-8",
    )

    assert launcher.running_control_api_mode("switch1", pid=5555) == "readwrite"
    assert launcher.running_control_api_mode("switch1", pid=9999) is None
    assert launcher.running_control_api_mode("switch1", pid=0) is None
    assert disc_file.is_file(), "stale なディスカバリファイルを勝手に削除してはいけない"


def test_launcher_window_control_api_columns_selection_warning_and_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Given 複数プロファイルと実 Tk ウィンドウ、When 操作すると、Then 一覧・記憶・警告表示・起動引数・削除・複製が仕様どおり動く。"""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "SETTING_GLOB", str(tmp_path / "settings*.ini"))
    monkeypatch.setattr(launcher, "running_pid", lambda _profile: 0)
    _write_settings(tmp_path, "", com="COM1")
    _write_settings(tmp_path, "switch1", com="COM5")
    launcher.set_profile_control_api_mode("switch1", "readwrite")

    root = _create_hidden_tk_root()
    try:
        win = launcher.LauncherWindow(root)
        # 6 列構成に control_api が含まれていること
        assert "control_api" in win.COLUMNS
        assert len(win.COLUMNS) == 6
        assert win.tree.set("switch1", "control_api") != win.tree.set(
            "\x00default", "control_api"
        )

        # switch1 を選択するとラジオボタンが readwrite に追従すること
        win.tree.selection_set("switch1")
        win.on_select_profile()
        assert win.control_api_var.get() == "readwrite"
        assert "LauncherWarn" not in str(win.control_api_desc.cget("style"))

        # direct_input に切り替えると保存され、Treeview と警告表示が更新されること
        win.control_api_var.set("direct_input")
        win.on_control_api_change()
        assert launcher.get_profile_control_api_mode("switch1") == "direct_input"
        assert "直接入力" in win.tree.set("switch1", "control_api")
        assert str(win.control_api_desc.cget("style")) == "LauncherWarn.TLabel"
        assert "⚠" in str(win.control_api_desc.cget("text"))

        # on_start() が選択中モードを launch() へ渡すこと
        launch_calls: list[tuple[str, bool, str]] = []

        def fake_launch(
            profile: str, force: bool = False, control_api_mode: str = "off"
        ) -> int:
            launch_calls.append((profile, force, control_api_mode))
            return 22222

        monkeypatch.setattr(launcher, "launch", fake_launch)
        monkeypatch.setattr(root, "after", lambda *_a, **_k: None)
        win.on_start()
        assert launch_calls == [("switch1", False, "direct_input")]

        # on_duplicate() で複製先プロファイルは安全側既定 off になること
        launcher.set_profile_control_api_mode("switch2", "direct_input")
        monkeypatch.setattr(launcher.tksimple, "askstring", lambda *_a, **_k: "switch2")
        win.tree.selection_set("switch1")
        win.on_duplicate()
        assert launcher.get_profile_control_api_mode("switch2") == "off"

        # on_delete() で該当プロファイルのプリファレンスが削除されること
        monkeypatch.setattr(launcher.tkmsg, "askokcancel", lambda *_a, **_k: True)
        win.tree.selection_set("switch1")
        win.on_delete()
        assert launcher.get_profile_control_api_mode("switch1") == "off"
        assert "switch1" not in launcher.load_launcher_prefs()
    finally:
        root.destroy()


def test_launcher_window_on_start_keeps_off_two_arg_compat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given control_api_var 未設定または off、When on_start() を呼ぶと、Then launch(profile, force=...) の 2 引数互換を維持する。"""
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(launcher, "running_pid", lambda _profile: 0)

    def fake_launch(profile: str, force: bool = False) -> int:
        calls.append((profile, force))
        return 33333

    monkeypatch.setattr(launcher, "launch", fake_launch)
    window = SimpleNamespace(
        selected_profile=lambda: "switch1",
        control_api_var=SimpleNamespace(get=lambda: "off"),
        start_button=SimpleNamespace(configure=lambda **_kw: None),
        status=SimpleNamespace(config=lambda **_kw: None),
        master=SimpleNamespace(
            update_idletasks=lambda: None,
            after=lambda *_a, **_k: None,
            destroy=lambda: None,
        ),
    )

    launcher.LauncherWindow.on_start(window)
    assert calls == [("switch1", False)]
