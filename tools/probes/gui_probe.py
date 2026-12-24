#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gui_probe.py - 実機シリアル/カメラを掴まずに PokeCon GUI を撮影・診断する常設 CLI。

使い方:
    uv run --frozen python tools/probes/gui_probe.py --json
    uv run --frozen python tools/probes/gui_probe.py --tabs run,control --themes light,dark --compact --json

安全ガード:
  - PokeControllerApp 生成前に WindowUtils.listComPorts / camera_panel.list_video_input_devices を
    空リストへ差し替え、実 COM ポートおよび実キャプチャボードを絶対に開かない。
  - 専用プロファイル "probe" のみを使用し、終了時・タイムアウト時に
    SerialController/settings.probe.ini と SerialController/pokecon.probe.lock を削除する。
  - GUI 起動時に sys.stdout がログ欄へリダイレクトされるため、元の stdout を退避して
    --json 出力を確実に標準出力へ返す。
"""

from __future__ import annotations

import argparse
import atexit
import ctypes
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

# PokeControllerApp が sys.stdout を LogPane へリダイレクトする前に実 stdout を保持する。
_REAL_STDOUT = sys.stdout
_REAL_STDERR = sys.stderr
# --json 出力の stdout に pygame バナーが混ざるのを防ぐ。
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

ROOT = Path(__file__).resolve().parents[2]
SC_DIR = ROOT / "SerialController"
if str(SC_DIR) not in sys.path:
    sys.path.insert(0, str(SC_DIR))

VALID_TABS: tuple[str, ...] = ("run", "control", "connect", "device")
VALID_THEMES: tuple[str, ...] = ("light", "dark")
PROBE_PROFILE = "probe"
MAX_WARNINGS_PER_SHOT = 25


def _parse_csv(raw: str, valid: tuple[str, ...], label: str) -> list[str]:
    """カンマ区切り文字列を検証し、順序を保って重複除去する。"""
    items: list[str] = []
    for part in raw.split(","):
        token = part.strip().lower()
        if not token:
            continue
        if token not in valid:
            choices = ", ".join(valid)
            raise argparse.ArgumentTypeError(
                f"{label} に未対応の値があります: {token!r}（有効値: {choices}）"
            )
        if token not in items:
            items.append(token)
    if not items:
        raise argparse.ArgumentTypeError(f"{label} は 1 件以上指定してください")
    return items


def _parse_size(raw: str) -> tuple[int, int]:
    """'1280x720' 形式のサイズ文字列を (width, height) に変換する。"""
    parts = raw.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(
            "size は WxH 形式で指定してください（例: 1280x720）"
        )
    try:
        w, h = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "size の幅・高さは整数で指定してください"
        ) from exc
    if w < 320 or h < 240:
        raise argparse.ArgumentTypeError("size は 320x240 以上で指定してください")
    return (w, h)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gui_probe.py",
        description="実機を掴まずに Poke-Controller Re: の実画面を撮影・診断する",
    )
    parser.add_argument(
        "--tabs",
        default="run,control,connect,device",
        help="撮影するタブ（カンマ区切り: run,control,connect,device）",
    )
    parser.add_argument(
        "--themes",
        default="light",
        help="撮影するテーマ（カンマ区切り: light,dark）",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="各テーマでコンパクト表示ショットも追加撮影する",
    )
    parser.add_argument(
        "--size",
        default=None,
        help="ウィンドウサイズ指定（例: 1280x720）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="強制終了までの上限秒数（既定: 20.0）",
    )
    parser.add_argument(
        "--outdir",
        default=None,
        help="出力ディレクトリ（省略時は .tmp/gui-probe/<日時>）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="結果サマリを JSON 形式で標準出力へ出す",
    )
    return parser


def _cleanup_probe_files() -> None:
    """probe 専用プロファイルの設定・ロックファイルを確実に削除する。"""
    for filename in (f"settings.{PROBE_PROFILE}.ini", f"pokecon.{PROBE_PROFILE}.lock"):
        target = SC_DIR / filename
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


def _collect_layout_warnings(root: Any) -> list[dict[str, Any]]:
    """表示中ウィジェットのクリッピング候補（req > actual）を機械検出する。"""
    warnings: list[dict[str, Any]] = []
    stack: list[Any] = [root]
    while stack and len(warnings) < MAX_WARNINGS_PER_SHOT:
        widget = stack.pop()
        try:
            children = list(widget.winfo_children())
        except Exception:
            children = []
        stack.extend(reversed(children))
        if widget is root:
            continue
        try:
            if not widget.winfo_ismapped():
                continue
            cls = str(widget.winfo_class())
            # テキスト・ラベル・ボタン等の見切れが出やすい部品に絞る
            if cls not in {
                "Label",
                "TLabel",
                "Button",
                "TButton",
                "Checkbutton",
                "TCheckbutton",
                "Radiobutton",
                "TRadiobutton",
                "Menubutton",
                "TMenubutton",
            }:
                continue
            actual_w = int(widget.winfo_width())
            req_w = int(widget.winfo_reqwidth())
            actual_h = int(widget.winfo_height())
            req_h = int(widget.winfo_reqheight())
            if actual_w > 1 and req_w > actual_w + 4:
                text_val = ""
                try:
                    text_val = str(widget.cget("text"))[:40]
                except Exception:
                    pass
                warnings.append(
                    {
                        "kind": "clipped_width",
                        "class": cls,
                        "widget": str(widget),
                        "text": text_val,
                        "req_w": req_w,
                        "actual_w": actual_w,
                    }
                )
            elif actual_h > 1 and req_h > actual_h + 4:
                text_val = ""
                try:
                    text_val = str(widget.cget("text"))[:40]
                except Exception:
                    pass
                warnings.append(
                    {
                        "kind": "clipped_height",
                        "class": cls,
                        "widget": str(widget),
                        "text": text_val,
                        "req_h": req_h,
                        "actual_h": actual_h,
                    }
                )
        except Exception:
            continue
    return warnings


def _emit_output(payload: dict[str, Any], as_json: bool) -> None:
    """元の標準出力へ結果を書き出す。"""
    if as_json:
        _REAL_STDOUT.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        outdir = payload.get("outdir", "")
        shots = payload.get("shots", [])
        _REAL_STDOUT.write(f"gui_probe 完了: {outdir} ({len(shots)} shots)\n")
        for shot in shots:
            warn_count = len(shot.get("warnings", []))
            _REAL_STDOUT.write(
                f"  - {shot['name']}: {shot['path']} geometry={shot['geometry']} warnings={warn_count}\n"
            )
    _REAL_STDOUT.flush()


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        tabs = _parse_csv(args.tabs, VALID_TABS, "--tabs")
        themes = _parse_csv(args.themes, VALID_THEMES, "--themes")
        size = _parse_size(args.size) if args.size else None
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))

    if args.timeout <= 0:
        parser.error("--timeout は正の秒数で指定してください")

    if os.name == "nt":
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    outdir = (
        Path(args.outdir)
        if args.outdir
        else ROOT / ".tmp" / "gui-probe" / time.strftime("%Y%m%d-%H%M%S")
    )
    if not outdir.is_absolute():
        outdir = (ROOT / outdir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)

    # 事前に残骸を掃除し、終了・タイムアウト時にも必ず消す
    _cleanup_probe_files()
    atexit.register(_cleanup_probe_files)

    def _on_timeout() -> None:
        _cleanup_probe_files()
        msg = json.dumps(
            {
                "ok": False,
                "error": f"timeout ({args.timeout}s) に達したため強制終了しました",
                "outdir": str(outdir),
            },
            ensure_ascii=False,
        )
        try:
            _REAL_STDERR.write(msg + "\n")
            _REAL_STDERR.flush()
        except Exception:
            pass
        os._exit(124)

    watchdog = threading.Timer(args.timeout, _on_timeout)
    watchdog.daemon = True
    watchdog.start()

    os.chdir(SC_DIR)

    from PIL import ImageGrab
    from pokecon.ui import WindowUtils, camera_panel

    # 実 COM ポート・実キャプチャボードへのフォールバックを確実に抑止する
    WindowUtils.listComPorts = lambda: []
    camera_panel.list_video_input_devices = lambda: []

    from pokecon.app.Window import PokeControllerApp

    app = PokeControllerApp(profile=PROBE_PROFILE)
    root = app.root

    if size is not None:
        root.geometry(f"{size[0]}x{size[1]}")

    def pump(steps: int = 8, delay: float = 0.05) -> None:
        for _ in range(steps):
            root.update_idletasks()
            root.update()
            time.sleep(delay)

    def snap(name: str) -> dict[str, Any]:
        pump(6, 0.05)
        x, y = int(root.winfo_rootx()), int(root.winfo_rooty())
        w, h = int(root.winfo_width()), int(root.winfo_height())
        shot_path = outdir / f"{name}.png"
        ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).save(shot_path)
        try:
            rel_shot = shot_path.relative_to(ROOT).as_posix()
        except ValueError:
            rel_shot = str(shot_path)
        return {
            "name": name,
            "path": rel_shot,
            "geometry": [x, y, w, h],
            "title": str(root.title()),
            "warnings": _collect_layout_warnings(root),
        }

    pump(15, 0.08)
    shots: list[dict[str, Any]] = []

    for theme in themes:
        app.set_theme(theme)
        for tab in tabs:
            app.select_tab(tab)
            shots.append(snap(f"{theme}_{tab}"))
        if args.compact:
            app.toggle_compact_mode()
            shots.append(snap(f"{theme}_compact"))
            app.toggle_compact_mode()

    try:
        rel_outdir = outdir.relative_to(ROOT).as_posix()
    except ValueError:
        rel_outdir = str(outdir)

    report: dict[str, Any] = {
        "ok": True,
        "outdir": rel_outdir,
        "tabs": tabs,
        "themes": themes,
        "compact": bool(args.compact),
        "shots": shots,
    }
    (outdir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    watchdog.cancel()
    _cleanup_probe_files()
    _emit_output(report, as_json=bool(args.json))
    # root.destroy() は裏スレッド待ちでハングする恐れがあるため即終了する
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
