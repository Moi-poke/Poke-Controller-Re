"""Phase 2: ext 互換コア API（holdChange / 2画面出力 / dialogue desc / Discord・LINE）の単体検査.

実機・カメラ不要。Tk ダイアログ・Discord PNG エンコード・LogPane 消去順序まで実経路で通す。
"""

from __future__ import annotations

import io
import queue
import sys
import tkinter as tk
import tkinter.ttk as ttk
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from Commands.Keys import Button, Direction, KeyPress
from Commands.PythonCommandBase import ImageProcPythonCommand, PythonCommand
from PIL import Image
from pokecon.app import DiscordNotify
from pokecon.domain.log_model import LogClearCommand
from pokecon.ui import LogPane, command_dialog as D


class _DummySender:
    """KeyPress 用の最小送信口（行だけ記録）。"""

    def __init__(self) -> None:
        self.rows: list[str] = []

    def writeRow(self, row: str, is_show: bool = True) -> None:
        _ = is_show
        self.rows.append(row)


class _TextCmd(PythonCommand):
    def __init__(self) -> None:
        super().__init__()
        self.waits: list[float] = []
        self.ser = _DummySender()
        self.keys = KeyPress(self.ser)

    def do(self) -> None:
        pass

    def wait(self, wait: float = 0.0) -> None:
        self.waits.append(float(wait))


class _FakeCam:
    def __init__(self, frame: np.ndarray) -> None:
        self._frame = frame

    def readFrame(self, copy: bool = False) -> np.ndarray:
        return self._frame.copy() if copy else self._frame


class _ImageCmd(ImageProcPythonCommand):
    def do(self) -> None:
        pass


# ---------------------------------------------------------------------------
# holdChange
# ---------------------------------------------------------------------------


def test_hold_change_swaps_only_diff_and_clears_on_empty() -> None:
    cmd = _TextCmd()
    cmd.hold([Button.A, Button.B], wait=0.05)
    assert cmd.keys.holdButton == [Button.A, Button.B]

    released: list[Any] = []
    held: list[Any] = []
    orig_hold = cmd.keys.hold
    orig_hold_end = cmd.keys.holdEnd

    def spy_hold(btns: Any) -> None:
        held.append(list(btns) if isinstance(btns, list) else [btns])
        orig_hold(btns)

    def spy_hold_end(btns: Any) -> None:
        released.append(list(btns) if isinstance(btns, list) else [btns])
        orig_hold_end(btns)

    cmd.keys.hold = spy_hold
    cmd.keys.holdEnd = spy_hold_end

    # A を離し、B は維持したまま X を追加
    cmd.holdChange([Button.B, Button.X], wait=0.2)
    assert released == [[Button.A]]
    assert held == [[Button.X]]
    assert cmd.keys.holdButton == [Button.B, Button.X]
    assert cmd.waits[-1] == pytest.approx(0.2)

    # 単一要素（リストでない）で Direction へ切替
    cmd.holdChange(Direction.UP, wait=0.1)
    assert cmd.keys.holdButton == [Direction.UP]

    # 空リスト / None で全解除
    cmd.holdChange([], wait=0.0)
    assert cmd.keys.holdButton == []
    cmd.hold(Button.Y, wait=0.0)
    cmd.holdChange(None, wait=0.0)
    assert cmd.keys.holdButton == []


# ---------------------------------------------------------------------------
# 2 画面出力（print_t1/t2/t/s/ts と b 系）
# ---------------------------------------------------------------------------


def _drain_all(q: queue.Queue[Any]) -> list[Any]:
    out: list[Any] = []
    while True:
        try:
            out.append(q.get_nowait())
        except queue.Empty:
            break
    return out


def test_print_routing_and_modes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    stream_q: queue.Queue[Any] = queue.Queue()
    pins_q: queue.Queue[Any] = queue.Queue()
    monkeypatch.setattr(LogPane, "text_queue", stream_q)

    cmd = _TextCmd()
    cmd.sub_log_queue = pins_q

    cmd.print_t1("out1")
    cmd.print_s("out_s")
    cmd.print_ts("out_ts")
    captured = capsys.readouterr().out
    assert captured == "out1\nout_s\nout_ts\n"

    cmd.print_t2("pin1", "ok", sep=":")
    cmd.print_t("pin2")
    assert _drain_all(pins_q) == ["pin1:ok\n", "pin2\n"]

    # t1b: 'w' は stream クリア後に stdout 出力、'd' はクリアのみ
    cmd.print_t1b("w", "fresh1")
    cmd.print_tbs("d", "ignored")
    assert _drain_all(stream_q) == [
        LogClearCommand(target="stream"),
        LogClearCommand(target="stream"),
    ]
    assert capsys.readouterr().out == "fresh1\n"

    # t2b / tb: 'w' は pins クリア後に sub_log_queue へ出力、'd' はクリアのみ
    cmd.print_t2b("w", "fresh2")
    cmd.print_tb("a", "appended")
    cmd.print_tb("d", "ignored")
    assert _drain_all(pins_q) == [
        LogClearCommand(target="pins"),
        "fresh2\n",
        "appended\n",
        LogClearCommand(target="pins"),
    ]

    with pytest.raises(ValueError, match="モード"):
        cmd.print_t1b("x", "bad")


def test_flush_queue_honors_clear_command_order(tk_root: tk.Tk) -> None:
    """LogPane.flushQueue が消去命令の前後順序を守ること."""
    area = tk.Text(tk_root)
    try:
        q: queue.Queue[Any] = queue.Queue()
        q.put("old line\n")
        q.put(LogClearCommand(target="stream"))
        q.put("new line\n")
        LogPane.flushQueue(q, area)
        assert area.get("1.0", "end-1c") == "new line\n"
    finally:
        area.destroy()


# ---------------------------------------------------------------------------
# dialogue / dialogue6widget の desc 互換と既存位置引数互換
# ---------------------------------------------------------------------------


def test_dialogue_positional_need_and_desc_forwarding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Any, type, int, str | None]] = []

    def fake_run(
        self: Any,
        title: str,
        message: Any,
        need: type,
        mode: int,
        desc: str | None = None,
    ) -> Any:
        _ = self
        calls.append((title, message, need, mode, desc))
        return {} if need is dict else []

    monkeypatch.setattr(D.DialogMixin, "_runDialogue", fake_run)
    cmd = _TextCmd()

    # 既存 Re: 形式（第3位置引数に type）
    cmd.dialogue("T1", ["A"], dict)
    cmd.dialogue6widget("T2", [["Entry", "A", "1"]], dict)
    # ext 形式（位置引数 desc / キーワード desc）
    cmd.dialogue("T3", ["A"], "説明3", dict)
    cmd.dialogue6widget("T4", [["Entry", "A", "1"]], desc="説明4", need=dict)

    assert calls == [
        ("T1", ["A"], dict, 0, None),
        ("T2", [["Entry", "A", "1"]], dict, 1, None),
        ("T3", ["A"], dict, 0, "説明3"),
        ("T4", [["Entry", "A", "1"]], dict, 1, "説明4"),
    ]


def test_pokecon_dialogue_renders_desc_label_and_returns_value(
    tk_root: tk.Tk,
) -> None:
    """実 Tk で desc ラベルが描画され、OK で値が返る."""
    captured: dict[str, Any] = {}
    top = tk.Toplevel(tk_root)
    after_id: str | None = None

    def auto_ok() -> None:
        nonlocal after_id
        after_id = None
        if not top.winfo_exists():
            return
        labels: list[str] = []
        buttons: dict[str, Any] = {}

        def walk(widget: tk.Misc) -> None:
            for child in widget.winfo_children():
                if isinstance(child, (tk.Label, ttk.Label)):
                    labels.append(str(child.cget("text")))
                if isinstance(child, ttk.Button):
                    buttons[str(child.cget("text"))] = child
                walk(child)

        walk(top)
        if "OK" not in buttons:
            after_id = tk_root.after(10, auto_ok)
            return
        captured["labels"] = labels
        buttons["OK"].invoke()

    try:
        after_id = tk_root.after(20, auto_ok)
        dlg = D.PokeConDialogue(
            top,
            "設定",
            [["Entry", "回数", "5"]],
            mode=1,
            desc="実行回数を入力してください",
        )
        assert dlg.ret_value(dict) == {"回数": "5"}
        assert "実行回数を入力してください" in captured["labels"]
    finally:
        if after_id is not None:
            try:
                tk_root.after_cancel(after_id)
            except tk.TclError:
                pass
        try:
            if top.winfo_exists():
                top.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# Discord keys / crop_fmt / crop 拡張と LINE 互換スタブ
# ---------------------------------------------------------------------------


def test_discord_text_keys_and_image_crop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(DiscordNotify, "BASE_DIR", str(tmp_path))
    frame = np.zeros((100, 120, 3), dtype=np.uint8)
    frame[20:50, 10:50] = (10, 200, 30)  # BGR

    cmd = _ImageCmd(_FakeCam(frame))
    cmd.Discord = DiscordNotify.Discord_Notify(camera=cmd.camera)
    cmd.Discord.webhooks = [
        {"name": "default", "url": "https://example.invalid/default"},
        {"name": "shiny", "url": "https://example.invalid/shiny"},
    ]

    sent: list[dict[str, Any]] = []

    class FakeRequests:
        @staticmethod
        def post(url: str, **kwargs: Any) -> Any:
            sent.append({"url": url, "kwargs": kwargs})
            return SimpleNamespace(status_code=204)

    monkeypatch.setitem(sys.modules, "requests", FakeRequests)

    # keys が Webhook 名と一致すればそちらへ送信
    assert cmd.discord_text("found!", keys="shiny") is True
    assert sent[-1]["url"] == "https://example.invalid/shiny"
    assert sent[-1]["kwargs"]["files"] == {}

    # crop_fmt=2 で [10, 20, 40, 30] 切り抜き送信
    assert (
        cmd.discord_image(
            "crop shot",
            crop_fmt=2,
            crop=[10, 20, 40, 30],
            keys="shiny",
        )
        is True
    )
    assert sent[-1]["url"] == "https://example.invalid/shiny"
    file_tuple = sent[-1]["kwargs"]["files"]["file"]
    img = Image.open(io.BytesIO(file_tuple[1]))
    assert img.size == (40, 30)
    # BGR (10, 200, 30) -> RGB (30, 200, 10)
    assert img.getpixel((0, 0)) == (30, 200, 10)


def test_line_stubs_do_not_crash_and_validate_crop() -> None:
    cmd = _ImageCmd(_FakeCam(np.zeros((40, 40, 3), dtype=np.uint8)))
    assert cmd.LINE_text("色違いが出ました") is False
    assert cmd.LINE_image("画像通知", crop_fmt=2, crop=[0, 0, 10, 10]) is False
    with pytest.raises(ValueError, match="crop_fmt"):
        cmd.LINE_image("bad", crop_fmt=99, crop=[0, 0, 10, 10])
