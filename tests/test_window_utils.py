"""WindowUtils.openDirectory と Blockly launcher の Low IL 検知を検証する。"""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path

import pytest
from loguru import logger
from pokecon.ui import WindowUtils
from pokecon.ui.blockly import launcher as blockly_launcher


def test_open_directory_warns_without_launching_on_low_integrity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given: Low IL 環境で、startfile / subprocess.call が呼ばれてはいけない
    warnings: list[str] = []
    sink_id = logger.add(lambda msg: warnings.append(str(msg)), level="WARNING")
    monkeypatch.setattr(WindowUtils, "is_windows_low_integrity", lambda: True)
    monkeypatch.setattr(
        os,
        "startfile",
        lambda _p: (_ for _ in ()).throw(AssertionError("startfile called")),
        raising=False,
    )
    monkeypatch.setattr(
        subprocess,
        "call",
        lambda _cmd: (_ for _ in ()).throw(AssertionError("subprocess.call called")),
    )
    try:
        # When: Windows として存在するフォルダを開く
        WindowUtils.openDirectory(str(tmp_path), "Windows")
    finally:
        logger.remove(sink_id)

    # Then: 警告ログと標準出力に Low IL の案内が出る
    out = capsys.readouterr().out
    assert any("Low" in w for w in warnings)
    assert "Low" in out
    assert os.path.normpath(str(tmp_path)) in out


def test_open_directory_uses_startfile_on_windows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Given: 通常の Windows 環境（Medium IL）
    opened: list[str] = []
    monkeypatch.setattr(WindowUtils, "is_windows_low_integrity", lambda: False)
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(
        subprocess,
        "call",
        lambda _cmd: (_ for _ in ()).throw(AssertionError("unexpected fallback")),
    )

    # When: 存在するフォルダを開く
    WindowUtils.openDirectory(str(tmp_path), "Windows")

    # Then: 非ブロッキングな os.startfile が正規化パスで呼ばれる
    assert opened == [os.path.normpath(str(tmp_path))]


def test_open_directory_falls_back_to_explorer_and_warns_on_abnormal_rc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given: os.startfile が OSError、explorer が 0xC0000142 を返す
    warnings: list[str] = []
    sink_id = logger.add(lambda msg: warnings.append(str(msg)), level="WARNING")
    calls: list[list[str]] = []

    def _fail_startfile(_path: str) -> None:
        raise OSError("association error")

    def _fake_call(cmd: list[str]) -> int:
        calls.append(cmd)
        return 0xC0000142

    monkeypatch.setattr(WindowUtils, "is_windows_low_integrity", lambda: False)
    monkeypatch.setattr(os, "startfile", _fail_startfile, raising=False)
    monkeypatch.setattr(subprocess, "call", _fake_call)
    try:
        # When: 存在するフォルダを開く
        WindowUtils.openDirectory(str(tmp_path), "Windows")
    finally:
        logger.remove(sink_id)

    # Then: explorer へフォールバックし、異常終了コードを 16 進で案内する
    norm = os.path.normpath(str(tmp_path))
    assert calls == [["explorer", norm]]
    out = capsys.readouterr().out
    assert any("0xC0000142" in w for w in warnings)
    assert "0xC0000142" in out
    assert norm in out


def test_open_browser_url_copies_and_warns_without_webbrowser_on_low_integrity(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given: Low IL 環境とクリップボードを持つ偽の root
    warnings: list[str] = []
    sink_id = logger.add(lambda msg: warnings.append(str(msg)), level="WARNING")
    clipboard: list[str] = []

    class _FakeRoot:
        def clipboard_clear(self) -> None:
            clipboard.clear()

        def clipboard_append(self, text: str) -> None:
            clipboard.append(text)

    monkeypatch.setattr(WindowUtils, "is_windows_low_integrity", lambda: True)
    monkeypatch.setattr(
        webbrowser,
        "open",
        lambda _url: (_ for _ in ()).throw(AssertionError("webbrowser.open called")),
    )
    url = "http://127.0.0.1:51793/"
    try:
        # When: ブラウザ起動を呼ぶ
        opened = blockly_launcher._open_browser_url(url, _FakeRoot())
    finally:
        logger.remove(sink_id)

    # Then: False を返し、URL をクリップボードへコピーして案内を出す
    out = capsys.readouterr().out
    assert opened is False
    assert clipboard == [url]
    assert any("Low" in w for w in warnings)
    assert "Low" in out
    assert url in out


def test_open_directory_missing_warns_and_prints_without_creating_by_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given: 未存在のフォルダ（create_if_missing=False が既定）
    missing = tmp_path / "missing_dir"
    warnings: list[str] = []
    sink_id = logger.add(lambda msg: warnings.append(str(msg)), level="WARNING")
    monkeypatch.setattr(WindowUtils, "is_windows_low_integrity", lambda: False)
    monkeypatch.setattr(
        os,
        "startfile",
        lambda _p: (_ for _ in ()).throw(AssertionError("startfile called")),
        raising=False,
    )
    try:
        # When: 既定のまま開く
        WindowUtils.openDirectory(str(missing), "Windows")
    finally:
        logger.remove(sink_id)

    # Then: フォルダは作られず、警告ログと標準出力に案内が出る
    norm = os.path.normpath(str(missing))
    out = capsys.readouterr().out
    assert not missing.exists()
    assert any("見つかりませんでした" in w and norm in w for w in warnings)
    assert "見つかりませんでした" in out
    assert norm in out


def test_open_directory_creates_missing_dir_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Given: 未存在のフォルダで create_if_missing=True
    target = tmp_path / "Captures"
    opened: list[str] = []
    monkeypatch.setattr(WindowUtils, "is_windows_low_integrity", lambda: False)
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)

    # When: 自動作成を有効にして開く
    WindowUtils.openDirectory(str(target), "Windows", create_if_missing=True)

    # Then: フォルダが作成されてから startfile が呼ばれる
    assert target.is_dir()
    assert opened == [os.path.normpath(str(target))]


def test_open_directory_warns_and_prints_when_create_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Given: フォルダ作成が OSError で失敗する環境
    target = tmp_path / "uncreatable"
    warnings: list[str] = []
    sink_id = logger.add(lambda msg: warnings.append(str(msg)), level="WARNING")
    monkeypatch.setattr(WindowUtils, "is_windows_low_integrity", lambda: False)
    monkeypatch.setattr(
        os,
        "makedirs",
        lambda _p, exist_ok=False: (_ for _ in ()).throw(OSError("permission denied")),
    )
    monkeypatch.setattr(
        os,
        "startfile",
        lambda _p: (_ for _ in ()).throw(AssertionError("startfile called")),
        raising=False,
    )
    try:
        # When: 自動作成を有効にして開く
        WindowUtils.openDirectory(str(target), "Windows", create_if_missing=True)
    finally:
        logger.remove(sink_id)

    # Then: 警告ログと標準出力に作成失敗の案内が出る
    norm = os.path.normpath(str(target))
    out = capsys.readouterr().out
    assert any("作成できませんでした" in w and norm in w for w in warnings)
    assert "作成できませんでした" in out
    assert norm in out


def test_is_windows_low_integrity_smoke_false_on_medium_windows() -> None:
    # Given/When/Then: 現行 Windows 開発環境（Medium IL）では False を返す
    if sys.platform != "win32":
        pytest.skip("Windows 専用スモーク検証")
    assert WindowUtils.is_windows_low_integrity() is False
