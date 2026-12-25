#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pack v1 (format: 1)・v0->v1 マイグレーション・promote・サンプル検証テスト。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from pokecon.domain import pack_manifest, pack_zip
from pokecon.runtime import pack_promote, script_pack
from pokecon.runtime.scene_evaluator import save_region, save_template


def test_pack_sample_v1_is_valid_core_pack() -> None:
    sample_dir = Path(__file__).resolve().parent.parent / "docs" / "pack_sample_v1"
    report = pack_zip.validate_staged(sample_dir)
    assert report.ok, report.errors
    assert report.manifest is not None
    assert report.manifest.format == 1
    assert report.manifest.kind == "core"
    assert report.manifest.entry == ""


def test_manifest_v1_validates_kind_and_lib_namespace() -> None:
    # kind=task では entry 必須
    errs_task = pack_manifest.validate_manifest_data(
        {
            "format": 1,
            "name": "my-task",
            "version": "0.1.0",
            "author": "alice",
            "description": "task pack",
            "minAppVersion": "0.1.0",
            "kind": "task",
            "templates": [],
        }
    )
    assert any("entry" in e for e in errs_task)

    # lib は lib/<pack_slug>/ 配下のみ許可
    errs_lib = pack_manifest.validate_manifest_data(
        {
            "format": 1,
            "name": "my-core",
            "version": "0.1.0",
            "author": "alice",
            "description": "core pack",
            "minAppVersion": "0.1.0",
            "kind": "core",
            "templates": [],
            "lib": ["lib/other_core/helper.py"],
        }
    )
    assert any("lib/my_core/" in e for e in errs_lib)

    errs_ok = pack_manifest.validate_manifest_data(
        {
            "format": 1,
            "name": "my-core",
            "version": "0.1.0",
            "author": "alice",
            "description": "core pack",
            "minAppVersion": "0.1.0",
            "kind": "core",
            "templates": [],
            "lib": ["lib/my_core/helper.py"],
        }
    )
    assert errs_ok == []


def test_install_v0_to_v1_migration_requires_and_uninstall(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()

    # 1) v0 パックを導入（Commands/PythonCommands/ へフラット展開）
    v0_src = tmp_path / "v0_src"
    (v0_src / "Commands" / "PythonCommands" / "my_pack").mkdir(parents=True)
    (v0_src / "Commands" / "PythonCommands" / "my_pack" / "Cmd.py").write_text(
        "NAME = 'V0'\n", encoding="utf-8"
    )
    (v0_src / "pokecon.json").write_text(
        json.dumps(
            {
                "name": "my-pack",
                "version": "0.1.0",
                "author": "alice",
                "description": "v0",
                "entry": "my_pack/Cmd.py",
                "minAppVersion": "0.1.0",
                "templates": [],
            }
        ),
        encoding="utf-8",
    )
    v0_zip = tmp_path / "my-pack-0.1.0.zip"
    pack_zip.create_pack(v0_src, v0_zip)
    res_v0 = script_pack.install_zip(app, v0_zip)
    assert res_v0.status == "installed", res_v0.message
    old_entry = app / "Commands" / "PythonCommands" / "my_pack" / "Cmd.py"
    assert old_entry.is_file()

    # 2) requires 未充足の v1 パックは拒否される
    v1_req_src = tmp_path / "v1_req_src"
    v1_req_src.mkdir()
    (v1_req_src / "SKILL.md").write_text("# req\n", encoding="utf-8")
    (v1_req_src / "pokecon.json").write_text(
        json.dumps(
            {
                "format": 1,
                "name": "need-core",
                "version": "0.1.0",
                "author": "alice",
                "description": "needs core",
                "minAppVersion": "0.1.0",
                "kind": "core",
                "requires": ["missing-core>=0.1.0"],
                "templates": [],
                "skill": "SKILL.md",
            }
        ),
        encoding="utf-8",
    )
    req_zip = tmp_path / "need-core.zip"
    pack_zip.create_pack(v1_req_src, req_zip)
    res_req = script_pack.install_zip(app, req_zip)
    assert res_req.status == "failed"
    assert "missing-core" in res_req.message

    # 3) v1 同名パックへ更新 -> 旧フラット配置削除 + Packs/my-pack/ へ一元配置
    v1_src = tmp_path / "v1_src"
    (v1_src / "Commands" / "PythonCommands" / "my_pack").mkdir(parents=True)
    (v1_src / "Commands" / "PythonCommands" / "my_pack" / "Cmd.py").write_text(
        "NAME = 'V1'\n", encoding="utf-8"
    )
    (v1_src / "SKILL.md").write_text("# my-pack v1\n", encoding="utf-8")
    (v1_src / "pokecon.json").write_text(
        json.dumps(
            {
                "format": 1,
                "name": "my-pack",
                "version": "1.0.0",
                "author": "alice",
                "description": "v1",
                "entry": "my_pack/Cmd.py",
                "minAppVersion": "0.1.0",
                "kind": "task",
                "templates": [],
                "skill": "SKILL.md",
            }
        ),
        encoding="utf-8",
    )
    v1_zip = tmp_path / "my-pack-1.0.0.zip"
    pack_zip.create_pack(v1_src, v1_zip)
    res_v1 = script_pack.install_zip(app, v1_zip, allow_overwrite=True)
    assert res_v1.status == "installed", res_v1.message
    assert not old_entry.exists()
    new_entry = (
        app / "Packs" / "my-pack" / "Commands" / "PythonCommands" / "my_pack" / "Cmd.py"
    )
    assert new_entry.is_file()
    assert (app / "Packs" / "my-pack" / "SKILL.md").is_file()

    # 4) アンインストールで Packs/my-pack/ がクリーン削除される
    res_rm = script_pack.uninstall_package(app, "my-pack")
    assert res_rm.status == "removed", res_rm.message
    assert not (app / "Packs" / "my-pack").exists()


def test_promote_pack_and_isolated_loader(tmp_path: Path) -> None:
    app = tmp_path / "app"
    frame = np.full((64, 64, 3), 200, dtype=np.uint8)
    save_template(app, pack="_draft", name="btn", frame=frame, crop=(0, 0, 16, 16))
    save_region(app, pack="_draft", name="msg", rect=(0, 0, 640, 120), ocr=True)

    entry_file = app / "Commands" / "PythonCommands" / "DraftCmd.py"
    entry_file.parent.mkdir(parents=True, exist_ok=True)
    entry_file.write_text(
        "class _Base:\n    pass\n\nclass DraftCmd(_Base):\n    NAME = 'DraftCmd'\n",
        encoding="utf-8",
    )
    res = pack_promote.promote_pack(
        app,
        pack_name="demo-task",
        description="テスト昇格",
        kind="task",
        entry_source="DraftCmd.py",
    )
    assert res["status"] == "ok", res["errors"]
    pdir = app / "Packs" / "demo-task"
    assert (pdir / "pokecon.json").is_file()
    assert (pdir / "SKILL.md").is_file()
    assert (pdir / "regions.yaml").is_file()
    assert (pdir / "Template" / "demo-task" / "btn.png").is_file()

    # 隔離ローダーで PythonCommand サブクラスが読めることも確認
    class _BaseCmd:
        NAME = ""

    cmd_py = pdir / "Commands" / "PythonCommands" / "demo_task" / "DraftCmd.py"
    cmd_py.write_text(
        "from Commands.PythonCommandBase import PythonCommand\n"
        "class DemoLoaded(PythonCommand):\n"
        "    NAME = 'DemoLoaded'\n"
        "    def do(self) -> None:\n"
        "        pass\n",
        encoding="utf-8",
    )
    from pokecon.app.python_command_base import PythonCommand

    loaded = pack_promote.load_pack_command_classes(app, PythonCommand)
    assert any(getattr(c, "NAME", "") == "DemoLoaded" for c in loaded)

    # overwrite=False では既存パックを上書き拒否する
    import pytest

    with pytest.raises(FileExistsError):
        pack_promote.promote_pack(
            app,
            pack_name="demo-task",
            kind="task",
            entry_source="DraftCmd.py",
            overwrite=False,
        )

    # 許可ルート外の entry_source は拒否する
    outside = tmp_path / "evil.py"
    outside.write_text("NAME = 'EVIL'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        pack_promote.promote_pack(
            app,
            pack_name="evil-task",
            kind="task",
            entry_source=str(outside),
        )
    assert not (app / "Packs" / "evil-task").exists()


def test_task_pack_imports_lib_from_required_core_pack(tmp_path: Path) -> None:
    from pokecon.app.python_command_base import PythonCommand

    app = tmp_path / "app"
    core_dir = app / "Packs" / "demo-core"
    (core_dir / "lib" / "demo_core").mkdir(parents=True)
    (core_dir / "lib" / "demo_core" / "__init__.py").write_text("", encoding="utf-8")
    (core_dir / "lib" / "demo_core" / "helper.py").write_text(
        "def tag() -> str:\n    return 'from_core'\n", encoding="utf-8"
    )
    (core_dir / "SKILL.md").write_text("# core\n", encoding="utf-8")
    (core_dir / "pokecon.json").write_text(
        json.dumps(
            {
                "format": 1,
                "name": "demo-core",
                "version": "0.1.0",
                "author": "test",
                "description": "core",
                "minAppVersion": "0.1.0",
                "kind": "core",
                "templates": [],
                "skill": "SKILL.md",
                "lib": [
                    "lib/demo_core/__init__.py",
                    "lib/demo_core/helper.py",
                ],
            }
        ),
        encoding="utf-8",
    )

    task_dir = app / "Packs" / "demo-subtask"
    (task_dir / "Commands" / "PythonCommands" / "demo_subtask").mkdir(parents=True)
    (
        task_dir / "Commands" / "PythonCommands" / "demo_subtask" / "SubCmd.py"
    ).write_text(
        "from demo_core.helper import tag\n"
        "from Commands.PythonCommandBase import PythonCommand\n"
        "class SubCmd(PythonCommand):\n"
        "    NAME = 'SubCmd'\n"
        "    TAG = tag()\n"
        "    def do(self) -> None:\n"
        "        pass\n",
        encoding="utf-8",
    )
    (task_dir / "SKILL.md").write_text("# subtask\n", encoding="utf-8")
    (task_dir / "pokecon.json").write_text(
        json.dumps(
            {
                "format": 1,
                "name": "demo-subtask",
                "version": "0.1.0",
                "author": "test",
                "description": "subtask",
                "minAppVersion": "0.1.0",
                "kind": "task",
                "requires": ["demo-core>=0.1.0"],
                "entry": "demo_subtask/SubCmd.py",
                "templates": [],
                "skill": "SKILL.md",
            }
        ),
        encoding="utf-8",
    )

    loaded = pack_promote.load_pack_command_classes(app, PythonCommand)
    matched = [c for c in loaded if getattr(c, "NAME", "") == "SubCmd"]
    assert matched
    assert getattr(matched[0], "TAG", "") == "from_core"
    assert getattr(matched[0], "_pokecon_pack_name", "") == "demo-subtask"
    assert getattr(matched[0], "_pokecon_pack_requires", ()) == ("demo-core>=0.1.0",)

    # AST 検証では requires 依存パックの slug を警告ゼロで許可する
    report = pack_zip.validate_staged(task_dir)
    assert report.ok, report.errors
    assert report.warnings == [], report.warnings


def test_pack_ast_blocks_internal_and_non_public_imports(tmp_path: Path) -> None:
    # Given: 内部モジュールや公開 API 面外の Commands を import する不正スクリプト
    forbidden_snippets = [
        ("from_pokecon", "from pokecon.ui import LogPane\n"),
        ("import_window", "import Window\n"),
        ("import_pycmd", "import Commands.PythonCommands.Foo\n"),
        ("from_pycmd", "from Commands.PythonCommands.Foo import Bar\n"),
    ]
    app = tmp_path / "app"
    for label, snippet in forbidden_snippets:
        # When: validate_staged で検証する
        pkg = tmp_path / f"staged_{label}"
        entry = pkg / "Commands" / "PythonCommands" / "bad_pack" / "Bad.py"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(snippet, encoding="utf-8")
        (pkg / "SKILL.md").write_text("# bad\n", encoding="utf-8")
        (pkg / "pokecon.json").write_text(
            json.dumps(
                {
                    "format": 1,
                    "name": "bad-pack",
                    "version": "0.1.0",
                    "author": "test",
                    "description": "bad",
                    "minAppVersion": "0.1.0",
                    "kind": "task",
                    "entry": "bad_pack/Bad.py",
                    "templates": [],
                    "skill": "SKILL.md",
                }
            ),
            encoding="utf-8",
        )
        rep = pack_zip.validate_staged(pkg)
        # Then: 導入不可のエラーになる
        assert not rep.ok, label
        assert rep.errors, label

        # When: promote_pack でも同じ不正スクリプトを昇格しようとする
        draft_entry = app / "Commands" / "PythonCommands" / f"Bad_{label}.py"
        draft_entry.parent.mkdir(parents=True, exist_ok=True)
        draft_entry.write_text(snippet, encoding="utf-8")
        res = pack_promote.promote_pack(
            app,
            pack_name=f"bad-{label.replace('_', '-')}",
            kind="task",
            entry_source=draft_entry.name,
        )
        # Then: 失敗して本番 Packs/<name>/ を残さない
        assert res["status"] == "failed", label
        assert res["errors"], label
        assert not (app / "Packs" / f"bad-{label.replace('_', '-')}").exists(), label
