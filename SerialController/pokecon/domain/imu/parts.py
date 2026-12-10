"""IMU 3D 共通パーツ（スティック・丸ボタン・キャプチャボタン）と Pro パレット定数。"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

from pokecon.domain.imu.builder import (
    _MeshBuilder,
    _Transform,
    _frame_z_to,
    _tilt_x,
)
from pokecon.domain.imu.models import (
    _BUTTON_GROUP,
    Color,
    MotionGroup,
    Vec3,
    _button_spec,
    _normalize3,
    _stick_spec,
)
from pokecon.domain.imu.primitives import (
    _add_decal,
    _add_disk,
    _add_lathe,
    _add_rounded_prism,
    _add_torus,
    _outline_rounded_rect,
)

# ====================================================================== 共通パーツ（ボタン・スティック）


_PRO_BUTTON_SIDE: Final = (0.050, 0.053, 0.060)
_PRO_BUTTON_TOP: Final = (0.020, 0.021, 0.025)
_PRO_BEZEL: Final = (0.010, 0.011, 0.013)
_PRO_HOLE: Final = (0.004, 0.004, 0.005)
_PRO_RUBBER: Final = (0.040, 0.042, 0.048)
_PRO_RUBBER_LIP: Final = (0.085, 0.090, 0.100)
_PRO_RUBBER_DARK: Final = (0.022, 0.023, 0.027)
_PRO_STICK_STEM: Final = (0.65, 0.68, 0.72)
_PRO_DPAD_SIDE: Final = (0.040, 0.043, 0.049)
_PRO_DPAD_TOP: Final = (0.070, 0.074, 0.083)
_PRO_ACCENT: Final = (0.300, 0.720, 0.960)


def _add_stick(
    mesh: _MeshBuilder,
    cx: float,
    cy: float,
    face_z: float,
    *,
    group: MotionGroup,
    stick: str,
    click: str,
    scale: float = 1.0,
    tilt: float = 0.0,
    press_depth: float = 0.012,
    lip_color: Color = _PRO_RUBBER_LIP,
    normal: Vec3 | None = None,
    well: bool = True,
    stem_lift: float = 0.0,
) -> None:
    """スティック。``normal`` を渡すとその向きに立てる（tilt は無視）。

    ``well=False`` は筐体側に穴を掘ってある場合（Pro）で、掘り込みの
    円盤とリングを作らない。``stem_lift`` は首を伸ばしてキャップを
    高くする量。
    """
    well_radius = 0.178 * scale
    origin = (cx, cy, face_z)
    transform = (
        _frame_z_to(normal, origin) if normal is not None else _tilt_x(tilt, origin)
    )
    if well:
        _add_stick_well(mesh, well_radius, scale, transform)

    s = scale
    spec = replace(
        _stick_spec(group, origin, stick, click, press_depth=press_depth),
        press_axis=transform.normal((0.0, 0.0, -1.0)),
        tilt_axes=(
            transform.normal((1.0, 0.0, 0.0)),
            transform.normal((0.0, 1.0, 0.0)),
        ),
    )
    with mesh.motion(spec):
        _add_stick_cap(mesh, s, stem_lift, lip_color, transform)


def _add_stick_well(
    mesh: _MeshBuilder, well_radius: float, scale: float, transform: _Transform
) -> None:
    # 掘り込み: 暗い穴＋縁の面取りリング。
    _add_disk(
        mesh,
        (0.0, 0.0),
        well_radius,
        0.0040,
        _PRO_HOLE,
        0.70,
        normal_z=1.0,
        segments=48,
        transform=transform,
    )
    _add_lathe(
        mesh,
        (0.0, 0.0),
        [
            (well_radius + 0.014 * scale, 0.0010),
            (well_radius + 0.006 * scale, 0.0060),
            (well_radius + 0.000 * scale, 0.0050),
            (well_radius - 0.004 * scale, 0.0000),
        ],
        48,
        [_PRO_BEZEL, (0.060, 0.064, 0.072), _PRO_BEZEL, _PRO_HOLE],
        [0.40, 0.30, 0.45, 0.70],
        transform=transform,
    )


def _add_stick_cap(
    mesh: _MeshBuilder,
    s: float,
    stem_lift: float,
    lip_color: Color,
    transform: _Transform,
) -> None:
    # 首の根元のドーム（傾けたときに見える部分）。
    _add_lathe(
        mesh,
        (0.0, 0.0),
        [
            (0.125 * s, 0.002),
            (0.112 * s, 0.020 * s),
            (0.085 * s, 0.034 * s),
            (0.050 * s, 0.040 * s),
            (0.000, 0.042 * s),
        ],
        40,
        [_PRO_STICK_STEM] * 5,
        [0.45, 0.40, 0.38, 0.38, 0.38],
        transform=transform,
    )
    # キャップ: 細い首→外へ張り出す肩→ローレット風の縁→浅い皿。
    profile = [
        (0.000, 0.030),
        (0.046, 0.030),
        (0.044, 0.060),
        (0.060, 0.070),
        (0.112, 0.076),
        (0.142, 0.084),
        (0.156, 0.094),
        (0.160, 0.104),
        (0.157, 0.114),
        (0.146, 0.121),
        (0.128, 0.122),
        (0.110, 0.117),
        (0.080, 0.111),
        (0.040, 0.108),
        (0.000, 0.107),
    ]
    profile = [
        (r * s, z * s + (stem_lift if index >= 2 else 0.0))
        for index, (r, z) in enumerate(profile)
    ]
    dark = _PRO_RUBBER_DARK
    rubber = _PRO_RUBBER
    colors: list[Color] = [
        _PRO_STICK_STEM,
        _PRO_STICK_STEM,
        _PRO_STICK_STEM,
        # キャップ下面の丸い肩も軸と同色にし、黒い指当てと区別する。
        _PRO_STICK_STEM,
        _PRO_STICK_STEM,
        _PRO_STICK_STEM,
        _PRO_STICK_STEM,
        lip_color,
        lip_color,
        lip_color,
        rubber,
        dark,
        dark,
        dark,
        dark,
    ]
    roughs = [
        0.40,
        0.40,
        0.40,
        0.82,
        0.82,
        0.80,
        0.70,
        0.55,
        0.55,
        0.60,
        0.80,
        0.92,
        0.94,
        0.95,
        0.95,
    ]
    _add_lathe(mesh, (0.0, 0.0), profile, 48, colors, roughs, transform=transform)
    # 皿の外周に細い溝を 1 本（指の当たり面の縁取り）。
    _add_torus(
        mesh,
        (0.0, 0.0),
        0.118 * s,
        0.0030 * s,
        0.1150 * s + stem_lift,
        (0.012, 0.013, 0.015),
        0.90,
        segments=48,
        tube_segments=6,
        transform=transform,
    )


def _add_round_button(
    mesh: _MeshBuilder,
    cx: float,
    cy: float,
    face_z: float,
    radius: float,
    *,
    group: MotionGroup | None = None,
    label: str | None = None,
    decal_size: float = 0.0,
    top_color: Color = _PRO_BUTTON_TOP,
    side_color: Color = _PRO_BUTTON_SIDE,
    height: float = 0.030,
    segments: int = 40,
    press_depth: float = 0.010,
    tilt: float = 0.0,
    normal: Vec3 | None = None,
) -> None:
    """丸ボタン。フェイスに開いた穴（暗い隙間＋面取りの縁）と凸の天面。

    ``normal`` を渡すと面の法線に沿って立て、押し込みも法線方向にする。
    """
    origin = (cx, cy, face_z)
    transform = (
        _frame_z_to(normal, origin) if normal is not None else _tilt_x(tilt, origin)
    )
    press_axis = transform.normal((0.0, 0.0, -1.0))
    gap = 0.006
    # 穴の縁（面取り）と、隙間の暗い底。
    _add_lathe(
        mesh,
        (0.0, 0.0),
        [
            (radius + gap + 0.010, 0.0012),
            (radius + gap + 0.003, 0.0040),
            (radius + gap, 0.0010),
            (radius + gap - 0.001, -0.004),
        ],
        segments,
        [_PRO_BEZEL, (0.050, 0.053, 0.060), _PRO_BEZEL, _PRO_HOLE],
        [0.45, 0.32, 0.50, 0.80],
        transform=transform,
    )
    _add_disk(
        mesh,
        (0.0, 0.0),
        radius + gap,
        -0.0035,
        _PRO_HOLE,
        0.85,
        segments=segments,
        transform=transform,
    )
    base = -0.006
    dome = min(0.006, radius * 0.08)
    profile: list[tuple[float, float]] = [
        (0.0, base),
        (radius * 0.94, base),
        (radius, base + 0.006),
        (radius * 1.004, height * 0.62),
        (radius * 0.975, height * 0.88),
        (radius * 0.90, height),
        (radius * 0.62, height + dome * 0.70),
        (radius * 0.30, height + dome * 0.95),
        (0.0, height + dome),
    ]
    k = (0.008, 0.009, 0.010)
    colors: list[Color] = [
        k,
        k,
        side_color,
        side_color,
        side_color,
        top_color,
        top_color,
        top_color,
        top_color,
    ]
    roughs = [0.80, 0.80, 0.50, 0.46, 0.40, 0.28, 0.26, 0.26, 0.26]
    resolved = group
    if resolved is None and label is not None:
        resolved = _BUTTON_GROUP.get(label)

    def emit() -> None:
        _add_lathe(
            mesh, (0.0, 0.0), profile, segments, colors, roughs, transform=transform
        )
        if label is not None and decal_size > 0.0:
            _add_decal(
                mesh,
                (0.0, 0.0),
                decal_size,
                label,
                height + dome + 0.0012,
                transform=transform,
            )

    if resolved is None:
        emit()
        return
    pivot = transform.point((0.0, 0.0, height))
    with mesh.motion(
        _button_spec(resolved, pivot, press_depth=press_depth, press_axis=press_axis)
    ):
        emit()


def _add_capture_button(
    mesh: _MeshBuilder,
    cx: float,
    cy: float,
    face_z: float,
    *,
    half: float = 0.044,
    height: float = 0.022,
    top_color: Color = _PRO_BUTTON_TOP,
    side_color: Color = _PRO_BUTTON_SIDE,
    decal_size: float = 0.052,
    press_depth: float = 0.010,
    normal: Vec3 | None = None,
) -> None:
    """角丸四角のキャプチャボタン（穴の縁＋本体）。"""
    outline = _outline_rounded_rect(half, half, half * 0.32, 6)
    hole = half + 0.010
    n = _normalize3(normal) if normal is not None else (0.0, 0.0, 1.0)
    frame = _frame_z_to(n, (cx, cy, face_z))
    _add_rounded_prism(
        mesh,
        _outline_rounded_rect(hole, hole, hole * 0.34, 6),
        (0.0, 0.0),
        -0.004,
        0.0025,
        0.002,
        lambda _p, role: _PRO_HOLE if role == "face" else _PRO_BEZEL,
        lambda _p, role: 0.80,
        transform=frame,
    )
    top = frame.point((0.0, 0.0, height))
    with mesh.motion(
        _button_spec(
            MotionGroup.CAPTURE,
            top,
            press_depth=press_depth,
            press_axis=(0.0 - n[0], 0.0 - n[1], 0.0 - n[2]),
        )
    ):
        _add_rounded_prism(
            mesh,
            outline,
            (0.0, 0.0),
            -0.004,
            height,
            0.003,
            lambda _p, role: top_color if role in ("face", "seam") else side_color,
            lambda _p, role: 0.28 if role == "face" else 0.48,
            face_bevel=0.006,
            transform=frame,
        )
        _add_decal(
            mesh,
            (0.0, 0.0),
            decal_size,
            "CAP",
            height + 0.0015,
            transform=frame,
        )


