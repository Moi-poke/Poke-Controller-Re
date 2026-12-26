"""pack_manifest（format: 1 / Packs/<name>/ 完結形式）の検証。"""

from __future__ import annotations

import json
from pathlib import Path

from pokecon.domain.pack_manifest import (
    load_manifest,
    validate_manifest_data,
    validate_package_layout,
)


def good_data() -> dict:
    return {
        "format": 1,
        "name": "my-pack",
        "version": "1.0.0",
        "author": "alice",
        "description": "sample",
        "commands": ["MyPack.py"],
        "minAppVersion": "0.1.0",
        "templates": ["a.png"],
    }


def test_good_data_has_no_errors() -> None:
    assert validate_manifest_data(good_data()) == []


def test_format_zero_is_rejected() -> None:
    data = good_data()
    data["format"] = 0
    errors = validate_manifest_data(data)
    assert any("format: 0" in e for e in errors)


def test_missing_field_reports_name() -> None:
    data = good_data()
    del data["author"]
    errors = validate_manifest_data(data)
    assert any("author" in e for e in errors)


def test_bad_name_rejected() -> None:
    data = good_data()
    data["name"] = "../evil"
    assert validate_manifest_data(data) != []


def test_dotdot_command_rejected() -> None:
    data = good_data()
    data["commands"] = ["../evil.py"]
    assert validate_manifest_data(data) != []


def test_absolute_template_rejected() -> None:
    data = good_data()
    data["templates"] = ["C:/abs/a.png"]
    assert validate_manifest_data(data) != []


def test_bad_extension_rejected() -> None:
    data = good_data()
    data["templates"] = ["a.txt"]
    assert validate_manifest_data(data) != []


def test_blocks_yaml_field_validated() -> None:
    data = good_data()
    data["blocks"] = "blocks.yaml"
    assert validate_manifest_data(data) == []

    data["blocks"] = "blocks.txt"
    assert any(".yaml" in e for e in validate_manifest_data(data))


def test_load_manifest_reads_file(tmp_path: Path) -> None:
    p = tmp_path / "pokecon.json"
    p.write_text(json.dumps(good_data()), encoding="utf-8")
    m = load_manifest(p)
    assert m.name == "my-pack"
    assert m.commands == ("MyPack.py",)
    assert m.entry == "MyPack.py"
    assert m.templates == ["a.png"]


def test_validate_package_layout_checks_files(tmp_path: Path) -> None:
    (tmp_path / "commands").mkdir(parents=True)
    (tmp_path / "templates").mkdir(parents=True)
    data = good_data()
    data["blocks"] = "blocks.yaml"
    (tmp_path / "pokecon.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "commands" / "MyPack.py").write_text("# ok\n", encoding="utf-8")
    (tmp_path / "templates" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "blocks.yaml").write_text("blocks: []\n", encoding="utf-8")
    assert validate_package_layout(tmp_path) == []


def test_entry_segments_reject_hyphen_dir() -> None:
    from pokecon.domain.pack_manifest import validate_entry_segments

    errors = validate_entry_segments("my-pack/MyPack.py")
    assert any("フォルダ名" in e for e in errors)


def test_entry_segments_accept_flat_and_ident_dir() -> None:
    from pokecon.domain.pack_manifest import validate_entry_segments

    assert validate_entry_segments("MyPack.py") == []
    assert validate_entry_segments("my_pack/MyPack.py") == []


def test_reserved_names_are_rejected() -> None:
    """Given: Windows の予約名 / When: 検証 / Then: 断ること。"""
    data = good_data()
    data["name"] = "CON"
    assert any("予約名" in e for e in validate_manifest_data(data))

    data = good_data()
    data["commands"] = ["con.py"]
    assert any("予約名" in e for e in validate_manifest_data(data))


def test_backslash_traversal_is_rejected() -> None:
    """Given: バックスラッシュの親参照 / When: 検証 / Then: 断ること。"""
    data = good_data()
    data["commands"] = ["..\\..\\evil.py"]
    assert any(".." in e for e in validate_manifest_data(data))


def test_trailing_dot_and_bad_chars_are_rejected() -> None:
    """Given: 末尾ドット・不正文字 / When: 検証 / Then: 断ること。"""
    data = good_data()
    data["templates"] = ["x/a?.png"]
    assert any("使えません" in e for e in validate_manifest_data(data))

    data = good_data()
    data["templates"] = ["x/a.png."]
    assert any("末尾" in e for e in validate_manifest_data(data))
