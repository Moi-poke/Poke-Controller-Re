#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Blockly v2 ランタイムサービス層・2 層拡張・刷新 Packs のテスト。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pokecon.domain import pack_manifest, pack_zip
from pokecon.domain.blockly.patch import PatchOp
from pokecon.domain.blockly.schema import (
    BlocklyDocument,
    BlocklyMeta,
    ScopeSpec,
    parse_document,
)
from pokecon.domain.blockly.validator import validate_generated_code
from pokecon.runtime import pack_promote, script_pack
from pokecon.runtime.blockly import (
    BlocklyService,
    ExtensionRegistry,
    ExternalEditConflictError,
    LiveHub,
    RevisionConflictError,
)
from pokecon.runtime.command_context import ScreenHandle


def _make_minimal_doc(
    stem: str = "TestCmd",
    *,
    name: str = "テストコマンド",
    scope: ScopeSpec | None = None,
    requires: tuple[str, ...] = (),
    do_block: dict[str, Any] | None = None,
    py_sha256: str = "",
) -> BlocklyDocument:
    prog: dict[str, Any] = {
        "type": "pokecon_program",
        "id": "prog1",
        "fields": {"NAME": name},
    }
    if do_block is not None:
        prog["inputs"] = {"DO": {"block": do_block}}
    return BlocklyDocument(
        meta=BlocklyMeta(
            stem=stem,
            name=name,
            scope=scope or ScopeSpec(kind="standalone", pack=""),
            requires=requires,
            py_sha256=py_sha256,
        ),
        inputs=(),
        workspace={
            "blocks": {
                "languageVersion": 0,
                "blocks": [prog],
            }
        },
    )


def _write_pack_manifest(
    pdir: Path,
    *,
    name: str,
    version: str = "0.1.0",
    kind: str = "task",
    commands: list[str] | None = None,
    templates: list[str] | None = None,
    requires: list[str] | None = None,
    blocks: str = "",
    lib: list[str] | None = None,
) -> Path:
    pdir.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {
        "format": 1,
        "name": name,
        "version": version,
        "author": "tester",
        "description": f"{name} テストパック",
        "minAppVersion": "0.1.0",
        "kind": kind,
        "requires": list(requires or []),
        "commands": list(commands or []),
        "templates": list(templates or []),
    }
    if blocks:
        data["blocks"] = blocks
    if lib is not None:
        data["lib"] = list(lib)
    mf = pdir / "pokecon.json"
    mf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return mf


def test_pack_blocks_yaml_loads_safe_extensions_and_isolates_invalid_defs(
    tmp_path: Path,
) -> None:
    # Given: 正当な call_command/recognize/lib 定義と不正な emit/lib 名前空間を含む blocks.yaml
    pack_dir = tmp_path / "Packs" / "demo-pack"
    _write_pack_manifest(pack_dir, name="demo-pack", kind="core", requires=["base-lib"])
    (pack_dir / "blocks.yaml").write_text(
        """
categoryLabel: デモ拡張
blocks:
  - id: demo_call
    label: デモ呼び出し
    kind: statement
    emit:
      type: call_command
      command: DemoCmd
  - id: demo_rec
    label: デモ認識
    kind: value
    output: Boolean
    emit:
      type: recognize
      recognizer: demo_checker
  - id: demo_lib
    label: デモライブラリ
    kind: statement
    emit:
      type: lib
      function: demo_pack.helper.run
  - id: demo_bad_emit
    label: 禁止コード
    kind: statement
    emit:
      type: exec
      code: "import os"
  - id: demo_bad_ns
    label: 他パック参照
    kind: statement
    emit:
      type: lib
      function: evil_mod.pwn
""".strip(),
        encoding="utf-8",
    )
    reg = ExtensionRegistry(tmp_path)

    # When: 拡張を再読込する
    report = reg.reload()

    # Then: 正当な 3 件のみ登録され、不正な 2 件は errors に隔離される
    assert set(report.loaded_ids) == {"demo_call", "demo_rec", "demo_lib"}
    assert len(report.errors) == 2
    assert any("demo_bad_emit" in e or "emit.type" in e for e in report.errors)
    assert any("evil_mod" in e for e in report.errors)


def test_gemini_decision_plugin_generates_valid_code_and_isolates_broken_plugin(
    tmp_path: Path,
) -> None:
    # Given: 実リポジトリの gemini_decision.py と意図的に壊したプラグインを配置する
    plugin_dir = tmp_path / "plugins" / "blockly_blocks"
    plugin_dir.mkdir(parents=True)
    src_plugin = (
        Path(__file__).resolve().parents[1]
        / "SerialController"
        / "plugins"
        / "blockly_blocks"
        / "gemini_decision.py"
    )
    (plugin_dir / "gemini_decision.py").write_text(
        src_plugin.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (plugin_dir / "broken_plugin.py").write_text(
        "raise RuntimeError('boom')\n", encoding="utf-8"
    )
    svc = BlocklyService(tmp_path)

    # When: 拡張を再読込して Gemini 2 ブロックを使うドキュメントを生成する
    report = svc.reload_extensions()
    assert set(report["loadedIds"]) == {"gemini_decide_yes_no", "gemini_decide_choice"}
    assert any("broken_plugin.py" in e for e in report["errors"])

    doc = _make_minimal_doc(
        stem="GeminiTest",
        do_block={
            "type": "controls_if",
            "id": "if1",
            "inputs": {
                "IF0": {
                    "block": {
                        "type": "gemini_decide_yes_no",
                        "id": "g1",
                        "fields": {
                            "PROMPT": "バトル画面ですか？",
                            "THRESHOLD": 0.85,
                            "CROP": "10,20,300,200",
                        },
                    }
                },
                "DO0": {
                    "block": {
                        "type": "variables_set",
                        "id": "v1",
                        "fields": {"VAR": "ans"},
                        "inputs": {
                            "VALUE": {
                                "block": {
                                    "type": "gemini_decide_choice",
                                    "id": "g2",
                                    "fields": {
                                        "PROMPT": "どれ？",
                                        "CHOICES": "たたかう,にげる",
                                        "MIN_CONFIDENCE": 0.7,
                                    },
                                }
                            }
                        },
                    }
                },
            },
        },
    )
    preview = svc.generate_preview(doc)

    # Then: AST 公開面検証をエラー 0 で通過し、control_server を import しない
    assert "self.decideYesNo(" in preview["code"]
    assert "self.decideChoice(" in preview["code"]
    assert "control_server" not in preview["code"]
    assert not [d for d in preview["diagnostics"] if d["level"] == "error"]
    assert not validate_generated_code(preview["code"])


def test_blockly_service_roundtrip_pack_save_v1_reject_and_unknown_block_lossless(
    tmp_path: Path,
) -> None:
    # Given: パック・単独・旧 v1 ファイルを用意する
    pack_dir = tmp_path / "Packs" / "my-game"
    _write_pack_manifest(pack_dir, name="my-game", kind="task", commands=[])
    standalone_dir = tmp_path / "Commands" / "PythonCommands"
    standalone_dir.mkdir(parents=True)
    (standalone_dir / "LegacyV1.blockly.json").write_text(
        json.dumps({"name": "Legacy", "workspace": {}}), encoding="utf-8"
    )
    svc = BlocklyService(tmp_path)

    # When: Pack スコープへ保存・読込し、一覧・削除を確認する
    doc = _make_minimal_doc(
        stem="PackCmd",
        name="パックコマンド",
        scope=ScopeSpec(kind="pack", pack="my-game"),
        requires=("swsh-core",),
        do_block={
            "type": "pokecon_press",
            "id": "p1",
            "fields": {"TARGET": "Button.A", "DURATION": 0.1, "WAIT": 0.5},
        },
    )
    saved = svc.save_workspace(doc)
    assert saved["pyWritten"] is True
    assert (pack_dir / "commands" / "PackCmd.py").is_file()
    assert (pack_dir / "commands" / "PackCmd.blockly.json").is_file()
    mf = pack_manifest.load_manifest(pack_dir / "pokecon.json")
    assert "PackCmd.py" in mf.commands

    loaded = svc.load_workspace("pack:my-game", "PackCmd", prefer_session=False)
    assert "_pokecon_pack_requires = ('swsh-core',)" in loaded["code"]

    listing = svc.list_workspaces()
    assert any(
        item["stem"] == "LegacyV1" and item["legacyV1"] is True for item in listing
    )
    assert any(
        item["stem"] == "PackCmd" and item["scope"]["pack"] == "my-game"
        for item in listing
    )

    with pytest.raises(ValueError, match="v1"):
        svc.load_workspace("standalone", "LegacyV1", prefer_session=False)

    # When: 未導入拡張ブロックのみを含むドキュメントを保存する
    unknown_doc = _make_minimal_doc(
        stem="UnknownCmd",
        do_block={
            "type": "pokecon_unknown_block",
            "id": "u1",
            "fields": {
                "ORIG_TYPE": "future_plugin_block",
                "RAW_JSON": '{"type":"future_plugin_block"}',
            },
        },
    )
    unk_saved = svc.save_workspace(unknown_doc)

    # Then: `.blockly.json` のみ無損失保存し、`.py` は生成しない
    assert unk_saved["pyWritten"] is False
    assert (standalone_dir / "UnknownCmd.blockly.json").is_file()
    assert not (standalone_dir / "UnknownCmd.py").exists()

    # Delete removes files and updates manifest
    svc.delete_workspace("pack:my-game", "PackCmd")
    assert not (pack_dir / "commands" / "PackCmd.py").exists()
    mf_after = pack_manifest.load_manifest(pack_dir / "pokecon.json")
    assert "PackCmd.py" not in mf_after.commands


def test_external_py_edit_protection_blocks_overwrite_until_forced(
    tmp_path: Path,
) -> None:
    # Given: Blockly から保存済みの .py を外部から直接書き換える
    svc = BlocklyService(tmp_path)
    doc = _make_minimal_doc(
        stem="GuardCmd",
        do_block={
            "type": "pokecon_wait",
            "id": "w1",
            "fields": {"SEC": 1.0},
        },
    )
    saved = svc.save_workspace(doc)
    py_path = Path(saved["pyPath"])
    py_path.write_text("# external hand edit\n", encoding="utf-8")

    # When: 再読込すると externalPyModified=True になり、強制無し保存は拒否される
    loaded = svc.load_workspace("standalone", "GuardCmd", prefer_session=False)
    assert loaded["externalPyModified"] is True
    loaded_doc, _ = parse_document(loaded["document"])
    assert loaded_doc is not None

    with pytest.raises(ExternalEditConflictError):
        svc.save_workspace(loaded_doc, force_overwrite_external=False)

    # Then: force_overwrite_external=True を指定した時のみ上書き保存できる
    forced = svc.save_workspace(loaded_doc, force_overwrite_external=True)
    assert forced["pyWritten"] is True
    assert "self.wait(1)" in py_path.read_text(encoding="utf-8")


def test_edit_session_live_hub_and_ai_patch_modes(tmp_path: Path) -> None:
    # Given: 初期ワークスペースを保存する
    hub = LiveHub()
    svc = BlocklyService(tmp_path, live_hub=hub)
    doc = _make_minimal_doc(
        stem="LiveCmd",
        do_block={
            "type": "pokecon_wait",
            "id": "w1",
            "fields": {"SEC": 1.0},
        },
    )
    saved = svc.save_workspace(doc)
    py_path = Path(saved["pyPath"])
    initial_py = py_path.read_text(encoding="utf-8")

    # When: ブラウザが購読し編集同期後、AI パッチを適用する
    sub_id, q = hub.subscribe()
    try:
        synced_doc = _make_minimal_doc(
            stem="LiveCmd",
            do_block={
                "type": "pokecon_wait",
                "id": "w1",
                "fields": {"SEC": 2.5},
            },
            py_sha256=saved["pySha256"],
        )
        sync_res = svc.sync_session(synced_doc)
        rev = sync_res["revision"]

        # 競合する base_revision は RevisionConflictError
        with pytest.raises(RevisionConflictError):
            svc.patch_workspace(
                "standalone",
                "LiveCmd",
                [PatchOp(op="set_field", block_id="w1", field="SEC", value=3.0)],
                base_revision=rev + 99,
            )

        patched = svc.patch_workspace(
            "standalone",
            "LiveCmd",
            [PatchOp(op="set_field", block_id="w1", field="SEC", value=3.0)],
            base_revision=rev,
            summary="待ち時間を3秒へ",
        )
        # Then: ブラウザ接続中はディスクを書き換えず SSE で patch_applied を配信する
        assert patched["savedToDisk"] is False
        assert py_path.read_text(encoding="utf-8") == initial_py
        assert "self.wait(3)" in patched["code"]
        assert patched["patch"]["inverseOps"]
        events = []
        while not q.empty():
            events.append(q.get_nowait()["event"])
        assert "patch_applied" in events
    finally:
        hub.unsubscribe(sub_id)

    # When: ブラウザ未接続＋クリーン状態では AI パッチがディスクへ保存される
    svc2 = BlocklyService(tmp_path)
    loaded2 = svc2.load_workspace("standalone", "LiveCmd", prefer_session=False)
    patched2 = svc2.patch_workspace(
        "standalone",
        "LiveCmd",
        [PatchOp(op="set_field", block_id="w1", field="SEC", value=4.0)],
        base_revision=loaded2["revision"],
        summary="オフラインで4秒へ",
    )
    assert patched2["savedToDisk"] is True
    assert "self.wait(4)" in py_path.read_text(encoding="utf-8")


def test_screen_handle_check_watch_runs_matching_rule_cooperatively(
    tmp_path: Path,
) -> None:
    # Given: 常に一致する HSV 条件と回復ステップを持つ watch ルールを用意する
    pack_dir = tmp_path / "Packs" / "watch-test"
    watch_dir = pack_dir / "watch"
    watch_dir.mkdir(parents=True)
    (watch_dir / "recover.yaml").write_text(
        """
rules:
  blue_alert:
    action: recover
    when:
      kind: hsv
      lower: [100, 100, 100]
      upper: [130, 255, 255]
      ratio: 0.5
    cooldown_s: 0.0
    max_attempts: 3
    steps:
      - buttons: [A]
        duration_s: 0.1
        wait_s: 0.1
""".strip(),
        encoding="utf-8",
    )
    pressed: list[tuple[Any, float, float]] = []

    class _FakeCmd:
        def press(self, btn: Any, duration: float = 0.1, wait: float = 0.1) -> None:
            pressed.append((btn, duration, wait))

    blue_frame = np.full((60, 60, 3), (255, 0, 0), dtype=np.uint8)
    screen = ScreenHandle(
        "run-1",
        frame_getter=lambda: blue_frame,
        app_dir=str(tmp_path),
        active_pack="watch-test",
        command=_FakeCmd(),
    )

    # When: 名前指定で check_watch を呼ぶ
    recovered = screen.check_watch("blue_alert")

    # Then: 同一スレッド上で回復が発火しルール名を返す
    assert recovered == ["blue_alert"]
    assert len(pressed) == 1
    assert screen.check_watch("non_existent_rule") == []


def test_unified_packs_multi_commands_templates_blocks_and_zip_install(
    tmp_path: Path,
) -> None:
    # Given: 複数コマンド・templates/・blocks.yaml を持つ Packs/<name>/ を構築する
    src_pack = tmp_path / "src_pack"
    (src_pack / "commands").mkdir(parents=True)
    (src_pack / "templates").mkdir(parents=True)
    (src_pack / "commands" / "CmdOne.py").write_text(
        "from Commands.PythonCommandBase import PythonCommand\n"
        "class CmdOne(PythonCommand):\n"
        "    NAME = 'CmdOne'\n"
        "    def do(self):\n"
        "        pass\n",
        encoding="utf-8",
    )
    (src_pack / "commands" / "CmdTwo.py").write_text(
        "from Commands.PythonCommandBase import PythonCommand\n"
        "class CmdTwo(PythonCommand):\n"
        "    NAME = 'CmdTwo'\n"
        "    def do(self):\n"
        "        pass\n",
        encoding="utf-8",
    )
    (src_pack / "templates" / "anchor.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (src_pack / "blocks.yaml").write_text("blocks: []\n", encoding="utf-8")
    _write_pack_manifest(
        src_pack,
        name="multi-pack",
        version="1.0.0",
        commands=["CmdOne.py", "CmdTwo.py"],
        templates=["anchor.png"],
        blocks="blocks.yaml",
    )

    # 旧 format: 0 は拒否される
    assert any(
        "format: 0" in e
        for e in pack_manifest.validate_manifest_data({"format": 0, "name": "old"})
    )

    # When: zip 梱包して別 app_dir へ導入し、複数コマンドをロードする
    out_zip = tmp_path / "multi-pack.zip"
    names = pack_zip.create_pack(src_pack, out_zip)
    assert "commands/CmdOne.py" in names
    assert "commands/CmdTwo.py" in names
    assert "templates/anchor.png" in names
    assert "blocks.yaml" in names

    app_dir = tmp_path / "app"
    inst = script_pack.install_zip(app_dir, out_zip)
    assert inst.status == "installed"
    assert (app_dir / "Packs" / "multi-pack" / ".installed.json").is_file()
    assert not (app_dir / "InstalledPacks").exists()

    from Commands.PythonCommandBase import PythonCommand

    loaded_classes = pack_promote.load_pack_command_classes(app_dir, PythonCommand)
    loaded_names = sorted(getattr(c, "NAME", "") for c in loaded_classes)
    assert loaded_names == ["CmdOne", "CmdTwo"]
    assert all(
        getattr(c, "_pokecon_pack_name", "") == "multi-pack" for c in loaded_classes
    )

    # 削除で Packs/multi-pack ごと消える
    uninst = script_pack.uninstall_package(app_dir, "multi-pack")
    assert uninst.status == "removed"
    assert not (app_dir / "Packs" / "multi-pack").exists()

    # 念のため zip の整合性も確認
    assert zipfile.is_zipfile(out_zip)


def test_extension_scope_isolation_custom_blocks_yaml_and_size_limit(
    tmp_path: Path,
) -> None:
    # Given: パック A（カスタム manifest.blocks）、パック B、サイズ超過パック C
    pack_a = tmp_path / "Packs" / "pack-a"
    _write_pack_manifest(
        pack_a, name="pack-a", kind="core", blocks="custom_blocks.yaml"
    )
    (pack_a / "custom_blocks.yaml").write_text(
        """
blocks:
  - id: shared_ext_id
    label: パックA専用
    kind: statement
    emit:
      type: call_command
      command: CmdA
""".strip(),
        encoding="utf-8",
    )
    pack_b = tmp_path / "Packs" / "pack-b"
    _write_pack_manifest(pack_b, name="pack-b", kind="core")
    (pack_b / "blocks.yaml").write_text(
        """
blocks:
  - id: shared_ext_id
    label: パックB専用
    kind: statement
    emit:
      type: call_command
      command: CmdB
""".strip(),
        encoding="utf-8",
    )
    pack_big = tmp_path / "Packs" / "pack-big"
    _write_pack_manifest(pack_big, name="pack-big", kind="core")
    (pack_big / "blocks.yaml").write_text(
        "blocks: []\n" + ("# " + "x" * 100 + "\n") * 3000, encoding="utf-8"
    )

    reg = ExtensionRegistry(tmp_path)
    report = reg.reload()

    # Then: 別パック間の同 ID は衝突せず両パックに隔離登録され、過大 YAML は拒否される
    assert any("サイズ上限" in e for e in report.errors)
    assert "shared_ext_id" not in reg.get_extensions_for(ScopeSpec("standalone", ""))
    ext_a = reg.get_extensions_for(ScopeSpec("pack", "pack-a"))
    ext_b = reg.get_extensions_for(ScopeSpec("pack", "pack-b"))
    assert ext_a["shared_ext_id"].label == "パックA専用"
    assert ext_b["shared_ext_id"].label == "パックB専用"
    ext_req = reg.get_extensions_for(ScopeSpec("standalone", ""), requires=("pack-a",))
    assert ext_req["shared_ext_id"].label == "パックA専用"


def test_rename_workspace_legacy_entry_preservation_and_per_workspace_sse(
    tmp_path: Path,
) -> None:
    # Given: 旧 entry を持つパックと、別コマンド A/B
    pack_dir = tmp_path / "Packs" / "legacy-entry-pack"
    pack_dir.mkdir(parents=True)
    (pack_dir / "pokecon.json").write_text(
        json.dumps(
            {
                "format": 1,
                "name": "legacy-entry-pack",
                "version": "0.1.0",
                "author": "test",
                "description": "legacy entry test",
                "entry": "ExistingMain.py",
                "minAppVersion": "0.1.0",
                "kind": "task",
                "templates": [],
            }
        ),
        encoding="utf-8",
    )
    hub = LiveHub()
    svc = BlocklyService(tmp_path, live_hub=hub)

    doc_pack = _make_minimal_doc(
        stem="AddedCmd",
        scope=ScopeSpec(kind="pack", pack="legacy-entry-pack"),
        do_block={"type": "pokecon_wait", "id": "w1", "fields": {"SEC": 1.0}},
    )
    svc.save_workspace(doc_pack)
    mf = pack_manifest.load_manifest(pack_dir / "pokecon.json")
    assert "ExistingMain.py" in mf.commands
    assert "AddedCmd.py" in mf.commands

    # rename_workspace で旧ファイル・旧セッションが消えること
    renamed = svc.rename_workspace(
        "pack:legacy-entry-pack",
        "AddedCmd",
        "standalone",
        "MovedCmd",
        new_name="移動後コマンド",
    )
    assert renamed["stem"] == "MovedCmd"
    assert not (pack_dir / "commands" / "AddedCmd.py").exists()
    assert (tmp_path / "Commands" / "PythonCommands" / "MovedCmd.py").is_file()
    mf_after = pack_manifest.load_manifest(pack_dir / "pokecon.json")
    assert "AddedCmd.py" not in mf_after.commands
    assert "ExistingMain.py" in mf_after.commands

    # ワークスペース単位 SSE: CmdA を開いている最中に閉中 CmdB をパッチ -> CmdB はディスク保存
    doc_a = _make_minimal_doc(
        stem="CmdA",
        do_block={"type": "pokecon_wait", "id": "wa", "fields": {"SEC": 1.0}},
    )
    doc_b = _make_minimal_doc(
        stem="CmdB",
        do_block={"type": "pokecon_wait", "id": "wb", "fields": {"SEC": 1.0}},
    )
    svc.save_workspace(doc_a)
    saved_b = svc.save_workspace(doc_b)
    sub_id, _q = hub.subscribe(active_key=("standalone", "", "CmdA"))
    try:
        loaded_b = svc.load_workspace("standalone", "CmdB", prefer_session=False)
        patched_b = svc.patch_workspace(
            "standalone",
            "CmdB",
            [PatchOp(op="set_field", block_id="wb", field="SEC", value=5.0)],
            base_revision=loaded_b["revision"],
        )
        assert patched_b["savedToDisk"] is True
        assert "self.wait(5)" in Path(saved_b["pyPath"]).read_text(encoding="utf-8")
    finally:
        hub.unsubscribe(sub_id)


def test_load_workspace_cached_session_detects_external_py_modification(
    tmp_path: Path,
) -> None:
    # Given: 保存済みワークスペースを一度ロードしてセッションキャッシュに載せる
    svc = BlocklyService(tmp_path)
    doc = _make_minimal_doc(
        stem="ExtCheck",
        do_block={"type": "pokecon_wait", "id": "w1", "fields": {"SEC": 1.0}},
    )
    saved = svc.save_workspace(doc)
    first = svc.load_workspace("standalone", "ExtCheck", prefer_session=True)
    assert first["externalPyModified"] is False

    # When: ディスク上の .py を外部編集して prefer_session=True で再読込する
    py_path = Path(saved["pyPath"])
    py_path.write_text(
        py_path.read_text(encoding="utf-8") + "\n# external edit\n",
        encoding="utf-8",
    )
    reloaded = svc.load_workspace("standalone", "ExtCheck", prefer_session=True)

    # Then: キャッシュ経由でも外部編集フラグが即座に True になる
    assert reloaded["externalPyModified"] is True


def test_rename_workspace_blocks_when_source_py_externally_modified(
    tmp_path: Path,
) -> None:
    # Given: 保存後に .py が外部で直接編集されたワークスペース
    svc = BlocklyService(tmp_path)
    doc = _make_minimal_doc(
        stem="ExtOrig",
        do_block={"type": "pokecon_wait", "id": "w1", "fields": {"SEC": 1.0}},
    )
    saved = svc.save_workspace(doc)
    orig_py = Path(saved["pyPath"])
    edited_text = orig_py.read_text(encoding="utf-8") + "\n# keep my edit\n"
    orig_py.write_text(edited_text, encoding="utf-8")

    # When / Then: force 無しのリネームは ExternalEditConflictError で保護され元ファイルが残る
    with pytest.raises(ExternalEditConflictError):
        svc.rename_workspace("standalone", "ExtOrig", "standalone", "ExtMoved")
    assert orig_py.read_text(encoding="utf-8") == edited_text
    assert not (tmp_path / "Commands" / "PythonCommands" / "ExtMoved.py").exists()

    # When: force_overwrite_external=True を明示したときのみリネーム完了
    moved = svc.rename_workspace(
        "standalone",
        "ExtOrig",
        "standalone",
        "ExtMoved",
        force_overwrite_external=True,
    )
    assert moved["stem"] == "ExtMoved"
    assert not orig_py.exists()
    assert (tmp_path / "Commands" / "PythonCommands" / "ExtMoved.py").is_file()


def test_preview_dedupes_unknown_extension_block_diagnostics(
    tmp_path: Path,
) -> None:
    # Given: 未導入拡張ブロック（pokecon_unknown_block）を含むワークスペース
    svc = BlocklyService(tmp_path)
    doc = _make_minimal_doc(
        stem="UnknownOnce",
        do_block={
            "type": "pokecon_unknown_block",
            "id": "unk1",
            "fields": {"ORIG_TYPE": "missing_ext_block"},
        },
    )

    # When: プレビューを生成する
    payload = svc.generate_preview(doc)

    # Then: unknown_extension_block 診断が重複せず 1 件だけ返る
    unk_diags = [
        d for d in payload["diagnostics"] if d["code"] == "unknown_extension_block"
    ]
    assert len(unk_diags) == 1
