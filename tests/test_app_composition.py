"""Contracts for PokeControllerApp panel composition and AppActions."""

from __future__ import annotations

from typing import Any

import pytest
from pokecon.app.Window import PokeControllerApp
from pokecon.ui.Menubar import PokeController_Menubar
from pokecon.ui.app_context import AppActions, CommandStateSnapshot, PanelHostProxy


def test_app_does_not_inherit_panel_mixins() -> None:
    mro_names = [cls.__name__ for cls in PokeControllerApp.__mro__]
    assert not any(name.endswith("PanelMixin") for name in mro_names), mro_names


def test_menubar_has_no_string_dispatch_helper() -> None:
    assert not hasattr(PokeController_Menubar, "_app_call")


def test_panels_delegate_and_missing_attr_does_not_recurse() -> None:
    app: Any = PokeControllerApp.__new__(PokeControllerApp)
    app._init_panels()

    independent = (
        "audio_panel",
        "bcon_panel",
        "history_panel",
        "log_panel",
        "layout_panel",
    )
    for attr in independent:
        panel = getattr(app, attr)
        assert not isinstance(panel, PanelHostProxy)

    migrating = (
        "camera_panel",
        "serial_panel",
        "command_panel",
    )
    for attr in migrating:
        panel = getattr(app, attr)
        assert isinstance(panel, PanelHostProxy)

    # Panel method lookup routes to the owning composed panel.
    assert callable(app.select_bcon_tab)
    assert callable(app.reloadAudio)
    assert callable(app.resetPaneSashes)

    # Unknown attribute raises AttributeError cleanly (no infinite recursion).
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
