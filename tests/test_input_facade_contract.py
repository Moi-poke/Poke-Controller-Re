"""InputFacade / OwnerSession・Arbiter・出力トレース・SendFormat シャドウ一致の契約テスト."""

from __future__ import annotations

from typing import Any

import pytest
from pokecon.domain import Keys
from pokecon.domain.input_log import models as il_models
from pokecon.domain.serial import Sender, format_legacy_row
from pokecon.ui.preview.preview_stick_controller import PreviewStickControllerMixin


class _RecordingTransport:
    def __init__(self, *, live_capable: bool = False) -> None:
        self.rows: list[str] = []
        self.live_snaps: list[dict[str, Any]] = []
        self.flushed = 0
        self.opened = True
        self._live = live_capable
        self.capability = "switch-bcon" if live_capable else "legacy_text"

    def is_opened(self) -> bool:
        return self.opened

    def send_row(self, row: str, measure_perf: bool = True) -> None:
        self.rows.append(row)

    def flush_pending(self) -> None:
        self.flushed += 1

    def put_live(self, snap: dict[str, Any]) -> None:
        self.live_snaps.append(dict(snap))

    def add_listener(self, cb: Any) -> bool:
        return True

    def remove_listener(self, cb: Any) -> None:
        return None

    def set_hooks(self, on_begin: Any, on_end: Any) -> None:
        return None


def _make_sender(*, live_capable: bool = False) -> tuple[Sender, _RecordingTransport]:
    tr = _RecordingTransport(live_capable=live_capable)
    sender = Sender(is_show_serial=False, transport=tr)
    sender.input_logger.set_enabled(False)
    return sender, tr


# ---------------------------------------------------------------------------
# 1. InputFacade / OwnerSession 契約
# ---------------------------------------------------------------------------


def test_input_facade_owner_session_composes_and_drops_only_own_inputs() -> None:
    """Given mouse が Y を押下中、When replay セッションが A+スティックを送って終了すると、Then Y は保持され replay の入力だけが解放される。"""
    from pokecon.domain.serial import InputFacade

    sender, _tr = _make_sender(live_capable=False)
    facade = InputFacade(sender)

    # mouse が Button.Y (bit 0) を保持
    assert sender.pressButtons([1 << 0], source="mouse") is True
    assert sender.getPosture()["btn"] == (1 << 0)

    with facade.owner("replay") as session:
        assert (
            session.apply_frame(
                btn=(1 << 2),
                hat=il_models.HAT_CENTER,
                lx=220,
                ly=128,
                rx=128,
                ry=128,
            )
            is True
        )
        post = sender.getPosture()
        assert post["btn"] == ((1 << 0) | (1 << 2))
        assert post["lx"] == 220

    # replay の終了後も mouse の Button.Y は保持されたまま、A とスティックだけ解放
    post_after = sender.getPosture()
    assert post_after["btn"] == (1 << 0)
    assert post_after["lx"] == 128


def test_input_facade_owner_session_drops_on_exception_and_control_channel_flushes() -> (
    None
):
    """Given セッション途中で例外が発生、When 抜けると、Then 所有入力が解放され、非姿勢制御コマンドは flush 後に直送信される。"""
    from pokecon.domain.serial import InputFacade

    sender, tr = _make_sender(live_capable=False)
    facade = InputFacade(sender)

    with pytest.raises(RuntimeError, match="boom"):
        with facade.owner("script") as session:
            session.apply_frame(
                btn=(1 << 2),
                hat=0,  # Hat.TOP
                lx=255,
                ly=0,
                rx=128,
                ry=128,
            )
            raise RuntimeError("boom")

    post = sender.getPosture()
    assert post["btn"] == 0
    assert post["hat"] == il_models.HAT_CENTER
    assert post["lx"] == 128 and post["ly"] == 128

    before_flush = tr.flushed
    facade.send_control("end")
    assert tr.flushed > before_flush
    assert tr.rows[-1] == "end"


# ---------------------------------------------------------------------------
# 2. Arbiter 棄却・復帰のエッジケース契約
# ---------------------------------------------------------------------------


def test_arbiter_human_cooldown_rejects_script_hold_without_post_cooldown_leak() -> (
    None
):
    """Given human モードの cooldown 中、When script が押下して棄却され cooldown 後に解放すると、Then 復帰後に誤発火しない。"""
    sender, _tr = _make_sender(live_capable=False)
    sender.setArbitration(mode="human", cooldown=10.0)

    # 人間の操作で cooldown 開始
    assert sender.pressButtons([1 << 0], source="keyboard") is True
    assert sender.releaseButtons([1 << 0], source="keyboard") is True

    # cooldown 中の script 押下は棄却される
    assert sender.pressButtons([1 << 2], source="script") is False
    assert sender.getPosture()["btn"] == 0

    # cooldown 解除後も、先ほど棄却された A は押されないまま
    sender.setArbitration(mode="off", cooldown=0.0)
    assert sender.releaseButtons([1 << 2], source="script") is True
    assert sender.getPosture()["btn"] == 0

    # holdHat 中に割り込まれても releaseAll で確実に中立へ戻る
    assert sender.holdHat(0, source="script") is True
    assert sender.getPosture()["hat"] == 0
    sender.sendNeutralAll(source="keyboard")
    assert sender.getPosture()["hat"] == il_models.HAT_CENTER


# ---------------------------------------------------------------------------
# 3. トランスポート別出力トレース契約
# ---------------------------------------------------------------------------


def test_input_facade_legacy_and_live_output_trace_invariants() -> None:
    """Given 同一フレーム連打と終了、When legacy と live 経路へ流すと、Then 終了時中立・live で同期 writeRow なしを満たす。"""
    from pokecon.domain.serial import InputFacade

    # legacy 経路
    leg_sender, leg_tr = _make_sender(live_capable=False)
    leg_facade = InputFacade(leg_sender)
    with leg_facade.owner("replay") as s:
        s.apply_frame(btn=1 << 2, hat=8, lx=200, ly=128, rx=128, ry=128)
        s.apply_frame(btn=1 << 2, hat=8, lx=200, ly=128, rx=128, ry=128)
    # legacy 経路では変化した側（L スティックのみ）の差分中立行が送出される
    expected_neutral = format_legacy_row(0, 8, 128, 128, 128, 128, True, False)
    assert leg_tr.rows[-1] == expected_neutral

    # 同一フレーム 2 回目で余計な重複送信が増えていないこと
    non_neutral = [r for r in leg_tr.rows if r != expected_neutral]
    assert len(non_neutral) == 1

    # switch-bcon 相当の live 経路（同期 writeRow ゼロ確認）
    live_sender, live_tr = _make_sender(live_capable=True)
    live_sender._liveCapable = lambda transport=None: True
    live_sender.putLive = lambda snap=None: live_tr.live_snaps.append(
        dict(snap if snap is not None else live_sender.snapshot())
    )
    live_facade = InputFacade(live_sender)
    with live_facade.owner("replay") as s:
        s.apply_frame(btn=1 << 2, hat=8, lx=200, ly=128, rx=128, ry=128)
    assert live_tr.rows == [], "live 経路で同期 send_row が呼ばれてはいけない"
    assert live_tr.live_snaps
    last_snap = live_tr.live_snaps[-1]
    assert last_snap["btn"] == 0 and last_snap["lx"] == 128


# ---------------------------------------------------------------------------
# 4. Keys.KeyPress × Sender.verifyAgainstSendFormat() シャドウ一致テスト
# ---------------------------------------------------------------------------


def test_keypress_shadow_matches_sender_posture_across_operations() -> None:
    """Given KeyPress と実 Sender、When 押下・hold/holdEnd・Hat・スティック操作を行うと、Then 常に SendFormat と Sender 姿勢が一致する。"""
    sender, _tr = _make_sender(live_capable=False)
    keys = Keys.KeyPress(sender)

    keys.input([Keys.Button.A])
    assert sender.verifyAgainstSendFormat(keys.format) is True

    keys.hold([Keys.Hat.TOP])
    assert sender.verifyAgainstSendFormat(keys.format) is True

    keys.inputEnd([Keys.Button.A])
    assert sender.verifyAgainstSendFormat(keys.format) is True
    assert sender.getPosture()["hat"] == int(Keys.Hat.TOP)

    keys.input([Keys.Direction.RIGHT])
    assert sender.verifyAgainstSendFormat(keys.format) is True

    keys.inputEnd([Keys.Direction.RIGHT])
    assert sender.verifyAgainstSendFormat(keys.format) is True

    keys.holdEnd([Keys.Hat.TOP])
    assert sender.verifyAgainstSendFormat(keys.format) is True
    assert sender.getPosture()["hat"] == il_models.HAT_CENTER


# ---------------------------------------------------------------------------
# 5. preview_stick_controller の直書き撤去とフォーカス喪失時解放
# ---------------------------------------------------------------------------


def test_preview_stick_controller_never_writes_raw_row_and_releases_on_focus_out() -> (
    None
):
    """Given マウススティック操作クラス、When 旧 Sender 相当や FocusOut が起きると、Then 生固定行を送らず両側を中立解放する。"""
    raw_rows: list[str] = []
    calls: list[tuple[str, Any]] = []

    class _LegacyOnlySer:
        def isOpened(self) -> bool:
            return True

        def writeRow(self, row: str, is_show: bool = False) -> None:
            raw_rows.append(row)

    class _ModernSer:
        def isOpened(self) -> bool:
            return True

        def setStick(
            self, side: str, x: int, y: int, source: str | None = None
        ) -> bool:
            calls.append(("setStick", (side, x, y, source)))
            return True

        def sendPosture(self, source: str | None = None) -> bool:
            calls.append(("sendPosture", source))
            return True

        def flushPending(self) -> None:
            calls.append(("flushPending", None))

    class _DummyArea(PreviewStickControllerMixin):
        def __init__(self, ser: Any) -> None:
            self.ser = ser
            self._stick_left = None
            self._stick_right = None
            self._langle: float | None = 90.0
            self._lmag: float | None = 1.0
            self._rangle: float | None = 0.0
            self._rmag: float | None = 0.5
            self._lrec = None
            self._rrec = None
            self.bindings: dict[str, Any] = {}

        def bind(self, seq: str, cb: Any) -> None:
            self.bindings[seq] = cb

        def unbind(self, seq: str) -> None:
            self.bindings.pop(seq, None)

        def config(self, *args: Any, **kwargs: Any) -> None:
            return None

        def _releaseStick(self, side: str) -> None:
            calls.append(("releaseStick", side))
            if side == "L":
                self._langle = None
                self._lmag = None
            else:
                self._rangle = None
                self._rmag = None

    # 旧 Sender 相手でもボタン固定の危険な生行 "3 8 ..." は送らないこと
    legacy_area = _DummyArea(_LegacyOnlySer())
    legacy_area._sendStick("L", 90.0, 1.0)
    legacy_area._sendNeutralStick("L")
    assert raw_rows == []

    # 現行 Sender ではドラッグ中のみ FocusOut/Unmap が張られ、解放で両側中立化 + flushPending + 解除が走る
    modern_area = _DummyArea(_ModernSer())
    modern_area._bindSafetyRelease()
    assert "<FocusOut>" in modern_area.bindings
    assert "<Unmap>" in modern_area.bindings
    modern_area._releaseAllActiveSticks()
    assert ("setStick", ("L", 128, 128, "mouse")) in calls
    assert ("setStick", ("R", 128, 128, "mouse")) in calls
    assert ("flushPending", None) in calls
    assert "<FocusOut>" not in modern_area.bindings
    assert "<Unmap>" not in modern_area.bindings
