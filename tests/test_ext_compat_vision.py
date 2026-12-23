"""Phase 1: ext 互換 Vision API（crop_fmt / BGR_range / 二値化 / 画像 I/O）の単体検査.

実機・カメラ不要。実ファイル（日本語パス含む）で読み書きと照合を通す。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from Commands.PythonCommandBase import ImageProcPythonCommand
from pokecon.domain import CommandVision
from pokecon.domain.recovery import TemplateImageError
from pokecon.domain.vision.crop import (
    normalize_crop,
    parse_bgr_range,
    parse_binary_threshold,
    resolve_rect_colors,
)


def _write_png(path: Path, image: np.ndarray) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", image)
    assert ok, f"PNG エンコード失敗: {path}"
    path.write_bytes(encoded.tobytes())
    return str(path)


def _pattern_bgr(seed: int = 11, h: int = 20, w: int = 24) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(20, 235, (h, w, 3), dtype=np.uint8)


class _FakeCam:
    """最新フレームとシーケンス番号を返す偽カメラ."""

    def __init__(self, frame: np.ndarray, seq: int = 1) -> None:
        self._frame = frame
        self._seq = seq
        self.reads = 0

    def readFrame(self, copy: bool = False) -> np.ndarray:
        self.reads += 1
        return self._frame.copy() if copy else self._frame

    def readFrameWithSeq(self) -> tuple[np.ndarray, int]:
        self.reads += 1
        return self._frame, self._seq


class _FakeGui:
    """ImgRect 呼び出しの座標・色・ms を記録する偽 GUI."""

    def __init__(self) -> None:
        self.rects: list[tuple[int, int, int, int, str, int]] = []

    def ImgRect(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        outline: str = "blue",
        tag: str = "",
        ms: int = 2000,
    ) -> None:
        _ = tag
        self.rects.append((x1, y1, x2, y2, outline, ms))


class _Cmd(ImageProcPythonCommand):
    def do(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _isolate_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    tpl_dir = tmp_path / "Template"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(CommandVision, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(CommandVision, "TEMPLATE_PATH", str(tpl_dir))
    CommandVision.clear_template_cache()
    yield
    CommandVision.clear_template_cache()


# ---------------------------------------------------------------------------
# crop_fmt 正規化
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("crop_fmt", "raw_crop"),
    [
        ("", [10, 20, 50, 80]),
        (None, [10, 20, 50, 80]),
        (1, [10, 20, 50, 80]),
        ("1", [10, 20, 50, 80]),
        (2, [10, 20, 40, 60]),
        ("2", [10, 20, 40, 60]),
        (3, [10, 50, 20, 80]),
        ("3", [10, 50, 20, 80]),
        (4, [10, 40, 20, 60]),
        ("4", [10, 40, 20, 60]),
        (11, [20, 10, 80, 50]),
        ("11", [20, 10, 80, 50]),
        (12, [20, 10, 60, 40]),
        ("12", [20, 10, 60, 40]),
        (13, [20, 80, 10, 50]),
        ("13", [20, 80, 10, 50]),
        (14, [20, 60, 10, 40]),
        ("14", [20, 60, 10, 40]),
    ],
)
def test_normalize_crop_all_ext_formats(crop_fmt: Any, raw_crop: list[int]) -> None:
    """全 9 パターンの crop_fmt が同一の [x1, y1, x2, y2] へ正規化される."""
    assert normalize_crop(raw_crop, crop_fmt) == [10, 20, 50, 80]


def test_normalize_crop_empty_and_errors() -> None:
    assert normalize_crop(None, 2) == []
    assert normalize_crop([], 14) == []
    with pytest.raises(ValueError, match="crop_fmt"):
        normalize_crop([0, 0, 10, 10], 99)
    with pytest.raises(ValueError, match="crop"):
        normalize_crop([0, 0, 10], 1)
    with pytest.raises(ValueError, match="crop"):
        normalize_crop(["a", 0, 10, 10], 1)


def test_parse_bgr_range_and_binary_and_colors() -> None:
    lo, hi = parse_bgr_range({"lower": [10, 20, 30], "upper": [100, 110, 120]}) or (
        None,
        None,
    )
    assert lo is not None and hi is not None
    assert lo.tolist() == [10, 20, 30]
    assert hi.tolist() == [100, 110, 120]

    lo2, hi2 = parse_bgr_range(([0, 0, 0], [255, 255, 255])) or (None, None)
    assert lo2 is not None and hi2 is not None
    assert parse_bgr_range(None) is None
    assert parse_bgr_range({}) is None

    with pytest.raises(ValueError, match="BGR_range"):
        parse_bgr_range({"lower": [200, 0, 0], "upper": [100, 0, 0]})
    with pytest.raises(ValueError, match="BGR_range"):
        parse_bgr_range({"lower": [0, 0], "upper": [10, 10, 10]})
    with pytest.raises(ValueError, match="BGR_range"):
        parse_bgr_range({"lower": [0, 0, 0], "upper": [300, 0, 0]})

    assert parse_binary_threshold(None) is None
    assert parse_binary_threshold(False) is None
    assert parse_binary_threshold(128) == (128.0, 255.0)
    assert parse_binary_threshold([100, 200]) == (100.0, 200.0)
    with pytest.raises(ValueError, match="threshold_binary"):
        parse_binary_threshold(True)
    with pytest.raises(ValueError, match="threshold_binary"):
        parse_binary_threshold(300)

    assert resolve_rect_colors(None) == ("blue", "red")
    assert resolve_rect_colors("green") == ("green", "red")
    assert resolve_rect_colors(["green", "orange"]) == ("green", "orange")


# ---------------------------------------------------------------------------
# isContainTemplate / isContainTemplate_max / isContainTemplateGPU 拡張
# ---------------------------------------------------------------------------


def test_is_contain_template_with_crop_fmt_and_rect_colors(tmp_path: Path) -> None:
    """crop_fmt=2 / 12 での照合、画面座標復元、color / not_show_false の描画を確認."""
    patch = _pattern_bgr(seed=1, h=20, w=24)
    other = _pattern_bgr(seed=2, h=20, w=24)
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    frame[30:50, 40:64] = patch

    _write_png(tmp_path / "Template" / "hit.png", patch)
    _write_png(tmp_path / "Template" / "miss.png", other)

    gui = _FakeGui()
    cmd = _Cmd(_FakeCam(frame), gui=gui)

    # crop_fmt=2: [x, y, w, h] = [30, 20, 50, 40] -> [30, 20, 80, 60]
    assert (
        cmd.isContainTemplate(
            "hit.png",
            threshold=0.95,
            crop_fmt=2,
            crop=[30, 20, 50, 40],
            color=["green", "orange"],
            ms=1500,
        )
        is True
    )
    assert gui.rects[-1] == (40, 30, 65, 51, "green", 1500)

    # crop_fmt=12: [y, x, h, w] = [20, 30, 40, 50] -> 同じ矩形
    assert (
        cmd.isContainTemplate(
            "miss.png",
            threshold=0.95,
            crop_fmt=12,
            crop=[20, 30, 40, 50],
            color=["green", "orange"],
            not_show_false=False,
            ms=900,
        )
        is False
    )
    assert gui.rects[-1][4] == "orange"
    assert gui.rects[-1][5] == 900


def test_is_contain_template_bgr_range_isolates_target_color(tmp_path: Path) -> None:
    """BGR_range で指定色だけを抽出し、同形状の別色パターンと区別できる."""
    # 青系（B高）と赤系（R高）で同じチェッカー模様を 2 箇所に置く
    checker = (np.indices((20, 20)).sum(axis=0) % 2) == 0
    blue_patch = np.zeros((20, 20, 3), dtype=np.uint8)
    blue_patch[checker] = (240, 20, 20)
    red_patch = np.zeros((20, 20, 3), dtype=np.uint8)
    red_patch[checker] = (20, 20, 240)

    frame = np.zeros((100, 120, 3), dtype=np.uint8)
    frame[10:30, 10:30] = blue_patch
    frame[50:70, 60:80] = red_patch

    _write_png(tmp_path / "Template" / "red.png", red_patch)
    cmd = _Cmd(_FakeCam(frame))

    red_range = {"lower": [0, 0, 180], "upper": [80, 80, 255]}
    # 右下（赤パッチ領域）は一致、左上（青パッチ領域）は色範囲外で不一致
    assert (
        cmd.isContainTemplate(
            "red.png",
            threshold=0.9,
            crop_fmt=2,
            crop=[55, 45, 30, 30],
            BGR_range=red_range,
        )
        is True
    )
    assert (
        cmd.isContainTemplate(
            "red.png",
            threshold=0.9,
            crop_fmt=2,
            crop=[5, 5, 30, 30],
            BGR_range=red_range,
        )
        is False
    )
    # カラー経路（use_gray=False）でも動作
    assert (
        cmd.isContainTemplate(
            "red.png",
            threshold=0.9,
            use_gray=False,
            crop_fmt=2,
            crop=[55, 45, 30, 30],
            BGR_range=([0, 0, 180], [80, 80, 255]),
        )
        is True
    )


def test_is_contain_template_binary_and_crop_template(tmp_path: Path) -> None:
    """threshold_binary と crop_template の組み合わせが正しく動作する."""
    # 明るい文字様パターン（輝度 220）と暗いノイズ背景（輝度 40）
    big_tmpl = np.full((40, 40, 3), 40, dtype=np.uint8)
    big_tmpl[12:28, 12:18] = 220
    big_tmpl[22:28, 12:28] = 220  # L字

    frame = np.full((100, 120, 3), 20, dtype=np.uint8)
    # フレームには切り抜き後（20x20）の L 字だけ置く
    frame[30:50, 50:70] = big_tmpl[10:30, 10:30]

    _write_png(tmp_path / "Template" / "big.png", big_tmpl)
    cmd = _Cmd(_FakeCam(frame))

    assert (
        cmd.isContainTemplate(
            "big.png",
            threshold=0.95,
            crop_fmt=2,
            crop=[45, 25, 30, 30],
            crop_template=[10, 10, 20, 20],
            threshold_binary=128,
        )
        is True
    )


def test_is_contain_template_use_gpu_falls_back_to_cpu_without_cuda(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """isContainTemplate(use_gpu=True) は CUDA 無効時に CPU で継続する."""
    monkeypatch.setattr(cv2.cuda, "getCudaEnabledDeviceCount", lambda: 0)
    patch = _pattern_bgr(seed=3)
    frame = np.zeros((100, 120, 3), dtype=np.uint8)
    frame[20:40, 30:54] = patch
    _write_png(tmp_path / "Template" / "gpu_fb.png", patch)

    cmd = _Cmd(_FakeCam(frame))
    assert cmd.isContainTemplate("gpu_fb.png", threshold=0.9, use_gpu=True) is True


def test_is_contain_template_max_with_ext_args_and_mask_list(tmp_path: Path) -> None:
    """isContainTemplate_max が crop_fmt / mask_path リスト / threshold_binary を受理する."""
    p1 = _pattern_bgr(seed=21)
    p2 = _pattern_bgr(seed=22)
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    frame[40:60, 70:94] = p2

    _write_png(tmp_path / "Template" / "p1.png", p1)
    _write_png(tmp_path / "Template" / "p2.png", p2)
    mask = np.full((20, 24), 255, dtype=np.uint8)
    _write_png(tmp_path / "Template" / "mask.png", mask)

    gui = _FakeGui()
    cmd = _Cmd(_FakeCam(frame), gui=gui)
    idx, vals, judged = cmd.isContainTemplate_max(
        ["p1.png", "p2.png"],
        threshold=0.9,
        crop_fmt=2,
        crop=[60, 30, 50, 40],
        mask_path=[None, "mask.png"],
        color=["cyan", "magenta"],
    )
    assert int(idx) == 1
    assert judged == [False, True]
    assert vals[1] >= 0.9
    assert gui.rects[-1][4] == "cyan"

    with pytest.raises(ValueError, match="mask_path"):
        cmd.isContainTemplate_max(["p1.png", "p2.png"], mask_path=["mask.png"])


def test_is_contain_template_gpu_validates_crop_fmt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cv2.cuda, "getCudaEnabledDeviceCount", lambda: 0)
    cmd = _Cmd(_FakeCam(np.zeros((40, 40, 3), dtype=np.uint8)))
    with pytest.raises(ValueError, match="crop_fmt"):
        cmd.isContainTemplateGPU("x.png", crop_fmt=77, crop=[0, 0, 10, 10])
    with pytest.raises(RuntimeError, match="CUDA"):
        cmd.isContainTemplateGPU("x.png", crop_fmt=2, crop=[0, 0, 10, 10])


# ---------------------------------------------------------------------------
# getCameraImage / setTemplateDir / get_filespec / openImage / saveCapture
# ---------------------------------------------------------------------------


def test_get_camera_image_returns_cropped_copy() -> None:
    frame = np.zeros((80, 100, 3), dtype=np.uint8)
    frame[10:40, 20:60] = (12, 34, 56)
    cmd = _Cmd(_FakeCam(frame))

    full = cmd.getCameraImage()
    assert full.shape == (80, 100, 3)
    full[0, 0] = (255, 255, 255)
    assert frame[0, 0].tolist() == [0, 0, 0]

    sub = cmd.getCameraImage(crop_fmt=2, crop=[20, 10, 40, 30])
    assert sub.shape == (30, 40, 3)
    assert sub[0, 0].tolist() == [12, 34, 56]


def test_set_template_dir_and_filespec_and_open_image_non_ascii(
    tmp_path: Path,
) -> None:
    """日本語フォルダを含む setTemplateDir 切替で同名テンプレートが混線しない."""
    dir_a = tmp_path / "Template" / "日本語A"
    dir_b = tmp_path / "別ルート日本語B"
    pat_a = _pattern_bgr(seed=31)
    pat_b = _pattern_bgr(seed=32)
    _write_png(dir_a / "icon.png", pat_a)
    _write_png(dir_b / "icon.png", pat_b)

    frame = np.zeros((100, 120, 3), dtype=np.uint8)
    frame[10:30, 10:34] = pat_b
    cmd = _Cmd(_FakeCam(frame))

    # 相対ディレクトリ設定（Template/日本語A）
    resolved_a = cmd.setTemplateDir("日本語A")
    assert Path(resolved_a) == dir_a
    assert Path(cmd.get_filespec("icon.png", mode="t")) == dir_a / "icon.png"
    loaded_a = cmd.openImage("icon.png", mode="t")
    assert np.array_equal(loaded_a, pat_a)
    assert cmd.isContainTemplate("icon.png", threshold=0.9) is False

    # 絶対ディレクトリへ切替（別ルート日本語B）
    resolved_b = cmd.setTemplateDir(str(dir_b))
    assert Path(resolved_b) == dir_b
    loaded_b = cmd.openImage("icon.png", mode="t")
    assert np.array_equal(loaded_b, pat_b)
    assert cmd.isContainTemplate("icon.png", threshold=0.9) is True

    # None で既定 Template/ へ復帰
    assert Path(cmd.setTemplateDir(None)) == tmp_path / "Template"

    # 不正 mode・欠損ファイル
    with pytest.raises(ValueError, match="mode"):
        cmd.get_filespec("icon.png", mode="z")
    with pytest.raises(TemplateImageError):
        cmd.openImage("存在しない.png", mode="t")


def test_save_capture_writes_cropped_non_ascii_and_mode_variants(
    tmp_path: Path,
) -> None:
    """saveCapture が crop_fmt 切り抜き・日本語パス保存・mode=False 日時付与を満たす."""
    frame = np.zeros((90, 120, 3), dtype=np.uint8)
    frame[20:50, 10:50] = (77, 88, 99)
    cmd = _Cmd(_FakeCam(frame))

    # 1. 日本語サブディレクトリ + 拡張子自動補完 + crop_fmt=2
    assert (
        cmd.saveCapture(
            filename="色違い/結果画像",
            crop_fmt=2,
            crop=[10, 20, 40, 30],
            mode=True,
        )
        is True
    )
    saved_path = Path(cmd.get_filespec("色違い/結果画像.png", mode="c"))
    assert saved_path.is_file()
    reloaded = cmd.openImage("色違い/結果画像.png", mode="c")
    assert reloaded.shape == (30, 40, 3)
    assert reloaded[0, 0].tolist() == [77, 88, 99]

    # 2. filename 省略時は Captures/ に日時 PNG が作成される
    captures_dir = tmp_path / "Captures"
    before = set(captures_dir.glob("*.png"))
    assert cmd.saveCapture() is True
    after = set(captures_dir.glob("*.png"))
    assert len(after - before) == 1

    # 3. mode=False は指定名の後ろに日時を付けて別ファイルへ保存する
    assert cmd.saveCapture(filename="snap", mode=False) is True
    stamped = list(captures_dir.glob("snap_*.png"))
    assert len(stamped) == 1
