"""互換ファサード: builder / primitives / parts / joycon へ分割済み。"""

from __future__ import annotations

from pokecon.domain.imu.builder import (
    _MeshBuilder as _MeshBuilder,
    _Transform as _Transform,
    _fit_mesh as _fit_mesh,
    _fit_specs as _fit_specs,
    _frame_z_to as _frame_z_to,
    _tilt_x as _tilt_x,
    _translate as _translate,
)
from pokecon.domain.imu.joycon import _build_joy as _build_joy
from pokecon.domain.imu.parts import (
    _PRO_ACCENT as _PRO_ACCENT,
    _PRO_DPAD_SIDE as _PRO_DPAD_SIDE,
    _PRO_DPAD_TOP as _PRO_DPAD_TOP,
    _PRO_HOLE as _PRO_HOLE,
    _add_capture_button as _add_capture_button,
    _add_round_button as _add_round_button,
    _add_stick as _add_stick,
)
from pokecon.domain.imu.primitives import (
    _RimStyle as _RimStyle,
    _add_decal as _add_decal,
    _add_disk as _add_disk,
    _add_lathe as _add_lathe,
    _add_rounded_prism as _add_rounded_prism,
    _add_shell as _add_shell,
    _add_sweep as _add_sweep,
    _add_torus as _add_torus,
    _cross_outline as _cross_outline,
    _outline_rounded_rect as _outline_rounded_rect,
)
