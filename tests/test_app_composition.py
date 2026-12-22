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
