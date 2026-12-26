"""不足依存の検出と導入確認の検証（Packs/<name>/ 完結形式）。"""

from __future__ import annotations

import json
from pathlib import Path

from pokecon.domain import pack_zip
from pokecon.domain.user_api_allowlist import THIRD_PARTY
from pokecon.runtime import script_pack


def _write_entry(base: Path, source: str) -> Path:
    entry = base / "entry.py"
    entry.write_text(source, encoding="utf-8")
    return entry


def _make_zip_with_entry(base: Path, entry_source: str) -> Path:
    src = base / "src"
    (src / "commands").mkdir(parents=True)
    (src / "templates").mkdir(parents=True)
    data = {
        "format": 1,
        "name": "my-pack",
        "version": "1.0.0",
        "author": "tester",
        "description": "不足依存の検証",
        "commands": ["MyPack.py"],
        "minAppVersion": "0.1.0",
        "templates": ["a.png"],
    }
    (src / "pokecon.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    (src / "commands" / "MyPack.py").write_text(entry_source, encoding="utf-8")
    (src / "templates" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    out = base / "my-pack.zip"
    pack_zip.create_pack(src, out)
    return out


def test_missing_deps_unknown_top_level(tmp_path: Path) -> None:
    entry = _write_entry(
        tmp_path,
        "import json\nimport cv2\nimport somelib_xyz_unknown_aaa\n",
    )
    missing = pack_zip.missing_third_party(entry)
    assert "somelib_xyz_unknown_aaa" in missing
    assert "json" not in missing
    assert "cv2" not in missing
    assert not (set(missing) & set(THIRD_PARTY))


def test_missing_deps_from_import_form(tmp_path: Path) -> None:
    entry = _write_entry(
        tmp_path,
        "from somelib_xyz_unknown_bbb import foo\n",
    )
    missing = pack_zip.missing_third_party(entry)
    assert "somelib_xyz_unknown_bbb" in missing


def test_confirm_install_deps_blocks_without_approval(tmp_path: Path) -> None:
    zip_path = _make_zip_with_entry(
        tmp_path / "pack",
        "from Commands.Keys import Button\nimport somelib_xyz_unknown_aaa\n",
    )
    app = tmp_path / "app"
    app.mkdir()
    res = script_pack.install_zip(app, zip_path)
    assert res.status == "confirm-install-deps"
    assert not (app / "Packs" / "my-pack" / "commands" / "MyPack.py").is_file()
