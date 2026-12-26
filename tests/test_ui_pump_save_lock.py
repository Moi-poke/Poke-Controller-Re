#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BlocklyService の同時保存でも `.py` と `.blockly.json` の整合が保たれることの検証。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from pokecon.domain.blockly.schema import BlocklyDocument, BlocklyMeta
from pokecon.runtime.blockly import BlocklyService


def _doc(stem: str, name: str) -> BlocklyDocument:
    return BlocklyDocument(
        meta=BlocklyMeta(stem=stem, name=name),
        inputs=(),
        workspace={
            "blocks": {
                "languageVersion": 0,
                "blocks": [
                    {
                        "type": "pokecon_program",
                        "id": "root",
                        "fields": {"NAME": name},
                    }
                ],
            }
        },
    )


def test_concurrent_save_keeps_valid_pair(tmp_path: Path) -> None:
    svc = BlocklyService(tmp_path)
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        try:
            svc.save_workspace(_doc("PairStem", f"name_{i}"))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    py_path = tmp_path / "Commands" / "PythonCommands" / "PairStem.py"
    js_path = tmp_path / "Commands" / "PythonCommands" / "PairStem.blockly.json"
    assert py_path.is_file()
    assert js_path.is_file()
    loaded = json.loads(js_path.read_text(encoding="utf-8"))
    assert loaded["format"] == 2
