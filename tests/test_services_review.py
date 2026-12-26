"""SERVICES層レビュー指摘の回帰検証。実挙動・偽物で回す。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import cv2
import numpy as np
import pytest


def _frame() -> np.ndarray:
    img = np.zeros((100, 200, 3), dtype=np.uint8)
    img[:] = (60, 60, 60)
    img[30:70, 60:140] = (255, 255, 255)
    img[40:60, 80:120] = (0, 0, 0)
    return img


def _png_of(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf)


def _make_pack_src(base: Path, version: str, min_app: str) -> Path:
    src = base / "src"
    (src / "commands").mkdir(parents=True, exist_ok=True)
    (src / "templates").mkdir(parents=True, exist_ok=True)
    data = {
        "format": 1,
        "name": "my-pack",
        "version": version,
        "author": "alice",
        "description": "sample",
        "commands": ["MyPack.py"],
        "minAppVersion": min_app,
        "templates": ["a.png"],
    }
    (src / "pokecon.json").write_text(json.dumps(data), encoding="utf-8")
    (src / "commands" / "MyPack.py").write_text(
        "from Commands.Keys import Button\n"
        "from Commands.PythonCommandBase import PythonCommand\n",
        encoding="utf-8",
    )
    (src / "templates" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    return src


def test_uninstall_skips_traversal_rels(tmp_path: Path) -> None:
    """Packs/<name>/ 完結削除でパック外のファイルには絶対に触れない。"""
    from pokecon.domain import pack_zip
    from pokecon.runtime import script_pack

    app = tmp_path / "app"
    app.mkdir()
    src = _make_pack_src(tmp_path / "v1", "1.0.0", "0.1.0")
    out = tmp_path / "p.zip"
    pack_zip.create_pack(src, out)
    assert script_pack.install_zip(app, out).status == "installed"
    # 導入記録へ外を指す相対を混ぜる（改ざんの再現）。
    rec_path = app / "Packs" / "my-pack" / ".installed.json"
    data = json.loads(rec_path.read_text(encoding="utf-8"))
    data["files"].append("../outside.txt")
    rec_path.write_text(json.dumps(data), encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("大切なファイル", encoding="utf-8")
    res = script_pack.uninstall_package(app, "my-pack")
    assert res.status == "removed"
    assert outside.is_file()
    assert not (app / "Packs" / "my-pack").exists()


def test_install_rolls_back_on_mid_copy_failure(tmp_path: Path) -> None:
    """途中で書けなくても旧版パックを保持する（ステージング＋退避復元）。"""
    from pokecon.domain import pack_zip
    from pokecon.runtime import script_pack

    app = tmp_path / "app"
    app.mkdir()
    src1 = _make_pack_src(tmp_path / "v1", "1.0.0", "0.1.0")
    z1 = tmp_path / "p1.zip"
    pack_zip.create_pack(src1, z1)
    assert script_pack.install_zip(app, z1).status == "installed"
    entry = app / "Packs" / "my-pack" / "commands" / "MyPack.py"
    entry.write_text("old-entry", encoding="utf-8")
    # 存在しないコピー元を混ぜたステージング検証で強制失敗させる
    src2 = _make_pack_src(tmp_path / "v2", "2.0.0", "0.1.0")
    (src2 / "commands" / "MyPack.py").write_text("new-entry", encoding="utf-8")
    z2 = tmp_path / "p2.zip"
    pack_zip.create_pack(src2, z2)
    orig_copy = script_pack._atomic_copy
    calls = {"n": 0}

    def fail_second(src_p: Path, dst_p: Path) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            raise OSError("disk full")
        orig_copy(src_p, dst_p)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(script_pack, "_atomic_copy", fail_second)
    try:
        res = script_pack.install_zip(app, z2, allow_overwrite=True)
    finally:
        monkeypatch.undo()
    assert res.status == "failed"
    assert entry.read_text(encoding="utf-8") == "old-entry"


def test_install_rejects_too_new_min_app_version(tmp_path: Path) -> None:
    """要る版が今より新しければ導入しない。"""
    from pokecon.domain import pack_zip
    from pokecon.runtime import script_pack

    app = tmp_path / "app"
    app.mkdir()
    src = _make_pack_src(tmp_path / "v9", "9.0.0", "99.0.0")
    out = tmp_path / "p9.zip"
    pack_zip.create_pack(src, out)
    res = script_pack.install_zip(app, out)
    assert res.status == "failed"
    assert "99.0.0" in res.message
    assert not (app / "Packs" / "my-pack").exists()


def test_save_template_clears_cpu_cache(tmp_path: Path) -> None:
    """保存後はCPU側の古い画像を読まない。"""
    from pokecon.domain.CommandVision import _imread_or_raise
    from pokecon.runtime.blockly import vision as blockly_vision

    png = _png_of(np.zeros((20, 20, 3), dtype=np.uint8) + 10)
    tpl_dir = tmp_path / "Template" / "pack"
    tpl_dir.mkdir(parents=True)
    (tpl_dir / "old.png").write_bytes(png)
    _imread_or_raise(str(tmp_path / "Template" / "pack" / "old.png"), 0)
    assert _imread_or_raise.cache_info().currsize >= 1
    res = blockly_vision.save_cropped_template(
        tmp_path, _png_of(_frame()), name="newmark", crop=[0, 0, 128, 72]
    )
    assert res["status"] == "ok"
    assert _imread_or_raise.cache_info().currsize == 0


def test_save_template_rejects_slash_name(tmp_path: Path) -> None:
    """保存名の `/`・`\\` は固定配置のため断る。"""
    from pokecon.runtime.blockly import vision as blockly_vision

    png = _png_of(_frame())
    with pytest.raises(ValueError):
        blockly_vision.save_cropped_template(
            tmp_path, png, name="a/b", crop=[0, 0, 128, 72]
        )
    with pytest.raises(ValueError):
        blockly_vision.save_cropped_template(
            tmp_path, png, name="a\\b", crop=[0, 0, 128, 72]
        )
    assert not (tmp_path / "Template" / "blockly" / "a").exists()


def test_match_rejects_symlink_escape(tmp_path: Path) -> None:
    """Template内の外へのリンクは読まない（editorと同じ閉じ込め）。"""
    from pokecon.runtime import vision_helpers

    frame = _frame()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_img = frame[30:70, 60:140]
    (outside_dir / "real.png").write_bytes(_png_of(outside_img))
    app = tmp_path / "app"
    link_dir = app / "Template" / "pack"
    link_dir.mkdir(parents=True)
    try:
        (link_dir / "link.png").symlink_to(outside_dir / "real.png")
    except OSError:
        pytest.skip("symlinkを作れません")
    # 壊れリンクでなく実画像への外しなので、読めば当たる。断るのが正しい。
    res = vision_helpers.match_template(app, _png_of(frame), "pack/link.png", 0.7)
    assert res.status == "failed"


def test_switch_transport_failure_keeps_target_and_finishes_failed() -> None:
    """失敗した切替は既存の送信先を保ち、失敗状態を完了する。"""
    from fakes import FakeTransport
    from pokecon.domain.serial.sender import Sender
    from pokecon.runtime.serial_service import SerialService

    class StuckSender(Sender):
        def stopLiveWorker(self, timeout: float = 1.0) -> bool:
            return False

    connection_logs: list[tuple[int, str]] = []
    service = SerialService(
        notify_user=lambda message: None,
        base_dir=".",
        input_log_emit=lambda line: None,
    )
    unsubscribe = service.subscribe_connection_log(
        lambda generation, message: connection_logs.append((generation, message))
    )
    try:
        service.sender = StuckSender(is_show_serial=False, transport=FakeTransport())
        old_name = service.sender.getTransportName()
        switched, linked = service.switch_transport("switch-bcon")

        assert (switched, linked) == (False, False)
        assert service.sender.getTransportName() == old_name
        snapshot = service.connection_snapshot()
        assert snapshot.phase == "failed"
        assert snapshot.operation is None
        assert snapshot.transport_name == old_name
        assert connection_logs
        assert all(
            generation == snapshot.generation for generation, _ in connection_logs
        )
    finally:
        unsubscribe()
        service.shutdown()


def test_switch_to_unlinked_updates_target_and_connection_log_consumer() -> None:
    """ログ非対応方式でも切替結果と確定状態を通知する。"""
    from typing import Any

    from fakes import FakeTransport
    from pokecon.domain import transport as Transport
    from pokecon.domain.transport.base import Transport as BaseTransport
    from pokecon.runtime.serial_service import SenderSpec, SerialService

    class DummyNoLog(BaseTransport):
        name = "dummy_nolog_review"
        capability = Transport.LEGACY_ROW

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

        def open(self, *args: Any, **kwargs: Any) -> bool:
            _ = (args, kwargs)
            return True

        def close(self) -> None:
            return None

        def is_open(self) -> bool:
            return False

        def send_row(self, row: str, measure_perf: bool = True) -> None:
            _ = (row, measure_perf)

    assert Transport.register_transport("dummy_nolog_review", DummyNoLog) is True
    service: SerialService | None = None
    unsubscribe = None
    try:
        service = SerialService(
            notify_user=lambda message: None,
            base_dir=".",
            input_log_emit=lambda line: None,
        )
        connection_logs: list[tuple[int, str]] = []
        unsubscribe = service.subscribe_connection_log(
            lambda generation, message: connection_logs.append((generation, message))
        )
        service.build_sender(
            SenderSpec(
                transport_name="legacy_text",
                is_show_serial=False,
                arbitration_mode="off",
                arbitration_cooldown=2.0,
                input_log_format="simple",
                input_log_actions="",
                input_log_enabled=True,
                input_log_stick_change=False,
                # ライブ入力の最低保持ミリ秒（SenderSpecの必須項目）
                live_min_dwell_ms=16,
            )
        )
        _ = FakeTransport
        switched, linked = service.switch_transport("dummy_nolog_review")

        assert (switched, linked) == (True, False)
        assert service.sender is not None
        assert service.sender.getTransportName() == "dummy_nolog_review"
        snapshot = service.connection_snapshot()
        assert snapshot.phase == "disconnected"
        assert snapshot.operation is None
        assert snapshot.transport_name == "dummy_nolog_review"
        assert connection_logs
        assert all(
            generation == snapshot.generation for generation, _ in connection_logs
        )
    finally:
        if unsubscribe is not None:
            unsubscribe()
        if service is not None:
            service.shutdown()
        assert Transport.unregister_transport("dummy_nolog_review") is True


def test_stop_waited_doc_says_ms() -> None:
    """stop_waitedの説明は秒でなくmsにする。"""
    from pokecon.runtime.command_runner import CommandRunner

    doc = str(CommandRunner.stop_waited.__doc__ or "")
    assert "秒数" not in doc
    assert "ms" in doc or "ミリ秒" in doc


def test_post_clears_watch_id() -> None:
    """後始末が済んだら見張りの予約は残さない。"""
    from fakes import FakeCommand, FakeScheduler, FakeSer, FakeThread
    from pokecon.runtime.command_runner import CommandRunner

    clock = FakeScheduler()
    runner = CommandRunner(
        stats={},
        schedule=clock.schedule,
        cancel=clock.cancel,
        notify_user=lambda m: None,
        on_state_changed=lambda: None,
        on_list_refresh=lambda: None,
    )
    runner.request_start(FakeCommand(thread=FakeThread(alive=False)), FakeSer())
    runner.request_stop()
    assert runner._watch_id is not None
    clock.run_next()
    assert runner.state == "idle"
    assert runner._watch_id is None


def test_save_returns_failed_on_unexpected_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """json書込みの想定外の例外で半端な .py を残さない。"""
    from pokecon.domain.blockly.schema import BlocklyDocument, BlocklyMeta
    from pokecon.runtime.blockly import BlocklyService, service as svc_mod

    app = tmp_path / "app"
    (app / "Commands" / "PythonCommands").mkdir(parents=True)
    doc = BlocklyDocument(
        meta=BlocklyMeta(stem="MyBlock", name="MyBlock"),
        inputs=(),
        workspace={
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "root",
                        "fields": {"NAME": "MyBlock"},
                    }
                ],
            }
        },
    )
    real = svc_mod._atomic_write_text
    calls = {"n": 0}

    def flaky(target: Path, text: str) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("想定外の書込み失敗")
        real(target, text)

    monkeypatch.setattr(svc_mod, "_atomic_write_text", flaky)
    with pytest.raises(RuntimeError):
        BlocklyService(app).save_workspace(doc)
    assert not (app / "Commands" / "PythonCommands" / "MyBlock.blockly.json").exists()


def test_decode_upload_double_decode_note() -> None:
    """uploadはbase64復号の二重実行を避けても文言は変えない。"""
    raw = _png_of(_frame())
    b64 = base64.b64encode(raw).decode()
    from pokecon.runtime import vision_helpers

    assert vision_helpers.decode_upload_image(b64) == raw


def test_install_rejects_escape_rel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """staged配置の外向き相対は導入せず外を壊さない（閉じ込め）。"""
    from pathlib import PurePosixPath

    from pokecon.domain import pack_manifest, pack_zip
    from pokecon.runtime import script_pack

    app = tmp_path / "app"
    app.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("大切なファイル", encoding="utf-8")
    manifest = pack_manifest.PackManifest(
        name="my-pack",
        version="1.0.0",
        author="alice",
        description="sample",
        entry="../../../outside.txt",
        minAppVersion="0.1.0",
        templates=[],
    )
    entry_rel = "Commands/PythonCommands/" + PurePosixPath(manifest.entry).as_posix()

    def fake_extract(zip_path: object, staged: object) -> list[str]:
        _ = zip_path
        base = Path(str(staged))
        src = base / PurePosixPath(entry_rel).as_posix()
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("evil", encoding="utf-8")
        return [entry_rel]

    def fake_validate(staged: object) -> pack_zip.StagedReport:
        _ = staged
        return pack_zip.StagedReport(manifest=manifest, errors=[], warnings=[])

    monkeypatch.setattr(pack_zip, "safe_extract", fake_extract)
    monkeypatch.setattr(pack_zip, "validate_staged", fake_validate)
    res = script_pack.install_zip(app, tmp_path / "dummy.zip")
    assert res.status == "failed"
    assert outside.read_text(encoding="utf-8") == "大切なファイル"
