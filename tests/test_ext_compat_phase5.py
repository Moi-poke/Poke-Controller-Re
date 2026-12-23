"""Phase 5: ext サンプル精査で発見した追加互換 API の単体検査.

検証対象:
  - isContainedImage（事前画像 vs カメラ画像の逆方向照合）
  - show_image=True デバッグ表示（isContainTemplate / _max / isContainedImage）
  - template_path / mask_path への numpy.ndarray 直接渡し
  - dialogue6widget の ["Next"] 複数列レイアウト（conftest.tk_root 使用）
  - ImageProcPythonCommand.template_path_name 同期＆Start 時リセット
  - tools/probes/ext_compat_audit.py の同一ファイル内継承メソッド解決
"""

from __future__ import annotations

import importlib.util
import sys
import tkinter as tk
import tkinter.ttk as ttk
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from Commands.PythonCommandBase import ImageProcPythonCommand
from pokecon.domain import CommandVision
from pokecon.ui import command_dialog as D


def _write_png(path: Path, image: np.ndarray) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", image)
    assert ok
    path.write_bytes(encoded.tobytes())
    return str(path)


def _pattern_bgr(seed: int = 41, h: int = 20, w: int = 24) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(25, 230, (h, w, 3), dtype=np.uint8)


class _FakeCam:
    def __init__(self, frame: np.ndarray, seq: int = 1) -> None:
        self._frame = frame
        self._seq = seq

    def readFrame(self, copy: bool = False) -> np.ndarray:
        return self._frame.copy() if copy else self._frame

    def readFrameWithSeq(self) -> tuple[np.ndarray, int]:
        return self._frame, self._seq


class _FakeGui:
    def __init__(self) -> None:
        self.rects: list[tuple[Any, ...]] = []
        self.popups: list[tuple[np.ndarray, str]] = []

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
        self.rects.append((x1, y1, x2, y2, outline, tag, ms))

    def popupImage(self, image_bgr: np.ndarray, title: str = "image") -> None:
        self.popups.append((image_bgr.copy(), title))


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
# isContainedImage & show_image
# ---------------------------------------------------------------------------


def test_is_contained_image_matches_cropped_camera_inside_reference_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """事前画像ファイル（日本語パス）の中に、カメラ切り抜き領域が含まれるかを判定する."""
    patch = _pattern_bgr(seed=51, h=24, w=28)

    # 事前画像（検索対象・大きめ）: (70, 50) に patch を配置
    ref_img = np.zeros((140, 180, 3), dtype=np.uint8)
    ref_img[50:74, 70:98] = patch
    ref_path = _write_png(tmp_path / "Template" / "日本語" / "map.png", ref_img)

    # カメラ画像（テンプレート側）: (30, 20) に同じ patch を配置
    cam_img = np.zeros((120, 160, 3), dtype=np.uint8)
    cam_img[20:44, 30:58] = patch

    gui = _FakeGui()
    cmd = _Cmd(_FakeCam(cam_img), gui=gui)

    # 事前画像全体からカメラの [30, 20, 58, 44] を探す -> True & show_image 出力
    assert (
        cmd.isContainedImage(
            ref_path,
            threshold=0.95,
            crop_template=[30, 20, 58, 44],
            show_value=True,
            show_image=True,
            color=["green", "red"],
        )
        is True
    )
    assert "ZNCC value:" in capsys.readouterr().out
    assert len(gui.popups) == 1
    popup_img, popup_title = gui.popups[0]
    assert popup_title == "isContainedImage"
    assert popup_img.shape == (140, 180, 3)

    # 事前画像側を crop=[60, 40, 120, 90] に絞っても一致
    assert (
        cmd.isContainedImage(
            ref_img,
            threshold=0.95,
            crop=[60, 40, 120, 90],
            crop_template=[30, 20, 58, 44],
        )
        is True
    )
    # 事前画像側を patch が無い左上 crop=[0, 0, 50, 40] に絞ると不一致
    assert (
        cmd.isContainedImage(
            ref_img,
            threshold=0.95,
            crop=[0, 0, 50, 40],
            crop_template=[30, 20, 58, 44],
        )
        is False
    )

    # ヘッドレス（gui=None）でも show_image=True で落ちない
    headless = _Cmd(_FakeCam(cam_img), gui=None)
    assert (
        headless.isContainedImage(
            ref_img,
            threshold=0.95,
            crop_template=[30, 20, 58, 44],
            show_image=True,
        )
        is True
    )


def test_show_image_on_is_contain_template_and_max(tmp_path: Path) -> None:
    patch = _pattern_bgr(seed=52, h=20, w=24)
    frame = np.zeros((100, 120, 3), dtype=np.uint8)
    frame[10:30, 20:44] = patch
    _write_png(tmp_path / "Template" / "a.png", patch)

    gui = _FakeGui()
    cmd = _Cmd(_FakeCam(frame), gui=gui)

    assert cmd.isContainTemplate("a.png", threshold=0.9, show_image=True) is True
    assert gui.popups[-1][1] == "isContainTemplate"
    assert gui.popups[-1][0].shape == (100, 120, 3)

    idx, _, judged = cmd.isContainTemplate_max(
        ["a.png"], threshold=0.9, show_image=True
    )
    assert int(idx) == 0 and judged == [True]
    assert gui.popups[-1][1] == "isContainTemplate_max"


# ---------------------------------------------------------------------------
# template_path / mask_path への numpy.ndarray 直接渡し
# ---------------------------------------------------------------------------


def test_ndarray_template_and_mask_inputs(capsys: pytest.CaptureFixture[str]) -> None:
    p1 = _pattern_bgr(seed=61, h=20, w=24)
    p2 = _pattern_bgr(seed=62, h=20, w=24)
    frame = np.zeros((100, 140, 3), dtype=np.uint8)
    frame[30:50, 50:74] = p2
    mask = np.full((20, 24), 255, dtype=np.uint8)

    cmd = _Cmd(_FakeCam(frame))

    # 単一照合（BGR ndarray + mask ndarray + show_value=True）
    assert (
        cmd.isContainTemplate(p2, threshold=0.95, mask_path=mask, show_value=True)
        is True
    )
    assert "<ndarray" in capsys.readouterr().out

    # 2D Gray ndarray をカラー照合へ渡しても自動変換で通る
    p2_gray = cv2.cvtColor(p2, cv2.COLOR_BGR2GRAY)
    assert cmd.isContainTemplate(p2_gray, threshold=0.95, use_gray=True) is True
    assert cmd.isContainTemplate(p2, threshold=0.95, use_gray=False) is True

    # isContainTemplate_max（ndarray リスト + 単一 mask ndarray / リスト混在）
    # TM_CCORR_NORMED は正値ランダム同士だと相関が高めに出るため、明確に異なる
    # パターン（0/255 反転）または 0.95 閾値で差を検証する。
    p1_orth = np.full((20, 24, 3), 255, dtype=np.uint8) - p2
    idx, vals, judged = cmd.isContainTemplate_max(
        [p1_orth, p2], threshold=0.95, mask_path=mask
    )
    assert int(idx) == 1
    assert judged == [False, True]
    assert vals[1] >= 0.95

    idx2, _, judged2 = cmd.isContainTemplate_max(
        [p1, p2], threshold=0.95, mask_path=[None, mask]
    )
    assert int(idx2) == 1 and judged2 == [False, True]

    # _matchOnce でも ndarray を受理（seq キャッシュの unhashable TypeError を起こさない）
    hit, score, center = cmd._matchOnce(p2, threshold=0.9, mask_path=mask)
    assert hit is True
    assert score >= 0.9
    assert center == (62, 40)

    # 空配列は明確に ValueError
    with pytest.raises(ValueError, match="空"):
        cmd.isContainTemplate(np.empty((0, 0, 3), dtype=np.uint8))


# ---------------------------------------------------------------------------
# dialogue6widget の ["Next"] 複数列レイアウト
# ---------------------------------------------------------------------------


def test_dialogue6widget_next_splits_columns_and_excludes_from_result(
    tk_root: tk.Tk,
) -> None:
    top = tk.Toplevel(tk_root)
    after_id: str | None = None
    grid_positions: dict[str, tuple[int, int]] = {}

    def auto_ok() -> None:
        nonlocal after_id
        after_id = None
        if not top.winfo_exists():
            return
        buttons: dict[str, Any] = {}

        def walk(widget: tk.Misc) -> None:
            for child in widget.winfo_children():
                if isinstance(child, ttk.LabelFrame):
                    info = child.grid_info()
                    grid_positions[str(child.cget("text"))] = (
                        int(info["column"]),
                        int(info["row"]),
                    )
                if isinstance(child, ttk.Button):
                    buttons[str(child.cget("text"))] = child
                walk(child)

        walk(top)
        if "OK" not in buttons:
            after_id = tk_root.after(10, auto_ok)
            return
        buttons["OK"].invoke()

    try:
        after_id = tk_root.after(20, auto_ok)
        dlg = D.PokeConDialogue(
            top,
            "複数列テスト",
            [
                ["Combo", "左1", ["Aa", "Bb"], "Aa"],
                ["Entry", "左2", "val1"],
                ["Next"],
                ["Radio", "右1", ["100", "200"], "200"],
                ["Scale", "右2", 0, 10, 5, 0],
            ],
            mode=1,
        )
        assert dlg.ret_value(dict) == {
            "左1": "Aa",
            "左2": "val1",
            "右1": "200",
            "右2": 5,
        }
        assert dlg.ret_value(list) == ["Aa", "val1", "200", 5]
        assert grid_positions == {
            "左1": (0, 0),
            "左2": (0, 1),
            "右1": (1, 0),
            "右2": (1, 1),
        }
    finally:
        if after_id is not None:
            try:
                tk_root.after_cancel(after_id)
            except tk.TclError:
                pass
        try:
            if top.winfo_exists():
                top.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# ImageProcPythonCommand.template_path_name 同期とリセット
# ---------------------------------------------------------------------------


def test_template_path_name_syncs_with_set_template_dir_and_resets(
    tmp_path: Path,
) -> None:
    custom = tmp_path / "カスタムテンプレ"
    custom.mkdir()
    cmd = _Cmd(_FakeCam(np.zeros((40, 40, 3), dtype=np.uint8)))

    assert Path(ImageProcPythonCommand.template_path_name) == tmp_path / "Template"
    assert Path(cmd.template_path_name) == tmp_path / "Template"

    resolved = cmd.setTemplateDir(str(custom))
    assert Path(resolved) == custom
    assert Path(cmd.template_path_name) == custom
    assert Path(ImageProcPythonCommand.template_path_name) == custom

    # Start（__post_init__）時に既定 Template/ へ戻る
    cmd.__post_init__()
    assert Path(cmd.template_path_name) == tmp_path / "Template"
    assert Path(ImageProcPythonCommand.template_path_name) == tmp_path / "Template"


# ---------------------------------------------------------------------------
# ext_compat_audit.py の同一ファイル内継承メソッド解決
# ---------------------------------------------------------------------------


def test_audit_scan_resolves_same_file_inherited_methods(tmp_path: Path) -> None:
    audit_path = (
        Path(__file__).resolve().parents[1] / "tools" / "probes" / "ext_compat_audit.py"
    )
    spec = importlib.util.spec_from_file_location("ext_compat_audit_mod", audit_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(spec.name, None)

    script = tmp_path / "inherited_sample.py"
    script.write_text(
        "from Commands.PythonCommandBase import ImageProcPythonCommand\n\n"
        "class BaseCmd(ImageProcPythonCommand):\n"
        "    def helper_loop(self, n):\n"
        "        self.wait(n)\n\n"
        "class ChildCmd(BaseCmd):\n"
        "    NAME = 'child'\n"
        "    def do(self):\n"
        "        self.helper_loop(1)\n"
        "        self.truly_missing_method()\n",
        encoding="utf-8",
    )
    count, issues = mod.scan_scripts([str(script)])
    assert count == 1
    symbols = [issue.symbol for issue in issues]
    assert "self.helper_loop" not in symbols
    assert "self.truly_missing_method" in symbols
