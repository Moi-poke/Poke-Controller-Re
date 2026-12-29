#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_call_command.py - PythonCommand.call_command の合成・安全伝播テスト。"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from pokecon.app.python_command_base import (
    ImageProcPythonCommand,
    PythonCommand,
    StopThread,
)
from pokecon.domain.watch_spec import WatchTriggeredError
from pokecon.runtime.command_context import RunContext
from pokecon.runtime.command_registry import (
    clear_command_catalog,
    register_command_class,
    resolve_command_class,
    set_command_catalog,
)


class _DummyKeys:
    def __init__(self) -> None:
        self.ended = False
        self.source = "script"
        self.ser = None

    def end(self) -> None:
        self.ended = True


class _DummyCamera:
    def __init__(self, frame: np.ndarray | None = None) -> None:
        self._frame = frame

    def readFrame(self) -> np.ndarray | None:
        return self._frame


@pytest.fixture(autouse=True)
def _reset_catalog() -> Any:
    clear_command_catalog()
    yield
    clear_command_catalog()


def test_call_command_chains_python_and_image_commands_with_inputs() -> None:
    # Given: POKECON_INPUTS を持つ子コマンド群を登録する
    calls: list[tuple[str, Any]] = []

    class ChildCalc(PythonCommand):
        NAME = "ChildCalc"
        POKECON_INPUTS = [
            {
                "key": "count",
                "title": "回数",
                "kind": "int",
                "min": 1,
                "max": 10,
                "default": 2,
            }
        ]

        def do(self) -> None:
            calls.append(("calc", self.input_value("count")))

    class ChildImg(ImageProcPythonCommand):
        NAME = "ChildImg"

        def do(self) -> None:
            frame = self.camera.readFrame()
            calls.append(("img", None if frame is None else frame.shape))

    class ParentCmd(ImageProcPythonCommand):
        NAME = "ParentCmd"

        def do(self) -> None:
            self.call_command("ChildCalc")
            self.call_command("ChildCalc", inputs={"count": 5}, input_policy="fail")
            self.call_command("ChildImg")

    set_command_catalog([ChildCalc, ChildImg, ParentCmd])
    assert resolve_command_class("ChildCalc") is ChildCalc

    parent = ParentCmd(_DummyCamera(np.zeros((16, 24, 3), dtype=np.uint8)))
    parent.keys = _DummyKeys()
    parent._run_context = RunContext(command_name="ParentCmd")

    # When: 親コマンドを実行する
    parent.do()

    # Then: 両方のサブコマンドが指定引数・カメラ付きで実行され、report に記録される
    assert calls == [("calc", 2), ("calc", 5), ("img", (16, 24, 3))]
    assert not parent.keys.ended
    snap = parent._run_context.report.snapshot()
    events = [
        r["data"] for r in snap["records"] if r["data"].get("event") == "call_command"
    ]
    assert [e["command"] for e in events] == ["ChildCalc", "ChildCalc", "ChildImg"]
    assert all(e["status"] == "ok" for e in events)


def test_call_command_rejects_invalid_inputs_and_undeclared_args() -> None:
    class NoInputCmd(PythonCommand):
        NAME = "NoInputCmd"

        def do(self) -> None:
            pass

    class RequiredInputCmd(PythonCommand):
        NAME = "RequiredInputCmd"
        POKECON_INPUTS = [
            {"key": "times", "title": "回数", "kind": "int", "min": 1, "max": 10}
        ]

        def do(self) -> None:
            pass

    register_command_class(NoInputCmd)
    register_command_class(RequiredInputCmd)

    parent = NoInputCmd()
    parent.keys = _DummyKeys()

    with pytest.raises(ValueError, match="POKECON_INPUTS"):
        parent.call_command("NoInputCmd", inputs={"foo": 1})
    with pytest.raises(ValueError, match="解決できません"):
        parent.call_command("RequiredInputCmd", inputs={}, input_policy="fail")
    with pytest.raises(ValueError, match="解決できません"):
        parent.call_command("RequiredInputCmd", inputs={"unknown": 1})
    with pytest.raises(ValueError, match="見つかりません"):
        parent.call_command("MissingCmd")


def test_child_finish_keeps_parent_alive_and_keys_owned() -> None:
    # Given: 途中で self.finish() する子コマンド
    after_child: list[bool] = []

    class ChildFinish(PythonCommand):
        NAME = "ChildFinish"

        def do(self) -> None:
            self.finish()

    class ParentCmd(PythonCommand):
        NAME = "ParentCmd"

        def do(self) -> None:
            self.call_command("ChildFinish")
            after_child.append(self.alive)

    set_command_catalog([ChildFinish, ParentCmd])
    parent = ParentCmd()
    parent.keys = _DummyKeys()

    # When: 実行する
    parent.do()

    # Then: 親は生存継続し、keys.end() も呼ばれない
    assert after_child == [True]
    assert parent.alive is True
    assert parent.keys.ended is False


def test_parent_stop_and_watch_abort_propagate_from_child() -> None:
    class ChildStop(PythonCommand):
        NAME = "ChildStop"

        def do(self) -> None:
            # 親の停止要求をシミュレート
            self._stop_event.set()
            self.checkIfAlive()

    class ChildWatch(PythonCommand):
        NAME = "ChildWatch"

        def do(self) -> None:
            raise WatchTriggeredError("rule_hit", reason="安全停止テスト")

    class ParentCmd(PythonCommand):
        NAME = "ParentCmd"

        def do(self) -> None:
            pass

    set_command_catalog([ChildStop, ChildWatch, ParentCmd])
    parent = ParentCmd()
    parent.keys = _DummyKeys()
    parent._run_context = RunContext(command_name="ParentCmd")

    # When / Then: 親停止は StopThread として伝播する
    with pytest.raises(StopThread):
        parent.call_command("ChildStop")
    assert parent.keys.ended is False

    # When / Then: WatchTriggeredError も親へ伝播し、report に error が残る
    parent2 = ParentCmd()
    parent2.keys = _DummyKeys()
    parent2._run_context = RunContext(command_name="ParentCmd")
    with pytest.raises(WatchTriggeredError, match="安全停止テスト"):
        parent2.call_command("ChildWatch")
    recs = parent2._run_context.report.snapshot()["records"]
    assert recs and recs[-1]["data"]["status"] == "error"


def test_call_command_enforces_recursion_limit() -> None:
    class LoopCmd(PythonCommand):
        NAME = "LoopCmd"

        def do(self) -> None:
            self.call_command("LoopCmd")

    register_command_class(LoopCmd)
    parent = LoopCmd()
    parent.keys = _DummyKeys()

    with pytest.raises(RuntimeError, match="上限"):
        parent.call_command("LoopCmd")


def test_use_caches_per_class_fresh_recreates_and_clears_on_cleanup() -> None:
    # Given: 状態を持つ子画像処理コマンド
    created: list[int] = []

    class HelperCmd(ImageProcPythonCommand):
        NAME = "HelperCmd"

        def __init__(self, cam: Any, gui: Any = None) -> None:
            super().__init__(cam, gui)
            created.append(len(created) + 1)
            self.counter = 0

        def do(self) -> None:
            pass

        def bump(self) -> int:
            self.counter += 1
            return self.counter

    class ParentCmd(ImageProcPythonCommand):
        NAME = "ParentCmd"

        def do(self) -> None:
            pass

    parent = ParentCmd(_DummyCamera(np.zeros((16, 24, 3), dtype=np.uint8)))
    parent.keys = _DummyKeys()
    parent.input_source = "script"

    # When: 同じ実行内で use() を複数回呼ぶ
    h1 = parent.use(HelperCmd)
    h2 = parent.use(HelperCmd)
    assert h1 is h2
    assert h1.bump() == 1
    assert h2.bump() == 2
    assert h1.keys is parent.keys
    assert h1._stop_event is parent._stop_event
    assert h1._resume_event is parent._resume_event
    assert h1.input_source == "script"

    # When: fresh=True を指定する
    h3 = parent.use(HelperCmd, fresh=True)
    assert h3 is not h1
    assert h3.counter == 0
    assert len(created) == 2

    # When: 子コマンドの後始末を呼んでも親の keys は閉じられない
    h3._cleanup()
    assert parent.keys.ended is False

    # When: 親の _cleanup() が走るとキャッシュが破棄され、共有 keys が解放される
    keys_ref = parent.keys
    parent._cleanup()
    assert parent._sub_command_cache == {}
    assert keys_ref.ended is True
    assert parent.keys is None


def test_use_propagates_parent_stop_and_rejects_invalid_calls() -> None:
    class ImgChild(ImageProcPythonCommand):
        NAME = "ImgChild"

        def do(self) -> None:
            pass

    class PlainParent(PythonCommand):
        NAME = "PlainParent"

        def do(self) -> None:
            pass

    plain = PlainParent()
    plain.keys = _DummyKeys()

    # カメラなし親から ImageProcPythonCommand を呼ぶと TypeError
    with pytest.raises(TypeError, match="カメラ付き"):
        plain.use(ImgChild)

    # 非 PythonCommand は TypeError
    with pytest.raises(TypeError, match="サブクラス"):
        plain.use(int)

    # 親の停止要求は use() 取得済み子コマンドの checkIfAlive に伝播する
    class PlainChild(PythonCommand):
        NAME = "PlainChild"

        def do(self) -> None:
            pass

    child = plain.use(PlainChild)
    plain._stop_event.set()
    with pytest.raises(StopThread):
        child.checkIfAlive()
