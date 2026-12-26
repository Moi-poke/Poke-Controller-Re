#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""extensions.py - Blockly v2 2 層拡張ブロック登録簿（GUI 非依存）。

層 1: `Packs/<pack>/<manifest.blocks or blocks.yaml>`
  安全な宣言的マッピング（`call_command` / `recognize` / `lib`）のみ許可し、
  任意 Python コード実行を禁止する。パック別に格納し、`scope` / `requires` に
  応じて有効な拡張だけを絞り込むことで別パック間の衝突と漏洩を防ぐ。

層 2: `SerialController/plugins/blockly_blocks/*.py`
  `runtime/recognizer_registry.py` と同様に per-file で隔離読込する。
"""

from __future__ import annotations

import importlib.util
import re
import sys
import threading
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from loguru import logger
from pokecon.domain import pack_manifest
from pokecon.domain.blockly.catalog_core import (
    build_core_catalog,
    export_catalog_json,
)
from pokecon.domain.blockly.schema import (
    ALLOWED_FIELD_TYPES,
    ExtensionBlockDef,
    FieldOption,
    FieldSpec,
    InputSlotSpec,
    ScopeSpec,
)
from pokecon.domain.scene_spec import PACKS_DIRNAME

_BLOCK_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LIB_FUNC_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$")
_ALLOWED_EMIT_TYPES: frozenset[str] = frozenset({"call_command", "recognize", "lib"})
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
MAX_BLOCKS_YAML_BYTES = 256 * 1024


@dataclass(frozen=True, slots=True)
class ExtensionLoadReport:
    """拡張ブロック再読込の結果レポート。"""

    loaded_ids: tuple[str, ...]
    errors: tuple[str, ...]


def _core_block_ids() -> set[str]:
    cat = build_core_catalog()
    return {str(b["type"]) for b in cat.get("blocks", ()) if "type" in b}


def _clean_req_name(raw: str) -> str:
    return str(raw).strip().split(">=", 1)[0].split("==", 1)[0].strip()


def _parse_field_options(raw_opts: Any) -> tuple[FieldOption, ...]:
    if not isinstance(raw_opts, list):
        return ()
    out: list[FieldOption] = []
    for item in raw_opts:
        if isinstance(item, Mapping):
            val = str(item.get("value", "") or "").strip()
            lbl = str(item.get("label", "") or val).strip()
            if val:
                out.append(FieldOption(value=val, label=lbl))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            val = str(item[0]).strip()
            lbl = str(item[1]).strip() or val
            if val:
                out.append(FieldOption(value=val, label=lbl))
    return tuple(out)


def _parse_yaml_fields(
    raw_fields: Any, *, ctx_label: str
) -> tuple[tuple[FieldSpec, ...], str | None]:
    if raw_fields is None:
        return (), None
    if not isinstance(raw_fields, list):
        return (), f"{ctx_label}: fields は配列にしてください"
    out: list[FieldSpec] = []
    for idx, item in enumerate(raw_fields):
        if not isinstance(item, Mapping):
            return (), f"{ctx_label}: fields[{idx}] はオブジェクトにしてください"
        name = str(item.get("name", "") or "").strip()
        ftype = str(item.get("type", "") or "").strip()
        label = str(item.get("label", "") or "").strip()
        if not name or not _BLOCK_ID_RE.fullmatch(name):
            return (), f"{ctx_label}: fields[{idx}].name が不正です: {name!r}"
        if ftype not in ALLOWED_FIELD_TYPES:
            return (), f"{ctx_label}: 未対応の field type です: {ftype!r}"
        if not label:
            return (), f"{ctx_label}: fields[{idx}].label（日本語表示名）は必須です"
        minimum = item.get("min")
        maximum = item.get("max")
        out.append(
            FieldSpec(
                name=name,
                field_type=ftype,
                label=label,
                default=item.get("default"),
                required=bool(item.get("required", False)),
                options=_parse_field_options(item.get("options")),
                minimum=float(minimum) if isinstance(minimum, (int, float)) else None,
                maximum=float(maximum) if isinstance(maximum, (int, float)) else None,
                advanced=bool(item.get("advanced", False)),
            )
        )
    return tuple(out), None


def _parse_yaml_inputs(
    raw_inputs: Any, *, ctx_label: str
) -> tuple[tuple[InputSlotSpec, ...], str | None]:
    if raw_inputs is None:
        return (), None
    if not isinstance(raw_inputs, list):
        return (), f"{ctx_label}: inputs は配列にしてください"
    out: list[InputSlotSpec] = []
    for idx, item in enumerate(raw_inputs):
        if not isinstance(item, Mapping):
            return (), f"{ctx_label}: inputs[{idx}] はオブジェクトにしてください"
        name = str(item.get("name", "") or "").strip()
        kind = str(item.get("kind", "value") or "value").strip()
        if not name or not _BLOCK_ID_RE.fullmatch(name):
            return (), f"{ctx_label}: inputs[{idx}].name が不正です: {name!r}"
        if kind not in ("statement", "value"):
            return (), f"{ctx_label}: inputs[{idx}].kind は statement / value です"
        check_raw = item.get("check")
        check = (
            str(check_raw).strip()
            if isinstance(check_raw, str) and check_raw.strip()
            else None
        )
        out.append(
            InputSlotSpec(
                name=name,
                kind="statement" if kind == "statement" else "value",
                check=check,
                label=str(item.get("label", "") or "").strip(),
            )
        )
    return tuple(out), None


def _resolve_pack_blocks_file(pdir: Path) -> tuple[Path | None, set[str], str | None]:
    """`(blocks_yaml_path, allowed_slugs, error)` を返す。"""
    slugs = {pack_manifest.pack_slug(pdir.name)}
    rel = "blocks.yaml"
    mf_path = pdir / pack_manifest.MANIFEST_FILENAME
    if mf_path.is_file() and not mf_path.is_symlink():
        try:
            manifest = pack_manifest.load_manifest(mf_path)
            if manifest.blocks:
                rel = manifest.blocks
            for req in manifest.requires:
                req_name = _clean_req_name(req)
                if req_name:
                    slugs.add(pack_manifest.pack_slug(req_name))
        except ValueError:
            pass
    norm_rel = rel.replace("\\", "/")
    if norm_rel.startswith("/") or ".." in norm_rel.split("/") or ":" in norm_rel:
        return (
            None,
            {s for s in slugs if s},
            f"{pdir.name}: blocks パスが不正です: {rel!r}",
        )
    candidate = pdir / PurePosixPath(norm_rel).as_posix()
    if candidate.is_symlink():
        return (
            None,
            {s for s in slugs if s},
            f"{pdir.name}/{norm_rel}: シンボリックリンクは読めません",
        )
    try:
        resolved = candidate.resolve()
        if not resolved.is_relative_to(pdir.resolve()):
            return (
                None,
                {s for s in slugs if s},
                f"{pdir.name}/{norm_rel}: パックディレクトリ外のパスです",
            )
    except OSError:
        return None, {s for s in slugs if s}, None
    if not resolved.is_file():
        return None, {s for s in slugs if s}, None
    return resolved, {s for s in slugs if s}, None


def _validate_yaml_emit(
    raw_emit: Any, *, allowed_slugs: set[str], ctx_label: str
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(raw_emit, Mapping):
        return None, f"{ctx_label}: emit は必須オブジェクトです"
    emit_type = str(raw_emit.get("type", "") or "").strip()
    if emit_type not in _ALLOWED_EMIT_TYPES:
        return (
            None,
            f"{ctx_label}: emit.type は {sorted(_ALLOWED_EMIT_TYPES)} のみ許可されます: {emit_type!r}",
        )
    if emit_type == "call_command":
        cmd = str(raw_emit.get("command", "") or "").strip()
        if not cmd:
            return None, f"{ctx_label}: emit.command が空です"
    elif emit_type == "recognize":
        rec = str(raw_emit.get("recognizer", "") or "").strip()
        if not rec:
            return None, f"{ctx_label}: emit.recognizer が空です"
    elif emit_type == "lib":
        func_expr = str(raw_emit.get("function", "") or "").strip()
        if not _LIB_FUNC_RE.fullmatch(func_expr):
            return (
                None,
                f"{ctx_label}: emit.function はモジュール修飾名にしてください: {func_expr!r}",
            )
        head = func_expr.split(".", 1)[0]
        if head not in allowed_slugs:
            return (
                None,
                f"{ctx_label}: emit.function の名前空間 '{head}' は自パック/requires 外です",
            )
    return dict(raw_emit), None


def _validate_extension_def(
    ext: ExtensionBlockDef,
    *,
    core_ids: set[str],
    ctx_label: str,
) -> str | None:
    if not isinstance(ext, ExtensionBlockDef):
        return f"{ctx_label}: ExtensionBlockDef を渡してください"
    if not _BLOCK_ID_RE.fullmatch(ext.id):
        return f"{ctx_label}: ブロック ID が不正です: {ext.id!r}"
    if ext.id in core_ids:
        return f"{ctx_label}: コアブロック ID と衝突しています: {ext.id!r}"
    if not ext.label.strip():
        return f"{ctx_label}: label（日本語表示名）が空です"
    if ext.kind not in ("statement", "value"):
        return f"{ctx_label}: kind は statement / value のいずれかです: {ext.kind!r}"
    for fld in ext.fields:
        if fld.field_type not in ALLOWED_FIELD_TYPES:
            return f"{ctx_label}: 未対応の field type です: {fld.field_type!r}"
        if not fld.name or not _BLOCK_ID_RE.fullmatch(fld.name):
            return f"{ctx_label}: field name が不正です: {fld.name!r}"
    if ext.emit is None and ext.emitter is None:
        return f"{ctx_label}: emit または emitter のどちらかが必要です"
    return None


class ExtensionRegistry:
    """Packs `blocks.yaml`（パック別隔離）と `plugins/blockly_blocks/*.py` の 2 層拡張登録簿。"""

    def __init__(self, app_dir: str | Path) -> None:
        self._app_dir = Path(app_dir)
        self._lock = threading.RLock()
        self._core_ids = _core_block_ids()
        self._pack_extensions: dict[str, dict[str, ExtensionBlockDef]] = {}
        self._plugin_extensions: dict[str, ExtensionBlockDef] = {}
        self._errors: tuple[str, ...] = ()

    @property
    def app_dir(self) -> Path:
        return self._app_dir

    def _load_pack_blocks(
        self,
        new_packs: dict[str, dict[str, ExtensionBlockDef]],
        loaded: list[str],
        errors: list[str],
    ) -> None:
        packs_base = self._app_dir / PACKS_DIRNAME
        if not packs_base.is_dir():
            return
        for pdir in sorted(
            p for p in packs_base.iterdir() if p.is_dir() and not p.is_symlink()
        ):
            if pdir.name.startswith("."):
                continue
            byaml, allowed_slugs, path_err = _resolve_pack_blocks_file(pdir)
            if path_err is not None:
                errors.append(path_err)
                continue
            if byaml is None:
                continue
            try:
                if byaml.stat().st_size > MAX_BLOCKS_YAML_BYTES:
                    errors.append(
                        f"{pdir.name}/{byaml.name}: サイズ上限（{MAX_BLOCKS_YAML_BYTES // 1024}KB）を超えています"
                    )
                    continue
                data = yaml.safe_load(byaml.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"{pdir.name}/{byaml.name}: 読込失敗 ({exc})")
                continue
            if not isinstance(data, Mapping):
                errors.append(
                    f"{pdir.name}/{byaml.name}: ルートはマッピングにしてください"
                )
                continue
            raw_blocks = data.get("blocks", [])
            if not isinstance(raw_blocks, list):
                errors.append(f"{pdir.name}/{byaml.name}: blocks は配列にしてください")
                continue
            cat_label = str(data.get("categoryLabel", "") or pdir.name).strip()
            pack_map: dict[str, ExtensionBlockDef] = {}
            for idx, item in enumerate(raw_blocks):
                ctx_label = f"{pdir.name}/{byaml.name}[{idx}]"
                if not isinstance(item, Mapping):
                    errors.append(
                        f"{ctx_label}: ブロック定義はオブジェクトにしてください"
                    )
                    continue
                bid = str(item.get("id", "") or "").strip()
                label = str(item.get("label", "") or "").strip()
                kind_raw = str(item.get("kind", "statement") or "statement").strip()
                if kind_raw not in ("statement", "value"):
                    errors.append(f"{ctx_label}: kind は statement / value です")
                    continue
                fields, ferr = _parse_yaml_fields(
                    item.get("fields"), ctx_label=ctx_label
                )
                if ferr is not None:
                    errors.append(ferr)
                    continue
                inputs, ierr = _parse_yaml_inputs(
                    item.get("inputs"), ctx_label=ctx_label
                )
                if ierr is not None:
                    errors.append(ierr)
                    continue
                emit, eerr = _validate_yaml_emit(
                    item.get("emit"), allowed_slugs=allowed_slugs, ctx_label=ctx_label
                )
                if eerr is not None:
                    errors.append(eerr)
                    continue
                colour_raw = str(item.get("colour", "#7C3AED") or "#7C3AED").strip()
                colour = (
                    colour_raw if _HEX_COLOR_RE.fullmatch(colour_raw) else "#7C3AED"
                )
                out_raw = item.get("output")
                output = (
                    str(out_raw).strip()
                    if isinstance(out_raw, str) and out_raw.strip()
                    else None
                )
                ext = ExtensionBlockDef(
                    id=bid,
                    category_label=str(
                        item.get("categoryLabel", "") or cat_label
                    ).strip(),
                    label=label,
                    kind="value" if kind_raw == "value" else "statement",
                    colour=colour,
                    icon=str(
                        item.get("icon", "pluginmodule") or "pluginmodule"
                    ).strip(),
                    tooltip=str(item.get("tooltip", "") or "").strip(),
                    output=output,
                    fields=fields,
                    inputs=inputs,
                    emit=emit,
                    source="pack",
                    source_name=pdir.name,
                )
                verr = _validate_extension_def(
                    ext, core_ids=self._core_ids, ctx_label=ctx_label
                )
                if verr is not None:
                    errors.append(verr)
                    continue
                if ext.id in pack_map:
                    errors.append(
                        f"{ctx_label}: 同一パック内でブロック ID が重複しています: {ext.id!r}"
                    )
                    continue
                pack_map[ext.id] = ext
                loaded.append(ext.id)
            if pack_map:
                new_packs[pdir.name] = pack_map

    def _load_plugin_blocks(
        self,
        new_plugins: dict[str, ExtensionBlockDef],
        loaded: list[str],
        errors: list[str],
    ) -> None:
        plugins_dir = self._app_dir / "plugins" / "blockly_blocks"
        if not plugins_dir.is_dir():
            return
        for fp in sorted(plugins_dir.glob("*.py")):
            if fp.name.startswith("_") or fp.is_symlink() or not fp.is_file():
                continue
            mod_name = f"pokecon_blockly_plugin_{fp.stem}"
            try:
                spec = importlib.util.spec_from_file_location(mod_name, fp)
                if spec is None or spec.loader is None:
                    errors.append(f"{fp.name}: モジュール spec を作成できません")
                    continue
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    sys.modules.pop(mod_name, None)
                    raise
                reg_hook = getattr(mod, "register", None)
                if not callable(reg_hook):
                    errors.append(
                        f"{fp.name}: register(register_block) が定義されていません"
                    )
                    continue

                def _scoped_register(
                    ext: ExtensionBlockDef,
                    *,
                    _fname: str = fp.name,
                    _stem: str = fp.stem,
                ) -> None:
                    verr = _validate_extension_def(
                        ext, core_ids=self._core_ids, ctx_label=_fname
                    )
                    if verr is not None:
                        errors.append(verr)
                        return
                    if ext.id in new_plugins:
                        errors.append(
                            f"{_fname}: プラグイン間でブロック ID が重複しています: {ext.id!r}"
                        )
                        return
                    normalized = ExtensionBlockDef(
                        id=ext.id,
                        category_label=ext.category_label or _stem,
                        label=ext.label,
                        kind=ext.kind,
                        colour=ext.colour,
                        icon=ext.icon,
                        tooltip=ext.tooltip,
                        output=ext.output,
                        fields=ext.fields,
                        inputs=ext.inputs,
                        emit=ext.emit,
                        emitter=ext.emitter,
                        source="plugin",
                        source_name=_stem,
                    )
                    new_plugins[normalized.id] = normalized
                    loaded.append(normalized.id)

                reg_cb: Callable[[ExtensionBlockDef], None] = _scoped_register
                reg_hook(reg_cb)
            except Exception as exc:
                logger.warning(
                    f"blockly_blocks プラグイン '{fp.name}' の読込に失敗しました: {exc}\n"
                    f"{traceback.format_exc()}"
                )
                errors.append(f"{fp.name}: {type(exc).__name__}: {exc}")

    def reload(self) -> ExtensionLoadReport:
        """2 層拡張ブロックを全再読込し、成功 ID とエラー一覧を返す。"""
        new_packs: dict[str, dict[str, ExtensionBlockDef]] = {}
        new_plugins: dict[str, ExtensionBlockDef] = {}
        loaded: list[str] = []
        errors: list[str] = []
        self._load_pack_blocks(new_packs, loaded, errors)
        self._load_plugin_blocks(new_plugins, loaded, errors)
        with self._lock:
            self._pack_extensions = new_packs
            self._plugin_extensions = new_plugins
            self._errors = tuple(errors)
        return ExtensionLoadReport(loaded_ids=tuple(loaded), errors=tuple(errors))

    def get_extensions_for(
        self,
        scope: ScopeSpec | None = None,
        requires: Sequence[str] = (),
    ) -> dict[str, ExtensionBlockDef]:
        """対象スコープ＋requires に適合する拡張ブロック辞書を返す。

        `scope is None` の場合は全登録拡張（互換用途）を返す。
        """
        with self._lock:
            if scope is None:
                merged: dict[str, ExtensionBlockDef] = {}
                for pmap in self._pack_extensions.values():
                    for k, v in pmap.items():
                        merged.setdefault(k, v)
                merged.update(self._plugin_extensions)
                return merged

            allowed_packs: list[str] = []
            if scope.kind == "pack" and scope.pack:
                allowed_packs.append(scope.pack)
            for req in requires:
                rname = _clean_req_name(req)
                if rname and rname not in allowed_packs:
                    allowed_packs.append(rname)

            scoped: dict[str, ExtensionBlockDef] = {}
            for pname in allowed_packs:
                cand_pmap = self._pack_extensions.get(pname)
                if cand_pmap:
                    for k, v in cand_pmap.items():
                        scoped.setdefault(k, v)
            scoped.update(self._plugin_extensions)
            return scoped

    def get_extensions(self) -> dict[str, ExtensionBlockDef]:
        return self.get_extensions_for(None)

    def list_extensions(
        self,
        scope: ScopeSpec | None = None,
        requires: Sequence[str] = (),
    ) -> list[ExtensionBlockDef]:
        return list(self.get_extensions_for(scope, requires).values())

    def list_errors(self) -> list[str]:
        with self._lock:
            return list(self._errors)

    def export_catalog(
        self,
        scope: ScopeSpec | None = None,
        requires: Sequence[str] = (),
    ) -> dict[str, Any]:
        """コア定義 + 指定スコープで有効な拡張ブロックの統合 JSON カタログを返す。"""
        exts = list(self.get_extensions_for(scope, requires).values())
        errs = self.list_errors()
        catalog = export_catalog_json(exts)
        if errs:
            catalog["extensionErrors"] = errs
        return catalog
