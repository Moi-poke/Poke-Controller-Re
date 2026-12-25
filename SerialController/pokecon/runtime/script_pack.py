#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自作スクリプト配布の導入・更新・削除・一覧の手順（GUI非依存）。

実ファイル操作だけを持ち、確認ダイアログや一覧表示は持たない。
上書きの要否は戻り値の status で返し、聞くのは呼び出し側（GUI・CLI）
の仕事にする。ヘッドレスの検証でそのまま動く。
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
from pokecon.domain.version import parse_version as _parse_version

RECORD_DIRNAME = "InstalledPacks"
BACKUP_DIRNAME = ".backup"

#: 導入可否の基準にする自アプリの版。正本は pokecon.__version__。
APP_VERSION = __version__

#: 依存導入の実行上限秒（blocking run の既定。短命の pip 呼び出しは
#: Popen の非同期化が要らないため、溜め込まず待てる値に留める）。
DEPS_INSTALL_TIMEOUT = 120.0

#: 依存名の許容形（英数・`_.-` と任意の `==` 版指定のみ）。
#: 供給網の注意：承認済み・版固定のパッケージだけを通す。不明な指定子
#: （`;`・URL・パス・空白など）は外して failed にする。
_SAFE_DEP_RE = re.compile(r"^[A-Za-z0-9_.-]+(==[A-Za-z0-9_.-]+)?$")


def _is_app_compatible(min_app: str, app_version: str) -> bool:
    """配布の要求版を今の版が満たすか。読めなければ通す（止めない）。"""
    need = _parse_version(min_app)
    have = _parse_version(app_version)
    if need is None or have is None:
        logger.warning(f"版を読めません（要求={min_app!r} 現在={app_version!r}）")
        return True
    return have >= need


def _is_safe_rel(rel: str) -> bool:
    """導入記録の相対として置けるか（絶対・`..`・`:`・空を断る）。"""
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


def _confined_path(app: Path, rel: str) -> Path | None:
    """app配下に収まる実パスを返す。外へ出るものは None。"""
    if not _is_safe_rel(rel):
        return None
    try:
        base = app.resolve()
        target = (app / PurePosixPath(rel).as_posix()).resolve()
        target.relative_to(base)
    except (OSError, ValueError):
        return None
    return target


def _prune_empty_dirs(app: Path, rels: list[str], *, roots: set[Path]) -> None:
    """削除済みファイルの親フォルダが空であれば roots 未満まで畳む。"""
    try:
        base = app.resolve()
        resolved_roots = {r.resolve() for r in roots}
    except OSError:
        base = app
        resolved_roots = set(roots)
    for rel in rels:
        confined = _confined_path(app, rel)
        if confined is None:
            continue
        folder = confined.parent
        while folder != base and folder not in resolved_roots and folder.is_dir():
            try:
                next(folder.iterdir())
                break
            except StopIteration:
                try:
                    folder.rmdir()
                except OSError as e:
                    logger.warning(f"空フォルダを消せません: {folder}（{e}）")
                    break
                folder = folder.parent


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
    """導入記録。InstalledPacks/<name>.json の中身そのもの。"""

    name: str
    version: str
    author: str
    description: str
    entry: str
    minAppVersion: str
    templates: list[str]
    files: list[str]
    installed_at: str
    zip_name: str
    dependencies: list[str] = field(default_factory=list)
    format: int = 0
    kind: str = "script"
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
        return InstalledRecord(
            name=str(data["name"]),
            version=str(data["version"]),
            author=str(data["author"]),
            description=str(data["description"]),
            entry=str(data.get("entry", "")),
            minAppVersion=str(data["minAppVersion"]),
            templates=[str(v) for v in data["templates"]],
            files=[str(v) for v in data["files"]],
            installed_at=str(data["installed_at"]),
            zip_name=str(data["zip_name"]),
            dependencies=deps,
            format=int(data.get("format", 0)),
            kind=str(data.get("kind", "script")),
            requires=reqs,
            pack_dir=str(data.get("pack_dir", "")),
        )


def _record_path(app_dir: Path, name: str) -> Path:
    return app_dir / RECORD_DIRNAME / f"{name}.json"


def read_record(app_dir: str | Path, name: str) -> InstalledRecord | None:
    """導入記録を読む。無ければ None（壊れていれば警告して None）。"""
    path = _record_path(Path(app_dir), name)
    if not path.is_file():
        return None
    try:
        return InstalledRecord.from_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as e:
        logger.warning(f"導入記録を読めません: {path}（{e}）")
        return None


def list_installed(app_dir: str | Path) -> list[InstalledRecord]:
    """導入済みの一覧を名前順で返す。"""
    base = Path(app_dir) / RECORD_DIRNAME
    if not base.is_dir():
        return []
    records: list[InstalledRecord] = []
    for path in sorted(base.glob("*.json")):
        rec = read_record(base.parent, path.stem)
        if rec is not None:
            records.append(rec)
    return records


def _clean_dep_names(packages: list[str]) -> list[str]:
    """重複を除いた依存名の一覧を返す（順序は保つ）。"""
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
    """不足依存を pip で導入する。承認が無ければ実行せず confirm で返す。

    承認ゲートを先に置く。allow_install_deps が偽なら subprocess へは
    一切触らず confirm-install-deps で止める（自動導入はしない）。
    実行系は sys.executable -m pip install を blocking run で呼び、
    stdout/stderr を捕捉する（代替手段: uv pip install）。
    失敗・タイムアウトは failed にして出力を残す。Popen は使わない
    （短命の pip 呼び出しに非同期化の証拠が無いため）。
    """
    # 供給網の注意：承認済み・版固定のパッケージだけを通す。ここでは
    # 呼び出し側が confirm-install-deps で示した名前だけを受け、形の
    # 怪しいものは実行前に落とす。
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
            [sys.executable, "-m", "pip", "install", *targets],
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
    """format: 1 の requires 依存パック不足一覧を返す。"""
    if manifest.format != 1 or not manifest.requires:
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
        dep_ver: str | None = None
        rec_dep = read_record(app, r_name)
        if rec_dep is not None:
            dep_ver = rec_dep.version
        else:
            # promote_pack でローカル配置されたパックの manifest.json も認識する
            local_mf = app / "Packs" / r_name / pack_manifest.MANIFEST_FILENAME
            if local_mf.is_file():
                try:
                    dep_ver = pack_manifest.load_manifest(local_mf).version
                except Exception:
                    dep_ver = None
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
    if manifest.entry:
        staged_entry = (
            staged
            / "Commands"
            / "PythonCommands"
            / PurePosixPath(manifest.entry).as_posix()
        )
        missing.extend(pack_zip.missing_third_party(staged_entry))
    if manifest.format == 1:
        for lib_rel in manifest.lib:
            lib_entry = staged / PurePosixPath(lib_rel).as_posix()
            if lib_entry.is_file():
                for m_pkg in pack_zip.missing_third_party(lib_entry):
                    if m_pkg not in missing:
                        missing.append(m_pkg)
    return missing


def _collect_install_pairs(
    staged: Path, manifest: pack_manifest.PackManifest
) -> tuple[list[str], list[tuple[str, str]]]:
    src_rels: list[str] = []
    if manifest.entry:
        entry_rel = (
            "Commands/PythonCommands/" + PurePosixPath(manifest.entry).as_posix()
        )
        src_rels.append(entry_rel)
        json_rel = PurePosixPath(entry_rel).with_suffix(".blockly.json").as_posix()
        if (staged / json_rel).is_file():
            src_rels.append(json_rel)
    src_rels.extend(
        "Template/" + PurePosixPath(t).as_posix() for t in manifest.templates
    )
    if manifest.format == 1:
        for opt_rel in (manifest.skill, manifest.scenes, manifest.regions):
            if opt_rel:
                src_rels.append(PurePosixPath(opt_rel).as_posix())
        src_rels.extend(PurePosixPath(w).as_posix() for w in manifest.watch)
        src_rels.extend(PurePosixPath(lb).as_posix() for lb in manifest.lib)
        if (staged / pack_manifest.MANIFEST_FILENAME).is_file():
            src_rels.append(pack_manifest.MANIFEST_FILENAME)
        pack_prefix = f"Packs/{manifest.name}/"
        rels = [f"{pack_prefix}{r}" for r in src_rels]
    else:
        rels = list(src_rels)
    return rels, list(zip(src_rels, rels, strict=True))


def _cleanup_after_install(
    app: Path,
    old: InstalledRecord | None,
    manifest: pack_manifest.PackManifest,
    new_rels: list[str],
    migrating_v0_to_v1: bool,
) -> None:
    if migrating_v0_to_v1 and old is not None:
        _remove_migrated_v0_files(app, old)
    elif old is not None and old.format == 1 and manifest.format == 1:
        obsolete = sorted(set(old.files) - set(new_rels))
        for obs_rel in obsolete:
            obs_path = _confined_path(app, obs_rel)
            if obs_path is not None and obs_path.is_file():
                try:
                    obs_path.unlink()
                except OSError as exc:
                    logger.warning(f"旧パックファイル削除に失敗: {obs_rel} ({exc})")


def _remove_migrated_v0_files(app: Path, old: InstalledRecord) -> None:
    """v0 フラット配置ファイルを削除して二重ロードを防ぐ。"""
    for old_rel in old.files:
        old_path = _confined_path(app, old_rel)
        if old_path is not None and old_path.is_file():
            try:
                old_path.unlink()
            except OSError as e:
                logger.warning(
                    f"v0→v1 移行で旧ファイルを削除できません: {old_path}（{e}）"
                )
    _prune_empty_dirs(
        app,
        old.files,
        roots={app / "Commands" / "PythonCommands", app / "Template"},
    )


def install_zip(
    app_dir: str | Path,
    zip_path: str | Path,
    *,
    allow_overwrite: bool = False,
    allow_install_deps: bool = False,
    app_version: str = APP_VERSION,
) -> InstallResult:
    """配布zipを導入する。上書き・不足依存が必要なら確認状態で返す。"""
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
        is_v1 = manifest.format == 1
        rels, file_pairs = _collect_install_pairs(staged, manifest)
        if old is None:
            collisions: list[str] = []
            for rel in rels:
                confined = _confined_path(app, rel)
                if confined is not None and confined.exists():
                    collisions.append(rel)
            if collisions:
                return InstallResult(
                    status="failed",
                    manifest=manifest,
                    message=(
                        f"既存のファイルと衝突します: {', '.join(collisions)}"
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
        stamp = (
            time.strftime("%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1_000_000_000:09d}"
        )
        backup_root = app / RECORD_DIRNAME / BACKUP_DIRNAME / f"{manifest.name}_{stamp}"
        backed = False
        backed_rels: set[str] = set()
        migrating_v0_to_v1 = (
            old is not None and old.format == 0 and manifest.format == 1
        )
        try:
            for rel in rels:
                confined = _confined_path(app, rel)
                if confined is None:
                    logger.warning(f"不正な配置のため導入を止めます: {rel!r}")
                    return InstallResult(
                        status="failed", message=f"配布物が不正です: {rel!r}"
                    )
                existed = confined
                if existed.is_file():
                    target = backup_root / PurePosixPath(rel).as_posix()
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(existed, target)
                    backed = True
                    backed_rels.add(rel)
            if migrating_v0_to_v1 and old is not None:
                for old_rel in old.files:
                    old_path = _confined_path(app, old_rel)
                    if old_path is not None and old_path.is_file():
                        target = backup_root / PurePosixPath(old_rel).as_posix()
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(old_path, target)
                        backed = True
        except OSError as e:
            logger.warning(f"導入前の退避に失敗: {e}")
            return InstallResult(status="failed", message=f"導入できません: {e}")
        copied: list[str] = []
        try:
            for src_rel, dst_rel in file_pairs:
                dst_confined = _confined_path(app, dst_rel)
                if dst_confined is None:
                    raise OSError(f"不正な配置です: {dst_rel!r}")
                src = staged / PurePosixPath(src_rel).as_posix()
                _atomic_copy(src, dst_confined)
                copied.append(dst_rel)
        except OSError as e:
            for rel in copied:
                try:
                    backup_file = backup_root / PurePosixPath(rel).as_posix()
                    dst = _confined_path(app, rel)
                    if dst is None:
                        continue
                    if rel in backed_rels and backup_file.is_file():
                        _atomic_copy(backup_file, dst)
                    else:
                        try:
                            dst.unlink(missing_ok=True)
                        except OSError:
                            pass
                except OSError:
                    pass
            logger.warning(f"導入に失敗し書き戻しました: {e}")
            return InstallResult(
                status="failed", message=f"導入に失敗しました（書き戻しました）: {e}"
            )
        _cleanup_after_install(app, old, manifest, rels, migrating_v0_to_v1)
        record = InstalledRecord(
            name=manifest.name,
            version=manifest.version,
            author=manifest.author,
            description=manifest.description,
            entry=manifest.entry,
            minAppVersion=manifest.minAppVersion,
            templates=list(manifest.templates),
            files=rels,
            installed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            zip_name=Path(zip_path).name,
            dependencies=(
                list(deps_result.installed_deps) if deps_result is not None else []
            ),
            format=manifest.format,
            kind=manifest.kind,
            requires=list(manifest.requires),
            pack_dir=f"Packs/{manifest.name}" if is_v1 else "",
        )
        rec_path = _record_path(app, manifest.name)
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_rec = rec_path.with_name(rec_path.name + ".tmp")
        tmp_rec.write_text(record.to_json() + "\n", encoding="utf-8")
        os.replace(tmp_rec, rec_path)
        logger.info(f"導入: {manifest.name} 版{manifest.version}（{len(rels)}件）")
        return InstallResult(
            status="installed",
            manifest=manifest,
            files=rels,
            warnings=list(report.warnings),
            missing=list(missing),
            backup_rel=backup_root.relative_to(app).as_posix() if backed else None,
            installed_deps=(
                list(deps_result.installed_deps) if deps_result is not None else []
            ),
            deps_stdout=deps_result.deps_stdout if deps_result is not None else "",
            deps_stderr=deps_result.deps_stderr if deps_result is not None else "",
            message=(
                f"導入しました: {manifest.name} 版{manifest.version}"
                f"（{len(rels)}件： manifestを除く）"
                + ("。上書き前の写しを残しました" if backed else "")
            ),
        )


def uninstall_package(app_dir: str | Path, name: str) -> UninstallResult:
    """導入記録に従って実体を消す。空になった配下フォルダだけ畳む。"""
    app = Path(app_dir)
    if not name or "/" in name or "\\" in name or ".." in name or ":" in name:
        return UninstallResult(status="failed", message=f"不正な名前です: {name}")
    rec = read_record(app, name)
    if rec is None:
        return UninstallResult(status="failed", message=f"導入記録がありません: {name}")
    removed: list[str] = []
    failed: list[str] = []
    missing: list[str] = []
    skipped: list[str] = []
    for rel in rec.files:
        path = _confined_path(app, rel)
        if path is None:
            logger.warning(f"不正な記録パスを無視します: {rel!r}")
            skipped.append(rel)
            continue
        if path.is_file():
            try:
                path.unlink()
            except OSError as e:
                logger.warning(f"削除できません: {path}（{e}）")
                failed.append(rel)
            else:
                removed.append(rel)
        else:
            missing.append(rel)
    try:
        base = app.resolve()
        roots = {
            (app / "Commands" / "PythonCommands").resolve(),
            (app / "Template").resolve(),
            (app / "Packs").resolve(),
        }
    except OSError:
        base = app
        roots = {app / "Commands" / "PythonCommands", app / "Template", app / "Packs"}
    for rel in rec.files:
        confined = _confined_path(app, rel)
        if confined is None:
            continue
        folder = confined.parent
        while folder != base and folder not in roots and folder.is_dir():
            try:
                next(folder.iterdir())
                break
            except StopIteration:
                try:
                    folder.rmdir()
                except OSError as e:
                    logger.warning(f"空フォルダを消せません: {folder}（{e}）")
                    break
                folder = folder.parent
    record_failed = False
    if failed:
        # 実体が残っているのに記録だけ消すと、所有権が分からず再試行できない。
        # 失敗したときは記録を残し、利用者が原因を直してから削除し直せるようにする。
        logger.warning(f"削除に失敗したため導入記録を残します: {name}")
    else:
        try:
            _record_path(app, name).unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f"導入記録を消せません: {name}（{e}）")
            record_failed = True
    logger.info(f"削除: {name}（{len(removed)}件）")
    if failed or record_failed:
        message = (
            f"削除できませんでした: {name}"
            f"（削除 {len(removed)}件 / 失敗 {len(failed)}件）"
        )
        if failed:
            message += f"。残ったもの: {', '.join(failed)}"
        if record_failed:
            message += "。導入記録を消せませんでした"
    else:
        message = f"削除しました: {name}（{len(removed)}件）"
    if missing:
        message += f"。見つからなかったもの: {', '.join(missing)}"
    if skipped:
        message += f"。無視したもの: {', '.join(skipped)}"
    return UninstallResult(
        status="failed" if failed or record_failed else "removed",
        message=message,
        removed=removed,
    )
