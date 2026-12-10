#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preview_hud.py - IMU 3D プレビューの 2D HUD 描画と dirty 判定。"""

from __future__ import annotations

from typing import Any, Final

from pokecon.ui.imu.preview_fonts import PreviewFonts as _Fonts, draw_text as _text

WINDOW_W: Final = 720
WINDOW_H: Final = 540
STALE_SECONDS: Final = 0.5

_TAB_RECTS: Final = (
    (20, 58, 160, 30),
    (188, 58, 150, 30),
    (346, 58, 150, 30),
)
_RESET_RECT: Final = (560, 58, 140, 30)

_PANEL = (32, 39, 52)
_PANEL_HOVER = (44, 53, 69)
_TEXT = (230, 236, 245)
_MUTED = (140, 152, 170)
_OK = (110, 220, 160)
_WARN = (255, 190, 80)
_DANGER = (255, 105, 105)

_JOY_L = (0, 195, 227)
_JOY_R = (255, 60, 40)

_MODEL_NAMES: Final = (
    "Proコントローラー",
    "Joy-Con (L)",
    "Joy-Con (R)",
)
_MODEL_ACCENTS: Final = ((96, 102, 116), _JOY_L, _JOY_R)


def hud_state_key(
    model_id: int,
    quaternion: tuple[float, float, float, float],
    stamp: float,
    age: float | None,
    reset_pending: bool,
    mouse_pos: tuple[int, int],
) -> tuple[Any, ...]:
    """HUD 表示内容の一意キー。前回と一致すればオーバーレイ再描画・GPU転送を省く。"""
    hovered_tab = 0
    for idx, rect in enumerate(_TAB_RECTS, start=1):
        if _point_in_rect(rect, mouse_pos):
            hovered_tab = idx
            break
    reset_hovered = _point_in_rect(_RESET_RECT, mouse_pos)
    if stamp > 0.0:
        q_key: tuple[str, ...] | None = (
            f"{quaternion[0]:+.3f}",
            f"{quaternion[1]:+.3f}",
            f"{quaternion[2]:+.3f}",
            f"{quaternion[3]:+.3f}",
        )
    else:
        q_key = None
    if reset_pending:
        status_key: tuple[Any, ...] = ("reset",)
    elif age is None:
        status_key = ("wait",)
    elif age > STALE_SECONDS:
        status_key = ("stale", f"{age:.1f}")
    else:
        status_key = ("live", f"{age * 1000.0:.0f}")
    return (model_id, hovered_tab, reset_hovered, reset_pending, q_key, status_key)


def _draw_ui(
    pygame: Any,
    surface: Any,
    fonts: _Fonts,
    model_id: int,
    quaternion: tuple[float, float, float, float],
    stamp: float,
    age: float | None,
    reset_pending: bool,
) -> None:
    pygame.draw.rect(surface, (13, 17, 24, 250), (0, 0, WINDOW_W, 101))
    pygame.draw.rect(surface, (24, 31, 44, 250), (0, 472, WINDOW_W, 68))
    pygame.draw.line(surface, (45, 55, 75), (0, 100), (WINDOW_W, 100))
    pygame.draw.line(surface, (45, 55, 75), (0, 472), (WINDOW_W, 472))

    _text(surface, fonts.title, "IMU 3D ジャイロプレビュー", (20, 12), _TEXT)
    _text(
        surface,
        fonts.subtitle,
        "Nintendo Switch コントローラー姿勢（送出値の積分・ヨーは磁気補正なし）",
        (20, 40),
        _MUTED,
    )

    mouse = pygame.mouse.get_pos()
    for index, (rect, label, accent) in enumerate(
        zip(_TAB_RECTS, _MODEL_NAMES, _MODEL_ACCENTS), start=1
    ):
        active = index == model_id
        hovered = _point_in_rect(rect, mouse)
        if active:
            base = _mix(accent, (18, 22, 30), 0.72)
        else:
            base = _PANEL_HOVER if hovered else _PANEL
        pygame.draw.rect(surface, base, rect, border_radius=8)
        if active:
            pygame.draw.rect(surface, accent, rect, 1, border_radius=8)
        pygame.draw.circle(surface, accent, (rect[0] + 13, rect[1] + 15), 4)
        label_surface = fonts.tab.render(label, True, _TEXT if active else _MUTED)
        surface.blit(
            label_surface,
            label_surface.get_rect(midleft=(rect[0] + 24, rect[1] + rect[3] // 2)),
        )

    reset_hovered = _point_in_rect(_RESET_RECT, mouse)
    reset_base = (66, 50, 36) if reset_pending else (48, 42, 36)
    if reset_hovered:
        reset_base = _mix(reset_base, (255, 255, 255), 0.08)
    pygame.draw.rect(surface, reset_base, _RESET_RECT, border_radius=8)
    pygame.draw.rect(
        surface,
        _WARN if reset_pending else (98, 78, 52),
        _RESET_RECT,
        1,
        border_radius=8,
    )
    reset_label = fonts.tab.render("正面リセット", True, _WARN)
    surface.blit(
        reset_label,
        reset_label.get_rect(
            center=(
                _RESET_RECT[0] + _RESET_RECT[2] // 2,
                _RESET_RECT[1] + _RESET_RECT[3] // 2,
            )
        ),
    )
    if reset_hovered:
        # 送出値ではなく、表示の基準だけを変える。
        tip_rect = (430, 94, 280, 24)
        pygame.draw.rect(surface, (42, 35, 26), tip_rect, border_radius=6)
        pygame.draw.rect(surface, _WARN, tip_rect, 1, border_radius=6)
        tip = fonts.hint.render("今の持ち方を正面の基準にする", True, _WARN)
        surface.blit(tip, tip.get_rect(center=(570, 106)))

    if stamp > 0.0:
        q_text = (
            f"W {quaternion[0]:+.3f}   X {quaternion[1]:+.3f}   "
            f"Y {quaternion[2]:+.3f}   Z {quaternion[3]:+.3f}"
        )
    else:
        q_text = "W ---   X ---   Y ---   Z ---"
    _text(surface, fonts.q, q_text, (700, 18), _MUTED, anchor="topright")

    if reset_pending:
        status = "リセット待ち：最初のサンプルの姿勢を正面の基準にします"
        status_color = _WARN
    elif age is None:
        status = "IMUサンプル待ち：パネルでジャイロ送出を開始してください"
        status_color = _MUTED
    elif age > STALE_SECONDS:
        status = f"入力停止：最終受信から {age:.1f} 秒"
        status_color = _DANGER
    else:
        status = f"受信中：最終受信 {age * 1000.0:.0f} ms 前"
        status_color = _OK

    pygame.draw.circle(surface, status_color, (24, 496), 4)
    _text(surface, fonts.status, status, (38, 484), status_color)
    _text(
        surface,
        fonts.hint,
        "1/2/3 モデル切替　R 今の持ち方を正面にする　Esc 閉じる",
        (20, 512),
        _MUTED,
    )

    if age is None:
        _badge(pygame, surface, fonts, "待機中", (78, 72, 46), _WARN)
    elif age > STALE_SECONDS:
        _badge(pygame, surface, fonts, "入力停止", (86, 36, 36), _DANGER)


def _badge(
    pygame: Any,
    surface: Any,
    fonts: _Fonts,
    label: str,
    background: tuple[int, int, int],
    foreground: tuple[int, int, int],
) -> None:
    rect = (300, 112, 120, 28)
    pygame.draw.rect(surface, background, rect, border_radius=14)
    pygame.draw.rect(surface, foreground, rect, 1, border_radius=14)
    image = fonts.hint.render(label, True, foreground)
    surface.blit(image, image.get_rect(center=(360, 126)))


def _window_caption(model_id: int) -> str:
    index = model_id - 1
    name = _MODEL_NAMES[index] if 0 <= index < len(_MODEL_NAMES) else _MODEL_NAMES[0]
    return f"PokeCon 3Dジャイロプレビュー - {name}"


def _mix(
    first: tuple[int, int, int],
    second: tuple[int, int, int],
    amount: float,
) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(first[0] + (second[0] - first[0]) * amount))),
        max(0, min(255, int(first[1] + (second[1] - first[1]) * amount))),
        max(0, min(255, int(first[2] + (second[2] - first[2]) * amount))),
    )


def _point_in_rect(rect: tuple[int, int, int, int], point: tuple[int, int]) -> bool:
    return (
        rect[0] <= point[0] < rect[0] + rect[2]
        and rect[1] <= point[1] < rect[1] + rect[3]
    )


