"""script_pack（導入・更新・削除・一覧 / Packs/<name>/ 完結形式）の検証。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from pokecon.domain import pack_zip
from pokecon.runtime import script_pack


def make_src(base: Path, version: str = "1.0.0") -> Path:
    src = base / "src"
    (src / "commands").mkdir(parents=True, exist_ok=True)
    (src / "templates").mkdir(parents=True, exist_ok=True)
    data = {
        "format": 1,
        "name": "my-pack",
        "version": version,
        "author": "alice",
        "description": "sample",
        "commands": ["MyPack.py"],
        "minAppVersion": "0.1.0",
        "templates": ["a.png"],
    }
    (src / "pokecon.json").write_text(json.dumps(data), encoding="utf-8")
    (src / "commands" / "MyPack.py").write_text(
        "from Commands.Keys import Button\n"
        "from Commands.PythonCommandBase import PythonCommand\n",
        encoding="utf-8",
    )
    (src / "templates" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return src


def make_zip(base: Path, version: str = "1.0.0") -> Path:
    out = base / f"my-pack-{version}.zip"
    pack_zip.create_pack(make_src(base / f"v{version}", version), out)
    return out


def test_install_happy_path(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    res = script_pack.install_zip(app, make_zip(tmp_path, "1.0.0"))
    assert res.status == "installed"
    assert (app / "Packs" / "my-pack" / "commands" / "MyPack.py").is_file()
    assert (app / "Packs" / "my-pack" / "templates" / "a.png").is_file()
    assert (app / "Packs" / "my-pack" / ".installed.json").is_file()
    assert not (app / "InstalledPacks").exists()
    assert [r.name for r in script_pack.list_installed(app)] == ["my-pack"]


def test_reinstall_same_version_fails(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    script_pack.install_zip(app, make_zip(tmp_path, "1.0.0"))
    res = script_pack.install_zip(app, make_zip(tmp_path, "1.0.0"))
    assert res.status == "failed"


def test_update_needs_confirm_then_backs_up(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    script_pack.install_zip(app, make_zip(tmp_path, "1.0.0"))
    (app / "Packs" / "my-pack" / "templates" / "a.png").write_bytes(b"old-bytes")
    res = script_pack.install_zip(app, make_zip(tmp_path, "2.0.0"))
    assert res.status == "confirm-overwrite"
    assert res.current_version == "1.0.0"
    res2 = script_pack.install_zip(
        app, make_zip(tmp_path, "2.0.0"), allow_overwrite=True
    )
    assert res2.status == "installed"
    assert res2.backup_rel is not None
    assert (app / res2.backup_rel / "templates/a.png").read_bytes() == b"old-bytes"
    assert (
        app / "Packs" / "my-pack" / "templates" / "a.png"
    ).read_bytes() == b"\x89PNG\r\n\x1a\n"


def test_uninstall_removes_files_and_record(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    script_pack.install_zip(app, make_zip(tmp_path, "1.0.0"))
    res = script_pack.uninstall_package(app, "my-pack")
    assert res.status == "removed"
    assert not (app / "Packs" / "my-pack").exists()
    assert script_pack.list_installed(app) == []
    again = script_pack.uninstall_package(app, "no-such-pack")
    assert again.status == "failed"


def test_install_missing_zip_fails_gracefully(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    res = script_pack.install_zip(app, tmp_path / "no-such.zip")
    assert res.status == "failed"


def test_overwrite_backups_do_not_collide(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    base = tmp_path / "chain"
    base.mkdir()
    script_pack.install_zip(app, make_zip(base / "a", "1.0.0"))
    (app / "Packs" / "my-pack" / "templates" / "a.png").write_bytes(b"old-1")
    first = script_pack.install_zip(
        app, make_zip(base / "b", "2.0.0"), allow_overwrite=True
    )
    (app / "Packs" / "my-pack" / "templates" / "a.png").write_bytes(b"old-2")
    second = script_pack.install_zip(
        app, make_zip(base / "c", "3.0.0"), allow_overwrite=True
    )
    assert first.status == "installed" and second.status == "installed"
    assert first.backup_rel is not None and second.backup_rel is not None
    assert first.backup_rel != second.backup_rel


def test_uninstall_path_escape_rejected(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    assert script_pack.uninstall_package(app, "../../x").status == "failed"
    assert script_pack.uninstall_package(app, "_draft").status == "failed"


def test_install_refuses_unowned_dir_collision(tmp_path: Path) -> None:
    app = tmp_path / "app"
    unowned = app / "Packs" / "other-pack"
    unowned.mkdir(parents=True)
    keep = unowned / "keep.txt"
    keep.write_text("# 手書き\n", encoding="utf-8")

    src = tmp_path / "other" / "src"
    (src / "commands").mkdir(parents=True)
    data = {
        "format": 1,
        "name": "other-pack",
        "version": "1.0.0",
        "author": "bob",
        "description": "other",
        "commands": ["MyPack.py"],
        "minAppVersion": "0.1.0",
        "templates": [],
    }
    (src / "pokecon.json").write_text(json.dumps(data), encoding="utf-8")
    (src / "commands" / "MyPack.py").write_text(
        "from Commands.Keys import Button\n", encoding="utf-8"
    )
    zip_path = tmp_path / "other-pack.zip"
    pack_zip.create_pack(src, zip_path)

    res = script_pack.install_zip(app, zip_path)

    assert res.status == "failed"
    assert "衝突" in res.message
    assert keep.read_text(encoding="utf-8") == "# 手書き\n"
    assert not (app / "Packs" / ".backup").exists()


def test_install_unsupported_compression_fails_gracefully(
    tmp_path: Path, monkeypatch
) -> None:
    app = tmp_path / "app"
    app.mkdir()
    zip_path = make_zip(tmp_path, "1.0.0")

    def raise_unsupported(*_args, **_kwargs):
        raise NotImplementedError("compression method 9")

    monkeypatch.setattr(zipfile.ZipFile, "open", raise_unsupported)
    res = script_pack.install_zip(app, zip_path)

    assert res.status == "failed"
    assert "zip を開けません" in res.message


def test_update_rollback_preserves_existing_pack_on_replace_failure(
    tmp_path: Path, monkeypatch
) -> None:
    """上書き時の os.replace が失敗しても旧パックが完全保持されること。"""
    import os

    app = tmp_path / "app"
    app.mkdir()
    script_pack.install_zip(app, make_zip(tmp_path / "v1", "1.0.0"))
    tpl = app / "Packs" / "my-pack" / "templates" / "a.png"
    tpl.write_bytes(b"keep-old")
    real_replace = os.replace
    calls = {"n": 0}

    def fail_second_replace(src: str | Path, dst: str | Path) -> None:
        s_str = str(src)
        d_str = str(dst)
        if ".staging_" in s_str and d_str.endswith("my-pack"):
            calls["n"] += 1
            raise OSError("locked by antivirus")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_second_replace)
    res = script_pack.install_zip(
        app, make_zip(tmp_path / "v2", "2.0.0"), allow_overwrite=True
    )
    assert res.status == "failed"
    assert calls["n"] == 1
    assert tpl.is_file()
    assert tpl.read_bytes() == b"keep-old"
