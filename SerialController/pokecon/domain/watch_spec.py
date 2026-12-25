#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""watch_spec.py - 協調 watch（回復ルール）の純粋スキーマ・検証・例外（Tk / I/O 非依存）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml
from pokecon.domain.Keys import Button, Hat
from pokecon.domain.scene_spec import ConditionSpec, parse_condition

VALID_WATCH_ACTIONS: frozenset[str] = frozenset({"recover", "pause", "abort"})
_VALID_WATCH_BUTTONS: frozenset[str] = frozenset(Button.__members__.keys()) | frozenset(
    Hat.__members__.keys()
)


class WatchTriggeredError(BaseException):
    """協調 watch が上限超過または pause/abort で実行を安全停止させた制御例外。

    ユーザースクリプト内の汎用 `except Exception:` に握り潰されないよう BaseException を継承する。
    """

    def __init__(
        self,
        rule_name: str,
        *,
        action: str = "abort",
        attempts: int = 0,
        reason: str = "",
        frame_path: str | None = None,
    ) -> None:
        msg = (
            reason
            or f"watch ルール '{rule_name}' が発火しました（action={action}, attempts={attempts}）"
        )
        super().__init__(msg)
        self.rule_name = rule_name
        self.action = action
        self.attempts = int(attempts)
        self.reason = msg
        self.frame_path = frame_path


@dataclass(frozen=True, slots=True)
class WatchStepSpec:
    """回復アクションの 1 ステップ。"""

    buttons: tuple[str, ...] = ()
    duration_s: float = 0.1
    wait_s: float = 0.2
    neutral: bool = False


@dataclass(frozen=True, slots=True)
class WatchRuleSpec:
    """協調 watch ルール 1 件の定義。"""

    name: str
    condition: ConditionSpec
    action: str = "recover"
    steps: tuple[WatchStepSpec, ...] = ()
    max_attempts: int = 3
    cooldown_s: float = 1.0
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _parse_step(raw: Any, label: str) -> WatchStepSpec:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} はマッピング形式にしてください")
    raw_btns = raw.get("buttons")
    buttons: tuple[str, ...] = ()
    if raw_btns is None:
        buttons = ()
    elif isinstance(raw_btns, str):
        buttons = tuple(p.strip().upper() for p in raw_btns.split(",") if p.strip())
    elif isinstance(raw_btns, list):
        buttons = tuple(str(p).strip().upper() for p in raw_btns if str(p).strip())
    else:
        raise ValueError(f"{label}.buttons は配列または文字列にしてください")
    invalid_btns = [b for b in buttons if b not in _VALID_WATCH_BUTTONS]
    if invalid_btns:
        raise ValueError(
            f"{label}.buttons に未知のボタン名があります: {', '.join(invalid_btns)}"
        )
    duration_s = max(0.0, float(raw.get("duration_s", 0.1)))
    wait_s = max(0.0, float(raw.get("wait_s", 0.2)))
    neutral = bool(raw.get("neutral", False))
    return WatchStepSpec(
        buttons=buttons, duration_s=duration_s, wait_s=wait_s, neutral=neutral
    )


def parse_watch_yaml(text: str) -> list[WatchRuleSpec]:
    """watch/*.yaml 本文を検証して WatchRuleSpec 一覧を返す。"""
    raw = yaml.safe_load(text)
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        raise ValueError("watch YAML はマッピング形式にしてください")
    items = raw.get("rules", raw.get("watch", raw))
    if not isinstance(items, Mapping):
        raise ValueError("watch YAML の rules はマッピング形式にしてください")
    rules: list[WatchRuleSpec] = []
    for key, val in items.items():
        name = str(key).strip()
        if not name or not isinstance(val, Mapping):
            raise ValueError(f"watch.{name} はマッピング形式にしてください")
        action = str(val.get("action", "recover")).strip().lower()
        if action not in VALID_WATCH_ACTIONS:
            raise ValueError(
                f"watch.{name}.action は recover / pause / abort のいずれかです"
            )
        raw_cond = val.get("when")
        if raw_cond is None:
            raise ValueError(f"watch.{name}.when が必要です")
        cond = parse_condition(raw_cond, f"watch.{name}.when")
        raw_steps = val.get("steps") or []
        if not isinstance(raw_steps, list):
            raise ValueError(f"watch.{name}.steps は配列にしてください")
        steps = tuple(
            _parse_step(st, f"watch.{name}.steps[{i}]")
            for i, st in enumerate(raw_steps)
        )
        max_attempts = max(0, int(val.get("max_attempts", 3)))
        cooldown_s = max(0.0, float(val.get("cooldown_s", 1.0)))
        note = str(val.get("note", "") or "")
        rules.append(
            WatchRuleSpec(
                name=name,
                condition=cond,
                action=action,
                steps=steps,
                max_attempts=max_attempts,
                cooldown_s=cooldown_s,
                note=note,
            )
        )
    return rules
