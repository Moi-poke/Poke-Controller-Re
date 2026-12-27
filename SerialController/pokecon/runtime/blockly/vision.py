#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vision.py - Blockly v2 統合実画面調整バックエンド（GUI 非依存）。

旧 `runtime/blockly_*` に一切依存せず、`domain/`・`runtime/ocr_engine.py`・
`runtime/scene_evaluator.py` の共通基盤のみで実装する。
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import cv2
import numpy as np
from loguru import logger
from pokecon.domain import CommandVision, pack_manifest, preview_filter
from pokecon.domain.blockly.schema import ScopeSpec, parse_crop
from pokecon.domain.scene_spec import (
    PACKS_DIRNAME,
    REFERENCE_HEIGHT,
    REFERENCE_WIDTH,
    OcrPreprocessSpec,
    normalize_jp_for_match,
    sanitize_pack_name,
    scale_rect,
)
from pokecon.runtime.ocr_engine import get_ocr_engine
from pokecon.runtime.scene_evaluator import (
    load_regions,
    resolve_pack_roots,
    save_region,
)

MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_PREVIEW_WIDTH = 640
_VALID_TPL_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_b2v_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _normalize_scope(scope: ScopeSpec | str | None) -> ScopeSpec:
    if isinstance(scope, ScopeSpec):
        if scope.kind == "pack" and scope.pack.strip():
            return ScopeSpec(
                kind="pack",
                pack=sanitize_pack_name(scope.pack, allow_empty_as_draft=False),
            )
        return ScopeSpec(kind="standalone", pack="")
    raw = str(scope or "standalone").strip()
    if not raw or raw == "standalone":
        return ScopeSpec(kind="standalone", pack="")
    pname = raw.split(":", 1)[1].strip() if raw.startswith("pack:") else raw
    return ScopeSpec(
        kind="pack", pack=sanitize_pack_name(pname, allow_empty_as_draft=False)
    )


def decode_frame(frame: bytes | str | np.ndarray) -> np.ndarray:
    """PNG/JPEG バイト列・base64 文字列・BGR ndarray を BGR 画像へ復号する。"""
    if isinstance(frame, np.ndarray):
        if frame.size == 0 or frame.ndim < 2:
            raise ValueError("画像を読み込めませんでした（取り直してください）")
        return frame
    if isinstance(frame, str):
        text = frame.strip()
        if text.startswith("data:") and "," in text:
            text = text.split(",", 1)[1]
        if not text:
            raise ValueError("画像データが空です")
        try:
            raw = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("画像の base64 データが不正です") from exc
    elif isinstance(frame, (bytes, bytearray)):
        raw = bytes(frame)
    else:
        raise ValueError("サポートされていない画像形式です")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("画像サイズが大きすぎます（10MB まで）")
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("画像を読み込めませんでした（取り直してください）")
    return img


def _parse_crop_1280(crop: Any) -> tuple[int, int, int, int] | None:
    if crop is None:
        return None
    if isinstance(crop, str):
        text = crop.strip()
        if not text:
            return None
        parsed = parse_crop(text)
        if parsed is None:
            raise ValueError(f"範囲の書式が不正です（例: 100,200,400,300）: {text!r}")
        return parsed
    if isinstance(crop, (list, tuple)) and len(crop) == 4:
        if any(isinstance(v, bool) for v in crop):
            raise ValueError("範囲に真偽値は指定できません")
        try:
            x1, y1, x2, y2 = (int(v) for v in crop)
        except (TypeError, ValueError) as exc:
            raise ValueError("範囲は [x1, y1, x2, y2] の整数にしてください") from exc
        if (
            x1 < 0
            or y1 < 0
            or x2 <= x1
            or y2 <= y1
            or x2 > REFERENCE_WIDTH
            or y2 > REFERENCE_HEIGHT
        ):
            raise ValueError(
                f"範囲は 0 <= x1 < x2 <= {REFERENCE_WIDTH} かつ 0 <= y1 < y2 <= {REFERENCE_HEIGHT} にしてください"
            )
        return (x1, y1, x2, y2)
    raise ValueError("範囲は [x1, y1, x2, y2] または 'x1,y1,x2,y2' で指定してください")


def scale_crop_1280(
    crop: Any, width: int, height: int
) -> tuple[int, int, int, int] | None:
    """1280x720 基準の crop を実フレーム解像度へ変換する。None/空は None。"""
    parsed = _parse_crop_1280(crop)
    if parsed is None:
        return None
    scaled = scale_rect(
        parsed, width, height, ref_w=REFERENCE_WIDTH, ref_h=REFERENCE_HEIGHT
    )
    sx1, sy1, sx2, sy2 = scaled
    if not (0 <= sx1 < sx2 <= width and 0 <= sy1 < sy2 <= height):
        raise ValueError("実フレーム解像度へ変換した後の範囲が空または画面外です")
    return scaled


def validate_template_filename(name: str) -> str:
    """保存用テンプレート名を検証し、`.png` 付きの安全なファイル名に正規化する。"""
    raw = str(name or "").strip()
    if not raw:
        raise ValueError("テンプレート名を入力してください")
    if "/" in raw or "\\" in raw or ":" in raw or ".." in raw:
        raise ValueError("テンプレート名にパス区切りや '..' は使えません")
    if raw.lower().endswith(".png"):
        stem = raw[:-4]
    else:
        stem = raw
    if not stem or not _VALID_TPL_NAME_RE.fullmatch(stem):
        raise ValueError(
            "テンプレート名は英数字・_・-・. のみ（1〜64文字）にしてください"
        )
    if stem.split(".", 1)[0].upper() in _RESERVED_STEMS:
        raise ValueError(f"Windows 予約名はテンプレート名に使えません: {stem!r}")
    return f"{stem}.png"


def _validate_template_rel(name: str) -> str:
    raw = str(name or "").strip().replace("\\", "/")
    if not raw:
        raise ValueError("テンプレート名が空です")
    if raw.startswith("/") or ":" in raw or ".." in raw.split("/"):
        raise ValueError("テンプレートパスが許可範囲外を指しています")
    return PurePosixPath(raw).as_posix()


def _parse_threshold(value: Any, default: float = 0.8) -> float:
    if value is None or value == "":
        return default
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("しきい値は 0〜1 の数値にしてください") from exc
    if not math.isfinite(num) or not (0.0 <= num <= 1.0):
        raise ValueError("しきい値は 0〜1 の数値にしてください")
    return num


def _count_template_hits(
    res: np.ndarray, threshold: float, tw: int, th: int, max_count: int = 20
) -> int:
    ys, xs = np.where(res >= threshold)
    if len(xs) == 0:
        return 0
    order = np.argsort(res[ys, xs])[::-1]
    near_x, near_y = max(1, tw // 2), max(1, th // 2)
    found: list[tuple[int, int]] = []
    for i in order:
        x, y = int(xs[i]), int(ys[i])
        if any(abs(x - px) < near_x and abs(y - py) < near_y for px, py in found):
            continue
        found.append((x, y))
        if len(found) >= max_count:
            break
    return len(found)


def _template_search_bases(
    app_dir: Path, scope: ScopeSpec, requires: Sequence[str]
) -> list[Path]:
    bases: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        rp = p.resolve()
        if rp not in seen and p.is_dir() and not p.is_symlink():
            seen.add(rp)
            bases.append(p)

    packs_root = app_dir / PACKS_DIRNAME
    if scope.kind == "pack" and scope.pack:
        _add(packs_root / scope.pack / "templates")
    for req in requires:
        rname = str(req).strip().split(">=", 1)[0].split("==", 1)[0].strip()
        if rname:
            try:
                safe = sanitize_pack_name(rname, allow_empty_as_draft=False)
                _add(packs_root / safe / "templates")
            except ValueError:
                continue
    _add(app_dir / "Template" / "blockly")
    _add(app_dir / "Template")
    return bases


def _resolve_template_path(
    app_dir: Path, rel_name: str, scope: ScopeSpec, requires: Sequence[str]
) -> Path | None:
    clean_rel = _validate_template_rel(rel_name)
    candidates = [clean_rel]
    if clean_rel.startswith("blockly/"):
        candidates.append(clean_rel[len("blockly/") :])
    if scope.kind == "pack" and clean_rel.startswith(f"{scope.pack}/"):
        candidates.append(clean_rel[len(scope.pack) + 1 :])

    for base in _template_search_bases(app_dir, scope, requires):
        base_resolved = base.resolve()
        for cand in candidates:
            target = base / cand
            if target.is_symlink():
                continue
            try:
                resolved = target.resolve()
                resolved.relative_to(base_resolved)
            except (OSError, ValueError):
                continue
            if resolved.is_file():
                return resolved
    return None


def _imread_unicode(path: Path, flags: int) -> np.ndarray:
    buf = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(buf, flags)
    if img is None:
        raise ValueError(f"テンプレート画像を読み込めません: {path.name}")
    return img


_TEMPLATE_CONTENT_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
}


def load_template_image_bytes(
    app_dir: str | Path,
    rel_name: str,
    *,
    scope: ScopeSpec | str | None = None,
    requires: Sequence[str] = (),
) -> tuple[bytes, str]:
    """テンプレート画像の生バイト列と Content-Type を安全に返す（symlink/トラバーサル拒否）。"""
    norm_scope = _normalize_scope(scope)
    tpl_path = _resolve_template_path(Path(app_dir), rel_name, norm_scope, requires)
    if tpl_path is None:
        raise FileNotFoundError(f"テンプレート画像が見つかりません: {rel_name}")
    ctype = _TEMPLATE_CONTENT_TYPES.get(tpl_path.suffix.lower())
    if ctype is None:
        raise ValueError(f"未対応の画像拡張子です: {tpl_path.suffix}")
    size = tpl_path.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ValueError("画像サイズが大きすぎます（10MB まで）")
    return tpl_path.read_bytes(), ctype


def test_template(
    app_dir: str | Path,
    frame: bytes | str | np.ndarray,
    *,
    template: str,
    threshold: float = 0.8,
    use_gray: bool = False,
    crop: Any = None,
    scope: ScopeSpec | str | None = None,
    requires: Sequence[str] = (),
) -> dict[str, Any]:
    """テンプレート照合を試し打ちし、スコア・一致件数・1280x720 基準矩形を返す。"""
    norm_scope = _normalize_scope(scope)
    th = _parse_threshold(threshold, 0.8)
    src_bgr = decode_frame(frame)
    fh, fw = src_bgr.shape[:2]
    scaled_crop = scale_crop_1280(crop, fw, fh)
    if scaled_crop is not None:
        cx1, cy1, cx2, cy2 = scaled_crop
        work = src_bgr[cy1:cy2, cx1:cx2]
        dx, dy = cx1, cy1
    else:
        work = src_bgr
        dx, dy = 0, 0

    try:
        tpl_path = _resolve_template_path(Path(app_dir), template, norm_scope, requires)
    except ValueError as exc:
        return {
            "status": "failed",
            "matched": False,
            "score": 0.0,
            "count": 0,
            "rect": None,
            "message": str(exc),
        }
    if tpl_path is None:
        return {
            "status": "failed",
            "matched": False,
            "score": 0.0,
            "count": 0,
            "rect": None,
            "message": f"テンプレートが見つかりません: {template}",
        }
    flags = cv2.IMREAD_GRAYSCALE if use_gray else cv2.IMREAD_COLOR
    try:
        tpl_img = _imread_unicode(tpl_path, flags)
        src_cmp = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY) if use_gray else work
        th_px, tw_px = tpl_img.shape[:2]
        sh_px, sw_px = src_cmp.shape[:2]
        if th_px > sh_px or tw_px > sw_px:
            return {
                "status": "failed",
                "matched": False,
                "score": 0.0,
                "count": 0,
                "rect": None,
                "message": "選択範囲がテンプレート画像より小さいため照合できません。",
            }
        res = cv2.matchTemplate(src_cmp, tpl_img, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        score = float(max(0.0, min(1.0, max_val)))
        count = _count_template_hits(res, th, tw_px, th_px)
        rx1 = dx + int(max_loc[0])
        ry1 = dy + int(max_loc[1])
        rx2 = rx1 + int(tw_px)
        ry2 = ry1 + int(th_px)
        sx = REFERENCE_WIDTH / float(fw) if fw > 0 else 1.0
        sy = REFERENCE_HEIGHT / float(fh) if fh > 0 else 1.0
        rect_1280 = [
            round(rx1 * sx),
            round(ry1 * sy),
            round(rx2 * sx),
            round(ry2 * sy),
        ]
    except (ValueError, cv2.error, OSError) as exc:
        logger.warning(f"Blockly v2 テンプレート照合失敗: {exc}")
        return {
            "status": "failed",
            "matched": False,
            "score": 0.0,
            "count": 0,
            "rect": None,
            "message": str(exc),
        }

    return {
        "status": "ok",
        "matched": score >= th,
        "score": round(score, 4),
        "threshold": th,
        "count": count,
        "rect": rect_1280,
        "templatePath": str(tpl_path),
        "message": (
            f"一致 ({score * 100:.1f}% / {count} 件)"
            if score >= th
            else f"未一致 ({score * 100:.1f}%)"
        ),
    }


def _sync_pack_manifest_template(app_dir: Path, pack: str, tpl_filename: str) -> bool:
    mf_path = app_dir / PACKS_DIRNAME / pack / pack_manifest.MANIFEST_FILENAME
    if not mf_path.is_file() or mf_path.is_symlink():
        return False
    try:
        data = json.loads(mf_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning(f"pokecon.json の templates 同期に失敗: {mf_path} ({exc})")
        return False
    if not isinstance(data, dict):
        return False
    raw_list = data.get("templates")
    templates = (
        [str(x) for x in raw_list if str(x).strip()]
        if isinstance(raw_list, list)
        else []
    )
    if tpl_filename not in templates:
        templates.append(tpl_filename)
        data["templates"] = templates
        _atomic_write_text(
            mf_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        )
        return True
    return False


def save_cropped_template(
    app_dir: str | Path,
    frame: bytes | str | np.ndarray,
    *,
    name: str,
    crop: Any,
    scope: ScopeSpec | str | None = None,
) -> dict[str, Any]:
    """選択範囲を切り出して PNG 保存し、Pack 時は `pokecon.json` の `templates` を自動同期する。"""
    norm_scope = _normalize_scope(scope)
    filename = validate_template_filename(name)
    src_bgr = decode_frame(frame)
    fh, fw = src_bgr.shape[:2]
    scaled_crop = scale_crop_1280(crop, fw, fh)
    if scaled_crop is None:
        raise ValueError("テンプレートを保存するには選択範囲を指定してください。")
    x1, y1, x2, y2 = scaled_crop
    sub = src_bgr[y1:y2, x1:x2]
    if sub.size == 0:
        raise ValueError("選択範囲が空です。")
    ok, buf = cv2.imencode(".png", sub)
    if not ok:
        raise RuntimeError("PNG エンコードに失敗しました。")

    base_app = Path(app_dir)
    base_app_resolved = base_app.resolve()
    manifest_synced = False
    if norm_scope.kind == "pack":
        pack_dir = base_app / PACKS_DIRNAME / norm_scope.pack
        if pack_dir.is_symlink() or not pack_dir.is_dir():
            raise ValueError(f"保存先パックが見つかりません: {norm_scope.pack}")
        tpl_dir = pack_dir / "templates"
        if tpl_dir.is_symlink():
            raise ValueError(
                "保存先テンプレートディレクトリにシンボリックリンクは使えません。"
            )
        tpl_root = tpl_dir.resolve()
        if not tpl_root.is_relative_to(base_app_resolved):
            raise ValueError("保存先パスが許可範囲外です。")
        target = tpl_root / filename
        if target.is_symlink() or not target.resolve().is_relative_to(tpl_root):
            raise ValueError("保存先パスが許可範囲外です。")
        _atomic_write_bytes(target, buf.tobytes())
        manifest_synced = _sync_pack_manifest_template(
            base_app, norm_scope.pack, filename
        )
        template_ref = filename
    else:
        tpl_parent = base_app / "Template"
        tpl_dir = tpl_parent / "blockly"
        if tpl_parent.is_symlink() or tpl_dir.is_symlink():
            raise ValueError(
                "保存先テンプレートディレクトリにシンボリックリンクは使えません。"
            )
        tpl_root = tpl_dir.resolve()
        if not tpl_root.is_relative_to(base_app_resolved):
            raise ValueError("保存先パスが許可範囲外です。")
        target = tpl_root / filename
        if target.is_symlink() or not target.resolve().is_relative_to(tpl_root):
            raise ValueError("保存先パスが許可範囲外です。")
        _atomic_write_bytes(target, buf.tobytes())
        template_ref = f"blockly/{filename}"

    clear_fn = getattr(CommandVision, "clear_template_cache", None)
    if callable(clear_fn):
        try:
            clear_fn()
        except Exception as exc:
            logger.debug(f"clear_template_cache 呼び出しをスキップ: {exc}")

    return {
        "status": "ok",
        "templateRef": template_ref,
        "filename": filename,
        "path": str(target),
        "width": int(sub.shape[1]),
        "height": int(sub.shape[0]),
        "manifestSynced": manifest_synced,
        "scope": norm_scope.to_dict(),
    }


def _to_int_triplet(raw: Any, label: str) -> list[int]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise ValueError(f"{label} は 3 整数配列で指定してください")
    out: list[int] = []
    for item in raw:
        if isinstance(item, bool):
            raise ValueError(f"{label} に真偽値は指定できません")
        try:
            out.append(int(item))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} は整数で指定してください") from exc
    return out


def test_hsv(
    frame: bytes | str | np.ndarray,
    *,
    lower: Any,
    upper: Any,
    crop: Any = None,
    mode: str = "mask",
    threshold: float = 0.6,
) -> dict[str, Any]:
    """指定 HSV 範囲の割合とフィルタプレビュー PNG (base64) を返す。"""
    m = str(mode or "mask").strip()
    if m not in ("mask", "gray_out"):
        raise ValueError("mode は mask または gray_out を指定してください")
    lo = _to_int_triplet(lower, "HSV 下限")
    hi = _to_int_triplet(upper, "HSV 上限")
    lo_list, hi_list = preview_filter.validate_hsv(lo, hi)
    th = _parse_threshold(threshold, 0.6)
    src_bgr = decode_frame(frame)
    fh, fw = src_bgr.shape[:2]
    scaled_crop = scale_crop_1280(crop, fw, fh)
    if scaled_crop is not None:
        cx1, cy1, cx2, cy2 = scaled_crop
        target = src_bgr[cy1:cy2, cx1:cx2]
    else:
        target = src_bgr
    ratio = preview_filter.color_ratio(target, lo_list, hi_list, None)
    filtered = preview_filter.apply_filter(target, lo_list, hi_list, m)
    ph, pw = filtered.shape[:2]
    if pw > _MAX_PREVIEW_WIDTH:
        scale = _MAX_PREVIEW_WIDTH / float(pw)
        filtered = cv2.resize(
            filtered,
            (_MAX_PREVIEW_WIDTH, max(1, round(ph * scale))),
            interpolation=cv2.INTER_AREA,
        )
    ok, buf = cv2.imencode(".png", filtered)
    if not ok:
        raise RuntimeError("HSV プレビュー画像の符号化に失敗しました")
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    return {
        "status": "ok",
        "ratio": round(ratio, 4),
        "threshold": th,
        "matched": ratio >= th,
        "mode": m,
        "previewPngBase64": b64,
        "message": f"一致割合 {ratio * 100:.1f}%",
    }


def test_ocr(
    app_dir: str | Path,
    frame: bytes | str | np.ndarray,
    *,
    crop: Any = None,
    region: str | None = None,
    expect: str = "",
    scope: ScopeSpec | str | None = None,
    requires: Sequence[str] = (),
    scale: float | None = None,
    binarize: bool | None = None,
    invert: bool | None = None,
    normalize_jp: bool = True,
) -> dict[str, Any]:
    """OCR を試し打ちし、読み取り文字と期待文字列一致結果を返す。"""
    norm_scope = _normalize_scope(scope)
    src_bgr = decode_frame(frame)
    fh, fw = src_bgr.shape[:2]
    opts = OcrPreprocessSpec()
    reg_name = str(region or "").strip()
    sub = src_bgr

    if reg_name:
        roots = resolve_pack_roots(
            app_dir,
            active_pack=norm_scope.pack if norm_scope.kind == "pack" else None,
            requires=requires,
        )
        regions = load_regions(roots)
        if reg_name not in regions:
            return {
                "status": "failed",
                "text": "",
                "lines": [],
                "matched": False,
                "available": True,
                "engine": "",
                "error": f"未登録の領域名です: {reg_name}",
            }
        rx1, ry1, rx2, ry2 = scale_rect(regions[reg_name].rect, fw, fh)
        sub = src_bgr[ry1:ry2, rx1:rx2]
        opts = regions[reg_name].ocr_opts
    else:
        scaled_crop = scale_crop_1280(crop, fw, fh)
        if scaled_crop is not None:
            cx1, cy1, cx2, cy2 = scaled_crop
            sub = src_bgr[cy1:cy2, cx1:cx2]

    overrides: dict[str, Any] = {}
    if scale is not None:
        sval = float(scale)
        if not math.isfinite(sval) or not (0.5 <= sval <= 4.0):
            raise ValueError("OCR 倍率は 0.5〜4.0 にしてください")
        overrides["scale"] = sval
    if binarize is not None:
        overrides["binarize"] = bool(binarize)
    if invert is not None:
        overrides["invert"] = bool(invert)
    if overrides:
        opts = replace(opts, **overrides)

    result = get_ocr_engine().recognize(sub, opts=opts)
    text = str(result.text or "")
    exp = str(expect or "")
    if exp:
        if normalize_jp:
            matched = normalize_jp_for_match(exp) in normalize_jp_for_match(text)
        else:
            matched = exp in text
    else:
        matched = bool(text.strip())
    return {
        "status": "ok" if result.available else "unavailable",
        "text": text,
        "lines": list(result.lines),
        "matched": matched,
        "expect": exp,
        "available": bool(result.available),
        "engine": str(result.engine or ""),
        "error": str(result.error or ""),
    }


def save_named_region(
    app_dir: str | Path,
    *,
    pack: str | None,
    name: str,
    crop: Any,
    ocr: bool = False,
    note: str = "",
) -> dict[str, Any]:
    """名前付き領域を `Packs/<pack>/regions.yaml` へ保存する。"""
    clean_pack = str(pack or "").strip()
    if not clean_pack:
        raise ValueError(
            "単独コマンドでは名前付き領域を保存できません。先にパック保存先を選んでください。"
        )
    parsed = _parse_crop_1280(crop)
    if parsed is None:
        raise ValueError("領域を保存するには範囲を指定してください。")
    return save_region(
        app_dir,
        pack=clean_pack,
        name=name,
        rect=parsed,
        ocr=ocr,
        note=note,
    )
