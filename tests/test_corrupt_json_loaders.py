"""壊れた UTF-8 の保存ファイルで起動を止めないことの検証。実機・GUIなしで回す。"""

from __future__ import annotations

from pathlib import Path

from pokecon.domain import CommandHistory, CommandStats
from pokecon.runtime.blockly import BlocklyService

#: UTF-8 として解釈できないバイト列。JSON の字面以前に復号で落ちる。
BROKEN_BYTES = b'{"name": "\xff\xfe"}'


def test_stats_load_returns_empty_for_invalid_utf8(tmp_path: Path) -> None:
    # Given: 不正な UTF-8 で書かれた使用履歴
    path = tmp_path / "command_stats.json"
    path.write_bytes(BROKEN_BYTES)
    original = CommandStats.STATS_JSON
    CommandStats.STATS_JSON = str(path)
    try:
        # When: 読む
        stats = CommandStats.load()
    finally:
        CommandStats.STATS_JSON = original
    # Then: 例外を漏らさず空で返す
    assert stats == {}


def test_stats_load_reads_valid_json(tmp_path: Path) -> None:
    # Given: 正しい使用履歴
    path = tmp_path / "command_stats.json"
    path.write_text(
        '{"A": {"count": 2, "last": "2026-10-23T10:00:00"}}',
        encoding="utf-8",
    )
    original = CommandStats.STATS_JSON
    CommandStats.STATS_JSON = str(path)
    try:
        # When: 読む
        stats = CommandStats.load()
    finally:
        CommandStats.STATS_JSON = original
    # Then: 従来どおり読める
    assert stats == {"A": {"count": 2, "last": "2026-10-23T10:00:00"}}


def test_history_load_returns_empty_for_invalid_utf8(tmp_path: Path) -> None:
    # Given: 不正な UTF-8 で書かれた実行履歴
    path = tmp_path / "command_history.json"
    path.write_bytes(BROKEN_BYTES)
    original = CommandHistory.HISTORY_JSON
    CommandHistory.HISTORY_JSON = str(path)
    try:
        # When: 読む
        entries = CommandHistory.load()
    finally:
        CommandHistory.HISTORY_JSON = original
    # Then: 例外を漏らさず空で返す
    assert entries == []


def test_history_load_reads_valid_json(tmp_path: Path) -> None:
    # Given: 正しい実行履歴
    path = tmp_path / "command_history.json"
    path.write_text(
        '[{"id": 1, "kind": "python", "name": "A", "result": "完了",'
        ' "started": "2026-10-23 10:00:00", "seconds": 1.5}]',
        encoding="utf-8",
    )
    original = CommandHistory.HISTORY_JSON
    CommandHistory.HISTORY_JSON = str(path)
    try:
        # When: 読む
        entries = CommandHistory.load()
    finally:
        CommandHistory.HISTORY_JSON = original
    # Then: 従来どおり読める
    assert [entry.name for entry in entries] == ["A"]


def test_load_blockly_returns_failed_for_invalid_utf8(tmp_path: Path) -> None:
    # Given: 不正な UTF-8 で書かれた `.blockly.json`
    import pytest

    py_dir = tmp_path / "Commands" / "PythonCommands"
    py_dir.mkdir(parents=True)
    (py_dir / "Bad.blockly.json").write_bytes(BROKEN_BYTES)
    svc = BlocklyService(tmp_path)
    # When / Then: ValueError で明確に拒否しクラッシュしない
    with pytest.raises(ValueError):
        svc.load_workspace("standalone", "Bad")


def test_load_blockly_reads_valid_json(tmp_path: Path) -> None:
    # Given: 正しい Blockly v2 `.blockly.json`
    import json

    py_dir = tmp_path / "Commands" / "PythonCommands"
    py_dir.mkdir(parents=True)
    doc = {
        "format": 2,
        "meta": {
            "stem": "Good",
            "name": "Good",
            "scope": {"kind": "standalone", "pack": ""},
        },
        "inputs": [],
        "workspace": {"blocks": {"languageVersion": 0, "blocks": []}},
    }
    (py_dir / "Good.blockly.json").write_text(json.dumps(doc), encoding="utf-8")
    # When: 開く
    result = BlocklyService(tmp_path).load_workspace("standalone", "Good")
    # Then: 正常に読める
    assert result["format"] == 2
    assert result["meta"]["stem"] == "Good"
