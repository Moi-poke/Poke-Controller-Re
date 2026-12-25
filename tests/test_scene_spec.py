#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scene_spec.py の単体テスト。"""

from __future__ import annotations

import pytest
from pokecon.domain.scene_spec import (
    RegionSpec,
    dump_regions_yaml,
    parse_regions_yaml,
    parse_scenes_yaml,
    sanitize_pack_name,
    scale_rect,
)


def test_sanitize_pack_name_rejects_traversal_and_reserved() -> None:
    assert sanitize_pack_name("") == "_draft"
    assert sanitize_pack_name("swsh-core") == "swsh-core"
    for bad in ("../evil", "a/b", "a\\b", "CON", "C:drive"):
        with pytest.raises(ValueError):
            sanitize_pack_name(bad)


def test_scale_rect_scales_reference_coords() -> None:
    assert scale_rect((100, 100, 500, 300), 640, 360) == (50, 50, 250, 150)
    assert scale_rect((0, 0, 1280, 720), 1280, 720) == (0, 0, 1280, 720)


def test_regions_yaml_round_trip() -> None:
    regions = {
        "dialog": RegionSpec(name="dialog", rect=(100, 500, 1180, 700), ocr=True),
        "hp_bar": RegionSpec(name="hp_bar", rect=(20, 40, 200, 70), ocr=False),
    }
    text = dump_regions_yaml(regions)
    loaded = parse_regions_yaml(text)
    assert loaded["dialog"].rect == (100, 500, 1180, 700)
    assert loaded["dialog"].ocr is True
    assert loaded["dialog"].ocr_opts.scale == 2.0
    assert loaded["hp_bar"].ocr is False


def test_scenes_yaml_supports_all_any_not_and_priority() -> None:
    yaml_text = """
scenes:
  low_scene:
    priority: 1
    when:
      kind: hsv
      lower: [0, 0, 200]
      upper: [179, 40, 255]
  high_scene:
    priority: 10
    when:
      all:
        - kind: template
          template: "swsh/dialog.png"
        - not:
            kind: ocr
            region: dialog
            contains: "エラー"
"""
    scenes = parse_scenes_yaml(yaml_text)
    assert [s.name for s in scenes] == ["high_scene", "low_scene"]
    assert scenes[0].condition.kind == "all"
    assert scenes[0].condition.children[1].kind == "not"
