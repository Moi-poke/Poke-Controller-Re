#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_recognizer_registry.py - 汎用 Recognizer プラグイン登録簿と scene/screen 連携テスト。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pokecon.domain.scene_spec import parse_scenes_yaml
from pokecon.runtime.command_context import ScreenHandle
from pokecon.runtime.recognizer_registry import (
    list_recognizers,
    load_recognizer_plugins,
    register_recognizer,
    run_recognizer,
    unregister_recognizer,
)
from pokecon.runtime.scene_evaluator import describe_frame, save_region


def test_register_run_and_error_isolation() -> None:
    names = ("_t_tuple_ok", "_t_dict_ok", "_t_boom")
    try:
        register_recognizer("_t_tuple_ok", lambda frame, params: (True, 0.91))
        register_recognizer(
            "_t_dict_ok",
            lambda frame, params: {
                "matched": bool(frame.mean() > float(params.get("min_mean", 10))),
                "score": round(float(frame.mean()) / 255.0, 3),
                "boxes": [[0, 0, 4, 4]],
            },
        )

        def _boom(_frame: Any, _params: dict[str, Any]) -> tuple[bool, float]:
            raise RuntimeError("推論失敗")

        register_recognizer("_t_boom", _boom)

        assert all(n in list_recognizers() for n in names)

        blank = np.full((16, 16, 3), 200, dtype=np.uint8)
        r1 = run_recognizer("_t_tuple_ok", blank)
        assert r1["status"] == "ok"
        assert r1["matched"] is True
        assert r1["score"] == pytest.approx(0.91)

        r2 = run_recognizer("_t_dict_ok", blank, {"min_mean": 100})
        assert r2["status"] == "ok"
        assert r2["matched"] is True
        assert r2["boxes"] == [[0, 0, 4, 4]]

        r_miss = run_recognizer("_t_unregistered", blank)
        assert r_miss["status"] == "not_found"
        assert r_miss["matched"] is False

        r_err = run_recognizer("_t_boom", blank)
        assert r_err["status"] == "error"
        assert r_err["matched"] is False
    finally:
        for n in names:
            unregister_recognizer(n)


def test_scenes_yaml_plugin_condition_and_screen_recognize(tmp_path: Path) -> None:
    rec_name = "_t_bright_zone"
    try:
        # 渡された切り抜き領域の平均輝度が閾値以上なら一致と判定する
        register_recognizer(
            rec_name,
            lambda sub, params: (
                float(sub.mean()) >= float(params.get("threshold", 180)),
                round(float(sub.mean()) / 255.0, 4),
            ),
        )

        # recognizer 名欠落は検証エラー
        with pytest.raises(ValueError, match="recognizer"):
            parse_scenes_yaml("scenes:\n  bad:\n    when:\n      kind: plugin\n")

        app = tmp_path / "app"
        pack_dir = app / "Packs" / "demo-plugin"
        pack_dir.mkdir(parents=True, exist_ok=True)
        save_region(app, pack="demo-plugin", name="top_left", rect=(0, 0, 64, 64))
        (pack_dir / "scenes.yaml").write_text(
            f"""
scenes:
  bright_box:
    priority: 10
    when:
      kind: plugin
      recognizer: {rec_name}
      region: top_left
      threshold: 180
""",
            encoding="utf-8",
        )

        frame = np.zeros((128, 128, 3), dtype=np.uint8)
        frame[0:64, 0:64] = 220

        desc = describe_frame(frame, app_dir=app, pack="demo-plugin")
        assert desc["scene"] == "bright_box"
        assert desc["scene_score"] == pytest.approx(220.0 / 255.0, abs=0.01)

        screen = ScreenHandle(
            "run_test",
            frame_getter=lambda: frame,
            app_dir=str(app),
            active_pack="demo-plugin",
        )
        res_full = screen.recognize(rec_name, threshold=180)
        assert res_full["matched"] is False
        res_region = screen.recognize(rec_name, region="top_left", threshold=180)
        assert res_region["matched"] is True
        res_crop = screen.recognize(rec_name, crop=(0, 0, 64, 64), threshold=180)
        assert res_crop["matched"] is True
    finally:
        unregister_recognizer(rec_name)


def test_load_recognizer_plugins_isolates_failures(tmp_path: Path) -> None:
    # 存在しないディレクトリは無害にスキップ
    loaded_none, err_none = load_recognizer_plugins(tmp_path / "missing")
    assert loaded_none == []
    assert err_none == []

    pdir = tmp_path / "plugins"
    pdir.mkdir()
    (pdir / "_ignored.py").write_text("raise RuntimeError('skip')\n", encoding="utf-8")
    (pdir / "broken.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    (pdir / "good.py").write_text(
        "def register(reg):\n"
        "    reg('_t_loaded_good', lambda frame, params: (True, 0.75))\n",
        encoding="utf-8",
    )

    try:
        loaded, errors = load_recognizer_plugins(pdir)
        assert "_t_loaded_good" in loaded
        assert any("broken.py" in e for e in errors)
        assert all("_ignored.py" not in e for e in errors)
        res = run_recognizer("_t_loaded_good", np.zeros((4, 4, 3), dtype=np.uint8))
        assert res["status"] == "ok"
        assert res["matched"] is True
    finally:
        unregister_recognizer("_t_loaded_good")


def test_bundled_recognizer_samples_load_and_evaluate() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    plugins_dir = repo_root / "SerialController" / "plugins" / "recognizers"
    assert (plugins_dir / "sample_brightness_color.py").is_file()
    assert (plugins_dir / "_onnx_yolo_template.py").is_file()
    assert (plugins_dir / "README.md").is_file()

    try:
        loaded, errors = load_recognizer_plugins(plugins_dir)
        assert errors == []
        assert "sample_blackout" in loaded
        assert "sample_dominant_bgr" in loaded
        # _ 始まりの ONNX/YOLO ひな形は自動読込されない
        assert "my_onnx_classifier" not in loaded

        black = np.zeros((32, 32, 3), dtype=np.uint8)
        white = np.full((32, 32, 3), 255, dtype=np.uint8)
        red = np.zeros((32, 32, 3), dtype=np.uint8)
        red[:, :, 2] = 240  # BGR の R

        r_dark = run_recognizer("sample_blackout", black, {"max_luma": 20.0})
        assert r_dark["status"] == "ok" and r_dark["matched"] is True
        r_not_dark = run_recognizer("sample_blackout", white, {"max_luma": 20.0})
        assert r_not_dark["status"] == "ok" and r_not_dark["matched"] is False
        r_bright = run_recognizer("sample_blackout", white, {"min_luma": 240.0})
        assert r_bright["status"] == "ok" and r_bright["matched"] is True

        r_red_hit = run_recognizer(
            "sample_dominant_bgr",
            red,
            {"target_bgr": [0, 0, 240], "tolerance": 20, "min_ratio": 0.9},
        )
        assert r_red_hit["status"] == "ok" and r_red_hit["matched"] is True
        r_red_miss = run_recognizer(
            "sample_dominant_bgr",
            red,
            {"target_bgr": [240, 0, 0], "tolerance": 20, "min_ratio": 0.5},
        )
        assert r_red_miss["status"] == "ok" and r_red_miss["matched"] is False
    finally:
        unregister_recognizer("sample_blackout")
        unregister_recognizer("sample_dominant_bgr")
