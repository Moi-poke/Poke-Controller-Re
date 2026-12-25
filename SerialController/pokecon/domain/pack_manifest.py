#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pokecon.json v0 の読み込みと検証（GUI非依存）。

zip梱包・導入（次plan）の土台。ここでは検証だけを持ち、zip操作・
GUI・CommandLoader への組み込みは行わない。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

MANIFEST_FILENAME = "pokecon.json"

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_VERSION_RE = re.compile(
    r"(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})"
)
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp"}
#: Windows の予約名。拡張子の有無に依らず予約される（con.py も作れない）。
_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
#: 名前に使えない文字。`:` はドライブ文字・代替 stream のため別に扱う。
_BAD_CHARS = frozenset('<>"|?*')
_REQUIRED_FIELDS = (
    "name",
    "version",
    "author",
    "description",
    "entry",
    "minAppVersion",
    "templates",
)
_REQUIRED_FIELDS_V1 = (
    "name",
    "version",
    "author",
    "description",
    "minAppVersion",
    "templates",
)
VALID_PACK_FORMATS: frozenset[int] = frozenset({0, 1})
VALID_PACK_KINDS: frozenset[str] = frozenset({"core", "task", "script"})


def pack_slug(name: str) -> str:
    """パック名から Python 名前空間用の slug を作る（例: swsh-core -> swsh_core）。"""
    return str(name).replace("-", "_")


@dataclass(frozen=True)
class PackManifest:
    """検証済み manifest。未検証の dict はこの型に入れない。"""

    name: str
    version: str
    author: str
    description: str
    entry: str
    minAppVersion: str
    templates: list[str]
    format: int = 0
    kind: str = "script"
    requires: tuple[str, ...] = ()
    skill: str = ""
    scenes: str = ""
    regions: str = ""
    watch: tuple[str, ...] = ()
    lib: tuple[str, ...] = ()


def _rel_parts(value: str) -> list[str]:
    """zip 内の相対パスを、区切りを統一してから分解する。"""
    return [p for p in value.replace("\\", "/").split("/") if p not in ("", ".")]


def _segment_problem(part: str) -> str | None:
    """1 つの区切りとして不正なら理由、正常なら None を返す。

    予約名・末尾のドットや空白・不正文字・制御文字・長さをここで見る。
    zip 内パスの検査（`_is_bad_rel`）はここを使う。import 名の検査
    （`validate_entry_segments`）は別規則（`_SEGMENT_RE`）である。
    """
    if part == "..":
        return "`..` は使えません"
    if not part:
        return "空の区切りは使えません"
    if part != part.rstrip(" ."):
        return "名前の末尾に `.` や空白は使えません（Windows で開けません）"
    bad = sorted(set(part) & _BAD_CHARS)
    if bad:
        return f"`{bad[0]}` は使えません"
    if any(ord(ch) < 32 for ch in part):
        return "制御文字は使えません"
    if len(part) > 255:
        return "1 つの区切りは 255 文字以内にしてください"
    # Windows は予約名を見るときに末尾の空白・ドットを落とす（`NUL .txt` も
    # NUL 扱い）。同じ落とし方をしてから照合する。
    stem = part.split(".")[0].rstrip(" .").upper()
    if stem in _RESERVED_STEMS:
        return f"`{part.split('.')[0]}` は Windows の予約名のため使えません"
    return None


def _is_bad_rel(value: str, *, need_py: bool = False) -> str | None:
    """zip内相対パスとして不正なら理由、正常なら None を返す。

    区切りは `/` と `\\` の両方を受け、同じ規則で検査する。片方だけを
    見ると `..\\..\\x.py` のような書き方が素通りする。
    """
    if not value or not value.strip():
        return "空です"
    if value.startswith("/") or value.startswith("\\"):
        return "絶対パスは使えません（相対で書いてください）"
    if ".." in value.replace("\\", "/").split("/"):
        return "`..` は使えません"
    if ":" in value:
        return "`:` は使えません（ドライブ文字・代替 stream のため）"
    parts = _rel_parts(value)
    if not parts:
        return "空です"
    for part in parts:
        reason = _segment_problem(part)
        if reason is not None:
            return f"{part!r}: {reason}"
    if need_py and not value.lower().endswith(".py"):
        return "末尾は `.py` にしてください"
    return None


def _validate_v1_extras(data: dict[str, object]) -> list[str]:
    """format: 1 固有の任意項目（kind/requires/skill/scenes/regions/watch/lib）を検査する。"""
    errors: list[str] = []
    name = str(data.get("name", ""))
    kind = str(data.get("kind", "script")).strip().lower()
    if kind not in VALID_PACK_KINDS:
        errors.append("`kind` は `core` / `task` / `script` のいずれかにしてください")
    raw_req = data.get("requires", [])
    if not isinstance(raw_req, list):
        errors.append("`requires` は文字列配列にしてください")
    else:
        for req in raw_req:
            if not isinstance(req, str) or not req.strip():
                errors.append(f"`requires` の要素は空でない文字列です: {req!r}")
                continue
            r_name = req.strip().split(">=", 1)[0].split("==", 1)[0].strip()
            if (
                not r_name
                or ".." in r_name
                or "/" in r_name
                or "\\" in r_name
                or ":" in r_name
            ):
                errors.append(f"`requires` のパック名が不正です: {req!r}")
    for key in ("skill", "scenes", "regions"):
        val = data.get(key)
        if val is None or val == "":
            continue
        if not isinstance(val, str):
            errors.append(f"`{key}` は相対パス文字列にしてください")
            continue
        reason = _is_bad_rel(val)
        if reason is not None:
            errors.append(f"`{key}` が不正です（{reason}）: {val!r}")
    raw_watch = data.get("watch", [])
    if not isinstance(raw_watch, list):
        errors.append("`watch` は相対パス配列にしてください")
    else:
        for item in raw_watch:
            if not isinstance(item, str):
                errors.append(f"`watch` の要素は文字にしてください: {item!r}")
                continue
            reason = _is_bad_rel(item)
            if reason is not None:
                errors.append(f"`watch` が不正です（{reason}）: {item!r}")
    raw_lib = data.get("lib", [])
    if not isinstance(raw_lib, list):
        errors.append("`lib` は相対パス配列にしてください")
    else:
        expected_prefix = f"lib/{pack_slug(name)}/"
        for item in raw_lib:
            if not isinstance(item, str):
                errors.append(f"`lib` の要素は文字にしてください: {item!r}")
                continue
            reason = _is_bad_rel(item, need_py=True)
            if reason is not None:
                errors.append(f"`lib` が不正です（{reason}）: {item!r}")
                continue
            norm = item.replace("\\", "/")
            if not norm.startswith(expected_prefix):
                errors.append(
                    f"`lib` は名前空間衝突防止のため `{expected_prefix}...` 配下にしてください: {item!r}"
                )
    return errors


def validate_manifest_data(data: object) -> list[str]:
    """未検証 dict を検査し、異常の一覧（日本語）を返す。空なら正常。"""
    if not isinstance(data, dict):
        return ["manifest は JSON オブジェクトで書いてください"]
    errors: list[str] = []
    raw_fmt = data.get("format", 0)
    if isinstance(raw_fmt, bool) or raw_fmt not in (0, 1):
        return ["`format` は 0 または 1（省略時は 0）にしてください"]
    fmt = int(raw_fmt)
    kind = str(data.get("kind", "script")).strip().lower() if fmt == 1 else "script"
    req_fields = (
        _REQUIRED_FIELDS_V1 if (fmt == 1 and kind == "core") else _REQUIRED_FIELDS
    )
    for field in req_fields:
        if field not in data:
            errors.append(f"`{field}` がありません")
    if errors:
        return errors

    name = data["name"]
    if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
        errors.append(
            "`name` は英数始まりの `[A-Za-z0-9_-]`（最大64文字）にしてください"
        )
    else:
        # 予約名は Windows でフォルダを作れない（Template/<name>/ に使う）。
        reason = _segment_problem(name)
        if reason is not None:
            errors.append(f"`name` が不正です（{reason}）: {name!r}")
    for field in ("version", "minAppVersion"):
        value = data[field]
        if not isinstance(value, str) or _VERSION_RE.fullmatch(value) is None:
            errors.append(
                f"`{field}` は `X.Y.Z`（各0〜999の数字）にしてください（例: 1.0.0）"
            )
    for field in ("author", "description"):
        value = data[field]
        limit = 128 if field == "author" else 1024
        if not isinstance(value, str) or not value.strip():
            errors.append(f"`{field}` を1文字以上書いてください")
        elif len(value) > limit:
            errors.append(f"`{field}` は{limit}文字以内にしてください")
    entry = data.get("entry", "")
    if fmt == 1 and kind == "core" and (entry is None or entry == ""):
        pass
    elif not isinstance(entry, str):
        errors.append(
            "`entry` は `PythonCommands/` からの相対 `.py` パスで書いてください"
        )
    else:
        reason = _is_bad_rel(entry, need_py=True)
        if reason is not None:
            errors.append(f"`entry` が不正です（{reason}）: {entry!r}")

    templates = data["templates"]
    if not isinstance(templates, list):
        errors.append("`templates` は一覧で書いてください（0件なら `[]`）")
    else:
        for item in templates:
            if not isinstance(item, str):
                errors.append(f"`templates` の要素は文字にしてください: {item!r}")
                continue
            reason = _is_bad_rel(item)
            if reason is not None:
                errors.append(f"`templates` が不正です（{reason}）: {item!r}")
                continue
            if PurePosixPath(item).suffix.lower() not in _IMAGE_SUFFIXES:
                errors.append(
                    "`templates` は `.png`/`.jpg`/`.jpeg`/`.bmp` にしてください: "
                    f"{item!r}"
                )
            if "/" not in item.replace("\\", "/"):
                pkg = data.get("name")
                example = (
                    f"Template/{pkg}/{item}"
                    if isinstance(pkg, str) and pkg
                    else "Template/<name>/..."
                )
                errors.append(
                    "`templates` は `Template/<name>/...` の形にしてください "
                    f"（例: {example}）。"
                    "素の名前は既存配布との衝突のため新規では使えません"
                )
    if fmt == 1:
        errors.extend(_validate_v1_extras(data))
    return errors


def load_manifest(path: str | Path) -> PackManifest:
    """`pokecon.json` を読み、検証済みなら返す。異常なら ValueError。"""
    filespec = Path(path)
    try:
        data: object = json.loads(filespec.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"manifest がありません: {filespec}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError(f"manifest を読めません: {filespec}（{e}）") from None
    except json.JSONDecodeError as e:
        raise ValueError(
            f"manifest の JSON が壊れています: {filespec}（{e}）"
        ) from None
    errors = validate_manifest_data(data)
    if errors:
        raise ValueError("manifest が不正です:\n- " + "\n- ".join(errors))
    assert isinstance(data, dict)
    templates = data["templates"]
    assert isinstance(templates, list)
    fmt = int(data.get("format", 0))
    kind = str(data.get("kind", "script")).strip().lower() if fmt == 1 else "script"
    raw_entry = data.get("entry")
    entry = str(raw_entry) if isinstance(raw_entry, str) else ""
    return PackManifest(
        name=data["name"],
        version=data["version"],
        author=data["author"],
        description=data["description"],
        entry=entry,
        minAppVersion=data["minAppVersion"],
        templates=[str(v) for v in templates],
        format=fmt,
        kind=kind,
        requires=tuple(str(v) for v in (data.get("requires") or ()))
        if fmt == 1
        else (),
        skill=str(data.get("skill") or "") if fmt == 1 else "",
        scenes=str(data.get("scenes") or "") if fmt == 1 else "",
        regions=str(data.get("regions") or "") if fmt == 1 else "",
        watch=tuple(str(v) for v in (data.get("watch") or ())) if fmt == 1 else (),
        lib=tuple(str(v) for v in (data.get("lib") or ())) if fmt == 1 else (),
    )


def validate_package_layout(pkg_dir: str | Path) -> list[str]:
    """展開済み配置（pokecon.json＋Commands/PythonCommands＋Template＋v1資産）を検査する。"""
    base = Path(pkg_dir)
    try:
        manifest = load_manifest(base / MANIFEST_FILENAME)
    except ValueError as e:
        return [str(e)]
    errors: list[str] = []
    if manifest.entry:
        entry = (
            base
            / "Commands"
            / "PythonCommands"
            / PurePosixPath(manifest.entry).as_posix()
        )
        if not entry.is_file():
            errors.append(
                f"`entry` の実体がありません: Commands/PythonCommands/{manifest.entry}"
            )
    for item in manifest.templates:
        if not (base / "Template" / PurePosixPath(item).as_posix()).is_file():
            errors.append(f"`templates` の実体がありません: Template/{item}")
    if manifest.format == 1:
        for label, rel in (
            ("skill", manifest.skill),
            ("scenes", manifest.scenes),
            ("regions", manifest.regions),
        ):
            if rel and not (base / PurePosixPath(rel).as_posix()).is_file():
                errors.append(f"`{label}` の実体がありません: {rel}")
        for rel in manifest.watch:
            if not (base / PurePosixPath(rel).as_posix()).is_file():
                errors.append(f"`watch` の実体がありません: {rel}")
        for rel in manifest.lib:
            if not (base / PurePosixPath(rel).as_posix()).is_file():
                errors.append(f"`lib` の実体がありません: {rel}")
    return errors


_SEGMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def validate_entry_segments(entry: str) -> list[str]:
    """entry の各区切りが import 可能な名前かを検査する。

    CommandLoader は受け取った相対パスをそのまま import 名にするため、
    `my-pack/MyPack.py` のような区切りは読み込み不能になる。配置前に
    ここで断り、使える書き方（例: my_pack/）を案内する。
    """
    if not isinstance(entry, str) or not entry.strip():
        return ["`entry` を書いてください"]
    parts = [p for p in entry.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return ["`entry` が空です"]
    errors: list[str] = []
    for part in parts[:-1]:
        if _SEGMENT_RE.fullmatch(part) is None:
            errors.append(
                f"`entry` のフォルダ名は英字・数字・`_`にしてください: {part!r}"
                "（例: my_pack/）"
            )
    stem = parts[-1]
    if not stem.lower().endswith(".py"):
        errors.append("`entry` の末尾は `.py` にしてください")
    elif _SEGMENT_RE.fullmatch(stem[:-3]) is None:
        errors.append(f"`entry` のファイル名は英字・数字・`_`にしてください: {stem!r}")
    return errors
