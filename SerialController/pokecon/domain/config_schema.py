#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""config_schema.py - settings.ini の宣言的検証ルール（Tkなし・純粋関数）。

config.complete_missing() の各セクション検証を宣言的なルール表と
小さな検証ヘルパへ分離し、循環複雑度を抑えつつ既存の ini 書式・
既定値・補正挙動を 100% 維持する。
"""

from __future__ import annotations

import configparser
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pokecon.domain.display_mode import (
    DEFAULT_LAYOUT,
    DEFAULT_SHOW_MODE,
    DEFAULT_SHOW_SIZE,
    LAYOUTS,
    SHOW_MODES,
    SHOW_SIZES,
    normalize_profile_color,
)
from pokecon.domain.gamepad_map import DEADZONE_MAX
from pokecon.domain.pad_layout import AUTO as PAD_AUTO, LAYOUTS as PAD_LAYOUTS
from pokecon.domain.pane_arrangement import (
    format_sash_ratios,
    normalize_arrangement,
    parse_sash_ratios,
)


@dataclass(frozen=True)
class IntRule:
    """整数キーの検証ルール。"""

    key: str
    default: str
    valid: Callable[[int], bool]
    strip_raw: bool = False


@dataclass(frozen=True)
class FloatRule:
    """浮動小数点キーの検証ルール。"""

    key: str
    default: str
    valid: Callable[[float], bool]


@dataclass(frozen=True)
class EnumRule:
    """列挙値キーの検証ルール。"""

    key: str
    default: str
    allowed: Container[str]
    strip: bool = False
    lower: bool = False


def apply_int_rules(
    proxy: Any,
    section: str,
    rules: Sequence[IntRule],
    changed: list[str],
) -> None:
    for rule in rules:
        try:
            raw = proxy.get(rule.key, "")
            if rule.strip_raw:
                stripped = raw.strip()
                value: int | None = int(stripped) if stripped != "" else None
            else:
                value = int(raw)
        except (TypeError, ValueError, AttributeError):
            value = None
        if value is None or not rule.valid(value):
            proxy[rule.key] = rule.default
            changed.append(f"{section}.{rule.key}")


def apply_float_rules(
    proxy: Any,
    section: str,
    rules: Sequence[FloatRule],
    changed: list[str],
) -> None:
    for rule in rules:
        try:
            value: float | None = float(proxy.get(rule.key, ""))
        except (TypeError, ValueError):
            value = None
        if value is None or not rule.valid(value):
            proxy[rule.key] = rule.default
            changed.append(f"{section}.{rule.key}")


def apply_enum_rules(
    proxy: Any,
    section: str,
    rules: Sequence[EnumRule],
    changed: list[str],
) -> None:
    for rule in rules:
        raw = str(proxy.get(rule.key, ""))
        if rule.strip:
            raw = raw.strip()
        if rule.lower:
            raw = raw.lower()
        if raw not in rule.allowed:
            proxy[rule.key] = rule.default
            changed.append(f"{section}.{rule.key}")


def apply_non_empty_rules(
    proxy: Any,
    section: str,
    rules: Sequence[tuple[str, str]],
    changed: list[str],
) -> None:
    for key, default in rules:
        if not str(proxy.get(key, "") or "").strip():
            proxy[key] = default
            changed.append(f"{section}.{key}")


GENERAL_INT_RULES: tuple[IntRule, ...] = (
    IntRule("camera_id", "0", lambda v: v >= 0),
    IntRule("com_port", "0", lambda v: v >= 0),
    IntRule("baud_rate", "9600", lambda v: v > 0),
    # index の範囲は domain/transport/bcon_protocol.py の BAUD_TABLE と揃える
    IntRule("bcon_baud_index", "3", lambda v: 0 <= v <= 4),
    IntRule("fps", "60", lambda v: v in (5, 15, 30, 45, 60)),
    IntRule("gamepad_index", "0", lambda v: 0 <= v <= 3),
    IntRule("gamepad_deadzone", "1638", lambda v: 0 <= v <= DEADZONE_MAX),
)

GENERAL_ENUM_RULES: tuple[EnumRule, ...] = (
    EnumRule("controller_layout", PAD_AUTO, PAD_LAYOUTS),
    EnumRule("show_size", DEFAULT_SHOW_SIZE, SHOW_SIZES),
    EnumRule("show_mode", DEFAULT_SHOW_MODE, SHOW_MODES),
    EnumRule("renderer", "auto", ("auto", "sdl", "gdi", "photo")),
)

BOOLEAN_SECTION_KEYS: Mapping[str, tuple[str, ...]] = {
    "General Setting": (
        "is_show_realtime",
        "is_show_serial",
        "is_use_keyboard",
        "is_use_gamepad",
        "is_use_left_stick_mouse",
        "is_use_right_stick_mouse",
        "is_take_stick_log",
    ),
    "Window": ("restore_geometry", "show_tabs", "show_log"),
    "Input Log": ("enabled", "log_stick_change"),
    "Log View": ("show_time", "wrap", "group_similar", "collect_problems"),
    "Audio": ("monitor_enabled",),
}

PREVIEW_FLOAT_RULES: tuple[FloatRule, ...] = (
    FloatRule("gamma", "1.0", lambda v: 0.1 <= v <= 3.0),
    FloatRule("contrast", "0.0", lambda v: -2.0 <= v <= 2.0),
    FloatRule("saturation", "1.0", lambda v: 0.0 <= v <= 3.0),
)

PREVIEW_INT_RULES: tuple[IntRule, ...] = (
    IntRule("brightness", "0", lambda v: -100 <= v <= 100, strip_raw=True),
    IntRule("hue_shift", "0", lambda v: -90 <= v <= 90, strip_raw=True),
    IntRule("lower_h", "0", lambda v: 0 <= v <= 179, strip_raw=True),
    IntRule("lower_s", "0", lambda v: 0 <= v <= 255, strip_raw=True),
    IntRule("lower_v", "0", lambda v: 0 <= v <= 255, strip_raw=True),
    IntRule("upper_h", "179", lambda v: 0 <= v <= 179, strip_raw=True),
    IntRule("upper_s", "255", lambda v: 0 <= v <= 255, strip_raw=True),
    IntRule("upper_v", "255", lambda v: 0 <= v <= 255, strip_raw=True),
)

IMU_SOURCES: tuple[str, ...] = (
    "sensor",
    "hid",
    "mouse",
    "file",
    "sine",
    "step",
    "rest",
    "manual",
)

IMU_INT_RULES: tuple[IntRule, ...] = (
    IntRule("pad_index", "0", lambda v: 0 <= v <= 3),
    IntRule("sine_axis", "2", lambda v: 0 <= v <= 2),
    IntRule("sine_amp", "4096", lambda v: 0 <= v <= 32767),
    IntRule("step_axis", "2", lambda v: 0 <= v <= 2),
    IntRule("step_raw", "5899", lambda v: -32768 <= v <= 32767),
    IntRule("acc_z", "4096", lambda v: -32768 <= v <= 32767),
    IntRule("acc_x", "0", lambda v: -32768 <= v <= 32767),
    IntRule("manual_gx", "0", lambda v: -32768 <= v <= 32767),
    IntRule("manual_gy", "0", lambda v: -32768 <= v <= 32767),
    IntRule("manual_gz", "0", lambda v: -32768 <= v <= 32767),
    IntRule("acc_y", "0", lambda v: -32768 <= v <= 32767),
    IntRule("mouse_yaw_axis", "2", lambda v: 0 <= v <= 2),
    IntRule("mouse_pitch_axis", "1", lambda v: 0 <= v <= 2),
    IntRule("mouse_yaw_sign", "-1", lambda v: v in (-1, 1)),
    IntRule("mouse_pitch_sign", "1", lambda v: v in (-1, 1)),
    IntRule("mouse_interval_ms", "5", lambda v: 1 <= v <= 20),
    IntRule("mouse_dpi", "800", lambda v: 100 <= v <= 32000),
    IntRule("mouse_roll_axis", "0", lambda v: 0 <= v <= 2),
    IntRule("mouse_roll_sign", "1", lambda v: v in (-1, 1)),
)

IMU_FLOAT_RULES: tuple[FloatRule, ...] = (
    FloatRule("sine_period_s", "2.0", lambda v: v > 0),
    FloatRule("step_duration_s", "4.0", lambda v: v > 0),
    FloatRule("gyro_dead_dps", "0.0", lambda v: 0 <= v <= 100),
    FloatRule("gyro_scale", "1.0", lambda v: 0.01 <= v <= 4.0),
    FloatRule("mouse_sensitivity", "0.05", lambda v: 0.0001 <= v <= 10.0),
    FloatRule("mouse_ratio_y", "1.0", lambda v: 0.05 <= v <= 10.0),
    FloatRule("mouse_backlog_deg", "30.0", lambda v: 0.0 <= v <= 360.0),
    FloatRule("mouse_smoothing", "1.0", lambda v: 0.05 <= v <= 1.0),
    FloatRule("mouse_deg_per_lsb", "0.06103", lambda v: 0.01 <= v <= 0.2),
    FloatRule("mouse_cm_per_360", "20.0", lambda v: 1.0 <= v <= 100.0),
    FloatRule("mouse_pitch_limit_deg", "89.0", lambda v: 1.0 <= v <= 89.0),
)

IMU_AXIS_MAP_RULES: tuple[tuple[str, tuple[int, ...], str], ...] = (
    ("accel_axes", (0, 1, 2), "2,0,1"),
    ("gyro_axes", (0, 1, 2), "2,0,1"),
    ("hid_accel_axes", (0, 1, 2), "0,1,2"),
    ("hid_gyro_axes", (0, 1, 2), "0,1,2"),
    ("accel_signs", (-1, 1), "-1,-1,1"),
    ("gyro_signs", (-1, 1), "-1,-1,1"),
    ("hid_accel_signs", (-1, 1), "1,1,1"),
    ("hid_gyro_signs", (-1, 1), "1,1,1"),
)

VALID_STATUS_ITEMS: frozenset[str] = frozenset(
    {"state", "target", "input", "bcon", "camera", "fps"}
)


def validate_window_section(
    window: Any,
    defaults: Mapping[str, Any],
    *,
    had_arrangement: bool,
    legacy_arrangement: bool,
    changed: list[str],
) -> None:
    apply_float_rules(
        window,
        "Window",
        (
            FloatRule(
                "log_sash_ratio",
                str(defaults["log_sash_ratio"]),
                lambda v: 0.0 <= v <= 1.0,
            ),
        ),
        changed,
    )
    apply_enum_rules(
        window,
        "Window",
        (EnumRule("layout", DEFAULT_LAYOUT, LAYOUTS),),
        changed,
    )
    color = normalize_profile_color(window.get("profile_color", ""))
    if window.get("profile_color", "") != color:
        window["profile_color"] = color
        changed.append("Window.profile_color")

    arrangement = window.get("arrangement", "")
    if not had_arrangement and legacy_arrangement:
        if arrangement != "log_right":
            window["arrangement"] = "log_right"
            changed.append("Window.arrangement")
    elif (normalized_arr := normalize_arrangement(arrangement)) != arrangement:
        window["arrangement"] = normalized_arr
        changed.append("Window.arrangement")

    sashes = window.get("pane_sashes", "")
    if sashes and format_sash_ratios(parse_sash_ratios(sashes)) != sashes:
        parsed = parse_sash_ratios(sashes)
        window["pane_sashes"] = format_sash_ratios(parsed) if parsed else ""
        changed.append("Window.pane_sashes")

    items = [part.strip() for part in window.get("status_items", "").split(",")]
    items = [part for part in items if part]
    if not items or any(part not in VALID_STATUS_ITEMS for part in items):
        window["status_items"] = "state,target,input,bcon,camera,fps"
        changed.append("Window.status_items")

    theme = window.get("theme", "light").strip().lower()
    if theme not in ("light", "dark"):
        window["theme"] = "light"
        changed.append("Window.theme")


def validate_imu_section(
    imu: Any,
    *,
    parse_axis_map: Callable[[str, tuple[int, ...]], tuple[int, int, int] | None],
    parse_bias: Callable[[str], tuple[float, float, float] | None],
    parse_scale: Callable[[str], tuple[float, float, float] | None],
    parse_bool: Callable[[Any], bool | None],
    changed: list[str],
) -> None:
    apply_enum_rules(
        imu,
        "IMU",
        (
            EnumRule("source", "hid", IMU_SOURCES, strip=True),
            EnumRule(
                "mouse_roll_modifier",
                "none",
                ("none", "right", "shift"),
                strip=True,
                lower=True,
            ),
        ),
        changed,
    )
    apply_int_rules(imu, "IMU", IMU_INT_RULES, changed)
    apply_float_rules(imu, "IMU", IMU_FLOAT_RULES, changed)
    for key, valid_axes, dflt in IMU_AXIS_MAP_RULES:
        if parse_axis_map(imu.get(key, ""), valid_axes) is None:
            imu[key] = dflt
            changed.append(f"IMU.{key}")
    if parse_bias(imu.get("gyro_bias", "")) is None:
        imu["gyro_bias"] = "0.0,0.0,0.0"
        changed.append("IMU.gyro_bias")
    if parse_scale(imu.get("hid_gyro_scale", "")) is None:
        imu["hid_gyro_scale"] = "1.0,1.0,1.0"
        changed.append("IMU.hid_gyro_scale")
    for key, dflt in (
        ("mouse_invert_x", "0"),
        ("mouse_invert_y", "0"),
        ("mouse_gravity_follow", "1"),
    ):
        if parse_bool(imu.get(key, "")) is None:
            imu[key] = dflt
            changed.append(f"IMU.{key}")
    apply_non_empty_rules(
        imu,
        "IMU",
        (
            ("mouse_hotkey", "ctrl+alt+m"),
            ("mouse_reset_hotkey", "ctrl+alt+r"),
        ),
        changed,
    )


def validate_sections(
    parser: configparser.ConfigParser,
    defaults: Mapping[str, Mapping[str, Any]],
    *,
    had_arrangement: bool,
    legacy_arrangement: bool,
    parse_bool: Callable[[Any], bool | None],
    parse_axis_map: Callable[[str, tuple[int, ...]], tuple[int, int, int] | None],
    parse_bias: Callable[[str], tuple[float, float, float] | None],
    parse_scale: Callable[[str], tuple[float, float, float] | None],
) -> list[str]:
    """欠落補完後の各セクション値をルール表に従って正規化・補正する。"""
    changed: list[str] = []

    general = parser["General Setting"]
    apply_int_rules(general, "General Setting", GENERAL_INT_RULES, changed)
    apply_enum_rules(general, "General Setting", GENERAL_ENUM_RULES, changed)

    for section, keys in BOOLEAN_SECTION_KEYS.items():
        proxy = parser[section]
        for key in keys:
            parsed = parse_bool(proxy.get(key, ""))
            if parsed is None:
                parsed = bool(defaults[section][key])
            normalized = "True" if parsed else "False"
            if proxy.get(key, "") != normalized:
                proxy[key] = normalized
                changed.append(f"{section}.{key}")

    if parser.has_section("Transport"):
        transport = parser["Transport"]
        apply_non_empty_rules(
            transport, "Transport", (("name", "legacy_text"),), changed
        )
        apply_int_rules(
            transport,
            "Transport",
            (IntRule("live_min_dwell_ms", "16", lambda v: 8 <= v <= 64),),
            changed,
        )

    if parser.has_section("Arbitration"):
        arb = parser["Arbitration"]
        apply_enum_rules(
            arb,
            "Arbitration",
            (
                EnumRule(
                    "mode", "off", ("off", "human", "script"), strip=True, lower=True
                ),
            ),
            changed,
        )
        apply_float_rules(
            arb,
            "Arbitration",
            (FloatRule("cooldown", "2.0", lambda v: v >= 0),),
            changed,
        )

    if parser.has_section("Audio"):
        apply_float_rules(
            parser["Audio"],
            "Audio",
            (FloatRule("monitor_volume", "0.8", lambda v: 0.0 <= v <= 1.0),),
            changed,
        )

    if parser.has_section("Window"):
        validate_window_section(
            parser["Window"],
            defaults["Window"],
            had_arrangement=had_arrangement,
            legacy_arrangement=legacy_arrangement,
            changed=changed,
        )

    if parser.has_section("PreviewFilter"):
        filt = parser["PreviewFilter"]
        apply_float_rules(filt, "PreviewFilter", PREVIEW_FLOAT_RULES, changed)
        apply_int_rules(filt, "PreviewFilter", PREVIEW_INT_RULES, changed)
        apply_enum_rules(
            filt,
            "PreviewFilter",
            (EnumRule("mode", "gray_out", ("gray_out", "mask"), strip=True),),
            changed,
        )

    if parser.has_section("IMU"):
        validate_imu_section(
            parser["IMU"],
            parse_axis_map=parse_axis_map,
            parse_bias=parse_bias,
            parse_scale=parse_scale,
            parse_bool=parse_bool,
            changed=changed,
        )

    return changed
