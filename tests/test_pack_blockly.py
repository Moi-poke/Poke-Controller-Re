"""packにおける `.blockly.json` 同梱の検証。実機・GUIなしで回す。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from pokecon.domain import pack_zip
from pokecon.runtime import script_pack

ENTRY_PY = (
    "from Commands.Keys import Button\n"
    "from Commands.PythonCommandBase import PythonCommand\n"
    "\n\n"
    "class PackCmd(PythonCommand):\n"
    '    NAME = "配布"\n'
    "\n"
    "    def do(self) -> None:\n"
    "        self.press(Button.A)\n"
)

WS_JSON = json.dumps({"format": 2, "workspace": {"blocks": {"blocks": []}}})

MANIFEST = {
    "format": 1,
    "name": "my-pack",
    "version": "1.0.0",
    "author": "tester",
    "description": "blockly同梱の検証",
    "commands": ["MyEntry.py"],
    "minAppVersion": "0.1.0",
    "templates": ["a.png"],
}


def make_staged(base: Path, *, with_json: bool) -> Path:
    staged = base / "staged"
    (staged / "commands").mkdir(parents=True)
    (staged / "templates").mkdir(parents=True)
    (staged / "pokecon.json").write_text(
        json.dumps(MANIFEST, ensure_ascii=False), encoding="utf-8"
    )
    (staged / "commands" / "MyEntry.py").write_text(ENTRY_PY, encoding="utf-8")
    if with_json:
        (staged / "commands" / "MyEntry.blockly.json").write_text(
            WS_JSON, encoding="utf-8"
        )
    (staged / "templates" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return staged


def test_create_includes_companion_json(tmp_path: Path) -> None:
    staged = make_staged(tmp_path, with_json=True)
    names = pack_zip.create_pack(staged, tmp_path / "out.zip")
    assert "commands/MyEntry.blockly.json" in names
    with zipfile.ZipFile(tmp_path / "out.zip") as zf:
        assert zf.read("commands/MyEntry.blockly.json").decode("utf-8") == WS_JSON


def test_create_without_json_stays_compatible(tmp_path: Path) -> None:
    staged = make_staged(tmp_path, with_json=False)
    names = pack_zip.create_pack(staged, tmp_path / "out.zip")
    assert "commands/MyEntry.blockly.json" not in names
    assert "commands/MyEntry.py" in names


def test_install_and_uninstall_carry_json(tmp_path: Path) -> None:
    staged = make_staged(tmp_path, with_json=True)
    pack_zip.create_pack(staged, tmp_path / "out.zip")
    app = tmp_path / "app"
    app.mkdir()
    res = script_pack.install_zip(app, tmp_path / "out.zip")
    assert res.status == "installed"
    assert "Packs/my-pack/commands/MyEntry.blockly.json" in res.files
    assert (app / "Packs" / "my-pack" / "commands" / "MyEntry.blockly.json").is_file()
    un = script_pack.uninstall_package(app, "my-pack")
    assert un.status == "removed"
    assert not (app / "Packs" / "my-pack").exists()
