#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Blockly v2 Phase 4（vision / record / trial / server 統合）の検証テスト。"""

from __future__ import annotations

import base64
import datetime
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from pokecon.domain import InputLog
from pokecon.domain.blockly.schema import BlocklyDocument, BlocklyMeta, ScopeSpec
from pokecon.runtime.blockly import (
    BlocklyService,
    RecordManager,
    TrialManager,
    TrialRunnerBridge,
    events_to_v2_blocks,
    vision as blockly_vision,
)
from pokecon.runtime.ocr_engine import OcrResult
from pokecon.ui.blockly.server import BlocklyServer


def _make_png_bytes(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _make_sample_frame() -> np.ndarray:
    # 1280x720 の黒背景に、赤い四角（HSV H=0 近傍）と白い識別パターンを配置
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[100:220, 120:260] = (0, 0, 255)  # BGR 赤
    # テンプレート照合用に特徴のある模様（左上 300..420, 200..300）
    frame[200:300, 300:420] = (20, 120, 200)
    frame[220:280, 320:400] = (240, 240, 240)
    frame[235:265, 340:380] = (10, 40, 250)
    return frame


def _create_test_pack(app_dir: Path, pack_name: str = "demo-pack") -> Path:
    pdir = app_dir / "Packs" / pack_name
    (pdir / "commands").mkdir(parents=True, exist_ok=True)
    (pdir / "templates").mkdir(parents=True, exist_ok=True)
    (pdir / "lib" / "demo_mod").mkdir(parents=True, exist_ok=True)
    manifest = {
        "format": 1,
        "name": pack_name,
        "version": "1.0.0",
        "commands": [],
        "templates": [],
    }
    (pdir / "pokecon.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (pdir / "lib" / "demo_mod" / "__init__.py").write_text(
        "PACK_MARKER = 'loaded-from-pack-lib'\n", encoding="utf-8"
    )
    return pdir


def _http_json(
    base_url: str,
    path: str,
    *,
    token: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"X-PokeCon-Token": token}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Vision テスト
# ---------------------------------------------------------------------------


def test_vision_template_save_syncs_pack_manifest_and_matches(tmp_path: Path) -> None:
    # Given: パックと模様付きフレームを用意
    pdir = _create_test_pack(tmp_path, "demo-pack")
    frame = _make_sample_frame()
    png = _make_png_bytes(frame)

    # When: Pack スコープで切り出し保存し、同フレームへ照合する
    saved = blockly_vision.save_cropped_template(
        tmp_path,
        png,
        name="target_box",
        crop=[300, 200, 420, 300],
        scope=ScopeSpec("pack", "demo-pack"),
    )
    matched = blockly_vision.test_template(
        tmp_path,
        png,
        template=saved["templateRef"],
        threshold=0.9,
        use_gray=False,
        scope=ScopeSpec("pack", "demo-pack"),
    )
    traversed = blockly_vision.test_template(
        tmp_path,
        png,
        template="../../secret.png",
        scope=ScopeSpec("pack", "demo-pack"),
    )

    # Then: pokecon.json の templates が同期され、照合一致・矩形が返り、トラバーサルは拒否される
    assert saved["templateRef"] == "target_box.png"
    assert saved["manifestSynced"] is True
    assert (pdir / "templates" / "target_box.png").is_file()
    mf = json.loads((pdir / "pokecon.json").read_text(encoding="utf-8"))
    assert "target_box.png" in mf["templates"]
    assert matched["status"] == "ok"
    assert matched["matched"] is True
    assert matched["score"] >= 0.99
    assert matched["rect"] == [300, 200, 420, 300]
    assert traversed["status"] == "failed"


def test_vision_template_standalone_saves_under_template_blockly(
    tmp_path: Path,
) -> None:
    # Given: 単独スコープ
    png = _make_png_bytes(_make_sample_frame())

    # When: 切り出し保存
    saved = blockly_vision.save_cropped_template(
        tmp_path,
        png,
        name="alone_tpl",
        crop="300,200,420,300",
        scope="standalone",
    )

    # Then: Template/blockly/ 配下に保存され blockly/ 相対参照が返る
    assert saved["templateRef"] == "blockly/alone_tpl.png"
    assert (tmp_path / "Template" / "blockly" / "alone_tpl.png").is_file()


def test_vision_hsv_returns_ratio_and_preview_png(tmp_path: Path) -> None:
    # Given: 赤い四角領域を含むフレーム
    png = _make_png_bytes(_make_sample_frame())

    # When: 赤色範囲（0 またぎ H=170..10）で mask と gray_out を試す
    res_mask = blockly_vision.test_hsv(
        png,
        lower=[170, 100, 100],
        upper=[10, 255, 255],
        crop=[120, 100, 260, 220],
        mode="mask",
        threshold=0.9,
    )
    res_gray = blockly_vision.test_hsv(
        png,
        lower=[170, 100, 100],
        upper=[10, 255, 255],
        crop=[120, 100, 260, 220],
        mode="gray_out",
        threshold=0.9,
    )

    # Then: 割合が高く PNG base64 プレビューが返る
    assert res_mask["ratio"] >= 0.99
    assert res_mask["matched"] is True
    assert base64.b64decode(res_mask["previewPngBase64"])[:4] == b"\x89PNG"
    assert base64.b64decode(res_gray["previewPngBase64"])[:4] == b"\x89PNG"


def test_vision_ocr_and_region_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: Pack とモック OCR エンジン
    _create_test_pack(tmp_path, "demo-pack")
    png = _make_png_bytes(_make_sample_frame())

    class _FakeOcr:
        def recognize(self, _img: Any, opts: Any = None) -> OcrResult:
            return OcrResult(
                text="タマゴがうまれそうだ！",
                lines=("タマゴがうまれそうだ！",),
                engine="fake",
                available=True,
                error="",
            )

    monkeypatch.setattr(blockly_vision, "get_ocr_engine", lambda: _FakeOcr())

    # When: 領域保存後に名前指定で OCR 試し打ち
    reg = blockly_vision.save_named_region(
        tmp_path,
        pack="demo-pack",
        name="dialog_box",
        crop=[100, 500, 1100, 700],
        ocr=True,
    )
    res_ok = blockly_vision.test_ocr(
        tmp_path,
        png,
        region="dialog_box",
        expect="うまれそうだ",
        scope=ScopeSpec("pack", "demo-pack"),
    )
    res_ng = blockly_vision.test_ocr(
        tmp_path,
        png,
        crop=[100, 500, 1100, 700],
        expect="存在しない文字",
    )

    # Then: regions.yaml に保存され expect 一致/不一致が正しく判定される
    assert reg["region"] == "dialog_box"
    assert (tmp_path / "Packs" / "demo-pack" / "regions.yaml").is_file()
    assert res_ok["matched"] is True
    assert res_ng["matched"] is False


# ---------------------------------------------------------------------------
# Record テスト
# ---------------------------------------------------------------------------


class _FakeTransport:
    def __init__(self) -> None:
        self._listeners: list[Any] = []
        self._imu_listeners: list[Any] = []

    def add_listener(self, fn: Any) -> bool:
        self._listeners.append(fn)
        return True

    def remove_listener(self, fn: Any) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def add_imu_listener(self, fn: Any) -> bool:
        self._imu_listeners.append(fn)
        return True

    def remove_imu_listener(self, fn: Any) -> None:
        if fn in self._imu_listeners:
            self._imu_listeners.remove(fn)

    def emit_row(self, row: str) -> None:
        for fn in list(self._listeners):
            fn(row)

    def emit_imu(self, sample: tuple[int, int, int, int, int, int]) -> None:
        for fn in list(self._imu_listeners):
            fn(sample)


def test_record_simple_mode_outputs_stick_pad_and_no_pgyro(tmp_path: Path) -> None:
    # Given: ボタン A と左スティック上のイベント列
    now = datetime.datetime.now()
    events = [
        InputLog.InputEvent("PRESS", "button", "Button.A", 1.0, now),
        InputLog.InputEvent("RELEASE", "button", "Button.A", 1.15, now, duration=0.15),
        InputLog.InputEvent(
            "PRESS", "stick", "Stick.LEFT", 1.3, now, deg=90.0, mag=1.0
        ),
        InputLog.InputEvent(
            "RELEASE",
            "stick",
            "Stick.LEFT",
            1.8,
            now,
            duration=0.5,
            deg=90.0,
            mag=1.0,
            max_mag=1.0,
        ),
    ]

    # When: シンプルモード変換
    blocks = events_to_v2_blocks(events, precision_gyro=False, stop_at=1.9)

    # Then: pokecon_press と pokecon_stick (PAD='90,100') が作られ motion/gyro は含まれない
    assert [b["type"] for b in blocks] == ["pokecon_press", "pokecon_stick"]
    assert blocks[0]["fields"]["TARGET"] == "Button.A"
    assert blocks[1]["fields"]["STICK"] == "LEFT"
    assert blocks[1]["fields"]["PAD"] == "90,100"
    assert list(tmp_path.rglob("*.pgyro")) == []


def test_record_manager_precision_gyro_and_subroutine(tmp_path: Path) -> None:
    # Given: 擬似トランスポート
    tr = _FakeTransport()
    mgr = RecordManager()

    # When: 精密・ジャイロで開始し、IMU ありで停止（subroutine）
    mgr.start(tr, precision_gyro=True)
    tr.emit_row("S 0004 8 80 80 80 80")  # Button.A press
    tr.emit_imu((0, 0, 4096, 120, 0, 0))
    time.sleep(0.06)
    tr.emit_row("S 0000 8 80 80 80 80")  # release
    res_gyro = mgr.stop(tmp_path, scope="standalone", insert_mode="subroutine")

    # Then: .pgyro と gyro_play + subDef/subCall が返る
    assert res_gyro["gyroPath"] is not None
    assert (tmp_path / "Commands" / "PythonCommands" / res_gyro["gyroPath"]).is_file()
    assert res_gyro["subDef"]["type"] == "pokecon_sub_def"
    assert res_gyro["subCall"]["type"] == "pokecon_sub_call"
    assert any(b["type"] == "pokecon_gyro_play" for b in res_gyro["blocks"])

    # When: 精密モードでも IMU なしなら .pgyro は作らない
    mgr.start(tr, precision_gyro=True)
    tr.emit_row("S 0004 8 80 80 80 80")
    time.sleep(0.06)
    tr.emit_row("S 0000 8 80 80 80 80")
    res_no_gyro = mgr.stop(tmp_path, scope="standalone", insert_mode="inline")
    assert res_no_gyro["gyroPath"] is None


# ---------------------------------------------------------------------------
# Trial テスト
# ---------------------------------------------------------------------------


class _FakeCommandBase:
    """TrialManager テスト用の最小コマンド基底クラス。"""

    def __init__(self, _cam: Any = None, _gui: Any = None) -> None:
        self.alive = True
        self._paused = False
        self._pause_started = 0.0
        self._paused_total = 0.0
        self.pause_calls = 0
        self.resume_calls = 0

    def pause(self) -> None:
        if not self._paused:
            self._paused = True
            self._pause_started = time.monotonic()
            self.pause_calls += 1

    def resume(self) -> None:
        if self._paused:
            self._paused_total += time.monotonic() - self._pause_started
            self._paused = False
            self.resume_calls += 1

    @property
    def paused_total(self) -> float:
        total = self._paused_total
        if self._paused:
            total += time.monotonic() - self._pause_started
        return total

    def checkIfAlive(self) -> bool:
        if not self.alive:
            raise RuntimeError("stopped")
        return True

    def press(self, _target: Any, duration: float = 0.1, wait: float = 0.1) -> None:
        self.wait(duration + wait)

    def wait(self, sec: float) -> None:
        end = time.monotonic() + max(0.0, sec)
        while time.monotonic() < end:
            self.checkIfAlive()
            time.sleep(0.01)


def _install_fake_commands_module(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    keys_mod = types.ModuleType("Commands.Keys")

    class _Button:
        A = "A"
        B = "B"

    class _Hat:
        TOP = "TOP"

    class _Direction:
        UP = "UP"

    class _Stick:
        LEFT = "LEFT"
        RIGHT = "RIGHT"

    keys_mod.Button = _Button  # type: ignore[attr-defined]
    keys_mod.Hat = _Hat  # type: ignore[attr-defined]
    keys_mod.Direction = _Direction  # type: ignore[attr-defined]
    keys_mod.Stick = _Stick  # type: ignore[attr-defined]

    base_mod = types.ModuleType("Commands.PythonCommandBase")
    base_mod.ImageProcPythonCommand = _FakeCommandBase  # type: ignore[attr-defined]
    base_mod.ImageProcAudioPythonCommand = _FakeCommandBase  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "Commands.Keys", keys_mod)
    monkeypatch.setitem(sys.modules, "Commands.PythonCommandBase", base_mod)


def _make_trial_doc(scope: ScopeSpec | None = None) -> BlocklyDocument:
    return BlocklyDocument(
        meta=BlocklyMeta(
            stem="TrialCmd",
            name="試し実行テスト",
            scope=scope or ScopeSpec("standalone", ""),
        ),
        inputs=(),
        workspace={
            "variables": [{"id": "v_cnt", "name": "counter"}],
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "root",
                        "fields": {"NAME": "試し実行テスト"},
                        "inputs": {
                            "DO": {
                                "block": {
                                    "type": "variables_set",
                                    "id": "b_set1",
                                    "fields": {
                                        "VAR": {"id": "v_cnt", "name": "counter"}
                                    },
                                    "inputs": {
                                        "VALUE": {
                                            "block": {
                                                "type": "math_number",
                                                "id": "n1",
                                                "fields": {"NUM": 42},
                                            }
                                        }
                                    },
                                    "next": {
                                        "block": {
                                            "type": "pokecon_wait",
                                            "id": "b_wait",
                                            "fields": {"SEC": 0.05},
                                            "next": {
                                                "block": {
                                                    "type": "variables_set",
                                                    "id": "b_set2",
                                                    "fields": {
                                                        "VAR": {
                                                            "id": "v_cnt",
                                                            "name": "counter",
                                                        }
                                                    },
                                                    "inputs": {
                                                        "VALUE": {
                                                            "block": {
                                                                "type": "text",
                                                                "id": "t1",
                                                                "fields": {
                                                                    "TEXT": "x" * 260
                                                                },
                                                            }
                                                        }
                                                    },
                                                    "next": {
                                                        "block": {
                                                            "type": "pokecon_wait",
                                                            "id": "b_wait_end",
                                                            "fields": {"SEC": 0.01},
                                                        }
                                                    },
                                                }
                                            },
                                        }
                                    },
                                }
                            }
                        },
                    }
                ],
            },
        },
    )


def test_trial_breakpoint_neutral_step_watch_and_pack_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: 偽コマンド実行環境と Pack 文脈
    _install_fake_commands_module(monkeypatch)
    _create_test_pack(tmp_path, "demo-pack")
    svc = BlocklyService(tmp_path)
    neutral_count = 0
    seen_pack_name: list[str] = []
    seen_lib_import: list[str] = []
    thread_holder: list[threading.Thread] = []

    def _start_cmd(cls: type, _inputs: dict[str, Any]) -> str | None:
        seen_pack_name.append(str(getattr(cls, "_pokecon_pack_name", "")))
        inst = cls(None)
        orig_wait = inst.wait

        def _wait_and_check_lib(sec: float) -> None:
            import demo_mod

            seen_lib_import.append(demo_mod.PACK_MARKER)
            orig_wait(sec)

        inst.wait = _wait_and_check_lib
        t = threading.Thread(target=inst.do, daemon=True)
        thread_holder.append(t)
        t.start()
        return None

    def _release() -> None:
        nonlocal neutral_count
        neutral_count += 1

    mgr = TrialManager(
        svc,
        runner_bridge=TrialRunnerBridge(
            start_command=_start_cmd,
            release_neutral=_release,
        ),
    )

    # When: b_wait にブレークポイントを置いて開始
    doc = _make_trial_doc(scope=ScopeSpec("pack", "demo-pack"))
    started = mgr.start(doc, breakpoints=["b_wait"])
    run_id = started["runId"]

    deadline = time.monotonic() + 3.0
    st = mgr.status(run_id=run_id)
    while not st["paused"] and time.monotonic() < deadline:
        time.sleep(0.02)
        st = mgr.status(run_id=run_id)

    # Then: b_wait で一時停止し、中立化が呼ばれ、counter=42 のみウォッチされる
    assert st["paused"] is True
    assert st["blockId"] == "b_wait"
    assert neutral_count >= 1
    assert seen_pack_name == ["demo-pack"]
    assert st["vars"][0]["name"] == "counter"
    assert st["vars"][0]["value"] == "42"
    assert len(st["vars"]) == 1

    # When: ステップ実行して b_set2 で止まり、そのまま再開して完了
    mgr.control(action="step", run_id=run_id)
    deadline = time.monotonic() + 3.0
    st = mgr.status(run_id=run_id)
    while not st["paused"] and st["running"] and time.monotonic() < deadline:
        time.sleep(0.02)
        st = mgr.status(run_id=run_id)
    assert st["blockId"] == "b_set2"

    mgr.control(action="resume", run_id=run_id)
    thread_holder[0].join(timeout=3.0)
    done = mgr.status(run_id=run_id)

    # Then: 完了状態と 200 文字打ち切り済み変数、再接続用 status が取れる
    assert done["running"] is False
    assert done["status"] == "finished"
    assert done["vars"][0]["name"] == "counter"
    assert len(done["vars"][0]["value"]) <= 200
    assert done["vars"][0]["value"].endswith("…")
    assert "loaded-from-pack-lib" in seen_lib_import


def test_trial_safe_format_var_excludes_ndarray_and_run_to_stops_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: ndarray 除外検証と 2 つの wait を持つ文書
    from pokecon.runtime.blockly import trial as trial_mod

    assert trial_mod._safe_format_var(np.zeros((4, 4), dtype=np.uint8)) is None
    assert trial_mod._safe_format_var(123) == "123"
    assert trial_mod._safe_format_var("abc") == "'abc'"

    _install_fake_commands_module(monkeypatch)
    svc = BlocklyService(tmp_path)
    threads: list[threading.Thread] = []

    def _start_cmd(cls: type, _inputs: dict[str, Any]) -> str | None:
        inst = cls(None)
        t = threading.Thread(target=inst.do, daemon=True)
        threads.append(t)
        t.start()
        return None

    mgr = TrialManager(
        svc,
        runner_bridge=TrialRunnerBridge(start_command=_start_cmd),
    )
    doc = BlocklyDocument(
        meta=BlocklyMeta(stem="RunToCmd", name="run_toテスト"),
        inputs=(),
        workspace={
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "root",
                        "fields": {"NAME": "run_toテスト"},
                        "inputs": {
                            "DO": {
                                "block": {
                                    "type": "pokecon_wait",
                                    "id": "w1",
                                    "fields": {"SEC": 0.01},
                                    "next": {
                                        "block": {
                                            "type": "pokecon_wait",
                                            "id": "w2",
                                            "fields": {"SEC": 0.01},
                                        }
                                    },
                                }
                            }
                        },
                    }
                ],
            }
        },
    )

    # When: run_to='w2' で開始する
    started = mgr.start(doc, run_to="w2")
    run_id = started["runId"]
    deadline = time.monotonic() + 2.0
    while not mgr.status(run_id=run_id)["paused"] and time.monotonic() < deadline:
        time.sleep(0.01)

    # Then: w2 のみで一度停止し、runTo はクリアされ、再開で最後まで完了する
    st = mgr.status(run_id=run_id)
    assert st["paused"] is True
    assert st["blockId"] == "w2"
    assert st["runTo"] == ""
    mgr.control(action="resume", run_id=run_id)
    threads[0].join(timeout=2.0)
    assert mgr.status(run_id=run_id)["status"] == "finished"


def test_record_precision_mode_emits_pokecon_motion() -> None:
    # Given: 左スティックの連続移動サンプル（精密モード）
    samples = [
        (0.00, 128, 128, 128, 128),
        (0.05, 128, 60, 128, 128),
        (0.10, 128, 0, 128, 128),
        (0.15, 128, 128, 128, 128),
    ]

    # When: 精密・ジャイロモードで変換（IMU なし）
    blocks = events_to_v2_blocks([], precision_gyro=True, stick_samples=samples)

    # Then: pokecon_motion が生成され、gyro_play は出ない
    assert len(blocks) >= 1
    assert all(b["type"] == "pokecon_motion" for b in blocks)
    assert blocks[0]["fields"]["STICK"] == "LEFT"
    assert blocks[-1]["fields"]["END"] == "RELEASE"


def test_trial_timeout_excludes_paused_time_and_stop_interrupts_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: 長い wait ブロック
    _install_fake_commands_module(monkeypatch)
    svc = BlocklyService(tmp_path)
    neutral_calls = 0
    threads: list[threading.Thread] = []

    def _start_cmd(cls: type, _inputs: dict[str, Any]) -> str | None:
        inst = cls(None)
        t = threading.Thread(target=inst.do, daemon=True)
        threads.append(t)
        t.start()
        return None

    def _release() -> None:
        nonlocal neutral_calls
        neutral_calls += 1

    mgr = TrialManager(
        svc,
        runner_bridge=TrialRunnerBridge(
            start_command=_start_cmd,
            release_neutral=_release,
        ),
    )
    long_doc = BlocklyDocument(
        meta=BlocklyMeta(stem="LongWait", name="長い待機"),
        inputs=(),
        workspace={
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "root",
                        "fields": {"NAME": "長い待機"},
                        "inputs": {
                            "DO": {
                                "block": {
                                    "type": "pokecon_wait",
                                    "id": "w_long",
                                    "fields": {"SEC": 10.0},
                                }
                            }
                        },
                    }
                ],
            }
        },
    )

    # When: ブレークポイントで 0.35s 停止しても maxSeconds=0.25 で即タイムアウトしない
    started = mgr.start(long_doc, breakpoints=["w_long"], max_seconds=0.25)
    run_id = started["runId"]
    deadline = time.monotonic() + 2.0
    while not mgr.status(run_id=run_id)["paused"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert mgr.status(run_id=run_id)["paused"] is True
    time.sleep(0.35)
    mgr.enforce_deadline()
    assert mgr.status(run_id=run_id)["running"] is True
    assert mgr.status(run_id=run_id)["timedOut"] is False

    # When: 停止を要求する
    mgr.control(action="stop", run_id=run_id)
    threads[0].join(timeout=2.0)
    final_st = mgr.status(run_id=run_id)
    assert final_st["running"] is False
    assert final_st["status"] == "stopped"
    assert neutral_calls >= 2


# ---------------------------------------------------------------------------
# BlocklyServer HTTP 統合テスト
# ---------------------------------------------------------------------------


def test_server_phase4_endpoints_auth_and_mutex(tmp_path: Path) -> None:
    # Given: Phase 4 機能を備えたサーバ
    _create_test_pack(tmp_path, "demo-pack")
    frame_png = _make_png_bytes(_make_sample_frame())
    fake_tr = _FakeTransport()
    srv = BlocklyServer(
        tmp_path,
        get_frame=lambda: frame_png,
        get_transport=lambda: fake_tr,
        preferred_port=0,
    )
    url = srv.start()
    try:
        # 1. トークン無しは 403
        st_no_tok, _ = _http_json(url, "/api/record/status", token="bad")
        assert st_no_tok == 403

        # 2. Vision HSV テスト
        st_hsv, hsv_res = _http_json(
            url,
            "/api/vision/hsv/test",
            token=srv.token,
            method="POST",
            body={
                "lower": [170, 100, 100],
                "upper": [10, 255, 255],
                "crop": [120, 100, 260, 220],
                "mode": "mask",
                "threshold": 0.9,
            },
        )
        assert st_hsv == 200
        assert hsv_res["matched"] is True

        # 3. 記録開始中は試し実行が 409 で拒否される
        st_rec, _ = _http_json(
            url,
            "/api/record/start",
            token=srv.token,
            method="POST",
            body={"precisionGyro": False},
        )
        assert st_rec == 200
        st_trial_blocked, _ = _http_json(
            url,
            "/api/trial/start",
            token=srv.token,
            method="POST",
            body={"document": {"format": 2, "meta": {"stem": "T"}, "workspace": {}}},
        )
        assert st_trial_blocked == 409

        # 4. 記録終了でブロック配列が返る
        fake_tr.emit_row("S 0004 8 80 80 80 80")
        time.sleep(0.06)
        fake_tr.emit_row("S 0000 8 80 80 80 80")
        st_stop, stop_res = _http_json(
            url,
            "/api/record/stop",
            token=srv.token,
            method="POST",
            body={"scope": "standalone", "insertMode": "inline"},
        )
        assert st_stop == 200
        assert stop_res["blockCount"] >= 1
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# Carbon レビュー指摘の回帰テスト
# ---------------------------------------------------------------------------


def test_vision_rejects_out_of_bounds_crop_bool_and_windows_reserved_name(
    tmp_path: Path,
) -> None:
    png = _make_png_bytes(_make_sample_frame())
    with pytest.raises(ValueError):
        blockly_vision.scale_crop_1280([1300, 800, 1400, 900], 1280, 720)
    with pytest.raises(ValueError):
        blockly_vision.scale_crop_1280([True, 0, 10, 10], 1280, 720)
    with pytest.raises(ValueError):
        blockly_vision.validate_template_filename("CON.foo.png")
    with pytest.raises(ValueError):
        blockly_vision.save_cropped_template(
            tmp_path, png, name="NUL.bar", crop=[0, 0, 20, 20]
        )


def test_server_hsv_preserves_zero_threshold_and_blocks_same_site_api(
    tmp_path: Path,
) -> None:
    frame_png = _make_png_bytes(_make_sample_frame())
    srv = BlocklyServer(tmp_path, get_frame=lambda: frame_png, preferred_port=0)
    url = srv.start()
    try:
        st_hsv, hsv_res = _http_json(
            url,
            "/api/vision/hsv/test",
            token=srv.token,
            method="POST",
            body={
                "lower": [90, 100, 100],
                "upper": [100, 255, 255],
                "mode": "mask",
                "threshold": 0.0,
            },
        )
        assert st_hsv == 200
        assert hsv_res["threshold"] == 0.0
        assert hsv_res["matched"] is True

        req = urllib.request.Request(
            f"{url.rstrip('/')}/api/health",
            headers={"X-PokeCon-Token": srv.token, "Sec-Fetch-Site": "same-site"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5.0)
        assert exc_info.value.code == 403
    finally:
        srv.stop()


def test_record_precision_interleaves_timeline_and_preserves_neutral_waits() -> None:
    now = datetime.datetime.now()
    events = [
        InputLog.InputEvent("PRESS", "button", "Button.A", 1.0, now),
        InputLog.InputEvent("RELEASE", "button", "Button.A", 1.6, now, duration=0.6),
    ]
    samples = [
        (0.00, 128, 128, 128, 128),
        (1.15, 128, 128, 128, 128),
        (1.20, 128, 60, 128, 128),
        (1.50, 128, 0, 128, 128),
        (1.80, 128, 128, 128, 128),
    ]
    blocks = events_to_v2_blocks(
        events,
        precision_gyro=True,
        stick_samples=samples,
        start_at=0.0,
        stop_at=2.0,
    )
    types = [b["type"] for b in blocks]
    # 先頭待機 -> hold(A) -> motion -> hold_end(A) -> 末尾待機 の時系列順であること
    assert types[0] == "pokecon_wait"
    assert blocks[0]["fields"]["SEC"] == 1.0
    hold_idx = types.index("pokecon_hold")
    motion_idx = types.index("pokecon_motion")
    end_idx = types.index("pokecon_hold_end")
    assert hold_idx < motion_idx < end_idx
    assert types[-1] == "pokecon_wait"


def test_record_chord_stick_wait_not_double_counted() -> None:
    now = datetime.datetime.now()
    events = [
        InputLog.InputEvent("PRESS", "button", "Button.A", 0.0, now),
        InputLog.InputEvent(
            "PRESS", "stick", "Stick.LEFT", 0.1, now, deg=90.0, mag=1.0
        ),
        InputLog.InputEvent(
            "RELEASE",
            "stick",
            "Stick.LEFT",
            0.6,
            now,
            duration=0.5,
            deg=90.0,
            mag=1.0,
            max_mag=1.0,
        ),
        InputLog.InputEvent("RELEASE", "button", "Button.A", 0.7, now, duration=0.7),
    ]
    blocks = events_to_v2_blocks(events, precision_gyro=False, stop_at=0.8)
    stick_blk = next(b for b in blocks if b["type"] == "pokecon_stick")
    assert stick_blk["fields"]["DURATION"] == 0.5
    assert stick_blk["fields"]["WAIT"] == 0.1


def test_trial_starting_no_false_timeout_and_paused_without_cmd_attr(
    tmp_path: Path,
) -> None:
    from pokecon.runtime.blockly import trial as trial_mod

    svc = BlocklyService(tmp_path)
    mgr = TrialManager(svc)
    session = trial_mod.TrialSession(
        run_id=1,
        scope=ScopeSpec("standalone", ""),
        stem="S",
        max_seconds=0.05,
        status="starting",
    )
    assert mgr._check_timeout(session, None) is False

    # cmd に paused_total が無くても session.paused 中はタイムアウトしない
    session.status = "paused"
    session.paused = True
    session.started_at = time.monotonic() - 10.0
    assert mgr._check_timeout(session, object()) is False

    # _pokecon_step AST 検査の厳格化
    assert trial_mod._check_debug_steps_only_literals("f = self._pokecon_step")
    assert trial_mod._check_debug_steps_only_literals(
        "self._pokecon_step(block_id='a')"
    )
    assert not trial_mod._check_debug_steps_only_literals("self._pokecon_step('a')")

    # 巨大 int のウォッチ例外防止
    big = 10**5000
    assert trial_mod._safe_format_var(big) is None


def test_launcher_call_on_gui_same_thread_no_deadlock() -> None:
    from pokecon.ui.blockly import launcher

    old_tid = launcher._GUI_THREAD_ID
    try:
        launcher._GUI_THREAD_ID = threading.get_ident()
        t0 = time.monotonic()
        assert launcher._call_on_gui(lambda: 42) == 42
        assert (time.monotonic() - t0) < 0.5
    finally:
        launcher._GUI_THREAD_ID = old_tid


def test_vision_helpers_build_get_frame_read_seq_only_and_cache() -> None:
    from pokecon.runtime.vision_helpers import build_get_frame

    calls = {"read_seq": 0}

    class _SeqCam:
        def readFrameWithSeq(self) -> tuple[np.ndarray, int]:
            calls["read_seq"] += 1
            return np.zeros((16, 16, 3), dtype=np.uint8), 1

    getter = build_get_frame(lambda: _SeqCam())
    p1 = getter()
    p2 = getter()
    assert p1 is not None and p1[:4] == b"\x89PNG"
    assert p2 == p1
    assert calls["read_seq"] == 1


def test_launcher_prints_url_and_copies_clipboard_when_browser_open_returns_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from pokecon.runtime.blockly import reset_shared_blockly_stack
    from pokecon.ui.blockly import launcher

    class _FakeRoot:
        def __init__(self) -> None:
            self.clipboard = ""

        def clipboard_clear(self) -> None:
            self.clipboard = ""

        def clipboard_append(self, text: str) -> None:
            self.clipboard += text

    monkeypatch.setattr(launcher.webbrowser, "open", lambda _url: False)
    root = _FakeRoot()
    reset_shared_blockly_stack(tmp_path)
    try:
        url = launcher.open_blockly(
            root,
            app_dir=tmp_path,
            reload_commands=lambda: None,
            open_browser=True,
        )
        assert launcher.is_blockly_running() is True
        assert root.clipboard == url
        assert url in capsys.readouterr().out
    finally:
        launcher.stop_blockly()
        reset_shared_blockly_stack(tmp_path)


def test_trial_bidirectional_host_pause_and_resume_no_deadlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: isPaused() を持つ偽コマンド基底クラス
    class _PausableCmd(_FakeCommandBase):
        def isPaused(self) -> bool:
            return bool(self._paused)

    _install_fake_commands_module(monkeypatch)
    import sys

    base_mod = sys.modules["Commands.PythonCommandBase"]
    monkeypatch.setattr(base_mod, "ImageProcPythonCommand", _PausableCmd)
    monkeypatch.setattr(base_mod, "ImageProcAudioPythonCommand", _PausableCmd)

    svc = BlocklyService(tmp_path)
    holder: list[tuple[Any, threading.Thread]] = []

    def _start_cmd(cls: type, _inputs: dict[str, Any]) -> str | None:
        inst = cls(None)
        t = threading.Thread(target=inst.do, daemon=True)
        holder.append((inst, t))
        t.start()
        return None

    mgr = TrialManager(svc, runner_bridge=TrialRunnerBridge(start_command=_start_cmd))
    doc = _make_trial_doc()

    # 1. ブレークポイント停止 -> 本体側 cmd.resume() でデッドロックせず完了する
    started = mgr.start(doc, breakpoints=["b_wait"])
    rid = started["runId"]
    dl = time.monotonic() + 2.0
    while not mgr.status(run_id=rid)["paused"] and time.monotonic() < dl:
        time.sleep(0.01)
    assert mgr.status(run_id=rid)["paused"] is True
    holder[-1][0].resume()
    holder[-1][1].join(timeout=2.0)
    assert mgr.status(run_id=rid)["status"] == "finished"

    # 2. 実行中に本体側 cmd.pause() -> sync_host_pause -> Blockly resume で完了する
    started2 = mgr.start(doc)
    rid2 = started2["runId"]
    while not holder[-1:] or len(holder) < 2:
        time.sleep(0.01)
    holder[-1][0].pause()
    mgr.sync_host_pause()
    st2 = mgr.status(run_id=rid2)
    assert st2["paused"] is True
    assert st2["status"] == "paused"
    res2 = mgr.control(action="resume", run_id=rid2)
    assert res2["status"] == "running"
    holder[-1][1].join(timeout=2.0)
    assert mgr.status(run_id=rid2)["status"] == "finished"


def test_trial_blockly_pause_pauses_cmd_immediately_and_step_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: pause()/resume()/isPaused() を備え、長い待機中に pause を尊重する偽コマンド
    entered_wait = threading.Event()

    class _PausableWaitCmd(_FakeCommandBase):
        def isPaused(self) -> bool:
            return bool(self._paused)

        def wait(self, duration: float) -> None:
            entered_wait.set()
            end = time.monotonic() + min(duration, 2.0)
            while time.monotonic() < end:
                if not self.alive:
                    return
                if self._paused:
                    time.sleep(0.01)
                    continue
                time.sleep(0.01)

    _install_fake_commands_module(monkeypatch)
    import sys

    base_mod = sys.modules["Commands.PythonCommandBase"]
    monkeypatch.setattr(base_mod, "ImageProcPythonCommand", _PausableWaitCmd)
    monkeypatch.setattr(base_mod, "ImageProcAudioPythonCommand", _PausableWaitCmd)

    svc = BlocklyService(tmp_path)
    holder: list[tuple[Any, threading.Thread]] = []

    def _start_cmd(cls: type, _inputs: dict[str, Any]) -> str | None:
        inst = cls(None)
        t = threading.Thread(target=inst.do, daemon=True)
        holder.append((inst, t))
        t.start()
        return None

    mgr = TrialManager(svc, runner_bridge=TrialRunnerBridge(start_command=_start_cmd))
    long_doc = BlocklyDocument(
        meta=BlocklyMeta(stem="PauseNow", name="即時停止テスト"),
        inputs=(),
        workspace={
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "root",
                        "fields": {"NAME": "即時停止テスト"},
                        "inputs": {
                            "DO": {
                                "block": {
                                    "type": "pokecon_wait",
                                    "id": "w_long",
                                    "fields": {"SEC": 0.1},
                                }
                            }
                        },
                    }
                ],
            }
        },
    )

    # When: 待機実行中に Blockly 側から control("pause") を呼ぶ
    started = mgr.start(long_doc)
    rid = started["runId"]
    dl = time.monotonic() + 2.0
    while len(holder) < 1 and time.monotonic() < dl:
        time.sleep(0.01)
    assert len(holder) == 1
    assert entered_wait.wait(timeout=2.0)
    cmd = holder[0][0]
    paused_snap = mgr.control(action="pause", run_id=rid)

    # Then: ブロック境界を待たずに cmd.isPaused() と Trial 状態が即座に paused になる
    assert cmd.isPaused() is True
    assert paused_snap["paused"] is True
    assert paused_snap["status"] == "paused"

    # When: step で再開要求する
    stepped_snap = mgr.control(action="step", run_id=rid)

    # Then: cmd.resume() が呼ばれてデッドロックせず完走する
    assert cmd.isPaused() is False
    assert stepped_snap["status"] in {"running", "finished"}
    holder[0][1].join(timeout=2.0)
    assert not holder[0][1].is_alive()
    assert mgr.status(run_id=rid)["status"] == "finished"


def test_control_adapter_call_on_gui_same_thread_no_deadlock(
    tmp_path: Path,
) -> None:
    from pokecon.app.control_adapter import AppControlAdapter

    class _DummyInbox:
        def post(self, _fn: Any, on_drop: Any = None) -> None:
            raise AssertionError("同一スレッドから inbox.post してはいけません")

    class _DummyApp:
        inbox = _DummyInbox()

    adapter = AppControlAdapter(_DummyApp(), base_dir=tmp_path)
    assert adapter._call_on_gui(lambda: "ok") == "ok"


def test_inputs_domain_accepts_input_modal_payload_shapes() -> None:
    from pokecon.domain import inputs as inputs_domain

    raw = [
        {
            "key": "loops",
            "title": "周回数",
            "kind": "int",
            "default": 2,
            "min": 1,
            "max": 10,
        },
        {
            "key": "rate",
            "title": "倍率",
            "kind": "float",
            "default": 1.5,
            "min": 0.5,
            "max": 3.0,
        },
        {"key": "verbose", "title": "詳細ログ", "kind": "bool", "default": True},
        {"key": "memo", "title": "メモ", "kind": "str", "default": "abc"},
    ]
    specs, errors = inputs_domain.parse_spec(raw)
    assert errors == []
    assert [s.key for s in specs] == ["loops", "rate", "verbose", "memo"]


def test_record_observe_owners_allows_human_sources_and_flags_non_human_with_sse(
    tmp_path: Path,
) -> None:
    # Given: LiveHub を購読した RecordManager と記録中トランスポート
    from pokecon.runtime.blockly.live_hub import LiveHub

    hub = LiveHub()
    sub_id, q = hub.subscribe()
    mgr = RecordManager(live_hub=hub)
    tr = _FakeTransport()
    mgr.start(tr)
    # start 時の record_state を読み捨てておく
    while not q.empty():
        q.get_nowait()

    try:
        # When: 手動入力元（keyboard / gui / mouse / gamepad）と空白文字列が現れる
        for src in ("keyboard", "gui", "mouse", "gamepad", "", "   "):
            assert mgr.observe_owners({"buttons": {src: True}}) is False
            assert mgr.observe_owners({"left": src}) is False
            assert mgr.observe_owners({"left": [src]}) is False

        # Then: 混入扱いにせず、SSE 通知も飛ばない
        assert mgr.status()["contaminated"] is False
        assert q.empty()

        # When: 非手動入力元（ai_control / script）が list/set で現れる
        assert mgr.observe_owners({"buttons": {"ai_control": True}}) is True

        # Then: contaminated=True になり SSE record_state が即配信される
        assert mgr.status()["contaminated"] is True
        msg = q.get_nowait()
        assert msg["event"] == "record_state"
        assert msg["data"]["recording"] is True
        assert msg["data"]["contaminated"] is True
    finally:
        hub.unsubscribe(sub_id)
        mgr.stop(tmp_path)


def test_record_observe_owners_detects_non_human_in_sequence(tmp_path: Path) -> None:
    mgr = RecordManager()
    tr = _FakeTransport()
    mgr.start(tr)
    try:
        assert mgr.observe_owners({"left": ["gamepad", "   "]}) is False
        assert mgr.observe_owners({"left": {"script"}}) is True
    finally:
        mgr.stop(tmp_path)


def test_trial_blockly_pause_falls_back_when_cmd_ignores_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: pause() を呼んでも isPaused() が False のままの非対応偽コマンド
    entered_wait = threading.Event()
    release_wait = threading.Event()

    class _NonPausableCmd(_FakeCommandBase):
        def isPaused(self) -> bool:
            return False

        def pause(self) -> None:
            return None

        def wait(self, _duration: float) -> None:
            entered_wait.set()
            release_wait.wait(timeout=2.0)

    _install_fake_commands_module(monkeypatch)
    import sys

    base_mod = sys.modules["Commands.PythonCommandBase"]
    monkeypatch.setattr(base_mod, "ImageProcPythonCommand", _NonPausableCmd)
    monkeypatch.setattr(base_mod, "ImageProcAudioPythonCommand", _NonPausableCmd)

    svc = BlocklyService(tmp_path)
    holder: list[tuple[Any, threading.Thread]] = []

    def _start_cmd(cls: type, _inputs: dict[str, Any]) -> str | None:
        inst = cls(None)
        t = threading.Thread(target=inst.do, daemon=True)
        holder.append((inst, t))
        t.start()
        return None

    mgr = TrialManager(svc, runner_bridge=TrialRunnerBridge(start_command=_start_cmd))
    doc = _make_trial_doc()
    started = mgr.start(doc)
    rid = started["runId"]
    assert entered_wait.wait(timeout=2.0)

    # When: pause() を呼んでも isPaused() が False のままなので pause_requested にフォールバックする
    snap = mgr.control(action="pause", run_id=rid)
    assert snap["paused"] is False
    release_wait.set()
    dl_p = time.monotonic() + 2.0
    while not mgr.status(run_id=rid)["paused"] and time.monotonic() < dl_p:
        time.sleep(0.01)

    # Then: ブロック境界の _wait_while_paused で確実に一時停止し、stop で安全に終了する
    assert mgr.status(run_id=rid)["paused"] is True
    mgr.control(action="stop", run_id=rid)
    holder[0][1].join(timeout=2.0)
    assert not holder[0][1].is_alive()


def test_wait_template_reports_progress_and_clears_on_exit(tmp_path: Path) -> None:
    """Given waitTemplate と _pokecon_wait_progress、When 待機が走って抜けると、Then スコア・残り秒数通知後に None でクリアされ、TrialSession.snapshot に waitProgress が含まれる。"""
    from pokecon.domain.vision.template_matching import VisionTemplateMatchingMixin
    from pokecon.runtime.blockly import trial as trial_mod

    reports: list[dict[str, Any] | None] = []
    attempts = {"n": 0}

    class _DummyVision(VisionTemplateMatchingMixin):
        def __init__(self) -> None:
            self._pokecon_wait_progress = reports.append

        def _deadline(self, timeout: float) -> Any:
            end = time.monotonic() + float(timeout)
            return lambda: time.monotonic() >= end

        def _matchOnce(
            self,
            template_path: Any,
            threshold: float,
            use_gray: bool,
            crop: Any = None,
            mask_path: Any = None,
            show_value: bool = False,
        ) -> tuple[bool, float, tuple[int, int]]:
            attempts["n"] += 1
            if attempts["n"] == 1:
                return False, 0.42, (0, 0)
            return True, 0.91, (10, 20)

        def wait(self, sec: float) -> None:
            time.sleep(min(0.01, sec))

    dv = _DummyVision()
    assert (
        dv.waitTemplate("blockly/foo.png", timeout=2.0, interval=0.01, threshold=0.7)
        is True
    )
    assert len(reports) == 3
    assert reports[0] is not None
    assert reports[0]["label"] == "foo.png"
    assert reports[0]["mode"] == "appear"
    assert reports[0]["score"] == 0.42
    assert reports[0]["threshold"] == 0.7
    assert reports[0]["remaining"] <= 2.0
    assert reports[1] is not None and reports[1]["score"] == 0.91
    assert reports[-1] is None

    # TrialSession.snapshot() が waitProgress を公開し、finish() でクリアされる
    session = trial_mod.TrialSession(
        run_id=7,
        scope=ScopeSpec("standalone", ""),
        stem="WaitProg",
    )
    session.wait_progress = dict(reports[0])
    assert session.snapshot()["waitProgress"]["label"] == "foo.png"
    session.finish("finished", "完了")
    assert session.snapshot()["waitProgress"] is None
