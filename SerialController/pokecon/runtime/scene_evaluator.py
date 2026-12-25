#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scene_evaluator.py - Packs/ スコープ解決・scenes/regions 評価・assets 保存（GUI 非依存）。

解決順（Carbon 申し送り 3）:
  1. リクエスト明示の pack
  2. 実行中コマンドの所属パック（active_pack）
  3. requires 依存パック（宣言順）
  4. ドラフト領域（Packs/_draft/）
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from pokecon.domain.scene_spec import (
    DRAFT_PACK_NAME,
    PACKS_DIRNAME,
    ConditionSpec,
    OcrPreprocessSpec,
    RegionSpec,
    SceneSpec,
    dump_regions_yaml,
    parse_regions_yaml,
    parse_scenes_yaml,
    sanitize_pack_name,
    scale_rect,
)
from pokecon.runtime import blockly_color, blockly_match
from pokecon.runtime.ocr_engine import OcrEngine, get_ocr_engine


def packs_root(base_dir: str | Path) -> Path:
    return Path(base_dir) / PACKS_DIRNAME


def pack_dir(base_dir: str | Path, pack: str | None) -> Path:
    safe = sanitize_pack_name(pack, allow_empty_as_draft=True)
    return packs_root(base_dir) / safe


def resolve_pack_roots(
    base_dir: str | Path,
    *,
    pack: str | None = None,
    active_pack: str | None = None,
    requires: Sequence[str] = (),
) -> list[Path]:
    """4 段階解決順の探索ルート一覧を返す（重複排除）。"""
    ordered_names: list[str] = []
    if pack and str(pack).strip():
        ordered_names.append(sanitize_pack_name(pack, allow_empty_as_draft=False))
    if active_pack and str(active_pack).strip():
        ordered_names.append(
            sanitize_pack_name(active_pack, allow_empty_as_draft=False)
        )
    for req in requires:
        raw = str(req).strip().split(">=", 1)[0].split("==", 1)[0].strip()
        if raw:
            ordered_names.append(sanitize_pack_name(raw, allow_empty_as_draft=False))
    ordered_names.append(DRAFT_PACK_NAME)

    roots: list[Path] = []
    seen: set[str] = set()
    base = packs_root(base_dir)
    for name in ordered_names:
        if name in seen:
            continue
        seen.add(name)
        roots.append(base / name)
    return roots


def load_regions(roots: Sequence[Path]) -> dict[str, RegionSpec]:
    """探索ルートを先勝ちでマージして regions 辞書を返す。"""
    merged: dict[str, RegionSpec] = {}
    for root in roots:
        path = root / "regions.yaml"
        if not path.is_file():
            continue
        parsed = parse_regions_yaml(path.read_text(encoding="utf-8"))
        for name, spec in parsed.items():
            if name not in merged:
                merged[name] = spec
    return merged


def load_scenes(roots: Sequence[Path]) -> list[SceneSpec]:
    """探索ルートを先勝ちでマージし priority 降順で返す。"""
    seen: set[str] = set()
    merged: list[SceneSpec] = []
    for root in roots:
        path = root / "scenes.yaml"
        if not path.is_file():
            continue
        for spec in parse_scenes_yaml(path.read_text(encoding="utf-8")):
            if spec.name in seen:
                continue
            seen.add(spec.name)
            merged.append(spec)
    merged.sort(key=lambda s: s.priority, reverse=True)
    return merged


def _resolve_crop(
    params: dict[str, Any],
    regions: dict[str, RegionSpec],
    frame_w: int,
    frame_h: int,
) -> tuple[int, int, int, int] | None:
    reg_name = str(params.get("region", "") or "").strip()
    if reg_name and reg_name in regions:
        return scale_rect(regions[reg_name].rect, frame_w, frame_h)
    raw_crop = params.get("crop")
    if isinstance(raw_crop, (list, tuple)) and len(raw_crop) == 4:
        return scale_rect(
            (int(raw_crop[0]), int(raw_crop[1]), int(raw_crop[2]), int(raw_crop[3])),
            frame_w,
            frame_h,
        )
    return None


def _match_template_in_roots(
    template: str,
    frame: np.ndarray,
    *,
    app_dir: str | Path,
    pack_roots: Sequence[Path],
    threshold: float,
    use_gray: bool,
    crop: tuple[int, int, int, int] | None,
) -> tuple[bool, float, str]:
    """Packs/<name>/Template/ を先勝ち探索し、無ければアプリ共通 Template/ へ落とす。"""
    search_bases: list[Path] = []
    for root in pack_roots:
        if (root / "Template").is_dir():
            search_bases.append(root)
    search_bases.append(Path(app_dir))

    last_msg = "テンプレートが見つかりません"
    for base in search_bases:
        res = blockly_match.match_template(
            str(base),
            frame,
            template=template,
            threshold=threshold,
            use_gray=use_gray,
            crop=list(crop) if crop is not None else None,
        )
        if res.status == "ok":
            return bool(res.matched), float(res.score), res.message
        last_msg = res.message
    return False, 0.0, last_msg


def _eval_condition(
    cond: ConditionSpec,
    frame: np.ndarray,
    regions: dict[str, RegionSpec],
    *,
    app_dir: str | Path,
    pack_roots: Sequence[Path],
    ocr_engine: OcrEngine,
) -> tuple[bool, float]:
    h, w = frame.shape[:2]
    if cond.kind == "all":
        scores: list[float] = []
        for child in cond.children:
            ok, sc = _eval_condition(
                child,
                frame,
                regions,
                app_dir=app_dir,
                pack_roots=pack_roots,
                ocr_engine=ocr_engine,
            )
            scores.append(sc)
            if not ok:
                return False, min(scores) if scores else 0.0
        return True, min(scores) if scores else 1.0

    if cond.kind == "any":
        best_sc = 0.0
        matched_any = False
        for child in cond.children:
            ok, sc = _eval_condition(
                child,
                frame,
                regions,
                app_dir=app_dir,
                pack_roots=pack_roots,
                ocr_engine=ocr_engine,
            )
            if sc > best_sc:
                best_sc = sc
            if ok:
                matched_any = True
        return matched_any, best_sc

    if cond.kind == "not":
        ok, sc = _eval_condition(
            cond.children[0],
            frame,
            regions,
            app_dir=app_dir,
            pack_roots=pack_roots,
            ocr_engine=ocr_engine,
        )
        return (not ok), round(1.0 - sc, 4)

    crop = _resolve_crop(cond.params, regions, w, h)
    if cond.kind == "template":
        tmpl = str(cond.params["template"]).strip()
        threshold = float(cond.params.get("threshold", 0.7))
        use_gray = bool(cond.params.get("use_gray", True))
        ok, sc, _msg = _match_template_in_roots(
            tmpl,
            frame,
            app_dir=app_dir,
            pack_roots=pack_roots,
            threshold=threshold,
            use_gray=use_gray,
            crop=crop,
        )
        return ok, sc

    if cond.kind == "hsv":
        lower = cond.params["lower"]
        upper = cond.params["upper"]
        ratio_limit = float(cond.params.get("ratio", 0.6))
        ratio, err = blockly_color.ratio_on_png(
            frame, lower, upper, list(crop) if crop is not None else None
        )
        if err is not None:
            return False, 0.0
        return ratio >= ratio_limit, float(ratio)

    # ocr
    if crop is not None:
        x1, y1, x2, y2 = crop
        sub = frame[y1:y2, x1:x2]
    else:
        sub = frame
    reg_name = str(cond.params.get("region", "") or "").strip()
    opts = regions[reg_name].ocr_opts if reg_name in regions else OcrPreprocessSpec()
    ocr_res = ocr_engine.recognize(sub, opts=opts)
    if not ocr_res.available:
        return False, 0.0
    text = ocr_res.text
    contains = cond.params.get("contains")
    pattern = cond.params.get("regex")
    if contains is not None:
        hit = str(contains) in text
        return hit, 1.0 if hit else 0.0
    if pattern is not None:
        hit = re.search(str(pattern), text) is not None
        return hit, 1.0 if hit else 0.0
    hit = bool(text)
    return hit, 1.0 if hit else 0.0


def describe_frame(
    frame: np.ndarray,
    *,
    frame_ts: float = 0.0,
    app_dir: str | Path,
    pack: str | None = None,
    active_pack: str | None = None,
    requires: Sequence[str] = (),
    include_regions: Sequence[str] = (),
    ocr_engine: OcrEngine | None = None,
) -> dict[str, Any]:
    """最新フレームを構造化テキスト（scene / candidates / regions OCR）へ変換する。"""
    roots = resolve_pack_roots(
        app_dir, pack=pack, active_pack=active_pack, requires=requires
    )
    regions = load_regions(roots)
    scenes = load_scenes(roots)
    engine = ocr_engine or get_ocr_engine()

    candidates: list[dict[str, Any]] = []
    for scene in scenes:
        ok, score = _eval_condition(
            scene.condition,
            frame,
            regions,
            app_dir=app_dir,
            pack_roots=roots,
            ocr_engine=engine,
        )
        if ok:
            candidates.append(
                {
                    "scene": scene.name,
                    "priority": scene.priority,
                    "score": round(float(score), 4),
                }
            )
    candidates.sort(key=lambda c: (c["priority"], c["score"]), reverse=True)
    top_scene = candidates[0]["scene"] if candidates else "unknown"
    top_score = candidates[0]["score"] if candidates else 0.0

    h, w = frame.shape[:2]
    wanted_names = set(include_regions)
    region_out: dict[str, Any] = {}
    engine_name = getattr(engine, "name", "unknown")
    for name, spec in regions.items():
        if not spec.ocr and name not in wanted_names:
            continue
        x1, y1, x2, y2 = scale_rect(spec.rect, w, h)
        sub = frame[y1:y2, x1:x2]
        res = engine.recognize(sub, opts=spec.ocr_opts)
        engine_name = res.engine
        region_out[name] = res.to_dict()

    return {
        "scene": top_scene,
        "scene_score": top_score,
        "candidates": candidates,
        "regions": region_out,
        "ocr_engine": engine_name,
        "packs_checked": [p.name for p in roots if p.is_dir()],
        "frame_ts": frame_ts if frame_ts else time.time(),
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_scene_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_template(
    base_dir: str | Path,
    *,
    pack: str | None,
    name: str,
    frame: np.ndarray,
    crop: tuple[int, int, int, int] | None = None,
) -> dict[str, Any]:
    """フレーム（または crop）を Packs/<pack>/Template/<pack>/<name>.png へ保存する。"""
    safe_pack = sanitize_pack_name(pack, allow_empty_as_draft=True)
    safe_name = str(name or "").strip()
    if safe_name.lower().endswith(".png"):
        safe_name = safe_name[:-4]
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$", safe_name):
        raise ValueError(f"不正なテンプレート名です: {name!r}")

    img = frame
    if crop is not None:
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = crop
        x1 = max(0, min(w - 1, x1))
        y1 = max(0, min(h - 1, y1))
        x2 = max(x1 + 1, min(w, x2))
        y2 = max(y1 + 1, min(h, y2))
        img = frame[y1:y2, x1:x2]

    target = pack_dir(base_dir, safe_pack) / "Template" / safe_pack / f"{safe_name}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("テンプレート PNG エンコードに失敗しました")
    target.write_bytes(buf.tobytes())
    return {
        "status": "ok",
        "pack": safe_pack,
        "template": f"{safe_pack}/{safe_name}.png",
        "path": str(target),
        "width": int(img.shape[1]),
        "height": int(img.shape[0]),
    }


def save_region(
    base_dir: str | Path,
    *,
    pack: str | None,
    name: str,
    rect: tuple[int, int, int, int],
    ocr: bool = False,
    ocr_opts: OcrPreprocessSpec | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Packs/<pack>/regions.yaml へ領域定義を原子的に追記・更新する。"""
    safe_pack = sanitize_pack_name(pack, allow_empty_as_draft=True)
    safe_name = str(name or "").strip()
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$", safe_name):
        raise ValueError(f"不正な領域名です: {name!r}")
    pdir = pack_dir(base_dir, safe_pack)
    path = pdir / "regions.yaml"
    existing = (
        parse_regions_yaml(path.read_text(encoding="utf-8")) if path.is_file() else {}
    )
    existing[safe_name] = RegionSpec(
        name=safe_name,
        rect=rect,
        ocr=bool(ocr),
        ocr_opts=ocr_opts or OcrPreprocessSpec(),
        note=str(note or ""),
    )
    _atomic_write_text(path, dump_regions_yaml(existing))
    return {
        "status": "ok",
        "pack": safe_pack,
        "region": safe_name,
        "rect": list(rect),
        "ocr": bool(ocr),
        "path": str(path),
    }
