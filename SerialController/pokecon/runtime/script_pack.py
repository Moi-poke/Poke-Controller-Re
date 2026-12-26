#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""パック（`Packs/<name>/` 完結形式）の導入・更新・削除・一覧の手順（GUI非依存）。

旧 `format: 0`（SerialController 直下展開）および `InstalledPacks/` 管理簿は廃止。
導入メタ情報は `Packs/<name>/.installed.json` に置き、更新時の退避は
`Packs/.backup/<name>_<stamp>/` へ残す。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from loguru import logger
from pokecon import __version__
from pokecon.domain import pack_manifest, pack_zip
from pokecon.domain.scene_spec import DRAFT_PACK_NAME, PACKS_DIRNAME
from pokecon.domain.version import parse_version as _parse_version

INSTALLED_META_FILENAME = ".installed.json"
BACKUP_DIRNAME = ".backup"

#: 導入可否の基準にする自アプリの版。正本は pokecon.__version__。
APP_VERSION = __version__

#: 依存導入の実行上限秒（blocking run の既定）。
DEPS_INSTALL_TIMEOUT = 120.0

#: 依存名の許容形（PEP 508 準拠: 先頭・末尾は英数字、オプション引数 `-` 始まりを遮断）。
_SAFE_DEP_RE = re.compile(
    r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?(==[A-Za-z0-9._-]+)?$"
)


def _is_app_compatible(min_app: str, app_version: str) -> bool:
    """要求版を今の版が満たすか。読めなければ通す（止めない）。"""
    need = _parse_version(min_app)
    have = _parse_version(app_version)
    if need is None or have is None:
        logger.warning(f"版を読めません（要求={min_app!r} 現在={app_version!r}）")
        return True
    return have >= need


def _is_safe_pack_name(name: str) -> bool:
    if not name or name.startswith("."):
        return False
    if "/" in name or "\\" in name or ".." in name or ":" in name:
        return False
    return True


def _is_safe_rel(rel: str) -> bool:
    if not rel or not rel.strip():
        return False
    probe = rel.replace("\\", "/")
    if probe.startswith("/") or PurePosixPath(probe).is_absolute():
        return False
    if len(probe) > 1 and probe[1] == ":":
        return False
    if ".." in PurePosixPath(probe).parts:
        return False
    if ":" in rel:
        return False
    return True


def _confined_path(base: Path, rel: str) -> Path | None:
    if not _is_safe_rel(rel):
        return None
    try:
        root = base.resolve()
        target = (base / PurePosixPath(rel).as_posix()).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return None
    return target


def _atomic_copy(src: Path, dst: Path) -> None:
    """一時ファイル経由で写す。書けたらのみ置き換える。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dst.parent), prefix=".tmp_pack_")
    os.close(fd)
    try:
        shutil.copy2(src, tmp_name)
        os.replace(tmp_name, dst)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, data: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_meta_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@dataclass
class InstallResult:
    """導入の結果。status は installed / confirm-overwrite / confirm-install-deps / failed。"""

    status: str
    message: str
    manifest: pack_manifest.PackManifest | None = None
    files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    backup_rel: str | None = None
    current_version: str | None = None
    installed_deps: list[str] = field(default_factory=list)
    deps_stdout: str = ""
    deps_stderr: str = ""


@dataclass
class UninstallResult:
    """削除の結果。status は removed / failed。"""

    status: str
    message: str
    removed: list[str] = field(default_factory=list)


@dataclass
class InstalledRecord:
    """導入記録。`Packs/<name>/.installed.json` と `pokecon.json` から構成される。"""

    name: str
    version: str
    author: str
    description: str
    minAppVersion: str
    templates: list[str]
    files: list[str]
    installed_at: str
    zip_name: str
    commands: list[str] = field(default_factory=list)
    entry: str = ""
    dependencies: list[str] = field(default_factory=list)
    format: int = 1
    kind: str = "task"
    requires: list[str] = field(default_factory=list)
    pack_dir: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @staticmethod
    def from_json(text: str) -> InstalledRecord:
        data = json.loads(text)
        raw_deps = data.get("dependencies", [])
        deps = [str(v) for v in raw_deps] if isinstance(raw_deps, list) else []
        raw_req = data.get("requires", [])
        reqs = [str(v) for v in raw_req] if isinstance(raw_req, list) else []
        raw_cmds = data.get("commands")
        if isinstance(raw_cmds, list):
            cmds = [str(v) for v in raw_cmds]
        else:
            ent = str(data.get("entry", "") or "")
            cmds = [ent] if ent else []
        entry = cmds[0] if cmds else str(data.get("entry", "") or "")
        return InstalledRecord(
            name=str(data["name"]),
            version=str(data["version"]),
            author=str(data["author"]),
            description=str(data["description"]),
            minAppVersion=str(data["minAppVersion"]),
            templates=[str(v) for v in data.get("templates", [])],
            files=[str(v) for v in data.get("files", [])],
            installed_at=str(data.get("installed_at", "")),
            zip_name=str(data.get("zip_name", "")),
            commands=cmds,
            entry=entry,
            dependencies=deps,
            format=1,
            kind=str(data.get("kind", "task")),
            requires=reqs,
            pack_dir=str(data.get("pack_dir", "")),
        )


def _packs_dir(app_dir: Path) -> Path:
    return app_dir / PACKS_DIRNAME


def _record_from_manifest(
    app: Path, pdir: Path, manifest: pack_manifest.PackManifest
) -> InstalledRecord:
    files = sorted(
        f"Packs/{manifest.name}/{fp.relative_to(pdir).as_posix()}"
        for fp in pdir.rglob("*")
        if fp.is_file() and fp.name != INSTALLED_META_FILENAME
    )
    return InstalledRecord(
        name=manifest.name,
        version=manifest.version,
        author=manifest.author,
        description=manifest.description,
        minAppVersion=manifest.minAppVersion,
        templates=list(manifest.templates),
        files=files,
        installed_at="",
        zip_name="",
        commands=list(manifest.commands),
        entry=manifest.entry,
        dependencies=[],
        format=1,
        kind=manifest.kind,
        requires=list(manifest.requires),
        pack_dir=f"Packs/{manifest.name}",
    )


def read_record(app_dir: str | Path, name: str) -> InstalledRecord | None:
    """パック記録を読む。`.installed.json` 無しでも `pokecon.json` から組み立てる。"""
    if not _is_safe_pack_name(name):
        return None
    app = Path(app_dir)
    pdir = _packs_dir(app) / name
    if not pdir.is_dir() or pdir.is_symlink():
        return None
    meta_path = pdir / INSTALLED_META_FILENAME
    if meta_path.is_file():
        try:
            return InstalledRecord.from_json(meta_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as e:
            logger.warning(f"導入記録を読めません: {meta_path}（{e}）")
            return None
    manifest_path = pdir / pack_manifest.MANIFEST_FILENAME
    if manifest_path.is_file():
        try:
            manifest = pack_manifest.load_manifest(manifest_path)
        except ValueError as e:
            logger.warning(f"パック manifest を読めません: {manifest_path}（{e}）")
            return None
        return _record_from_manifest(app, pdir, manifest)
    return None


def list_installed(app_dir: str | Path) -> list[InstalledRecord]:
    """`Packs/` 配下の導入済み・ローカル配置パック一覧を名前順で返す。"""
    base = _packs_dir(Path(app_dir))
    if not base.is_dir():
        return []
    records: list[InstalledRecord] = []
    for pdir in sorted(base.iterdir()):
        if not pdir.is_dir() or pdir.is_symlink():
            continue
        if pdir.name.startswith(".") or pdir.name == DRAFT_PACK_NAME:
            continue
        rec = read_record(base.parent, pdir.name)
        if rec is not None:
            records.append(rec)
    return records


def _clean_dep_names(packages: list[str]) -> list[str]:
    cleaned: list[str] = []
    for name in packages:
        item = name.strip()
        if item and item not in cleaned:
            cleaned.append(item)
    return cleaned


def install_dependencies(
    packages: list[str],
    *,
    allow_install_deps: bool = False,
    timeout: float = DEPS_INSTALL_TIMEOUT,
) -> InstallResult:
    """不足依存を pip で導入する。承認が無ければ実行せず confirm で返す。"""
    targets = _clean_dep_names(list(packages))
    if not allow_install_deps:
        return InstallResult(
            status="confirm-install-deps",
            message=(
                f"追加の依存が必要です（{', '.join(targets)}）。導入してよいですか。"
                if targets
                else "追加の依存が必要です。導入してよいですか。"
            ),
            missing=targets,
        )
    if not targets:
        return InstallResult(status="installed", message="導入する依存はありません。")
    for item in targets:
        if not _SAFE_DEP_RE.match(item):
            return InstallResult(
                status="failed",
                message=f"導入できない依存名です: {item!r}",
                missing=targets,
            )
    try:
        done = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--", *targets],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        out = str(e.stdout or "") if e.stdout else ""
        err = str(e.stderr or "") if e.stderr else ""
        message = f"依存の導入が時間切れです（{', '.join(targets)}）。"
        if out or err:
            message += f"\nstdout: {out}\nstderr: {err}"
        logger.warning(message)
        return InstallResult(
            status="failed",
            message=message,
            missing=targets,
            deps_stdout=out,
            deps_stderr=err,
        )
    except (OSError, subprocess.SubprocessError) as e:
        message = f"依存を導入できません（{', '.join(targets)}）: {e}"
        logger.warning(message)
        return InstallResult(status="failed", message=message, missing=targets)
    stdout = done.stdout or ""
    stderr = done.stderr or ""
    if done.returncode != 0:
        message = f"依存を導入できません（{', '.join(targets)}）。"
        if stdout or stderr:
            message += f"\nstdout: {stdout}\nstderr: {stderr}"
        logger.warning(message)
        return InstallResult(
            status="failed",
            message=message,
            missing=targets,
            deps_stdout=stdout,
            deps_stderr=stderr,
        )
    logger.info(f"依存を導入: {', '.join(targets)}")
    return InstallResult(
        status="installed",
        message=f"依存を導入しました（{', '.join(targets)}）。",
        missing=targets,
        installed_deps=targets,
        deps_stdout=stdout,
        deps_stderr=stderr,
    )


def _check_pack_requires(app: Path, manifest: pack_manifest.PackManifest) -> list[str]:
    """`requires` 依存パック不足一覧を返す。"""
    if not manifest.requires:
        return []
    unsatisfied: list[str] = []
    for req in manifest.requires:
        op = ""
        if ">=" in req:
            r_name, r_ver = (p.strip() for p in req.split(">=", 1))
            op = ">="
        elif "==" in req:
            r_name, r_ver = (p.strip() for p in req.split("==", 1))
            op = "=="
        else:
            r_name, r_ver = req.strip(), ""
        rec_dep = read_record(app, r_name)
        dep_ver = rec_dep.version if rec_dep is not None else None
        if dep_ver is None:
            unsatisfied.append(f"{req}（未導入）")
        elif r_ver and op == "==":
            if _parse_version(dep_ver) != _parse_version(r_ver):
                unsatisfied.append(f"{req}（導入済み {dep_ver}）")
        elif r_ver and op == ">=" and not _is_app_compatible(r_ver, dep_ver):
            unsatisfied.append(f"{req}（導入済み {dep_ver}）")
    return unsatisfied


def _collect_missing_deps(
    staged: Path, manifest: pack_manifest.PackManifest
) -> list[str]:
    missing: list[str] = []
    if manifest.commands:
        for rel in manifest.commands:
            cmd_file = staged / "commands" / PurePosixPath(rel).as_posix()
            if cmd_file.is_file():
                for pkg in pack_zip.missing_third_party(cmd_file):
                    if pkg not in missing:
                        missing.append(pkg)
    for lib_rel in manifest.lib:
        lib_entry = staged / PurePosixPath(lib_rel).as_posix()
        if lib_entry.is_file():
            for pkg in pack_zip.missing_third_party(lib_entry):
                if pkg not in missing:
                    missing.append(pkg)
    return missing


def _collect_src_rels(staged: Path, manifest: pack_manifest.PackManifest) -> list[str]:
    rels: list[str] = []
    for cmd in manifest.commands:
        cmd_rel = "commands/" + PurePosixPath(cmd).as_posix()
        rels.append(cmd_rel)
        json_rel = PurePosixPath(cmd_rel).with_suffix(".blockly.json").as_posix()
        if (staged / json_rel).is_file():
            rels.append(json_rel)
    for tpl in manifest.templates:
        rels.append("templates/" + PurePosixPath(tpl).as_posix())
    for opt_rel in (manifest.skill, manifest.scenes, manifest.regions, manifest.blocks):
        if opt_rel:
            rels.append(PurePosixPath(opt_rel).as_posix())
    rels.extend(PurePosixPath(w).as_posix() for w in manifest.watch)
    rels.extend(PurePosixPath(lb).as_posix() for lb in manifest.lib)
    if (staged / pack_manifest.MANIFEST_FILENAME).is_file():
        rels.append(pack_manifest.MANIFEST_FILENAME)
    # 重複除去（順序維持）
    seen: set[str] = set()
    unique: list[str] = []
    for r in rels:
        if r not in seen:
            seen.add(r)
            unique.append(r)
    return unique


def install_zip(
    app_dir: str | Path,
    zip_path: str | Path,
    *,
    allow_overwrite: bool = False,
    allow_install_deps: bool = False,
    app_version: str = APP_VERSION,
) -> InstallResult:
    """配布zip（format: 1）を `Packs/<name>/` へ導入する。"""
    app = Path(app_dir)
    with tempfile.TemporaryDirectory(prefix="pokecon_pack_") as tmp:
        staged = Path(tmp) / "staged"
        staged.mkdir()
        try:
            pack_zip.safe_extract(zip_path, staged)
        except (
            pack_zip.PackError,
            OSError,
            zipfile.BadZipFile,
            RuntimeError,
            NotImplementedError,
            ValueError,
        ) as e:
            return InstallResult(status="failed", message=f"zip を開けません: {e}")
        report = pack_zip.validate_staged(staged)
        if not report.ok or report.manifest is None:
            return InstallResult(
                status="failed",
                message="配布物が不正です:\n- " + "\n- ".join(report.errors),
            )
        manifest = report.manifest
        if not _is_safe_pack_name(manifest.name):
            return InstallResult(
                status="failed",
                manifest=manifest,
                message=f"不正なパック名です: {manifest.name!r}",
            )
        if not _is_app_compatible(manifest.minAppVersion, app_version):
            return InstallResult(
                status="failed",
                manifest=manifest,
                message=(
                    f"この配布はアプリ版 {manifest.minAppVersion} 以上が必要です"
                    f"（現在 {app_version}）。アプリを更新してください。"
                ),
            )
        unsatisfied = _check_pack_requires(app, manifest)
        if unsatisfied:
            return InstallResult(
                status="failed",
                manifest=manifest,
                message=(
                    f"{manifest.name} の依存パックが不足しています: "
                    + ", ".join(unsatisfied)
                ),
            )
        missing = _collect_missing_deps(staged, manifest)
        if missing and not allow_install_deps:
            return InstallResult(
                status="confirm-install-deps",
                manifest=manifest,
                warnings=list(report.warnings),
                missing=list(missing),
                message=(
                    f"{manifest.name} は追加の依存が必要です"
                    f"（{', '.join(missing)}）。導入してよいですか。"
                ),
            )

        dst_dir = _packs_dir(app) / manifest.name
        old = read_record(app, manifest.name)
        if old is not None and not allow_overwrite:
            if old.version == manifest.version:
                return InstallResult(
                    status="failed",
                    manifest=manifest,
                    message=f"すでに同じ版（{old.version}）が導入済みです: {manifest.name}",
                )
            return InstallResult(
                status="confirm-overwrite",
                manifest=manifest,
                warnings=list(report.warnings),
                missing=list(missing),
                current_version=old.version,
                message=(
                    f"{manifest.name} は版 {old.version} が導入済みです。"
                    f"版 {manifest.version} に更新します。上書きしてよいですか。"
                ),
            )
        if old is None and dst_dir.exists():
            return InstallResult(
                status="failed",
                manifest=manifest,
                message=(
                    f"既存のフォルダと衝突します: Packs/{manifest.name}"
                    "（手動で退避してから導入してください）"
                ),
            )

        deps_result: InstallResult | None = None
        if missing and allow_install_deps:
            deps_result = install_dependencies(list(missing), allow_install_deps=True)
            if deps_result.status != "installed":
                return InstallResult(
                    status="failed",
                    manifest=manifest,
                    warnings=list(report.warnings),
                    missing=list(missing),
                    installed_deps=[],
                    deps_stdout=deps_result.deps_stdout,
                    deps_stderr=deps_result.deps_stderr,
                    message=(
                        f"{manifest.name} の依存を導入できません: {deps_result.message}"
                    ),
                )

        src_rels = _collect_src_rels(staged, manifest)
        # テスト・モック経由の validate_staged バイパス時も外向き相対パスを拒否する
        unsafe_rels = [r for r in src_rels if not _is_safe_rel(r)]
        if manifest.entry and not _is_safe_rel(manifest.entry):
            unsafe_rels.append(manifest.entry)
        if unsafe_rels:
            return InstallResult(
                status="failed",
                manifest=manifest,
                message=f"不正な相対パスが含まれています: {', '.join(unsafe_rels)}",
            )
        pack_rels = [f"Packs/{manifest.name}/{r}" for r in src_rels]

        stamp = (
            time.strftime("%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1_000_000_000:09d}"
        )
        backup_dir = _packs_dir(app) / BACKUP_DIRNAME / f"{manifest.name}_{stamp}"
        backed = False
        if dst_dir.is_dir():
            try:
                backup_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(dst_dir, backup_dir, symlinks=True)
                backed = True
            except OSError as e:
                logger.warning(f"導入前の退避に失敗: {e}")
                return InstallResult(status="failed", message=f"導入できません: {e}")

        staging_dst = (
            _packs_dir(app)
            / f".staging_{manifest.name}_{time.time_ns() % 1_000_000_000:09d}"
        )
        old_tmp = (
            _packs_dir(app)
            / f".old_{manifest.name}_{time.time_ns() % 1_000_000_000:09d}"
        )
        moved_old = False
        try:
            staging_dst.mkdir(parents=True, exist_ok=True)
            for rel in src_rels:
                src = _confined_path(staged, rel)
                dst = _confined_path(staging_dst, rel)
                if src is None or dst is None:
                    raise OSError(f"不正な配置です: {rel!r}")
                _atomic_copy(src, dst)
            record = InstalledRecord(
                name=manifest.name,
                version=manifest.version,
                author=manifest.author,
                description=manifest.description,
                minAppVersion=manifest.minAppVersion,
                templates=list(manifest.templates),
                files=pack_rels,
                installed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                zip_name=Path(zip_path).name,
                commands=list(manifest.commands),
                entry=manifest.entry,
                dependencies=(
                    list(deps_result.installed_deps) if deps_result is not None else []
                ),
                format=1,
                kind=manifest.kind,
                requires=list(manifest.requires),
                pack_dir=f"Packs/{manifest.name}",
            )
            _atomic_write_json(staging_dst / INSTALLED_META_FILENAME, asdict(record))
            if dst_dir.exists():
                os.replace(dst_dir, old_tmp)
                moved_old = True
            os.replace(staging_dst, dst_dir)
            if moved_old and old_tmp.exists():
                shutil.rmtree(old_tmp, ignore_errors=True)
        except OSError as e:
            if staging_dst.exists():
                shutil.rmtree(staging_dst, ignore_errors=True)
            if moved_old and old_tmp.exists() and not dst_dir.exists():
                try:
                    os.replace(old_tmp, dst_dir)
                except OSError:
                    pass
            elif backed and not dst_dir.exists() and backup_dir.is_dir():
                try:
                    shutil.copytree(backup_dir, dst_dir, symlinks=True)
                except OSError:
                    pass
            logger.warning(f"導入に失敗し書き戻しました: {e}")
            return InstallResult(
                status="failed", message=f"導入に失敗しました（書き戻しました）: {e}"
            )

        logger.info(f"導入: {manifest.name} 版{manifest.version}（{len(pack_rels)}件）")
        return InstallResult(
            status="installed",
            manifest=manifest,
            files=pack_rels,
            warnings=list(report.warnings),
            missing=list(missing),
            backup_rel=backup_dir.relative_to(app).as_posix() if backed else None,
            installed_deps=(
                list(deps_result.installed_deps) if deps_result is not None else []
            ),
            deps_stdout=deps_result.deps_stdout if deps_result is not None else "",
            deps_stderr=deps_result.deps_stderr if deps_result is not None else "",
            message=(
                f"導入しました: {manifest.name} 版{manifest.version}"
                f"（{len(pack_rels)}件）"
                + ("。上書き前の写しを残しました" if backed else "")
            ),
        )


def uninstall_package(app_dir: str | Path, name: str) -> UninstallResult:
    """`Packs/<name>/` を丸ごと安全に削除する。"""
    app = Path(app_dir)
    if not _is_safe_pack_name(name) or name == DRAFT_PACK_NAME:
        return UninstallResult(status="failed", message=f"不正な名前です: {name}")
    packs_root = _packs_dir(app)
    pdir = packs_root / name
    if not pdir.is_dir() or pdir.is_symlink():
        return UninstallResult(status="failed", message=f"導入記録がありません: {name}")
    if not (pdir / pack_manifest.MANIFEST_FILENAME).is_file():
        return UninstallResult(
            status="failed",
            message=f"pokecon.json が見つからないため削除しません: {name}",
        )
    try:
        resolved = pdir.resolve()
        resolved.relative_to(packs_root.resolve())
    except (OSError, ValueError):
        return UninstallResult(status="failed", message=f"不正な配置です: {name}")

    removed = sorted(
        f"Packs/{name}/{fp.relative_to(pdir).as_posix()}"
        for fp in pdir.rglob("*")
        if fp.is_file()
    )
    try:
        shutil.rmtree(pdir)
    except OSError as e:
        logger.warning(f"削除できません: {pdir}（{e}）")
        return UninstallResult(
            status="failed",
            message=f"削除できませんでした: {name}（{e}）",
            removed=[],
        )
    logger.info(f"削除: {name}（{len(removed)}件）")
    return UninstallResult(
        status="removed",
        message=f"削除しました: {name}（{len(removed)}件）",
        removed=removed,
    )
