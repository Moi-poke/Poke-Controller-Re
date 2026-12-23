#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ext 互換の ``Commands.SwitchKeyboard`` 再公開シム。実体は ``pokecon.domain.SwitchKeyboard``。"""

from __future__ import annotations

from pokecon.domain.SwitchKeyboard import (
    KEY as KEY,
    MODIFIER_BITS as MODIFIER_BITS,
    KeyboardMixin as KeyboardMixin,
    build_boot_report as build_boot_report,
    resolve_key_spec as resolve_key_spec,
)
