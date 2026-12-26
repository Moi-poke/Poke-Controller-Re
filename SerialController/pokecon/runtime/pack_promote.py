#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pack_promote.py - _draft 資産のパック昇格と `Packs/<name>/commands/` 複数コマンド読込（GUI 非依存）。"""

from __future__ import annotations

import importlib.util
import inspect
import json
import shutil
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any

from loguru import logger
from pokecon.domain import pack_manifest, pack_zip
from pokecon.domain.scene_spec import (
    DRAFT_PACK_NAME,
    PACKS_DIRNAME,
    sanitize_pack_name,
)


def _skill_template(pack_name: str, description: str, kind: str) -> str:
    return f"""# {pack_name}

{description or f"{pack_name} ({kind}) パック"}

## 使う場面 / 使わない場面
- 使う場面: （対象ゲーム・作業を記述）
- 使わない場面: （未検証の画面・別バージョン）

## 前提条件
- ゲームバージョン / 言語 / 開始位置: （要記入）

## 手順と完了判定
1. `pokecon_describe(pack="{pack_name}")` で開始画面を確認する。
2. コマンドを実行し、`pokecon_wait` → `pokecon_report` で完了を判定する。

## 既知の失敗と対処
- （回復ルール `watch/*.yaml` との対応を記入）

## 承認が必要な操作（禁止操作）
- 上書きセーブ・逃がす・売却・オンライン通信などは必ずユーザー確認を取る。
"""


def _resolve_confined_entry(base: Path, entry_source: str, source_pack: str) -> Path:
    """entry_source を Commands/PythonCommands または Packs/<source_pack> 配下へ閉じ込める。"""
    raw = str(entry_source or "").strip()
    if not raw or raw.startswith("\\\\") or raw.startswith("//"):
        raise ValueError(f"不正な entry_source です: {entry_source!r}")
    allowed_roots = (
        (base / "Commands" / "PythonCommands").resolve(),
        (base / PACKS_DIRNAME / source_pack).resolve(),
    )
    cand = Path(raw)
    candidates: list[Path] = []
    if cand.is_absolute():
        candidates.append(cand)
    else:
        candidates.append(base / "Commands" / "PythonCommands" / cand)
        candidates.append(base / PACKS_DIRNAME / source_pack / cand)
    for item in candidates:
        if item.is_symlink():
            raise ValueError(
                f"entry_source にシンボリックリンクは使えません: {entry_source!r}"
            )
        resolved = item.resolve()
        if not any(resolved.is_relative_to(root) for root in allowed_roots):
            continue
        if resolved.is_file() and resolved.suffix.lower() == ".py":
            return resolved
    if cand.is_absolute():
        resolved_abs = cand.resolve()
        if not any(resolved_abs.is_relative_to(root) for root in allowed_roots):
            raise ValueError(
                "entry_source は Commands/PythonCommands または source_pack 配下のみ許可されます"
            )
    raise ValueError(f"entry_source が見つかりません: {entry_source!r}")


def promote_pack(
    app_dir: str | Path,
    *,
    pack_name: str,
    version: str = "0.1.0",
    author: str = "local",
    description: str = "",
    kind: str = "task",
    entry_source: str | None = None,
    requires: Sequence[str] = (),
    source_pack: str = DRAFT_PACK_NAME,
    min_app_version: str = "0.1.0",
    overwrite: bool = False,
) -> dict[str, Any]:
    """実験中資産（既定 Packs/_draft/）と任意スクリプトを `Packs/<pack_name>/` へ昇格する。"""
    base = Path(app_dir)
    safe_name = sanitize_pack_name(pack_name, allow_empty_as_draft=False)
    if safe_name == DRAFT_PACK_NAME:
        raise ValueError("昇格先 pack 名に '_draft' は指定できません")
    safe_src = sanitize_pack_name(source_pack, allow_empty_as_draft=True)
    clean_kind = str(kind or "task").strip().lower()
    if clean_kind not in pack_manifest.VALID_PACK_KINDS:
        raise ValueError("kind は core / task / script のいずれかにしてください")

    src_dir = base / PACKS_DIRNAME / safe_src
    dst_dir = base / PACKS_DIRNAME / safe_name
    if dst_dir.exists() and not overwrite:
        raise FileExistsError(
            f"パック '{safe_name}' は既に存在します（上書きする場合は overwrite=True を指定してください）"
        )

    packs_parent = base / PACKS_DIRNAME
    packs_parent.mkdir(parents=True, exist_ok=True)
    staging_dir = packs_parent / f".staging_{safe_name}_{id(packs_parent)}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    try:
        commands: list[str] = []
        if entry_source:
            src_entry = _resolve_confined_entry(base, entry_source, safe_src)
            cmd_rel = src_entry.name
            dst_entry = staging_dir / "commands" / cmd_rel
            dst_entry.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_entry, dst_entry)
            # 隣接 .blockly.json があれば同梱する
            src_blockly = src_entry.with_suffix(".blockly.json")
            if src_blockly.is_file() and not src_blockly.is_symlink():
                shutil.copy2(src_blockly, dst_entry.with_suffix(".blockly.json"))
            commands.append(cmd_rel)
        elif clean_kind != "core":
            raise ValueError(f"kind={clean_kind!r} では entry_source が必要です")

        templates: list[str] = []
        src_tpl_root = src_dir / "templates"
        if not src_tpl_root.is_dir():
            legacy_tpl = src_dir / "Template" / safe_src
            if legacy_tpl.is_dir():
                src_tpl_root = legacy_tpl
        if src_tpl_root.is_dir():
            dst_tpl_root = staging_dir / "templates"
            dst_tpl_root.mkdir(parents=True, exist_ok=True)
            for fp in sorted(src_tpl_root.rglob("*")):
                if not fp.is_file() or fp.is_symlink():
                    continue
                rel_sub = fp.relative_to(src_tpl_root).as_posix()
                out_fp = dst_tpl_root / rel_sub
                out_fp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fp, out_fp)
                templates.append(rel_sub)

        scenes_rel = ""
        if (src_dir / "scenes.yaml").is_file():
            shutil.copy2(src_dir / "scenes.yaml", staging_dir / "scenes.yaml")
            scenes_rel = "scenes.yaml"

        regions_rel = ""
        if (src_dir / "regions.yaml").is_file():
            shutil.copy2(src_dir / "regions.yaml", staging_dir / "regions.yaml")
            regions_rel = "regions.yaml"

        blocks_rel = ""
        if (src_dir / "blocks.yaml").is_file():
            shutil.copy2(src_dir / "blocks.yaml", staging_dir / "blocks.yaml")
            blocks_rel = "blocks.yaml"

        watch_rels: list[str] = []
        src_watch = src_dir / "watch"
        if src_watch.is_dir():
            dst_watch = staging_dir / "watch"
            dst_watch.mkdir(parents=True, exist_ok=True)
            for wf in sorted(src_watch.glob("*.yaml")):
                if wf.is_symlink():
                    continue
                shutil.copy2(wf, dst_watch / wf.name)
                watch_rels.append(f"watch/{wf.name}")

        skill_dst = staging_dir / "SKILL.md"
        existing_skill = dst_dir / "SKILL.md"
        if overwrite and existing_skill.is_file():
            shutil.copy2(existing_skill, skill_dst)
        else:
            skill_dst.write_text(
                _skill_template(safe_name, description, clean_kind), encoding="utf-8"
            )

        manifest_data: dict[str, Any] = {
            "format": 1,
            "name": safe_name,
            "version": str(version),
            "author": str(author),
            "description": str(description or f"{safe_name} パック"),
            "minAppVersion": str(min_app_version),
            "kind": clean_kind,
            "requires": list(requires),
            "commands": commands,
            "templates": templates,
            "skill": "SKILL.md",
        }
        if scenes_rel:
            manifest_data["scenes"] = scenes_rel
        if regions_rel:
            manifest_data["regions"] = regions_rel
        if blocks_rel:
            manifest_data["blocks"] = blocks_rel
        if watch_rels:
            manifest_data["watch"] = watch_rels

        (staging_dir / pack_manifest.MANIFEST_FILENAME).write_text(
            json.dumps(manifest_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        staged = pack_zip.validate_staged(staging_dir)
        if not staged.ok:
            return {
                "status": "failed",
                "pack": safe_name,
                "pack_dir": str(dst_dir),
                "errors": list(staged.errors),
                "warnings": list(staged.warnings),
            }
        if dst_dir.exists():
            shutil.rmtree(dst_dir)
        shutil.move(str(staging_dir), str(dst_dir))
        return {
            "status": "ok",
            "pack": safe_name,
            "pack_dir": str(dst_dir),
            "manifest": manifest_data,
            "errors": [],
            "warnings": list(staged.warnings),
        }
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def _register_pack_libs(
    packs_base: Path, pdir: Path, manifest: pack_manifest.PackManifest
) -> None:
    """自パックと requires 依存パックの名前空間付き lib/ を sys.path 末尾へ追加する。"""
    lib_dirs: list[Path] = []
    own_lib = pdir / "lib"
    if own_lib.is_dir() and not own_lib.is_symlink():
        lib_dirs.append(own_lib.resolve())
    for req in manifest.requires:
        req_name = str(req).strip().split(">=", 1)[0].split("==", 1)[0].strip()
        if not req_name:
            continue
        try:
            safe_req = sanitize_pack_name(req_name, allow_empty_as_draft=False)
        except ValueError:
            continue
        dep_lib = packs_base / safe_req / "lib"
        if dep_lib.is_dir() and not dep_lib.is_symlink():
            lib_dirs.append(dep_lib.resolve())
    for lib_path in lib_dirs:
        lib_str = str(lib_path)
        if lib_str not in sys.path:
            sys.path.append(lib_str)


def _collect_pack_command_files(
    pdir: Path, manifest: pack_manifest.PackManifest
) -> list[tuple[Path, PurePosixPath]]:
    """`Packs/<name>/commands/` 配下の全 `.py` を安全な順序付き一覧で返す。"""
    cmd_root = pdir / "commands"
    if not cmd_root.is_dir() or cmd_root.is_symlink():
        return []
    resolved_root = cmd_root.resolve()
    seen: set[Path] = set()
    files: list[tuple[Path, PurePosixPath]] = []

    def _add(fp: Path) -> None:
        if fp.name.startswith("_") or fp.is_symlink() or not fp.is_file():
            return
        if fp.suffix.lower() != ".py":
            return
        try:
            resolved = fp.resolve()
            rel = PurePosixPath(resolved.relative_to(resolved_root).as_posix())
        except (OSError, ValueError):
            return
        if resolved in seen:
            return
        seen.add(resolved)
        files.append((resolved, rel))

    for declared in manifest.commands:
        _add(cmd_root / PurePosixPath(declared).as_posix())
    for fp in sorted(cmd_root.rglob("*.py")):
        _add(fp)
    return files


def load_pack_command_classes(
    app_dir: str | Path,
    base_class: type,
    *,
    include_draft: bool = False,
) -> list[type]:
    """`Packs/<name>/commands/**/*.py` を隔離モジュール名で複数自動ロードする。

    1 ファイルの失敗が他を止めないよう per-file で例外を捕捉し、
    パック間衝突を避けるため `pokecon_pack_<slug>_<rel>` をモジュール名にする。
    """
    packs_base = Path(app_dir) / PACKS_DIRNAME
    if not packs_base.is_dir():
        return []

    found: list[type] = []
    for pdir in sorted(
        p for p in packs_base.iterdir() if p.is_dir() and not p.is_symlink()
    ):
        if pdir.name.startswith("."):
            continue
        if not include_draft and pdir.name == DRAFT_PACK_NAME:
            continue
        manifest_path = pdir / pack_manifest.MANIFEST_FILENAME
        if not manifest_path.is_file():
            continue
        try:
            manifest = pack_manifest.load_manifest(manifest_path)
        except Exception as exc:
            logger.warning(
                f"パック manifest の検証に失敗したため読込をスキップします: {pdir.name} ({exc})"
            )
            continue

        cmd_files = _collect_pack_command_files(pdir, manifest)
        if not cmd_files:
            continue
        _register_pack_libs(packs_base, pdir, manifest)
        slug = pack_manifest.pack_slug(pdir.name)
        for py_file, rel in cmd_files:
            mod_name = f"pokecon_pack_{slug}_" + "_".join(rel.with_suffix("").parts)
            try:
                mod = _load_single_module(mod_name, py_file)
                if mod is None:
                    continue
                for _cname, obj in inspect.getmembers(mod, inspect.isclass):
                    if (
                        issubclass(obj, base_class)
                        and obj is not base_class
                        and obj.__module__ == mod.__name__
                        and getattr(obj, "NAME", None)
                    ):
                        setattr(obj, "_pokecon_pack_name", pdir.name)
                        setattr(obj, "_pokecon_pack_requires", tuple(manifest.requires))
                        found.append(obj)
            except (Exception, SystemExit):
                logger.error(
                    f"パックコマンドの読込に失敗しました: {py_file}\n{traceback.format_exc()}"
                )
    return found


def _load_single_module(mod_name: str, py_file: Path) -> ModuleType | None:
    spec = importlib.util.spec_from_file_location(mod_name, str(py_file))
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module
