#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scene_spec.py - scenes.yaml / regions.yaml の純粋スキーマ・検証・座標正規化（Tk / I/O 非依存）。"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml

#: OCR 前処理の上限（巨大バッファ OOM 防止）。
MAX_OCR_SCALE = 4.0
MAX_OCR_PAD = 128

#: 日本語 OCR 照合時の小書き仮名→大書き仮名変換テーブル（Windows OCR の拗音誤認対策）。
_SMALL_KANA_MAP = str.maketrans(
    "ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮ",
    "あいうえおつやゆよわアイウエオツヤユヨワ",
)
_OCR_NOISE_CHARS = (
    "/\\|｜()（）[]「」『』・。、,.:;0O〇○●①②③④⑤⑥⑦⑧⑨+-_=~*#@!?！？ \u3000"
)


def normalize_jp_for_match(text: str) -> str:
    """OCR 条件照合向けに小書き仮名の大文字化・前後記号ノイズ除去を行う。"""
    cleaned = unicodedata.normalize("NFKC", str(text or ""))
    cleaned = cleaned.replace(" ", "").replace("\u3000", "")
    cleaned = cleaned.translate(_SMALL_KANA_MAP)
    return cleaned.strip(_OCR_NOISE_CHARS)


PACKS_DIRNAME = "Packs"
DRAFT_PACK_NAME = "_draft"
REFERENCE_WIDTH = 1280
REFERENCE_HEIGHT = 720

_PACK_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
VALID_CONDITION_KINDS: frozenset[str] = frozenset(
    {"template", "hsv", "ocr", "plugin", "all", "any", "not"}
)


def sanitize_pack_name(name: str | None, *, allow_empty_as_draft: bool = True) -> str:
    """パック名を検証して返す。空は allow_empty_as_draft 時のみ '_draft' にする。"""
    cleaned = str(name or "").strip()
    if not cleaned:
        if allow_empty_as_draft:
            return DRAFT_PACK_NAME
        raise ValueError("pack 名が空です")
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned or ":" in cleaned:
        raise ValueError(f"不正な pack 名です: {cleaned!r}")
    if not _PACK_NAME_RE.match(cleaned):
        raise ValueError(
            f"pack 名は英数字・_・- のみ（1〜64文字）にしてください: {cleaned!r}"
        )
    if cleaned.upper() in _RESERVED_STEMS:
        raise ValueError(f"Windows 予約名は pack 名に使えません: {cleaned!r}")
    return cleaned


def scale_rect(
    rect: tuple[int, int, int, int],
    frame_w: int,
    frame_h: int,
    *,
    ref_w: int = REFERENCE_WIDTH,
    ref_h: int = REFERENCE_HEIGHT,
) -> tuple[int, int, int, int]:
    """基準解像度（1280x720）の矩形を実フレーム解像度へスケーリングする。"""
    x1, y1, x2, y2 = rect
    sx = frame_w / float(ref_w) if ref_w > 0 else 1.0
    sy = frame_h / float(ref_h) if ref_h > 0 else 1.0
    nx1 = max(0, min(frame_w - 1, round(x1 * sx)))
    ny1 = max(0, min(frame_h - 1, round(y1 * sy)))
    nx2 = max(nx1 + 1, min(frame_w, round(x2 * sx)))
    ny2 = max(ny1 + 1, min(frame_h, round(y2 * sy)))
    return (nx1, ny1, nx2, ny2)


def _parse_rect(raw: Any, label: str) -> tuple[int, int, int, int]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise ValueError(f"{label} は [x1, y1, x2, y2] の 4 要素配列にしてください")
    try:
        x1, y1, x2, y2 = (int(v) for v in raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} は 4 つの整数にしてください") from exc
    if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1:
        raise ValueError(f"{label} は 0 <= x1 < x2 かつ 0 <= y1 < y2 にしてください")
    return (x1, y1, x2, y2)


@dataclass(frozen=True, slots=True)
class OcrPreprocessSpec:
    """OCR 前処理設定（Windows 標準 OCR 向けに拡大・白余白・空白除去・空文字反転フォールバックを既定有効）。"""

    scale: float = 2.0
    pad: int = 16
    binarize: bool = False
    invert: bool = False
    strip_spaces: bool = True
    lang: str = "ja"
    fallback_polarity: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "scale": self.scale,
            "pad": self.pad,
            "binarize": self.binarize,
            "invert": self.invert,
            "strip_spaces": self.strip_spaces,
            "lang": self.lang,
            "fallback_polarity": self.fallback_polarity,
        }


@dataclass(frozen=True, slots=True)
class RegionSpec:
    """名前付き矩形領域（1280x720 基準座標）。"""

    name: str
    rect: tuple[int, int, int, int]
    ocr: bool = False
    ocr_opts: OcrPreprocessSpec = field(default_factory=OcrPreprocessSpec)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rect": list(self.rect),
            "ocr": self.ocr,
        }
        if self.ocr:
            out["ocr_opts"] = self.ocr_opts.to_dict()
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True, slots=True)
class ConditionSpec:
    """シーン判定条件 AST（template / hsv / ocr / all / any / not）。"""

    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    children: tuple[ConditionSpec, ...] = ()


@dataclass(frozen=True, slots=True)
class SceneSpec:
    """画面判定 1 件の定義。"""

    name: str
    condition: ConditionSpec
    priority: int = 0
    note: str = ""


def parse_ocr_opts_dict(raw: Any) -> OcrPreprocessSpec:
    """辞書から OcrPreprocessSpec を検証付きで生成する（NaN/Inf/過大値 OOM 防止）。"""
    if raw is None:
        return OcrPreprocessSpec()
    if not isinstance(raw, Mapping):
        raise ValueError("ocr_opts はマッピング形式で指定してください")
    try:
        scale = float(raw.get("scale", 2.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("ocr_opts.scale は数値にしてください") from exc
    if not math.isfinite(scale) or scale <= 0.0 or scale > MAX_OCR_SCALE:
        raise ValueError(
            f"ocr_opts.scale は 0 < scale <= {MAX_OCR_SCALE} の有限数値にしてください"
        )
    try:
        pad = int(raw.get("pad", 16))
    except (TypeError, ValueError) as exc:
        raise ValueError("ocr_opts.pad は整数にしてください") from exc
    if pad < 0 or pad > MAX_OCR_PAD:
        raise ValueError(f"ocr_opts.pad は 0〜{MAX_OCR_PAD} の整数にしてください")
    return OcrPreprocessSpec(
        scale=scale,
        pad=pad,
        binarize=bool(raw.get("binarize", False)),
        invert=bool(raw.get("invert", False)),
        strip_spaces=bool(raw.get("strip_spaces", True)),
        lang=str(raw.get("lang", "ja") or "ja").strip(),
        fallback_polarity=bool(raw.get("fallback_polarity", True)),
    )


def _parse_ocr_opts(raw: Any) -> OcrPreprocessSpec:
    if not isinstance(raw, Mapping):
        return OcrPreprocessSpec()
    return parse_ocr_opts_dict(raw)


def parse_regions_yaml(text: str) -> dict[str, RegionSpec]:
    """regions.yaml 本文を検証して dict[name, RegionSpec] を返す。"""
    raw = yaml.safe_load(text)
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("regions.yaml はマッピング形式にしてください")
    items = raw.get("regions", raw)
    if not isinstance(items, Mapping):
        raise ValueError("regions.yaml の regions はマッピング形式にしてください")
    out: dict[str, RegionSpec] = {}
    for key, val in items.items():
        name = str(key).strip()
        if not name:
            continue
        if isinstance(val, (list, tuple)):
            rect = _parse_rect(val, f"regions.{name}")
            out[name] = RegionSpec(name=name, rect=rect)
            continue
        if not isinstance(val, Mapping):
            raise ValueError(f"regions.{name} はオブジェクトまたは [x1,y1,x2,y2] です")
        rect = _parse_rect(val.get("rect"), f"regions.{name}.rect")
        ocr_flag = bool(val.get("ocr", False))
        ocr_opts = _parse_ocr_opts(val.get("ocr_opts"))
        note = str(val.get("note", "") or "")
        out[name] = RegionSpec(
            name=name, rect=rect, ocr=ocr_flag, ocr_opts=ocr_opts, note=note
        )
    return out


def dump_regions_yaml(regions: Mapping[str, RegionSpec]) -> str:
    """RegionSpec 辞書を regions.yaml テキストへ直列化する。"""
    payload = {
        "regions": {name: spec.to_dict() for name, spec in sorted(regions.items())}
    }
    return yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)


def parse_condition(raw: Any, label: str = "condition") -> ConditionSpec:
    """条件定義（dict）を再帰的に ConditionSpec へ変換・検証する。"""
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} はマッピング形式にしてください")

    if "all" in raw:
        children = raw["all"]
        if not isinstance(children, list) or not children:
            raise ValueError(f"{label}.all は 1 件以上の配列にしてください")
        return ConditionSpec(
            kind="all",
            children=tuple(
                parse_condition(c, f"{label}.all[{i}]") for i, c in enumerate(children)
            ),
        )
    if "any" in raw:
        children = raw["any"]
        if not isinstance(children, list) or not children:
            raise ValueError(f"{label}.any は 1 件以上の配列にしてください")
        return ConditionSpec(
            kind="any",
            children=tuple(
                parse_condition(c, f"{label}.any[{i}]") for i, c in enumerate(children)
            ),
        )
    if "not" in raw:
        return ConditionSpec(
            kind="not",
            children=(parse_condition(raw["not"], f"{label}.not"),),
        )

    kind = str(raw.get("kind", "")).strip().lower()
    if kind not in ("template", "hsv", "ocr", "plugin"):
        raise ValueError(
            f"{label}: kind は template / hsv / ocr / plugin または all / any / not を指定してください"
        )
    params = dict(raw)
    params.pop("kind", None)
    if kind == "template":
        tmpl = str(params.get("template", "")).strip()
        if not tmpl:
            raise ValueError(f"{label}: template が必要です")
        if (
            tmpl.startswith("/")
            or tmpl.startswith("\\")
            or ":" in tmpl
            or ".." in tmpl.replace("\\", "/").split("/")
        ):
            raise ValueError(f"{label}: template パスが不正です: {tmpl!r}")
    if kind == "hsv" and ("lower" not in params or "upper" not in params):
        raise ValueError(f"{label}: hsv には lower と upper が必要です")
    if kind == "ocr" and (not params.get("region") and not params.get("crop")):
        raise ValueError(f"{label}: ocr には region または crop が必要です")
    if kind == "ocr" and params.get("regex"):
        try:
            re.compile(str(params["regex"]))
        except re.error as exc:
            raise ValueError(f"{label}: ocr.regex が不正です: {exc}") from exc
    if kind == "plugin" and not str(params.get("recognizer", "") or "").strip():
        raise ValueError(f"{label}: plugin には recognizer 名が必要です")
    return ConditionSpec(kind=kind, params=params)


def parse_scenes_yaml(text: str) -> list[SceneSpec]:
    """scenes.yaml 本文を検証して priority 降順の SceneSpec 一覧を返す。"""
    raw = yaml.safe_load(text)
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        raise ValueError("scenes.yaml はマッピング形式にしてください")
    items = raw.get("scenes", raw)
    if not isinstance(items, Mapping):
        raise ValueError("scenes.yaml の scenes はマッピング形式にしてください")
    scenes: list[SceneSpec] = []
    for key, val in items.items():
        name = str(key).strip()
        if not name or not isinstance(val, Mapping):
            raise ValueError(f"scenes.{name} はマッピング形式にしてください")
        raw_cond = val.get("when", val)
        priority = int(val.get("priority", 0))
        note = str(val.get("note", "") or "")
        scenes.append(
            SceneSpec(
                name=name,
                condition=parse_condition(raw_cond, f"scenes.{name}"),
                priority=priority,
                note=note,
            )
        )
    scenes.sort(key=lambda s: s.priority, reverse=True)
    return scenes
