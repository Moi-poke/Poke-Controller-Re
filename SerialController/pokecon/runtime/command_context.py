#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""command_context.py - コマンド実行単位の RunContext（report / state）。

GUI 非依存。`CommandRunner` が実行開始時に生成してコマンドへ注入する。
未注入（単体テスト・直接起動）の場合はインメモリバッファへフォールバックする。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from pokecon.domain.run_report import InMemoryReportBuffer, RunSummary
from pokecon.domain.scene_spec import OcrPreprocessSpec, scale_rect
from pokecon.runtime.ocr_engine import get_ocr_engine
from pokecon.runtime.recognizer_registry import run_recognizer
from pokecon.runtime.run_store import RunStore, generate_run_id
from pokecon.runtime.scene_evaluator import (
    describe_frame,
    load_regions,
    resolve_pack_roots,
)


class ReportHandle:
    """コマンドスクリプトの `self.report` 公開面。"""

    def __init__(
        self,
        buffer: InMemoryReportBuffer,
        store: RunStore | None = None,
    ) -> None:
        self._buffer = buffer
        self._store = store

    @property
    def run_id(self) -> str:
        return self._buffer.run_id

    def record(self, **kv: Any) -> dict[str, Any]:
        rec = self._buffer.add_record(**kv)
        if self._store is not None:
            self._store.append_record(self._buffer.run_id, rec)
        return rec.to_dict()

    def table(self, name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        clean = self._buffer.set_table(name, rows)
        if self._store is not None:
            self._store.write_table(self._buffer.run_id, name, clean)
        return clean

    def flag(
        self,
        name: str,
        *,
        note: str = "",
        frame: str | None = None,
        **data: Any,
    ) -> dict[str, Any]:
        fl = self._buffer.add_flag(name, note=note, frame=frame, **data)
        if self._store is not None:
            self._store.append_flag(self._buffer.run_id, fl)
        return fl.to_dict()

    def summary(
        self,
        *,
        status: str = "ok",
        reason: str = "",
        error: str = "",
        **metrics: Any,
    ) -> RunSummary:
        summary = self._buffer.finalize(
            status=status, reason=reason, error=error, force=True, **metrics
        )
        if self._store is not None:
            self._store.write_summary(summary)
        return summary

    def finalize_if_missing(
        self,
        *,
        status: str = "ok",
        reason: str = "",
        error: str = "",
    ) -> RunSummary:
        """終了時の finally 保証: 未確定なら summary.json を書き出して確定する。"""
        already = self._buffer.summary_data is not None
        summary = self._buffer.finalize(
            status=status, reason=reason, error=error, force=False
        )
        if not already and self._store is not None:
            self._store.write_summary(summary)
        return summary

    def snapshot(self) -> dict[str, Any]:
        return self._buffer.to_dict()


class StateHandle:
    """コマンドスクリプトの `self.state` 公開面。

    `restore()` は実行時に `resume_from` を明示した場合のみ前回 `checkpoint.json` を返す。
    既定（通常実行・GUI からの単体起動）では常に空 `{}` を返す。
    """

    def __init__(
        self,
        run_id: str,
        *,
        store: RunStore | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> None:
        self._run_id = run_id
        self._store = store
        self._initial: dict[str, Any] = dict(initial_state) if initial_state else {}
        self._latest: dict[str, Any] = dict(self._initial)

    def restore(self) -> dict[str, Any]:
        return dict(self._initial)

    def checkpoint(self, data: dict[str, Any]) -> dict[str, Any]:
        clean = dict(data)
        self._latest = clean
        if self._store is not None:
            self._store.write_checkpoint(self._run_id, clean)
        return dict(clean)

    @property
    def latest(self) -> dict[str, Any]:
        return dict(self._latest)


class ScreenHandle:
    """コマンドスクリプトの `self.screen` 公開面（観測・OCR・待機・証拠保存）。"""

    def __init__(
        self,
        run_id: str,
        *,
        store: RunStore | None = None,
        frame_getter: Callable[[], Any | None] | None = None,
        app_dir: str | None = None,
        active_pack: str | None = None,
        requires: tuple[str, ...] = (),
        check_alive: Callable[[], None] | None = None,
        command: Any = None,
    ) -> None:
        self._run_id = run_id
        self._store = store
        self._frame_getter = frame_getter
        self._app_dir = app_dir
        self._active_pack = active_pack
        self._requires = tuple(requires)
        self._check_alive = check_alive
        self._command = command
        self._watch_coordinators: dict[tuple[str | None, str], Any] = {}

    def _get_frame(self) -> Any | None:
        if self._frame_getter is None:
            return None
        try:
            return self._frame_getter()
        except Exception:
            return None

    def find(
        self,
        template: str,
        *,
        threshold: float = 0.7,
        use_gray: bool = True,
        crop: tuple[int, int, int, int] | None = None,
        pack: str | None = None,
    ) -> dict[str, Any]:
        from pokecon.paths import BASE_DIR
        from pokecon.runtime.scene_evaluator import _match_template_in_roots

        frame = self._get_frame()
        if frame is None:
            return {"matched": False, "score": 0.0, "status": "no_frame"}
        base_dir = self._app_dir or BASE_DIR
        roots = resolve_pack_roots(
            base_dir,
            pack=pack,
            active_pack=self._active_pack,
            requires=self._requires,
        )
        matched, score, message = _match_template_in_roots(
            template,
            frame,
            app_dir=base_dir,
            pack_roots=roots,
            threshold=threshold,
            use_gray=use_gray,
            crop=crop,
        )
        ok_status = "ok" if message != "テンプレートが見つかりません" else "failed"
        return {
            "matched": bool(matched) if ok_status == "ok" else False,
            "score": float(score) if ok_status == "ok" else 0.0,
            "status": ok_status,
            "message": message,
        }

    def ocr(
        self,
        target: str | tuple[int, int, int, int] | None = None,
        *,
        pack: str | None = None,
        scale: float | None = None,
        pad: int | None = None,
        binarize: bool | None = None,
        invert: bool | None = None,
        strip_spaces: bool | None = None,
        lang: str | None = None,
    ) -> str:
        from dataclasses import replace

        from pokecon.paths import BASE_DIR

        frame = self._get_frame()
        if frame is None:
            return ""
        h, w = frame.shape[:2]
        opts = OcrPreprocessSpec()
        sub = frame
        if isinstance(target, str):
            roots = resolve_pack_roots(
                self._app_dir or BASE_DIR,
                pack=pack,
                active_pack=self._active_pack,
                requires=self._requires,
            )
            regions = load_regions(roots)
            if target not in regions:
                raise ValueError(f"未登録の領域名です: {target!r}")
            x1, y1, x2, y2 = scale_rect(regions[target].rect, w, h)
            sub = frame[y1:y2, x1:x2]
            opts = regions[target].ocr_opts
        elif isinstance(target, (list, tuple)) and len(target) == 4:
            x1, y1, x2, y2 = scale_rect(
                (int(target[0]), int(target[1]), int(target[2]), int(target[3])), w, h
            )
            sub = frame[y1:y2, x1:x2]
        # 明示指定されたオプションがあれば領域既定値を上書きする
        overrides: dict[str, Any] = {}
        if scale is not None:
            overrides["scale"] = float(scale)
        if pad is not None:
            overrides["pad"] = int(pad)
        if binarize is not None:
            overrides["binarize"] = bool(binarize)
        if invert is not None:
            overrides["invert"] = bool(invert)
        if strip_spaces is not None:
            overrides["strip_spaces"] = bool(strip_spaces)
        if lang is not None:
            overrides["lang"] = str(lang)
        if overrides:
            opts = replace(opts, **overrides)
        return get_ocr_engine().recognize(sub, opts=opts).text

    def recognize(
        self,
        recognizer: str,
        *,
        crop: tuple[int, int, int, int] | None = None,
        region: str | None = None,
        pack: str | None = None,
        **params: Any,
    ) -> dict[str, Any]:
        """登録済み Recognizer プラグインを現在フレーム（または指定領域）へ実行する。"""
        from pokecon.paths import BASE_DIR

        frame = self._get_frame()
        if frame is None:
            return {
                "status": "no_frame",
                "recognizer": recognizer,
                "matched": False,
                "score": 0.0,
            }
        h, w = frame.shape[:2]
        sub = frame
        if region:
            roots = resolve_pack_roots(
                self._app_dir or BASE_DIR,
                pack=pack,
                active_pack=self._active_pack,
                requires=self._requires,
            )
            regions = load_regions(roots)
            if region not in regions:
                raise ValueError(f"未登録の領域名です: {region!r}")
            x1, y1, x2, y2 = scale_rect(regions[region].rect, w, h)
            sub = frame[y1:y2, x1:x2]
        elif crop is not None:
            x1, y1, x2, y2 = scale_rect(
                (int(crop[0]), int(crop[1]), int(crop[2]), int(crop[3])), w, h
            )
            sub = frame[y1:y2, x1:x2]
        return run_recognizer(recognizer, sub, params)

    def describe(
        self, *, pack: str | None = None, regions: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        from pokecon.paths import BASE_DIR

        frame = self._get_frame()
        if frame is None:
            return {
                "scene": "unknown",
                "scene_score": 0.0,
                "candidates": [],
                "regions": {},
            }
        return describe_frame(
            frame,
            app_dir=self._app_dir or BASE_DIR,
            pack=pack,
            active_pack=self._active_pack,
            requires=self._requires,
            include_regions=regions,
        )

    def wait_until(
        self,
        *,
        scene: str | None = None,
        template: str | None = None,
        threshold: float = 0.7,
        timeout: float = 10.0,
        poll_s: float = 0.1,
        pack: str | None = None,
    ) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        interval = max(0.02, float(poll_s))
        while True:
            if callable(self._check_alive):
                self._check_alive()
            if scene is not None:
                desc = self.describe(pack=pack)
                if desc.get("scene") == scene:
                    return True
            elif template is not None:
                if self.find(template, threshold=threshold, pack=pack).get("matched"):
                    return True
            else:
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(interval, max(0.0, deadline - time.monotonic())))

    def check_watch(
        self,
        rule: str = "",
        *,
        pack: str | None = None,
        force: bool = True,
    ) -> list[str]:
        """同一コマンドスレッド上で `watch/*.yaml` ルールを協調評価・回復する。"""
        from pokecon.paths import BASE_DIR
        from pokecon.runtime.watch_runner import WatchCoordinator, load_watch_rules

        key = (pack, str(rule or "").strip())
        coord = self._watch_coordinators.get(key)
        if coord is None:
            app_dir = self._app_dir or BASE_DIR
            roots = resolve_pack_roots(
                app_dir,
                pack=pack,
                active_pack=self._active_pack,
                requires=self._requires,
            )
            rules = load_watch_rules(roots)
            if key[1]:
                rules = [r for r in rules if r.name == key[1]]
            if not rules:
                return []
            coord = WatchCoordinator(
                rules,
                app_dir=app_dir,
                pack=pack,
                active_pack=self._active_pack,
                requires=self._requires,
                frame_getter=self._get_frame,
                command=self._command,
            )
            self._watch_coordinators[key] = coord
        return list(coord.poll(force=force))

    def keep(self, name: str = "frame", *, quality: int = 85) -> str | None:
        if self._store is None:
            return None
        frame = self._get_frame()
        if frame is None:
            return None
        import cv2

        ok, buf = cv2.imencode(
            ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
        )
        if not ok:
            return None
        return self._store.save_frame_bytes(
            self._run_id, name, buf.tobytes(), ext=".jpg"
        )

    def scan_grid(
        self,
        cols: int,
        rows: int,
        *,
        crop: tuple[int, int, int, int] | None = None,
    ) -> list[dict[str, Any]]:
        frame = self._get_frame()
        if frame is None or cols <= 0 or rows <= 0:
            return []
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = scale_rect(crop, w, h) if crop is not None else (0, 0, w, h)
        cw = max(1, (x2 - x1) // cols)
        ch = max(1, (y2 - y1) // rows)
        cells: list[dict[str, Any]] = []
        for r in range(rows):
            for c in range(cols):
                cx1 = x1 + c * cw
                cy1 = y1 + r * ch
                cx2 = x2 if c == cols - 1 else min(x2, cx1 + cw)
                cy2 = y2 if r == rows - 1 else min(y2, cy1 + ch)
                sub = frame[cy1:cy2, cx1:cx2]
                mean_bgr = sub.mean(axis=(0, 1)) if sub.size else (0.0, 0.0, 0.0)
                cells.append(
                    {
                        "row": r,
                        "col": c,
                        "rect": [cx1, cy1, cx2, cy2],
                        "mean_bgr": [round(float(v), 1) for v in mean_bgr],
                    }
                )
        return cells


class RunContext:
    """1 回のコマンド実行に紐づく構造化コンテキスト。"""

    def __init__(
        self,
        *,
        command_name: str = "",
        run_id: str | None = None,
        store: RunStore | None = None,
        resume_from: str | None = None,
    ) -> None:
        self.run_id = run_id or generate_run_id()
        self.command_name = str(command_name)
        self.store = store
        self.resume_from = resume_from
        self._buffer = InMemoryReportBuffer(self.run_id, self.command_name)
        self.report = ReportHandle(self._buffer, store=store)
        initial: dict[str, Any] = {}
        if resume_from and store is not None:
            initial = store.load_checkpoint(resume_from)
        self.state = StateHandle(self.run_id, store=store, initial_state=initial)

    def finalize_if_missing(
        self,
        *,
        status: str = "ok",
        reason: str = "",
        error: str = "",
    ) -> RunSummary:
        return self.report.finalize_if_missing(
            status=status, reason=reason, error=error
        )
