#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配布zipの生成と安全な展開（GUI非依存・Packs/<name>/ 完結形式）。

zip配置（format: 1）: ルート直下に `pokecon.json`＋`commands/*.py`（＋隣接
`.blockly.json`）＋`templates/*`＋任意の `scenes.yaml` / `regions.yaml` /
`blocks.yaml` / `watch/*.yaml` / `lib/<slug>/*.py` / `SKILL.md` を持つ。

安全の考え方:
  zipは他人が作ったものとして扱う。絶対パス・`..`・ドライブ文字・
  シンボリックリンクは展開前に断り、件数と容量に上限を付ける。
  commands / lib の import 走査の許可集合は `user_api_allowlist.py` が正本。
"""

from __future__ import annotations

import ast
import shutil
import sys
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from pokecon.domain import pack_manifest
from pokecon.domain.pack_manifest import PackManifest
from pokecon.domain.user_api_allowlist import (
    ALLOWED_COMMANDS_SUBS,
    FORBIDDEN_INTERNAL_TOP_LEVELS,
    THIRD_PARTY,
)

ZIP_MANIFEST = "pokecon.json"
MAX_ZIP_FILES = 1000
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024

_ALLOWED_COMMANDS_SUBS = ALLOWED_COMMANDS_SUBS
_THIRD_PARTY = THIRD_PARTY


class PackError(ValueError):
    """zipの形・容量・配置の異常。利用者にそのまま見せられる文面にする。"""


@dataclass
class StagedReport:
    """展開済み配置の検証結果。ok のときだけ manifest が入る。"""

    manifest: PackManifest | None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and self.manifest is not None


def _unknown_top_levels(tree: ast.AST) -> list[str]:
    """構文木から未知トップレベル（不足の第三者依存候補）を順序付きで返す。"""
    allowed_top = set(sys.stdlib_module_names) | _THIRD_PARTY | {"Commands"}
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                if top not in allowed_top and top not in found:
                    found.append(top)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                continue
            if node.module:
                top = node.module.split(".")[0]
                if top not in allowed_top and top not in found:
                    found.append(top)
    return found


def missing_third_party(entry_file: str | Path) -> list[str]:
    """Python ファイルの不足第三者依存（未知トップレベル）の一覧を返す。"""
    try:
        tree = ast.parse(
            Path(entry_file).read_text(encoding="utf-8"),
            filename=Path(entry_file).name,
        )
    except (OSError, UnicodeDecodeError, SyntaxError):
        return []
    return _unknown_top_levels(tree)


def _allowed_pack_slugs(manifest: PackManifest) -> tuple[str, ...]:
    """パック自身および requires 依存パックの名前空間 slug 一覧を返す。"""
    ordered: list[str] = []
    own = pack_manifest.pack_slug(manifest.name)
    if own:
        ordered.append(own)
    for req in manifest.requires:
        req_name = str(req).strip().split(">=", 1)[0].split("==", 1)[0].strip()
        if not req_name:
            continue
        slug = pack_manifest.pack_slug(req_name)
        if slug and slug not in ordered:
            ordered.append(slug)
    return tuple(ordered)


def scan_entry_imports(
    entry_file: Path,
    *,
    allowed_pack_slugs: Sequence[str] = (),
) -> tuple[list[str], list[str]]:
    """Python ファイルの import を走査する。(異常, 注意) を返す。"""
    try:
        tree = ast.parse(
            Path(entry_file).read_text(encoding="utf-8"),
            filename=Path(entry_file).name,
        )
    except (OSError, UnicodeDecodeError) as e:
        return ([f"entry を読めません: {e}"], [])
    except SyntaxError as e:
        return ([f"entry の文法が壊れています（{e}）"], [])
    allowed_top = (
        set(sys.stdlib_module_names)
        | _THIRD_PARTY
        | {"Commands"}
        | set(allowed_pack_slugs)
    )
    errors: list[str] = []
    warnings: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                if top in FORBIDDEN_INTERNAL_TOP_LEVELS:
                    errors.append(
                        "アプリ内部モジュールの import は禁止されています"
                        f"（公開 API を使ってください）: import {a.name}"
                    )
                elif top == "Commands":
                    parts = a.name.split(".")
                    sub = parts[1] if len(parts) > 1 else ""
                    if sub not in _ALLOWED_COMMANDS_SUBS:
                        errors.append(
                            f"公開API面外の Commands 経路です: import {a.name}"
                        )
                elif top not in allowed_top:
                    warnings.append(
                        f"未知の import があります: import {a.name}"
                        "（導入先で動かない可能性があります）"
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                errors.append("相対 import は使えません（絶対 import にしてください）")
            elif node.module:
                top = node.module.split(".")[0]
                if top in FORBIDDEN_INTERNAL_TOP_LEVELS:
                    errors.append(
                        "アプリ内部モジュールの import は禁止されています"
                        f"（公開 API を使ってください）: from {node.module} import ..."
                    )
                elif top == "Commands":
                    parts = node.module.split(".")
                    sub = parts[1] if len(parts) > 1 else ""
                    if sub not in _ALLOWED_COMMANDS_SUBS:
                        errors.append(
                            "公開API面外の Commands 経路です: "
                            f"from {node.module} import ..."
                        )
                elif top not in allowed_top:
                    warnings.append(
                        f"未知の import があります: from {node.module} import ..."
                        "（導入先で動かない可能性があります）"
                    )
    return (errors, warnings)


def _checked_rel(info: zipfile.ZipInfo) -> str | None:
    """zip 1 件の配置先（posix 相対）を返す。置けないものは PackError。"""
    raw = info.filename.replace("\\", "/")
    if raw.endswith("/"):
        return None
    parts = PurePosixPath(raw).parts
    if (
        not raw
        or raw.startswith("/")
        or PurePosixPath(raw).is_absolute()
        or ".." in parts
        or ":" in raw
    ):
        raise PackError(f"置けないパスです: {info.filename!r}")
    for part in parts:
        problem = pack_manifest._segment_problem(part)
        if problem is not None:
            raise PackError(
                f"置けないパスです: {info.filename!r}（{part!r}: {problem}）"
            )
    if (info.external_attr >> 16) & 0o170000 == 0o120000:
        raise PackError(f"シンボリックリンクは置けません: {info.filename!r}")
    return PurePosixPath(raw).as_posix()


def safe_extract(zip_path: str | Path, dest_dir: str | Path) -> list[str]:
    """zipを dest_dir へ安全に展開し、置いた相対の一覧を返す。"""
    dest = Path(dest_dir)
    files: list[str] = []
    total = 0
    with zipfile.ZipFile(zip_path) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_FILES:
            raise PackError(f"件数が多すぎます（上限 {MAX_ZIP_FILES} 件）")
        rels: list[tuple[zipfile.ZipInfo, str]] = []
        for info in infos:
            rel = _checked_rel(info)
            if rel is None:
                continue
            if info.file_size > MAX_FILE_BYTES:
                raise PackError(f"大きすぎるファイルがあります: {rel}")
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise PackError(
                    f"合計が大きすぎます（上限 {MAX_TOTAL_BYTES // 1024 // 1024} MiB）"
                )
            rels.append((info, rel))
        seen: dict[str, str] = {}
        for _info, rel in rels:
            key = "/".join(
                part.rstrip(" .").casefold() for part in PurePosixPath(rel).parts
            )
            if key in seen:
                raise PackError(f"同名になるファイルがあります: {seen[key]} と {rel}")
            seen[key] = rel
        for info, rel in rels:
            target = dest / PurePosixPath(rel).as_posix()
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            files.append(rel)
    return files


def validate_staged(staged_dir: str | Path) -> StagedReport:
    """展開済み `Packs/<name>/` 配置を検証する。"""
    base = Path(staged_dir)
    try:
        manifest = pack_manifest.load_manifest(base / pack_manifest.MANIFEST_FILENAME)
    except ValueError as e:
        return StagedReport(manifest=None, errors=[str(e)])
    errors = pack_manifest.validate_package_layout(base)
    warnings: list[str] = []
    slugs = _allowed_pack_slugs(manifest)
    for rel in manifest.commands:
        errors.extend(pack_manifest.validate_entry_segments(rel))
        cmd_file = base / "commands" / PurePosixPath(rel).as_posix()
        if cmd_file.is_file():
            import_errors, import_warnings = scan_entry_imports(
                cmd_file, allowed_pack_slugs=slugs
            )
            errors.extend(import_errors)
            warnings.extend(import_warnings)
    for rel in manifest.lib:
        lib_file = base / PurePosixPath(rel).as_posix()
        if lib_file.is_file():
            lib_errors, lib_warnings = scan_entry_imports(
                lib_file, allowed_pack_slugs=slugs
            )
            errors.extend(lib_errors)
            warnings.extend(lib_warnings)
    return StagedReport(manifest=manifest, errors=errors, warnings=warnings)


def _pack_archive_targets(base: Path, manifest: PackManifest) -> list[PurePosixPath]:
    """検証済みパックの収録対象相対パス一覧を組み立てる。"""
    targets: list[PurePosixPath] = []
    for rel in manifest.commands:
        cmd_rel = PurePosixPath("commands") / PurePosixPath(rel)
        targets.append(cmd_rel)
        json_rel = cmd_rel.with_suffix(".blockly.json")
        if (base / json_rel.as_posix()).is_file():
            targets.append(json_rel)
    targets.extend(PurePosixPath("templates") / t for t in manifest.templates)
    for opt_rel in (manifest.skill, manifest.scenes, manifest.regions, manifest.blocks):
        if opt_rel:
            targets.append(PurePosixPath(opt_rel))
    targets.extend(PurePosixPath(r) for r in manifest.watch)
    targets.extend(PurePosixPath(r) for r in manifest.lib)
    return targets


def _discover_packs_at(base: Path) -> list[Path]:
    """単一階層内で単体または複数パックを検出する。"""
    if (base / ZIP_MANIFEST).is_file():
        return [base]
    packs: list[Path] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or child.is_symlink() or child.name.startswith("."):
            continue
        if (child / ZIP_MANIFEST).is_file():
            packs.append(child)
    return packs


def discover_staged_packs(staged_dir: str | Path) -> list[Path]:
    """展開済みフォルダからパックディレクトリを検出する。

    対応形式:
      - 単体 zip: 直下に `pokecon.json`
      - まとめ zip: 直下に `<pack>/pokecon.json` を複数配置
      - GitHub zipball: 直下にファイルが無く非隠しディレクトリが 1 つだけの場合、
        その 1 段下を剥がして上記 2 形式を同様に判定する。
    """
    base = Path(staged_dir)
    if not base.is_dir():
        return []
    found = _discover_packs_at(base)
    if found:
        return found
    entries = [p for p in base.iterdir() if not p.name.startswith(".")]
    dirs = [p for p in entries if p.is_dir() and not p.is_symlink()]
    files = [p for p in entries if p.is_file()]
    if not files and len(dirs) == 1:
        return _discover_packs_at(dirs[0])
    return []


def create_pack(src_dir: str | Path, out_zip: str | Path) -> list[str]:
    """配置済み `Packs/<name>/` フォルダから配布zipを作り、収録名の一覧を返す。"""
    report = validate_staged(src_dir)
    if not report.ok or report.manifest is None:
        raise PackError("梱包できません:\n- " + "\n- ".join(report.errors))
    manifest = report.manifest
    base = Path(src_dir)
    targets = _pack_archive_targets(base, manifest)
    seen: set[str] = {ZIP_MANIFEST}
    names: list[str] = [ZIP_MANIFEST]
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(base / ZIP_MANIFEST, ZIP_MANIFEST)
        for target in targets:
            arc = target.as_posix()
            if arc in seen:
                continue
            seen.add(arc)
            zf.write(base / arc, arc)
            names.append(arc)
    return names


def create_bundle_pack(
    src_dirs: Sequence[str | Path], out_zip: str | Path
) -> list[str]:
    """複数の `Packs/<name>/` を `<name>/pokecon.json` 構造のまとめ zip に梱包する。"""
    if not src_dirs:
        raise PackError("梱包するパックがありません")
    validated: list[tuple[Path, PackManifest, list[PurePosixPath]]] = []
    seen_names: set[str] = set()
    for raw_dir in src_dirs:
        base = Path(raw_dir)
        report = validate_staged(base)
        if not report.ok or report.manifest is None:
            raise PackError(
                f"梱包できません（{base.name}）:\n- " + "\n- ".join(report.errors)
            )
        manifest = report.manifest
        if manifest.name in seen_names:
            raise PackError(f"パック名が重複しています: {manifest.name}")
        seen_names.add(manifest.name)
        validated.append((base, manifest, _pack_archive_targets(base, manifest)))

    names: list[str] = []
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for base, manifest, targets in validated:
            prefix = manifest.name
            manifest_arc = f"{prefix}/{ZIP_MANIFEST}"
            zf.write(base / ZIP_MANIFEST, manifest_arc)
            names.append(manifest_arc)
            seen_arcs: set[str] = {manifest_arc}
            for target in targets:
                rel_arc = target.as_posix()
                arc = f"{prefix}/{rel_arc}"
                if arc in seen_arcs:
                    continue
                seen_arcs.add(arc)
                zf.write(base / rel_arc, arc)
                names.append(arc)
    return names
