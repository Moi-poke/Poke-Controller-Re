"""忠実リプレイ（.pinput 生入力トラック）・トリム/分割/展開・Blockly 記録修正のテスト."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from pokecon.domain import input_track
from pokecon.domain.blockly import (
    BlocklyDocument,
    BlocklyMeta,
    ScopeSpec,
    build_core_catalog,
    generate_python,
    validate_document,
    validate_generated_code,
)
from pokecon.domain.input_log import models as il_models
from pokecon.domain.serial import encoding
from pokecon.runtime.blockly import record as blk_record
from pokecon.ui.blockly.server import BlocklyServer


class _FakeTransport:
    def __init__(self) -> None:
        self.listeners: list[Any] = []
        self.imu_listeners: list[Any] = []

    def add_listener(self, cb: Any) -> bool:
        self.listeners.append(cb)
        return True

    def remove_listener(self, cb: Any) -> None:
        if cb in self.listeners:
            self.listeners.remove(cb)

    def add_imu_listener(self, cb: Any) -> bool:
        self.imu_listeners.append(cb)
        return True

    def remove_imu_listener(self, cb: Any) -> None:
        if cb in self.imu_listeners:
            self.imu_listeners.remove(cb)

    def emit_row(self, row: str) -> None:
        for cb in list(self.listeners):
            cb(row)


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    token: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-PokeCon-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        base_url.rstrip("/") + path, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. input_track ドメイン（JSONL 往復・トリム・分割）
# ---------------------------------------------------------------------------


def test_input_track_masks_roundtrip_and_jsonl_save_load(tmp_path: Path) -> None:
    """Given 全ボタン・Hat・スティック値、When 変換と JSONL 保存/読込を行うと、Then 無劣化で往復する。"""
    btn_mask = (1 << 2) | (1 << 5)  # A + R
    names = input_track.mask_to_button_names(btn_mask)
    assert names == ["A", "R"]
    assert input_track.button_names_to_mask(names) == btn_mask
    assert input_track.hat_name_to_code(input_track.hat_code_to_name(0)) == 0
    assert input_track.hat_name_to_code("CENTER") == il_models.HAT_CENTER

    track = input_track.InputTrack(
        duration_ms=500,
        gyro_path="Commands/PythonCommands/g.pgyro",
        frames=(
            input_track.InputFrame(
                t_ms=0,
                buttons=("A",),
                hat="TOP",
                lx=200,
                ly=40,
                rx=128,
                ry=128,
            ),
            input_track.InputFrame(
                t_ms=200,
                buttons=("A", "B"),
                hat="CENTER",
                lx=255,
                ly=128,
                rx=64,
                ry=192,
            ),
            input_track.make_neutral_frame(500),
        ),
    )
    out = tmp_path / "rec.pinput"
    input_track.save_input_track(out, track)
    loaded = input_track.load_input_track(out)
    assert loaded == track

    # 不正 JSON は ValueError で拒否
    bad = tmp_path / "bad.pinput"
    bad.write_text("{broken\n", encoding="utf-8")
    with pytest.raises(ValueError):
        input_track.load_input_track(bad)


def test_input_track_auto_trim_manual_trim_and_split() -> None:
    """Given 先頭/末尾の無操作区間を含むトラック、When 自動トリム・途中切り出し・分割を行うと、Then 押下状態継承と中立終端が保たれる。"""
    samples = [
        (0.00, 0, 8, 128, 128, 128, 128),  # 先頭アイドル
        (0.30, 0, 8, 128, 128, 128, 128),  # まだアイドル
        (0.50, 1 << 2, 8, 128, 128, 128, 128),  # A 押下
        (0.70, (1 << 2) | (1 << 1), 8, 220, 128, 128, 128),  # A+B+L右
        (1.00, 1 << 2, 8, 220, 128, 128, 128),  # B 離す（A+L右維持）
        (1.20, 0, 8, 128, 128, 128, 128),  # 全解放
        (1.80, 0, 8, 128, 128, 128, 128),  # 末尾アイドル
    ]
    trimmed = input_track.build_track_from_samples(
        samples, start_at=0.0, stop_at=1.80, auto_trim=True
    )
    assert trimmed.frames[0].t_ms == 0
    assert trimmed.frames[0].buttons == ("A",)
    assert input_track.frame_is_neutral(trimmed.frames[-1])
    assert trimmed.duration_ms == 700

    # 途中トリム: 250ms 時点は A+B+L右 が継続中 -> 先頭フレームに状態を引き継ぐ
    sub = input_track.trim_input_track(trimmed, start_ms=250, end_ms=550)
    assert sub.frames[0].t_ms == 0
    assert set(sub.frames[0].buttons) == {"A", "B"}
    assert sub.frames[0].lx == 220
    assert input_track.frame_is_neutral(sub.frames[-1])
    assert sub.duration_ms == 300

    # 分割: 300ms で前半/後半に分割、両方中立終端
    p1, p2 = input_track.split_input_track(trimmed, 300)
    assert p1.duration_ms == 300
    assert input_track.frame_is_neutral(p1.frames[-1])
    assert p2.frames[0].t_ms == 0
    assert set(p2.frames[0].buttons) == {"A", "B"}
    assert input_track.frame_is_neutral(p2.frames[-1])


# ---------------------------------------------------------------------------
# 2. CommandOperate.input_play 再生テスト
# ---------------------------------------------------------------------------


def test_command_operate_input_play_replays_exact_rows_and_neutrals_on_abort(
    tmp_path: Path,
) -> None:
    """Given 重なり同時押し＋スティック変化の .pinput、When input_play() で再生すると、Then 順序/ビットマスクが一致し終了・中断時に必ず中立を送る。"""
    from pokecon.domain.CommandOperate import OperateMixin

    track = input_track.InputTrack(
        duration_ms=40,
        frames=(
            input_track.InputFrame(0, ("A",), "CENTER", 128, 128, 128, 128),
            input_track.InputFrame(10, ("A", "B"), "CENTER", 220, 60, 128, 128),
            input_track.InputFrame(20, ("A",), "CENTER", 220, 60, 128, 128),
            input_track.make_neutral_frame(40),
        ),
    )
    pfile = tmp_path / "demo.pinput"
    input_track.save_input_track(pfile, track)

    sent_rows: list[str] = []

    class _FakeSer:
        def writeRow(self, row: str, is_show: bool = False) -> None:
            sent_rows.append(row)

    class _FakeKeys:
        ser = _FakeSer()

    class _DummyCmd(OperateMixin):
        def __init__(self, alive_after: int = 999) -> None:
            self.keys = _FakeKeys()
            self._checks = 0
            self._alive_after = alive_after

        def checkIfAlive(self) -> None:
            self._checks += 1
            if self._checks > self._alive_after:
                raise InterruptedError("stopped")

        def isPaused(self) -> bool:
            return False

    cmd = _DummyCmd()
    assert cmd.input_play(str(pfile)) is True
    expected = [row for _t, row in input_track.track_to_wire_rows(track)]
    assert sent_rows[: len(expected)] == expected
    assert sent_rows[-1] == encoding.format_legacy_row(
        0, il_models.HAT_CENTER, 128, 128, 128, 128, True, True
    )

    # 途中停止でも必ず中立を送る
    sent_rows.clear()
    aborted_cmd = _DummyCmd(alive_after=1)
    with pytest.raises(InterruptedError):
        aborted_cmd.input_play(str(pfile))
    assert sent_rows[-1] == encoding.format_legacy_row(
        0, il_models.HAT_CENTER, 128, 128, 128, 128, True, True
    )


# ---------------------------------------------------------------------------
# 3. 既存 Blockly 記録バグ修正の検証
# ---------------------------------------------------------------------------


def test_record_events_to_v2_blocks_fixes_stick_overlap_hat_order_short_gap_and_tail() -> (
    None
):
    """Given スティック＋ボタン重なり・同時刻 Hat 切替・20ms ギャップ・非中立終了、When 変換すると、Then 4 件の既存不具合が解消されている。"""
    import datetime

    now = datetime.datetime.now()
    # 1. スティック 0.0-1.0s 中に 0.20-0.40s で A 押下（通常モード＋stick_samples あり）
    events = [
        il_models.InputEvent(
            "PRESS", "stick", "Stick.LEFT", 0.0, now, deg=0.0, mag=1.0
        ),
        il_models.InputEvent("PRESS", "button", "Button.A", 0.20, now),
        il_models.InputEvent("RELEASE", "button", "Button.A", 0.40, now, duration=0.20),
        il_models.InputEvent("RELEASE", "stick", "Stick.LEFT", 1.0, now, duration=1.0),
    ]
    stick_samples = [
        (0.0, 255, 128, 128, 128),
        (0.5, 255, 128, 128, 128),
        (1.0, 128, 128, 128, 128),
    ]
    blocks = blk_record.events_to_v2_blocks(
        events,
        precision_gyro=False,
        stick_samples=stick_samples,
        start_at=0.0,
        stop_at=1.0,
    )
    types = [b["type"] for b in blocks]
    assert "pokecon_stick" not in types, (
        "ブロッキング stick ではなく motion で織り込むべき"
    )
    assert "pokecon_hold" in types and "pokecon_hold_end" in types
    assert "pokecon_motion" in types
    # A の hold が最後の motion より前に現れること
    assert types.index("pokecon_hold") < len(types) - 1

    # 2. 同時刻の Hat 切替（A 押下中に TOP -> RIGHT）で end(TOP) が hold(RIGHT) より先
    hat_events = [
        il_models.InputEvent("PRESS", "button", "Button.A", 0.0, now),
        il_models.InputEvent("PRESS", "hat", "Hat.TOP", 0.0, now),
        il_models.InputEvent("RELEASE", "hat", "Hat.TOP", 0.20, now, duration=0.20),
        il_models.InputEvent("PRESS", "hat", "Hat.RIGHT", 0.20, now),
        il_models.InputEvent("RELEASE", "hat", "Hat.RIGHT", 0.40, now, duration=0.20),
        il_models.InputEvent("RELEASE", "button", "Button.A", 0.40, now, duration=0.40),
    ]
    hat_blocks = blk_record.events_to_v2_blocks(
        hat_events, precision_gyro=False, start_at=0.0, stop_at=0.40
    )
    idx_end_top = next(
        i
        for i, b in enumerate(hat_blocks)
        if b["type"] == "pokecon_hold_end" and b["fields"]["TARGET"] == "Hat.TOP"
    )
    idx_hold_right = next(
        i
        for i, b in enumerate(hat_blocks)
        if b["type"] == "pokecon_hold" and b["fields"]["TARGET"] == "Hat.RIGHT"
    )
    assert idx_end_top < idx_hold_right

    # 3. 20ms の短いギャップを 50ms 閾値で捨てない & 4. 非中立終了でも RELEASE 終端を補う
    short_samples = [
        (0.00, 128, 128, 128, 128),
        (0.02, 128, 128, 128, 128),
        (0.05, 255, 128, 128, 128),
        (0.20, 255, 128, 128, 128),
    ]
    short_events = [
        il_models.InputEvent("PRESS", "button", "Button.A", 0.00, now),
        il_models.InputEvent("RELEASE", "button", "Button.A", 0.02, now, duration=0.02),
    ]
    short_blocks = blk_record.events_to_v2_blocks(
        short_events,
        precision_gyro=True,
        stick_samples=short_samples,
        start_at=0.0,
        stop_at=0.20,
    )
    # 先頭 hold の WAIT が 0.02s として残ること
    first_hold = next(b for b in short_blocks if b["type"] == "pokecon_hold")
    assert first_hold["fields"]["WAIT"] >= 0.02
    # 最終 motion は中立解放（END=RELEASE）されていること
    motions = [
        b for b in short_blocks if b["type"] in ("pokecon_motion", "pokecon_motion2")
    ]
    assert motions and motions[-1]["fields"]["END"] == "RELEASE"


# ---------------------------------------------------------------------------
# 4. Blockly カタログ・検証・コード生成・RecordManager・HTTP API
# ---------------------------------------------------------------------------


def test_pokecon_input_play_block_catalog_validator_codegen() -> None:
    """Given pokecon_input_play ブロック、When 検証とコード生成すると、Then self.input_play() を出力する。"""
    catalog = build_core_catalog()
    assert "pokecon_input_play" in catalog

    doc = BlocklyDocument(
        meta=BlocklyMeta(stem="ReplayCmd", name="リプレイ", scope=ScopeSpec()),
        inputs=(),
        workspace={
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "p0",
                        "fields": {"NAME": "リプレイ"},
                        "inputs": {
                            "DO": {
                                "block": {
                                    "type": "pokecon_input_play",
                                    "id": "ip1",
                                    "fields": {
                                        "PATH": "Commands/PythonCommands/demo.pinput",
                                        "SPEED": 1.5,
                                    },
                                }
                            }
                        },
                    }
                ],
            }
        },
    )
    assert not [d for d in validate_document(doc) if d.level == "error"]
    gen = generate_python(doc)
    assert (
        "self.input_play('Commands/PythonCommands/demo.pinput', speed=1.5)" in gen.code
    )
    assert not [d for d in validate_generated_code(gen.code) if d.level == "error"]


def test_record_manager_replay_mode_and_http_input_track_apis(
    tmp_path: Path,
) -> None:
    """Given BlocklyServer とフェイク送信線、When 忠実リプレイ記録・info/trim/split/expand を呼ぶと、Then 全操作が往復しパストラバーサルは拒否される。"""
    app_dir = tmp_path / "app"
    (app_dir / "Commands" / "PythonCommands").mkdir(parents=True)
    tr = _FakeTransport()
    srv = BlocklyServer(app_dir, preferred_port=0, get_transport=lambda: tr)
    url = srv.start()
    try:
        st, _ = _http_json(
            url,
            "/api/record/start",
            method="POST",
            token=srv.token,
            body={"mode": "replay", "autoTrim": True},
        )
        assert st == 200
        import time

        tr.emit_row(
            encoding.format_legacy_row(1 << 2, 8, 220, 128, 128, 128, True, True)
        )
        time.sleep(0.06)
        tr.emit_row(encoding.format_legacy_row(0, 8, 128, 128, 128, 128, True, True))

        st_stop, stop_res = _http_json(
            url,
            "/api/record/stop",
            method="POST",
            token=srv.token,
            body={"scope": "standalone"},
        )
        assert st_stop == 200
        assert stop_res["recordMode"] == "replay"
        rel_path = stop_res["inputTrackPath"]
        assert rel_path.endswith(".pinput")
        assert (app_dir / rel_path).is_file()
        assert stop_res["blocks"][0]["type"] == "pokecon_input_play"

        # info
        st_info, info = _http_json(
            url,
            "/api/input-track/info",
            method="POST",
            token=srv.token,
            body={"path": rel_path},
        )
        assert st_info == 200
        assert info["frameCount"] >= 2
        assert isinstance(info["events"], list) and info["events"]
        assert "autoTrimStartMs" in info and "autoTrimEndMs" in info
        assert isinstance(info["previewFrames"], list) and info["previewFrames"]

        # trim
        st_trim, trim_res = _http_json(
            url,
            "/api/input-track/trim",
            method="POST",
            token=srv.token,
            body={"path": rel_path, "startMs": 0, "endMs": max(1, info["durationMs"])},
        )
        assert st_trim == 200
        assert trim_res["path"] == rel_path

        # split
        split_at = max(1, info["durationMs"] // 2) if info["durationMs"] >= 2 else 1
        st_split, split_res = _http_json(
            url,
            "/api/input-track/split",
            method="POST",
            token=srv.token,
            body={"path": rel_path, "splitMs": split_at},
        )
        assert st_split == 200
        assert (app_dir / split_res["part1Path"]).is_file()
        assert (app_dir / split_res["part2Path"]).is_file()

        # expand
        st_exp, exp_res = _http_json(
            url,
            "/api/input-track/expand",
            method="POST",
            token=srv.token,
            body={"path": rel_path},
        )
        assert st_exp == 200
        assert isinstance(exp_res["blocks"], list)
        assert exp_res["blockCount"] >= 1

        # traversal rejected
        st_bad, _ = _http_json(
            url,
            "/api/input-track/info",
            method="POST",
            token=srv.token,
            body={"path": "../../etc/passwd"},
        )
        assert st_bad in (400, 403)
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# イベント要約・自動トリム範囲・プレビュー軽量フレーム抽出
# ---------------------------------------------------------------------------


def test_summarize_input_track_handles_idle_stick_chord_mash_and_empty() -> None:
    """Given 待機・微小揺れスティック・8方向移動・同時押し・連打を含むトラック、When 要約すると、Then 人間向けの節目イベントへ圧縮される。"""
    # 空トラック
    empty = input_track.InputTrack(duration_ms=0, frames=())
    assert input_track.summarize_input_track(empty) == []
    assert input_track.compute_auto_trim_range(empty) == (0, 0)
    assert input_track.build_preview_frames(empty) == []

    frames = (
        # 先頭の微小揺れ（デッドゾーン ±19 以内 -> 実効中立）
        input_track.InputFrame(t_ms=0, lx=135, ly=120),
        # 400ms で ZL 押下 -> 20ms 後に A 追加（同時押し統合）
        input_track.InputFrame(t_ms=400, buttons=("ZL",)),
        input_track.InputFrame(t_ms=420, buttons=("ZL", "A")),
        input_track.InputFrame(t_ms=520),
        # 520..920ms（400ms）の待機スロット
        input_track.InputFrame(t_ms=920, lx=200, ly=60),  # 右上 ↗
        input_track.InputFrame(
            t_ms=1100, lx=240, ly=30
        ),  # さらに右上 ↗（同一区間へ畳み込み）
        input_track.InputFrame(t_ms=1300),
        # 短い待機（300ms）
        # A 連打 ×3（間隔 100ms < 250ms）
        input_track.InputFrame(t_ms=1600, buttons=("A",)),
        input_track.InputFrame(t_ms=1680),
        input_track.InputFrame(t_ms=1780, buttons=("A",)),
        input_track.InputFrame(t_ms=1860),
        input_track.InputFrame(t_ms=1960, buttons=("A",)),
        input_track.InputFrame(t_ms=2040),
        input_track.make_neutral_frame(2600),
    )
    track = input_track.InputTrack(duration_ms=2600, frames=frames)
    events = input_track.summarize_input_track(track)
    labels = [e.label for e in events]

    assert events[0].kind == "idle" and events[0].safe_cut is True
    assert events[0].start_ms == 0 and events[0].end_ms == 400

    assert any(e.kind == "combo" and "ZL" in e.label and "A" in e.label for e in events)
    assert any(
        e.kind == "idle" and e.start_ms == 520 and e.end_ms == 920 for e in events
    )
    assert any(e.kind == "stick" and "L↗" in e.label for e in events), labels
    assert any(
        e.kind == "button" and e.label == "A 連打 ×3" and e.count == 3 for e in events
    ), labels
    assert events[-1].kind == "idle" and events[-1].safe_cut is True

    # 自動トリム範囲は先頭と末尾の実効中立を除く
    assert input_track.compute_auto_trim_range(track) == (400, 2040)


def test_build_preview_frames_caps_length_while_preserving_button_changes() -> None:
    """Given 大量のスティックフレームと数回のボタン変化、When max_frames=20 で間引くと、Then 先頭/末尾とボタン変化フレームが必ず保持される。"""
    frames_list: list[input_track.InputFrame] = []
    for i in range(100):
        btns = ("A",) if i in (25, 26, 75) else ()
        hat = "TOP" if i == 50 else "CENTER"
        frames_list.append(
            input_track.InputFrame(
                t_ms=i * 10,
                buttons=btns,
                hat=hat,
                lx=min(255, 128 + i),
                ly=128,
            )
        )
    track = input_track.InputTrack(duration_ms=1000, frames=tuple(frames_list))
    preview = input_track.build_preview_frames(track, max_frames=20)
    assert len(preview) <= 20
    times = {f["t"] for f in preview}
    assert 0 in times and 990 in times
    # ボタン押下/解放および Hat 変化フレームが残っていること
    assert {250, 270, 500, 510, 750, 760}.issubset(times)
