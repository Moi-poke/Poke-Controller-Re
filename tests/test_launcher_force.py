"""launcher --force / write_lock 原子性 / sanitize_profile の回帰検証."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from pokecon.app import launcher


def test_launch_force_steals_lock(monkeypatch, tmp_path: Path) -> None:
    """--force 相当で既存ロックを奪って起動できること (RED: force 引数なし)."""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "WINDOW_SCRIPT", str(tmp_path / "Window.py"))
    (tmp_path / "Window.py").write_text("# dummy", encoding="utf-8")
    # 生きている別プロセスが握っている想定
    monkeypatch.setattr(launcher, "running_pid", lambda profile: 999999)
    monkeypatch.setattr(launcher, "STARTUP_GRACE_SEC", 0.0)

    class FakeProc:
        pid = 12345

        def poll(self) -> None:
            return None

    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **k: FakeProc())

    import tempfile

    real_tmp = tempfile.NamedTemporaryFile

    def fake_tmp(*a, **k):
        return real_tmp(*a, **k)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", fake_tmp)
    written: dict = {}

    def fake_write_lock(profile: str, pid: int) -> None:
        written["profile"] = profile
        written["pid"] = pid

    monkeypatch.setattr(launcher, "write_lock", fake_write_lock)
    # force=True で奪えること。現行は引数なしのため TypeError (RED).
    pid = launcher.launch("prof", force=True)  # type: ignore[call-arg]
    assert pid == 12345
    assert written["pid"] == 12345


def test_write_lock_is_atomic(monkeypatch, tmp_path: Path) -> None:
    """write_lock が temp+os.replace で原子的に書くこと (RED: 直接 open)."""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    calls: list = []
    real_replace = os.replace

    def spy_replace(src: str, dst: str) -> None:
        calls.append((src, dst))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    launcher.write_lock("", 4242)
    assert calls, "os.replace が呼ばれていない (非原子)"
    import json

    data = json.loads((tmp_path / "pokecon.lock").read_text(encoding="utf-8"))
    assert data["pid"] == 4242


def test_sanitize_profile_no_syspath_pollution() -> None:
    """sanitize_profile 連打で sys.path が膨らまないこと (RED: 毎回 insert)."""
    before = list(sys.path)
    try:
        launcher.sanitize_profile("abc")
        launcher.sanitize_profile("abc")
        launcher.sanitize_profile("def")
        assert sys.path.count(launcher.APP_DIR) <= 1
    finally:
        # 汚染分を戻す (テスト隔離用)
        while sys.path.count(launcher.APP_DIR) > before.count(launcher.APP_DIR):
            sys.path.remove(launcher.APP_DIR)


def test_launch_force_restores_lock_on_popen_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """--forceで奪った後に起動できなくても被害者の目印を残す。"""
    import json

    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "WINDOW_SCRIPT", str(tmp_path / "Window.py"))
    (tmp_path / "Window.py").write_text("# dummy", encoding="utf-8")
    victim = 777777
    launcher.write_lock("prof", victim)
    before = (tmp_path / "pokecon.prof.lock").read_bytes()

    def boom(*args: object, **kwargs: object) -> object:
        raise OSError("起動できません")

    monkeypatch.setattr(launcher.subprocess, "Popen", boom)
    try:
        launcher.launch("prof", force=True)
    except launcher.LaunchError:
        pass
    else:
        raise AssertionError("LaunchError が出るはず")
    after = tmp_path / "pokecon.prof.lock"
    assert after.is_file(), "被害者の目印が消えている"
    data = json.loads(after.read_bytes().decode("utf-8"))
    assert int(data.get("pid", 0)) == victim
    assert after.read_bytes() == before


def test_read_summary_reads_percent_literally(monkeypatch, tmp_path: Path) -> None:
    """com_port_name の % が補間エラーにならず literal に読めること."""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "SETTING_GLOB", str(tmp_path / "settings*.ini"))
    (tmp_path / "settings.a.ini").write_text(
        "[General Setting]\ncom_port_name = COM 100%\n", encoding="utf-8"
    )
    try:
        assert launcher.read_summary("a")["com"] == "COM 100%"
        assert "a" in launcher.list_profiles()
    finally:
        while str(tmp_path) in sys.path:
            sys.path.remove(str(tmp_path))


def test_list_profiles_skips_unsanitized_names(monkeypatch, tmp_path: Path) -> None:
    """settings.a.b.ini は a_b に正規化されるため一覧に出さないこと."""
    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher, "SETTING_GLOB", str(tmp_path / "settings*.ini"))
    (tmp_path / "settings.a.b.ini").write_text(
        "[General Setting]\ncom_port_name = COM 7\n", encoding="utf-8"
    )
    (tmp_path / "settings.a_b.ini").write_text(
        "[General Setting]\ncom_port_name = COM 8\n", encoding="utf-8"
    )
    try:
        profiles = launcher.list_profiles()
    finally:
        while str(tmp_path) in sys.path:
            sys.path.remove(str(tmp_path))
    assert "a_b" in profiles
    assert "a.b" not in profiles


def test_duplicate_preserves_settings_bytes(monkeypatch, tmp_path: Path) -> None:
    """読めない文字や改行を含む設定も、複製時にはそのまま残す。"""
    from types import SimpleNamespace

    monkeypatch.setattr(launcher, "APP_DIR", str(tmp_path))
    monkeypatch.setattr(launcher.tksimple, "askstring", lambda *a, **k: "backup")
    source = tmp_path / "settings.source.ini"
    body = b"[General Setting]\r\ncom_port_name = COM1\r\n; \xff\xfe\r\n"
    source.write_bytes(body)
    status: dict = {}
    window = SimpleNamespace(
        selected_profile=lambda: "source",
        master=None,
        refresh=lambda: None,
        status=SimpleNamespace(config=lambda **kw: status.update(kw)),
    )

    launcher.LauncherWindow.on_duplicate(window)

    assert (tmp_path / "settings.backup.ini").read_bytes() == body
    assert source.read_bytes() == body
    assert "backup を作成しました" in status["text"]


def test_on_start_passes_force_after_duplicate_confirm(monkeypatch) -> None:
    """二重起動確認ダイアログで OK を押した後、launch(..., force=True) で起動すること。"""
    from types import SimpleNamespace

    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(launcher, "running_pid", lambda profile: 4321)
    monkeypatch.setattr(launcher.tkmsg, "askokcancel", lambda *a, **k: True)

    def fake_launch(profile: str, force: bool = False) -> int:
        calls.append((profile, force))
        return 9876

    monkeypatch.setattr(launcher, "launch", fake_launch)
    window = SimpleNamespace(
        selected_profile=lambda: "switch1",
        start_button=SimpleNamespace(configure=lambda **kw: None),
        status=SimpleNamespace(config=lambda **kw: None),
        master=SimpleNamespace(
            update_idletasks=lambda: None,
            after=lambda *a, **k: None,
            destroy=lambda: None,
        ),
    )

    launcher.LauncherWindow.on_start(window)

    assert calls == [("switch1", True)]
