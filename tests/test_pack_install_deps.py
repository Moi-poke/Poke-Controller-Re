"""承認済みのみ依存導入を実行する検証（Packs/<name>/ 完結形式）。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from pokecon.domain import pack_zip
from pokecon.runtime import script_pack


def _make_zip_with_dep(base: Path, dep: str = "somelib_xyz_unknown_aaa") -> Path:
    src = base / "src"
    (src / "commands").mkdir(parents=True)
    (src / "templates").mkdir(parents=True)
    data = {
        "format": 1,
        "name": "my-pack",
        "version": "1.0.0",
        "author": "tester",
        "description": "依存導入の検証",
        "commands": ["MyPack.py"],
        "minAppVersion": "0.1.0",
        "templates": ["a.png"],
    }
    (src / "pokecon.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    (src / "commands" / "MyPack.py").write_text(
        f"from Commands.Keys import Button\nimport {dep}\n",
        encoding="utf-8",
    )
    (src / "templates" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    out = base / "my-pack.zip"
    pack_zip.create_pack(src, out)
    return out


def test_unapproved_install_deps_never_runs_subprocess(tmp_path: Path) -> None:
    with patch.object(script_pack.subprocess, "run", autospec=True) as mock_run:
        res = script_pack.install_dependencies(
            ["somelib_xyz_unknown_aaa"], allow_install_deps=False
        )
        assert res.status == "confirm-install-deps"
        mock_run.assert_not_called()


def test_unapproved_install_zip_never_runs_subprocess(tmp_path: Path) -> None:
    zip_path = _make_zip_with_dep(tmp_path / "pack")
    app = tmp_path / "app"
    app.mkdir()
    with patch.object(script_pack.subprocess, "run", autospec=True) as mock_run:
        res = script_pack.install_zip(app, zip_path)
        assert res.status == "confirm-install-deps"
        mock_run.assert_not_called()
    assert not (app / "Packs" / "my-pack" / "commands" / "MyPack.py").is_file()


def test_approved_install_deps_runs_pip_with_captured_output() -> None:
    import sys

    done = MagicMock()
    done.returncode = 0
    done.stdout = "ok-stdout"
    done.stderr = "ok-stderr"
    with patch.object(
        script_pack.subprocess, "run", autospec=True, return_value=done
    ) as mock_run:
        res = script_pack.install_dependencies(
            ["somelib_xyz_unknown_aaa"], allow_install_deps=True
        )
        assert res.status == "installed"
        assert res.deps_stdout == "ok-stdout"
        assert res.deps_stderr == "ok-stderr"
    assert mock_run.call_count == 1
    args, kwargs = mock_run.call_args
    cmd = list(args[0])
    assert cmd[:4] == [sys.executable, "-m", "pip", "install"]
    assert "somelib_xyz_unknown_aaa" in cmd
    assert kwargs.get("capture_output") is True
    assert kwargs.get("encoding") == "utf-8"
    assert kwargs.get("errors") == "replace"
    assert isinstance(kwargs.get("timeout"), (int, float))


def test_install_deps_failure_returns_failed_with_output() -> None:
    done = MagicMock()
    done.returncode = 1
    done.stdout = "fail-out"
    done.stderr = "fail-err"
    with patch.object(script_pack.subprocess, "run", autospec=True, return_value=done):
        res = script_pack.install_dependencies(
            ["somelib_xyz_unknown_aaa"], allow_install_deps=True
        )
        assert res.status == "failed"
        assert "fail-out" in res.message or "fail-err" in res.message


def test_install_deps_timeout_returns_failed() -> None:
    with patch.object(
        script_pack.subprocess,
        "run",
        autospec=True,
        side_effect=subprocess.TimeoutExpired(cmd="pip", timeout=1),
    ):
        res = script_pack.install_dependencies(
            ["somelib_xyz_unknown_aaa"], allow_install_deps=True
        )
        assert res.status == "failed"


def test_approved_install_zip_runs_pip_then_installs(tmp_path: Path) -> None:
    zip_path = _make_zip_with_dep(tmp_path / "pack")
    app = tmp_path / "app"
    app.mkdir()
    done = MagicMock()
    done.returncode = 0
    done.stdout = "ok"
    done.stderr = ""
    with patch.object(
        script_pack.subprocess, "run", autospec=True, return_value=done
    ) as mock_run:
        res = script_pack.install_zip(app, zip_path, allow_install_deps=True)
        assert res.status == "installed"
        mock_run.assert_called_once()
    assert (app / "Packs" / "my-pack" / "commands" / "MyPack.py").is_file()
    rec = script_pack.read_record(app, "my-pack")
    assert rec is not None
    assert "somelib_xyz_unknown_aaa" in rec.dependencies


def test_install_zip_skips_pip_when_collision_or_overwrite_rejected(
    tmp_path: Path,
) -> None:
    zip_path = _make_zip_with_dep(tmp_path / "pack")
    app = tmp_path / "app"
    target = app / "Packs" / "my-pack"
    target.mkdir(parents=True)
    with patch.object(script_pack, "install_dependencies", autospec=True) as mock_deps:
        res = script_pack.install_zip(app, zip_path, allow_install_deps=True)
        assert res.status == "failed"
        mock_deps.assert_not_called()


def test_install_dependencies_blocks_pip_option_injection() -> None:
    """Given: `-` 始まりのフラグ文字列 / When: 導入 / Then: subprocess を呼ばず拒否し通常時は `--` 区切りを使う。"""
    import sys

    for bad in ("--pre", "-e", "--find-links", ".hidden", "pkg-"):
        with patch.object(script_pack.subprocess, "run", autospec=True) as mock_run:
            res = script_pack.install_dependencies([bad], allow_install_deps=True)
            assert res.status == "failed", bad
            mock_run.assert_not_called()

    done = MagicMock()
    done.returncode = 0
    done.stdout = ""
    done.stderr = ""
    with patch.object(
        script_pack.subprocess, "run", autospec=True, return_value=done
    ) as mock_run:
        res = script_pack.install_dependencies(
            ["requests==2.32.0"], allow_install_deps=True
        )
        assert res.status == "installed"
    cmd = list(mock_run.call_args.args[0])
    assert cmd == [sys.executable, "-m", "pip", "install", "--", "requests==2.32.0"]
