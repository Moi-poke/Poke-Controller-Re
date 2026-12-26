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
    REFERENCE_HEIGHT,
    REFERENCE_WIDTH,
    ConditionSpec,
    OcrPreprocessSpec,
    RegionSpec,
    SceneSpec,
    dump_regions_yaml,
    normalize_jp_for_match,
    parse_regions_yaml,
    parse_scenes_yaml,
    sanitize_pack_name,
    scale_rect,
)
from pokecon.runtime import vision_helpers
from pokecon.runtime.ocr_engine import OcrEngine, get_ocr_engine
from pokecon.runtime.recognizer_registry import run_recognizer


def normalize_frame_for_templates(
    frame: np.ndarray,
    *,
    ref_w: int = REFERENCE_WIDTH,
    ref_h: int = REFERENCE_HEIGHT,
) -> np.ndarray:
    """テンプレート照合・保存専用に 16:9 フレームを基準解像度 1280x720 へ正規化する。

    既に 1280x720 ならゼロコピーで返し、極小テスト画像・非 16:9 画像は変更しない。
    """
    if frame is None or frame.size == 0:
        return frame
    h, w = frame.shape[:2]
    if w == ref_w and h == ref_h:
        return frame
    if w < 320 or h < 180:
        return frame
    if abs((w / float(h)) - (ref_w / float(ref_h))) > 0.05:
        return frame
    interp = cv2.INTER_AREA if w > ref_w else cv2.INTER_LINEAR
    return cv2.resize(frame, (ref_w, ref_h), interpolation=interp)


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


def match_template_result_in_roots(
    template: str,
    frame: np.ndarray,
    *,
    app_dir: str | Path,
    pack_roots: Sequence[Path],
    threshold: float,
    use_gray: bool,
    crop: tuple[int, int, int, int] | None,
) -> vision_helpers.MatchResult:
    """Packs/<name>/Template/ を先勝ち探索し、MatchResult（rect/count 含む）を返す。"""
    norm_frame = normalize_frame_for_templates(frame)
    fh, fw = frame.shape[:2]
    nh, nw = norm_frame.shape[:2]
    scaled = (fw, fh) != (nw, nh) and fw > 0 and fh > 0
    norm_crop: list[int] | None = None
    if crop is not None:
        if scaled:
            norm_crop = list(scale_rect(crop, nw, nh, ref_w=fw, ref_h=fh))
        else:
            norm_crop = list(crop)

    search_bases: list[tuple[Path, Path | None, list[str]]] = []
    norm_tpl = str(template or "").strip().replace("\\", "/")
    for root in pack_roots:
        tpl_dir = root / "templates"
        if tpl_dir.is_dir():
            cands = [norm_tpl]
            prefix = f"{root.name}/"
            if norm_tpl.startswith(prefix):
                cands.append(norm_tpl[len(prefix) :])
            search_bases.append((Path(app_dir), tpl_dir, cands))
    search_bases.append((Path(app_dir), None, [norm_tpl]))

    last_res = vision_helpers.MatchResult(
        status="failed", message="テンプレートが見つかりません"
    )
    for base, cand_tpl_dir, candidates in search_bases:
        for cand in candidates:
            if not cand:
                continue
            res = vision_helpers.match_template(
                str(base),
                norm_frame,
                template=cand,
                threshold=threshold,
                use_gray=use_gray,
                crop=norm_crop,
                template_dir=cand_tpl_dir,
            )
            if res.status == "ok":
                if scaled and res.rect:
                    sx = fw / float(nw)
                    sy = fh / float(nh)
                    res = vision_helpers.MatchResult(
                        status=res.status,
                        message=res.message,
                        score=res.score,
                        matched=res.matched,
                        count=res.count,
                        rect={
                            k: int(round(v * (sx if k in ("x", "w") else sy)))
                            for k, v in res.rect.items()
                        },
                    )
                return res
            last_res = res
    return last_res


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
    res = match_template_result_in_roots(
        template,
        frame,
        app_dir=app_dir,
        pack_roots=pack_roots,
        threshold=threshold,
        use_gray=use_gray,
        crop=crop,
    )
    if res.status == "ok":
        return bool(res.matched), float(res.score), res.message
    return False, 0.0, res.message


def _eval_condition(
    cond: ConditionSpec,
    frame: np.ndarray,
    regions: dict[str, RegionSpec],
    *,
    app_dir: str | Path,
    pack_roots: Sequence[Path],
    ocr_engine: OcrEngine,
    ocr_cache: dict[tuple[Any, ...], Any] | None = None,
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
                ocr_cache=ocr_cache,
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
                ocr_cache=ocr_cache,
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
            ocr_cache=ocr_cache,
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
        ratio, err = vision_helpers.ratio_on_png(
            frame, lower, upper, list(crop) if crop is not None else None
        )
        if err is not None:
            return False, 0.0
        return ratio >= ratio_limit, float(ratio)

    if cond.kind == "plugin":
        rec_name = str(cond.params.get("recognizer", "") or "").strip()
        if crop is not None:
            x1, y1, x2, y2 = crop
            sub = frame[y1:y2, x1:x2]
        else:
            sub = frame
        rec_res = run_recognizer(rec_name, sub, cond.params)
        return bool(rec_res.get("matched", False)), float(rec_res.get("score", 0.0))

    # ocr（元フレームから切り出して文字精細度を維持しつつ 1 フレーム内メモ化）
    reg_name = str(cond.params.get("region", "") or "").strip()
    opts = regions[reg_name].ocr_opts if reg_name in regions else OcrPreprocessSpec()
    cache_key = (crop, opts)
    if ocr_cache is not None and cache_key in ocr_cache:
        ocr_res = ocr_cache[cache_key]
    else:
        if crop is not None:
            x1, y1, x2, y2 = crop
            sub = frame[y1:y2, x1:x2]
        else:
            sub = frame
        ocr_res = ocr_engine.recognize(sub, opts=opts)
        if ocr_cache is not None:
            ocr_cache[cache_key] = ocr_res
    if not ocr_res.available:
        return False, 0.0
    text = ocr_res.text
    use_norm_jp = bool(cond.params.get("normalize_jp", True))
    match_text = normalize_jp_for_match(text) if use_norm_jp else text
    contains = cond.params.get("contains")
    pattern = cond.params.get("regex")
    if contains is not None:
        needle = normalize_jp_for_match(str(contains)) if use_norm_jp else str(contains)
        hit = needle in match_text
        return hit, 1.0 if hit else 0.0
    if pattern is not None:
        hit = re.search(str(pattern), text) is not None or (
            use_norm_jp and re.search(str(pattern), match_text) is not None
        )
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
    ocr_cache: dict[tuple[Any, ...], Any] = {}

    candidates: list[dict[str, Any]] = []
    for scene in scenes:
        ok, score = _eval_condition(
            scene.condition,
            frame,
            regions,
            app_dir=app_dir,
            pack_roots=roots,
            ocr_engine=engine,
            ocr_cache=ocr_cache,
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
        crop = scale_rect(spec.rect, w, h)
        cache_key = (crop, spec.ocr_opts)
        if cache_key in ocr_cache:
            res = ocr_cache[cache_key]
        else:
            x1, y1, x2, y2 = crop
            sub = frame[y1:y2, x1:x2]
            res = engine.recognize(sub, opts=spec.ocr_opts)
            ocr_cache[cache_key] = res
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
    """フレーム（または crop）を Packs/<pack>/templates/<name>.png へ保存する。"""
    safe_pack = sanitize_pack_name(pack, allow_empty_as_draft=True)
    safe_name = str(name or "").strip()
    if safe_name.lower().endswith(".png"):
        safe_name = safe_name[:-4]
    if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$", safe_name):
        raise ValueError(f"不正なテンプレート名です: {name!r}")

    if frame is None or frame.size == 0:
        raise ValueError("空フレームはテンプレートとして保存できません")
    img = normalize_frame_for_templates(frame)
    if crop is not None:
        h, w = img.shape[:2]
        x1, y1, x2, y2 = scale_rect(crop, w, h)
        img = img[y1:y2, x1:x2]

    target = pack_dir(base_dir, safe_pack) / "templates" / f"{safe_name}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("テンプレート PNG エンコードに失敗しました")
    target.write_bytes(buf.tobytes())
    return {
        "status": "ok",
        "pack": safe_pack,
        "template": f"{safe_name}.png",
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
