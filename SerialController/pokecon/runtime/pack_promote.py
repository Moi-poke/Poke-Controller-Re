#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pack_promote.py - _draft 資産の v1 パック昇格と Packs/ コマンド隔離ローダー（GUI 非依存）。"""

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
from pokecon.domain import pack_manifest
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
) -> dict[str, Any]:
    """実験中資産（既定 Packs/_draft/）と任意スクリプトを Packs/<pack_name>/ へ昇格する。"""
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
    dst_dir.mkdir(parents=True, exist_ok=True)
    slug = pack_manifest.pack_slug(safe_name)

    entry_rel = ""
    if entry_source:
        src_entry = Path(entry_source)
        if not src_entry.is_absolute():
            src_entry = (base / "Commands" / "PythonCommands" / entry_source).resolve()
            if not src_entry.is_file():
                src_entry = (base / entry_source).resolve()
        if not src_entry.is_file():
            raise ValueError(f"entry_source が見つかりません: {entry_source}")
        entry_rel = f"{slug}/{src_entry.name}"
        dst_entry = dst_dir / "Commands" / "PythonCommands" / entry_rel
        dst_entry.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_entry, dst_entry)
    elif clean_kind != "core":
        raise ValueError(f"kind={clean_kind!r} では entry_source が必要です")

    # templates の移行（Template/<source_pack>/* -> Template/<pack_name>/*）
    templates: list[str] = []
    src_tpl_root = src_dir / "Template" / safe_src
    if src_tpl_root.is_dir():
        dst_tpl_root = dst_dir / "Template" / safe_name
        dst_tpl_root.mkdir(parents=True, exist_ok=True)
        for fp in sorted(src_tpl_root.rglob("*")):
            if not fp.is_file():
                continue
            rel_sub = fp.relative_to(src_tpl_root).as_posix()
            out_fp = dst_tpl_root / rel_sub
            out_fp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, out_fp)
            templates.append(f"{safe_name}/{rel_sub}")

    scenes_rel = ""
    if (src_dir / "scenes.yaml").is_file():
        shutil.copy2(src_dir / "scenes.yaml", dst_dir / "scenes.yaml")
        scenes_rel = "scenes.yaml"

    regions_rel = ""
    if (src_dir / "regions.yaml").is_file():
        shutil.copy2(src_dir / "regions.yaml", dst_dir / "regions.yaml")
        regions_rel = "regions.yaml"

    watch_rels: list[str] = []
    src_watch = src_dir / "watch"
    if src_watch.is_dir():
        dst_watch = dst_dir / "watch"
        dst_watch.mkdir(parents=True, exist_ok=True)
        for wf in sorted(src_watch.glob("*.yaml")):
            shutil.copy2(wf, dst_watch / wf.name)
            watch_rels.append(f"watch/{wf.name}")

    skill_path = dst_dir / "SKILL.md"
    if not skill_path.is_file():
        skill_path.write_text(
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
        "entry": entry_rel,
        "templates": templates,
        "skill": "SKILL.md",
    }
    if scenes_rel:
        manifest_data["scenes"] = scenes_rel
    if regions_rel:
        manifest_data["regions"] = regions_rel
    if watch_rels:
        manifest_data["watch"] = watch_rels

    (dst_dir / pack_manifest.MANIFEST_FILENAME).write_text(
        json.dumps(manifest_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    errors = pack_manifest.validate_package_layout(dst_dir)
    if errors:
        return {
            "status": "failed",
            "pack": safe_name,
            "pack_dir": str(dst_dir),
            "errors": errors,
        }
    return {
        "status": "ok",
        "pack": safe_name,
        "pack_dir": str(dst_dir),
        "manifest": manifest_data,
        "errors": [],
    }


def load_pack_command_classes(
    app_dir: str | Path,
    base_class: type,
    *,
    include_draft: bool = False,
) -> list[type]:
    """Packs/<name>/Commands/PythonCommands/**/*.py を隔離モジュール名で安全ロードする。

    1 ファイルの失敗が他を止めないよう per-module で例外を捕捉し、
    パック間衝突を避けるため `pokecon_pack_<slug>_<rel>` をモジュール名にする。
    """
    packs_base = Path(app_dir) / PACKS_DIRNAME
    if not packs_base.is_dir():
        return []

    found: list[type] = []
    for pdir in sorted(p for p in packs_base.iterdir() if p.is_dir()):
        if not include_draft and pdir.name == DRAFT_PACK_NAME:
            continue
        cmd_root = pdir / "Commands" / "PythonCommands"
        if not cmd_root.is_dir():
            continue
        slug = pack_manifest.pack_slug(pdir.name)
        lib_dir = pdir / "lib"
        added_lib = False
        if lib_dir.is_dir() and str(lib_dir) not in sys.path:
            # 名前空間付き lib/<pack_slug>/ 前提。末尾追加で既存モジュールを覆わない。
            sys.path.append(str(lib_dir))
            added_lib = True
        try:
            for py_file in sorted(cmd_root.rglob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                rel = PurePosixPath(py_file.relative_to(cmd_root).as_posix())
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
                            found.append(obj)
                except (Exception, SystemExit):
                    logger.error(
                        f"パックコマンドの読込に失敗しました: {py_file}\n{traceback.format_exc()}"
                    )
        finally:
            if added_lib:
                try:
                    sys.path.remove(str(lib_dir))
                except ValueError:
                    pass
    return found


def _load_single_module(mod_name: str, py_file: Path) -> ModuleType | None:
    spec = importlib.util.spec_from_file_location(mod_name, str(py_file))
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module
