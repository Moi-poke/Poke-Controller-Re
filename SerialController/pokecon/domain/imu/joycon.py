"""Joy-Con (L/R) 3D メッシュ生成。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from pokecon.domain.imu.builder import (
    _MeshBuilder,
    _tilt_x,
)
from pokecon.domain.imu.models import (
    Color,
    ColorFn,
    MotionGroup,
    RoughFn,
    Vec2,
    Vec3,
    _button_spec,
    _mix_color,
    _scale_color,
    _smoothstep,
)
from pokecon.domain.imu.parts import (
    _add_capture_button,
    _add_round_button,
    _add_stick,
)
from pokecon.domain.imu.primitives import (
    _RimStyle,
    _add_decal,
    _add_disk,
    _add_rounded_prism,
    _add_shell,
    _add_sweep,
    _add_torus,
    _outline_path,
    _outline_rounded_rect,
    _outline_rounded_rect_corners,
)

# ====================================================================== Joy-Con


_JOY_L_BASE: Final = (0.000, 0.690, 0.820)
_JOY_R_BASE: Final = (0.940, 0.205, 0.140)
_JOY_RAIL: Final = (0.300, 0.318, 0.348)
_JOY_RAIL_DARK: Final = (0.060, 0.064, 0.072)
_JOY_BUTTON_SIDE: Final = (0.050, 0.053, 0.060)
_JOY_BUTTON_TOP: Final = (0.016, 0.017, 0.020)
_JOY_DPAD_SIDE: Final = (0.050, 0.053, 0.060)
_JOY_DPAD_TOP: Final = (0.030, 0.032, 0.037)

_JOY_HALF_X: Final = 0.260
_JOY_HALF_Y: Final = 0.790
#: 外側（レールと反対側）の角 R と、レール側の角 R。
_JOY_OUTER_RADIUS: Final = 0.225
_JOY_INNER_RADIUS: Final = 0.085

_JOY_RIM: Final = _RimStyle(
    back_radius=0.075,
    face_radius=0.020,
    bulge=0.006,
    seam=True,
    seam_fraction=0.46,
    seam_width=0.004,
    seam_depth=0.0035,
    back_steps=6,
    face_steps=4,
    side_steps=4,
)


def _joy_side_top(x: float, y: float) -> float:
    return 0.105


def _joy_side_bottom(x: float, y: float) -> float:
    return -0.105


def _joy_face_z(x: float, y: float) -> float:
    dome = 0.012 * max(0.0, 1.0 - (x / 0.30) ** 2 - (y / 0.84) ** 2)
    return 0.105 + dome


def _joy_back_z(x: float, y: float) -> float:
    q = math.hypot(x / 0.26, y / 0.80)
    belly = 0.024 * _smoothstep(1.0, 0.10, q)
    return -0.105 - belly


def _joy_face_slope(x: float, y: float) -> float:
    return (_joy_face_z(x, y + 0.08) - _joy_face_z(x, y - 0.08)) / 0.16


def _make_joy_colors(base: Color) -> tuple[ColorFn, RoughFn]:
    sheen = _mix_color(base, (1.0, 1.0, 1.0), 0.10)

    def color(position: Vec3, role: str) -> Color:
        if role == "seam":
            return _scale_color(base, 0.22)
        if role == "back":
            return _scale_color(base, 0.66)
        if role == "side":
            return _scale_color(base, 0.86)
        x, y, _z = position
        glow = 0.6 * max(0.0, 1.0 - (x / 0.24) ** 2 - ((y - 0.10) / 0.70) ** 2)
        return _mix_color(base, sheen, glow)

    def roughness(position: Vec3, role: str) -> float:
        if role == "seam":
            return 0.85
        if role == "back":
            return 0.56
        if role == "side":
            return 0.40
        return 0.30

    return color, roughness


def _joy_rail_sign(model_id: int) -> float:
    # Joy-Con L の内側レールは +X、R は -X。
    return 1.0 if model_id == 2 else -1.0


def _joy_outline(sign: float) -> list[Vec2]:
    outer = _JOY_OUTER_RADIUS
    inner = _JOY_INNER_RADIUS
    if sign > 0.0:
        radii = (inner, outer, outer, inner)
    else:
        radii = (outer, inner, inner, outer)
    return _outline_rounded_rect_corners(_JOY_HALF_X, _JOY_HALF_Y, radii, 12)


def _add_joy_rail(mesh: _MeshBuilder, sign: float) -> None:
    rail_x = 0.272 * sign
    _add_rounded_prism(
        mesh,
        _outline_rounded_rect(0.032, 0.680, 0.014, 5),
        (rail_x, 0.0),
        -0.075,
        0.075,
        0.008,
        lambda _p, role: _JOY_RAIL
        if role in ("face", "side")
        else _scale_color(_JOY_RAIL, 0.62),
        lambda _p, role: 0.30,
    )
    # レール外面の溝。
    _add_rounded_prism(
        mesh,
        _outline_rounded_rect(0.003, 0.600, 0.002, 3),
        (rail_x + 0.031 * sign, 0.0),
        -0.050,
        0.050,
        0.0008,
        lambda _p, role: _JOY_RAIL_DARK,
        lambda _p, role: 0.70,
    )
    # SL / SR の上面ラベル（+Z の小さな棚）。
    # 実機では左右で上下が入れ替わる（L は上=SL、R は上=SR）。
    top_label = "SL" if sign > 0.0 else "SR"
    bottom_label = "SR" if sign > 0.0 else "SL"
    for label, y in ((top_label, 0.520), (bottom_label, -0.520)):
        group = MotionGroup.SL if label == "SL" else MotionGroup.SR
        with mesh.motion(_button_spec(group, (rail_x, y, 0.110), press_depth=0.006)):
            _add_rounded_prism(
                mesh,
                _outline_rounded_rect(0.044, 0.050, 0.016, 5),
                (rail_x, y),
                0.070,
                0.110,
                0.004,
                lambda _p, role: _JOY_BUTTON_TOP
                if role in ("face", "seam")
                else _JOY_BUTTON_SIDE,
                lambda _p, role: 0.28 if role == "face" else 0.48,
                face_bevel=0.008,
            )
            _add_decal(mesh, (rail_x, y), 0.050, label, 0.1115)


def _add_joy_stick(mesh: _MeshBuilder, cx: float, cy: float, model_id: int) -> None:
    group = MotionGroup.STICK_L if model_id == 2 else MotionGroup.STICK_R
    stick = "left" if model_id == 2 else "right"
    click = "LCLICK" if model_id == 2 else "RCLICK"
    _add_stick(
        mesh,
        cx,
        cy,
        _joy_face_z(cx, cy),
        group=group,
        stick=stick,
        click=click,
        scale=0.82,
        tilt=math.atan(_joy_face_slope(cx, cy)),
        press_depth=0.010,
    )


def _add_joy_dpad(mesh: _MeshBuilder, cx: float, cy: float) -> None:
    for dx, dy, group in (
        (0.0, 0.115, MotionGroup.DPAD_UP),
        (0.115, 0.0, MotionGroup.DPAD_RIGHT),
        (0.0, -0.115, MotionGroup.DPAD_DOWN),
        (-0.115, 0.0, MotionGroup.DPAD_LEFT),
    ):
        x = cx + dx
        y = cy + dy
        frame = _tilt_x(math.atan(_joy_face_slope(x, y)), (x, y, _joy_face_z(x, y)))
        _add_round_button(
            mesh,
            x,
            y,
            _joy_face_z(x, y),
            0.050,
            group=group,
            top_color=_JOY_DPAD_TOP,
            side_color=_JOY_DPAD_SIDE,
            height=0.022,
            segments=32,
            press_depth=0.008,
            tilt=math.atan(_joy_face_slope(x, y)),
        )
        # 方向を示す小さな三角（ボタン天面に刻む）。
        top = 0.022 + 0.0042
        length = math.hypot(dx, dy)
        ux = dx / length
        uy = dy / length
        tip = 0.020
        half = 0.014
        p0 = frame.point((ux * tip, uy * tip, top))
        p1 = frame.point((-ux * 0.004 - uy * half, -uy * 0.004 + ux * half, top))
        p2 = frame.point((-ux * 0.004 + uy * half, -uy * 0.004 - ux * half, top))
        n = frame.normal((0.0, 0.0, 1.0))
        mark = (0.150, 0.158, 0.175)
        with mesh.motion(
            _button_spec(
                group,
                frame.point((0.0, 0.0, 0.022)),
                press_depth=0.008,
                press_axis=frame.normal((0.0, 0.0, -1.0)),
            )
        ):
            mesh.oriented_triangle(p0, p1, p2, n, n, n, mark, mark, mark, 0.4, 0.4, 0.4)


def _add_joy_abxy(mesh: _MeshBuilder, cx: float, cy: float) -> None:
    diamond = 0.120
    for label, dx, dy in (
        ("X", 0.0, diamond),
        ("A", diamond, 0.0),
        ("B", 0.0, -diamond),
        ("Y", -diamond, 0.0),
    ):
        x = cx + dx
        y = cy + dy
        _add_round_button(
            mesh,
            x,
            y,
            _joy_face_z(x, y),
            0.050,
            label=label,
            decal_size=0.056,
            top_color=_JOY_BUTTON_TOP,
            side_color=_JOY_BUTTON_SIDE,
            height=0.022,
            segments=32,
            press_depth=0.008,
            tilt=math.atan(_joy_face_slope(x, y)),
        )


def _add_joy_special_buttons(mesh: _MeshBuilder, model_id: int) -> None:
    sign = _joy_rail_sign(model_id)
    x = 0.130 * sign
    # 内側レール側の上端は -/+。
    top_label = "-" if model_id == 2 else "+"
    y = 0.630
    _add_round_button(
        mesh,
        x,
        y,
        _joy_face_z(x, y),
        0.036,
        label=top_label,
        decal_size=0.040,
        top_color=_JOY_BUTTON_TOP,
        side_color=_JOY_BUTTON_SIDE,
        height=0.018,
        segments=28,
        press_depth=0.007,
    )
    # 下端は L=キャプチャ（角丸四角）、R=HOME（丸＋縁取り）。
    y = -0.630
    if model_id == 2:
        _add_capture_button(
            mesh,
            x,
            y,
            _joy_face_z(x, y),
            half=0.032,
            height=0.018,
            top_color=_JOY_BUTTON_TOP,
            side_color=_JOY_BUTTON_SIDE,
            decal_size=0.040,
            press_depth=0.007,
        )
    else:
        _add_round_button(
            mesh,
            x,
            y,
            _joy_face_z(x, y),
            0.038,
            label="HOME",
            decal_size=0.044,
            top_color=_JOY_BUTTON_TOP,
            side_color=_JOY_BUTTON_SIDE,
            height=0.018,
            segments=28,
            press_depth=0.007,
        )
        _add_torus(
            mesh,
            (x, y),
            0.038 + 0.0135,
            0.0026,
            _joy_face_z(x, y) + 0.0035,
            (0.180, 0.190, 0.210),
            0.25,
            segments=36,
            tube_segments=6,
        )


def _add_joy_shoulders(
    mesh: _MeshBuilder, model_id: int, outline: Sequence[Vec2]
) -> None:
    """L/R と ZL/ZR。外側上端の大きな角に沿って曲がるスイープ。"""
    sign = _joy_rail_sign(model_id)
    bumper_face = (0.070, 0.074, 0.084)
    bumper_side = (0.040, 0.043, 0.049)
    trigger_face = (0.050, 0.053, 0.060)
    trigger_side = (0.028, 0.030, 0.034)

    def bumper_color(position: Vec3, role: str) -> Color:
        return bumper_face if role == "face" else bumper_side

    def trigger_color(position: Vec3, role: str) -> Color:
        return trigger_face if role == "face" else trigger_side

    def keep(x: float, y: float) -> bool:
        return y > 0.50 and sign * x < 0.200

    path, normals = _outline_path(outline, keep, 0.003, smooth=1)
    mid = path[len(path) // 2]
    bumper_group = MotionGroup.L if model_id == 2 else MotionGroup.R
    trigger_group = MotionGroup.ZL if model_id == 2 else MotionGroup.ZR
    with mesh.motion(
        _button_spec(
            bumper_group,
            (mid[0], mid[1], 0.055),
            press_depth=0.010,
            press_axis=(0.0, -1.0, 0.0),
        )
    ):
        _add_sweep(
            mesh,
            path,
            normals,
            lambda _t: 0.060,
            0.070,
            0.070,
            0.026,
            bumper_color,
            lambda _p, role: 0.32 if role == "face" else 0.44,
            taper=0.12,
        )
    trigger_path = [
        (x + n[0] * 0.010, y + n[1] * 0.010) for (x, y), n in zip(path, normals)
    ]
    with mesh.motion(
        _button_spec(
            trigger_group,
            (mid[0], mid[1], -0.060),
            press_depth=0.012,
            press_axis=(0.0, -1.0, 0.0),
        )
    ):
        _add_sweep(
            mesh,
            trigger_path,
            normals,
            lambda _t: -0.058,
            0.085,
            0.090,
            0.032,
            trigger_color,
            lambda _p, role: 0.58,
            taper=0.12,
        )


def _add_joy_back_button(mesh: _MeshBuilder, sign: float) -> None:
    # 背面のレール解除ボタン（レール寄りの上端）。
    x = 0.200 * sign
    y = 0.660
    z = _joy_back_z(x, y)
    _add_disk(
        mesh,
        (x, y),
        0.026,
        z - 0.0035,
        (0.040, 0.043, 0.050),
        0.50,
        normal_z=-1.0,
        segments=24,
    )
    _add_torus(
        mesh,
        (x, y),
        0.030,
        0.0045,
        z - 0.0015,
        _JOY_RAIL,
        0.32,
        segments=24,
        tube_segments=6,
    )


def _build_joy(model_id: int) -> _MeshBuilder:
    base = _JOY_L_BASE if model_id == 2 else _JOY_R_BASE
    color_fn, rough_fn = _make_joy_colors(base)
    sign = _joy_rail_sign(model_id)
    mesh = _MeshBuilder()
    outline = _joy_outline(sign)
    _add_shell(
        mesh,
        outline,
        (0.0, 0.0),
        _joy_side_bottom,
        _joy_side_top,
        _joy_face_z,
        _joy_back_z,
        _JOY_RIM,
        color_fn,
        rough_fn,
        bottom_scales=(0.12, 0.34, 0.56, 0.74, 0.88),
        top_scales=(0.90, 0.76, 0.58, 0.38, 0.16),
    )

    _add_joy_rail(mesh, sign)

    if model_id == 2:
        _add_joy_stick(mesh, 0.0, 0.340, model_id)
        _add_joy_dpad(mesh, 0.0, -0.300)
    else:
        _add_joy_abxy(mesh, 0.0, 0.340)
        _add_joy_stick(mesh, 0.0, -0.300, model_id)

    _add_joy_special_buttons(mesh, model_id)
    _add_joy_shoulders(mesh, model_id, outline)
    _add_joy_back_button(mesh, sign)
    return mesh

