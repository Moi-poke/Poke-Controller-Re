"""Contracts for PokeControllerApp panel composition and AppActions."""

from __future__ import annotations

from typing import Any

import pytest
from pokecon.app.Window import PokeControllerApp
from pokecon.ui import app_context
from pokecon.ui.Menubar import PokeController_Menubar
from pokecon.ui.app_context import AppActions, CommandStateSnapshot


def test_app_does_not_inherit_panel_mixins() -> None:
    mro_names = [cls.__name__ for cls in PokeControllerApp.__mro__]
    assert not any(name.endswith("PanelMixin") for name in mro_names), mro_names
    assert not hasattr(PokeControllerApp, "__getattr__")
    assert not hasattr(app_context, "PanelHostProxy")


def test_menubar_has_no_string_dispatch_helper() -> None:
    assert not hasattr(PokeController_Menubar, "_app_call")


def test_panels_are_independent_without_magic_delegation() -> None:
    app: Any = PokeControllerApp.__new__(PokeControllerApp)
    app._init_panels()

    independent = (
        "camera_panel",
        "audio_panel",
        "serial_panel",
        "controller_panel",
        "bcon_panel",
        "command_panel",
        "history_panel",
        "log_panel",
        "layout_panel",
    )
    for attr in independent:
        panel = getattr(app, attr)
        assert not hasattr(panel, "_app")

    assert callable(app.bcon_panel.select_bcon_tab)
    assert callable(app.audio_panel.reloadAudio)
    assert callable(app.layout_panel.resetPaneSashes)

    with pytest.raises(AttributeError):
        _ = app.definitely_nonexistent_attribute_xyz
    with pytest.raises(AttributeError):
        _ = app.bcon_panel.definitely_nonexistent_attribute_xyz


def test_build_app_actions_binds_composed_panels() -> None:
    app: Any = PokeControllerApp.__new__(PokeControllerApp)
    app._init_panels()
    actions = app._build_app_actions()
    assert isinstance(actions, AppActions)
    assert actions.save_capture == app.camera_panel.saveCapture
    assert actions.start_command == app.command_panel.StartCommandWithF6
    assert actions.apply_layout == app.layout_panel.applyLayout
    assert actions.reload_serial_port == app.serial_panel.reloadSerialPort
    assert actions.reload_audio == app.audio_panel.reloadAudio
    assert actions.select_bcon_tab == app.bcon_panel.select_bcon_tab
    assert actions.exit_app == app.exit


def test_command_state_snapshot_defaults() -> None:
    snap = CommandStateSnapshot()
    assert snap.is_busy is False
    assert snap.is_paused is False
    assert snap.command_name == ""
    assert snap.stop_waited == 0


def test_camera_panel_on_apply_layout_calls_layout_panel_apply_layout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: Window._init_panels() で組み立てたカメラパネルとレイアウトパネル
    app: Any = PokeControllerApp.__new__(PokeControllerApp)
    app._init_panels()
    called: list[str] = []
    monkeypatch.setattr(
        app.layout_panel, "apply_layout", lambda: called.append("apply_layout")
    )

    # When: カメラパネルの _apply_layout()（プレビューサイズ変更時など）を呼ぶ
    app.camera_panel._apply_layout()

    # Then: 引数不足の TypeError にならず layout_panel.apply_layout() が呼ばれる
    assert called == ["apply_layout"]


def test_apply_display_settings_syncs_preview_card_size_var(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: 表示設定変更後に preview_card.size_var が同期されるべきアプリ構成
    app: Any = PokeControllerApp.__new__(PokeControllerApp)
    app._init_panels()

    class _Var:
        def __init__(self, value: str) -> None:
            self._v = value

        def get(self) -> str:
            return self._v

        def set(self, value: str) -> None:
            self._v = value

    app.camera_panel.show_mode = _Var("fit")
    app.camera_panel.show_size = _Var("640x360")
    preview_var = _Var("自動 (16:9)")
    app.preview_card = type("_Card", (), {"size_var": preview_var})()

    def _fake_apply(
        mode: str,
        size: str,
        color: str | None = None,
        fps: str | None = None,
        renderer: str | None = None,
    ) -> None:
        _ = (color, fps, renderer)
        app.camera_panel.show_mode.set(mode)
        app.camera_panel.show_size.set(size)

    monkeypatch.setattr(app.camera_panel, "applyDisplaySettings", _fake_apply)

    # When: 固定サイズ 960x540 を適用し、続いて fit に戻す
    app._apply_display_settings("fixed", "960x540")
    fixed_label = preview_var.get()
    app._apply_display_settings("fit", "960x540")
    fit_label = preview_var.get()

    # Then: プレビュー上バーの表記も追従する
    assert fixed_label == "960×540"
    assert fit_label == "自動 (16:9)"
