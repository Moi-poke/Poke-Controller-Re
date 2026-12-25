#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scene_evaluator.py の単体テスト（解決順・複合条件・save_template / save_region）。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from pokecon.domain.scene_spec import OcrPreprocessSpec
from pokecon.runtime.ocr_engine import OcrResult
from pokecon.runtime.scene_evaluator import (
    describe_frame,
    resolve_pack_roots,
    save_region,
    save_template,
)


class _StubOcr:
    name = "stub_ocr"

    def __init__(self, text: str) -> None:
        self._text = text

    def recognize(
        self, bgr_image: np.ndarray, *, opts: OcrPreprocessSpec | None = None
    ) -> OcrResult:
        return OcrResult(
            text=self._text, lines=(self._text,), engine=self.name, available=True
        )


def test_resolve_pack_roots_follows_4_tier_priority(tmp_path: Path) -> None:
    roots = resolve_pack_roots(
        tmp_path,
        pack="explicit",
        active_pack="swsh-egg",
        requires=("swsh-core>=0.1.0", "common"),
    )
    assert [p.name for p in roots] == [
        "explicit",
        "swsh-egg",
        "swsh-core",
        "common",
        "_draft",
    ]


def test_save_assets_and_describe_frame_with_composite_rules(tmp_path: Path) -> None:
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    tmpl = np.zeros((20, 20, 3), dtype=np.uint8)
    tmpl[:, :10] = 240
    frame[10:30, 10:30] = tmpl

    saved_t = save_template(
        tmp_path, pack=None, name="marker", frame=frame, crop=(10, 10, 30, 30)
    )
    assert saved_t["pack"] == "_draft"
    assert Path(saved_t["path"]).is_file()

    saved_r = save_region(
        tmp_path,
        pack=None,
        name="dialog",
        rect=(0, 80, 1280, 720),
        ocr=True,
        note="会話欄",
    )
    assert saved_r["pack"] == "_draft"
    assert Path(saved_r["path"]).is_file()

    scenes_path = tmp_path / "Packs" / "_draft" / "scenes.yaml"
    scenes_path.write_text(
        """
scenes:
  fallback:
    priority: 1
    when:
      kind: template
      template: "_draft/marker.png"
      threshold: 0.9
  dialog_ok:
    priority: 10
    when:
      all:
        - kind: template
          template: "_draft/marker.png"
          threshold: 0.9
        - kind: ocr
          region: dialog
          contains: "はい"
""",
        encoding="utf-8",
    )
    desc = describe_frame(
        frame, app_dir=tmp_path, ocr_engine=_StubOcr("はい、わかりました")
    )
    assert desc["scene"] == "dialog_ok"
    assert len(desc["candidates"]) == 2
    assert desc["regions"]["dialog"]["text"] == "はい、わかりました"
    assert desc["ocr_engine"] == "stub_ocr"


def test_template_normalization_matches_across_960x540_and_1280x720(
    tmp_path: Path,
) -> None:
    # 1280x720 から切り出したテンプレートが 960x540 の縮小フレームでも高スコア一致する
    fr720 = np.zeros((720, 1280, 3), dtype=np.uint8)
    fr720[200:260, 400:560] = (240, 240, 240)
    fr720[215:245, 430:480] = (40, 180, 250)
    save_template(
        tmp_path, pack="_draft", name="norm_btn", frame=fr720, crop=(390, 190, 570, 270)
    )
    (tmp_path / "Packs" / "_draft" / "scenes.yaml").write_text(
        """
scenes:
  btn_scene:
    priority: 10
    when:
      kind: template
      template: "_draft/norm_btn.png"
      threshold: 0.9
      crop: [380, 180, 580, 280]
""",
        encoding="utf-8",
    )
    import cv2

    fr540 = cv2.resize(fr720, (960, 540), interpolation=cv2.INTER_AREA)
    desc = describe_frame(fr540, app_dir=tmp_path, ocr_engine=_StubOcr(""))
    assert desc["scene"] == "btn_scene"
    assert desc["scene_score"] >= 0.95


def test_ocr_condition_normalizes_japanese_small_kana(tmp_path: Path) -> None:
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    save_region(tmp_path, pack="_draft", name="msg", rect=(0, 0, 1280, 720), ocr=True)
    (tmp_path / "Packs" / "_draft" / "scenes.yaml").write_text(
        """
scenes:
  battle_msg:
    priority: 5
    when:
      kind: ocr
      region: msg
      contains: "しょうぶがはじまる"
""",
        encoding="utf-8",
    )
    # Windows OCR が起こしやすい「しようぶ」でも正規化一致する
    desc = describe_frame(
        frame, app_dir=tmp_path, ocr_engine=_StubOcr("/しようぶがはじまる/")
    )
    assert desc["scene"] == "battle_msg"
