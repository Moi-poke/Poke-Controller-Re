"""DirectShow デバイス列挙の失敗時の契約（COM は呼ばない）。

一覧は起動時に呼ばれる。列挙に失敗しても GUI を止めず、空リストで
「カメラ無し」として続行する。Windows 以外では COM を触らない。
"""

from __future__ import annotations

import threading

import pytest
from pokecon.domain import dshow_devices


def test_non_windows_never_touches_com(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dshow_devices, "_IS_WINDOWS", False)

    assert dshow_devices.list_video_input_devices() == []


def test_enumeration_failure_returns_empty_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom() -> list[dshow_devices.VideoInputDevice]:
        raise OSError("CoCreateInstance failed: 0x80070005")

    monkeypatch.setattr(dshow_devices, "_IS_WINDOWS", True)
    monkeypatch.setattr(dshow_devices, "_enumerate_windows", boom)

    assert dshow_devices.list_video_input_devices() == []


def test_ensure_com_uses_apartment_threaded(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given: CoInitializeEx の呼び出し引数を記録する偽の ole32
    calls: list[tuple[object, int]] = []

    class _FakeOle32:
        def CoInitializeEx(self, reserved: object, coinit: int) -> int:
            calls.append((reserved, coinit))
            return 0

    prev_ready = getattr(dshow_devices._COM_READY, "ok", False)
    dshow_devices._COM_READY.ok = False
    monkeypatch.setattr(dshow_devices, "_ole32", _FakeOle32())
    try:
        # When: COM 初期化を実行する
        dshow_devices._ensure_com()
    finally:
        dshow_devices._COM_READY.ok = prev_ready

    # Then: MTA (0x0) ではなく STA (0x2) が渡され、メインスレッドは解放不要
    assert calls == [(None, 0x2)]


def test_non_main_thread_uninitializes_com_after_enumeration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: 非メインスレッドで CoInitializeEx が S_OK を返し、CoCreateInstance が失敗する偽の ole32
    events: list[str] = []

    class _FakeOle32:
        def CoInitializeEx(self, _reserved: object, coinit: int) -> int:
            events.append(f"init:{coinit}")
            return 0

        def CoCreateInstance(self, *_args: object) -> int:
            events.append("create")
            return -2147024891  # E_ACCESSDENIED

        def CoUninitialize(self) -> None:
            events.append("uninit")

    monkeypatch.setattr(dshow_devices, "_IS_WINDOWS", True)
    monkeypatch.setattr(dshow_devices, "_ole32", _FakeOle32())

    result: list[list[dshow_devices.VideoInputDevice]] = []

    def _worker() -> None:
        result.append(dshow_devices.list_video_input_devices())

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=5)

    # Then: 失敗しても空リストで戻り、finally で必ず CoUninitialize が呼ばれる
    assert result == [[]]
    assert events == ["init:2", "create", "uninit"]


def test_non_main_thread_skips_uninit_on_rpc_e_changed_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: 非メインスレッドで既に別モデル初期化済み（RPC_E_CHANGED_MODE）
    events: list[str] = []

    class _FakeOle32:
        def CoInitializeEx(self, _reserved: object, _coinit: int) -> int:
            events.append("init")
            return -2147417850  # 0x80010106 RPC_E_CHANGED_MODE

        def CoUninitialize(self) -> None:
            events.append("uninit")

    monkeypatch.setattr(dshow_devices, "_ole32", _FakeOle32())

    need_uninit: list[bool] = []

    def _worker() -> None:
        need_uninit.append(dshow_devices._ensure_com())

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=5)

    # Then: 参照カウントが増えていないため False を返し、CoUninitialize は呼ばない
    assert need_uninit == [False]
    assert events == ["init"]
