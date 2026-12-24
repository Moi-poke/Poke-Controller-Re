---
name: gui-probe
description: Poke-Controller Re: (v0.1.0+) の tkinter GUI を、実機シリアル/キャプチャボードを掴まずに起動してスクリーンショットとウィジェット geometry を .tmp/gui-probe/ に保存する手順。4 タブ構成（▶ コマンド / 🎮 操作 / 🔌 接続 / ⚙ 機器）、ライト/ダークテーマ、コンパクト表示、ラベル、ツールチップ、スクロールバーの実画面確認に使う。Windows のデスクトップセッション専用。
---

# GUI probe

「実画面を確認したい」「スクショで見せて」と言われたとき、または UI のレイアウト・テーマ・表示条件を変えたときに使う。ヘッドレスでは確認できない見た目だけを対象にする。

## 手順

1. 既存の個人設定（`SerialController/settings.ini`）はコピーせず、`profile="probe"` 用の最小設定または未生成状態（既定値自動生成）を使う。テーマや表示条件を変えたい場合だけ `SerialController/settings.probe.ini` に必要なキーを書く（`settings*.ini` は終了時・変更時に上書きされるため、実プロファイルは絶対に使わない）。
2. 実機 COM ポート・実カメラを掴まないよう、`PokeControllerApp` 生成前に以下 2 つを空リスト関数へ差し替える。
   - `WindowUtils.listComPorts = lambda: []`（実 COM ポートへのフォールバック防止）
   - `camera_panel.list_video_input_devices = lambda: []`（`camera_dic` が `{0: "Disable"}` になり実キャプチャボードを開かない）
3. `.tmp/gui-probe/probe.py` を作る（下の雛形）。出力先は `.tmp/gui-probe/<時刻>/`。`%TEMP%` は環境により venv の Python から書けない場合があるためリポジトリ内 `.tmp/` を使う（gitignore 済み）。
4. 実行する。
   - Windows PowerShell:
     ```powershell
     $env:PYTHONUTF8 = '1'
     $p = Start-Process uv -ArgumentList 'run','--frozen','python','.tmp/gui-probe/probe.py' -PassThru -NoNewWindow
     if (-not $p.WaitForExit(20000)) { $p.Kill() }
     ```
   - Git Bash:
     ```bash
     PYTHONUTF8=1 timeout 20 uv run --frozen python .tmp/gui-probe/probe.py || true
     ```
   タイムアウトや非ゼロ終了でも `report.json` と `*.png` が揃っていれば撮影自体は成功している。終了コードだけで判断しない。
5. 最新の `.tmp/gui-probe/*/` を開き、`report.json` の `geometry` / `title` / `shots` と各 PNG 画像を確認する。崩れ（文字切れ、重なり、コントラスト不足、不要なスクロールバー、英語のままの表示、ツールチップの実装メモ）を、画像ファイル名と座標・相対位置つきで報告する。
6. 後片付けとして `SerialController/settings.probe.ini` を消す。`.tmp/gui-probe/` はコミットしない。

## 雛形（v0.1.0 4 タブ・テーマ・コンパクト対応）

```python
import ctypes
import json
import os
import sys
import time
from pathlib import Path

ctypes.windll.user32.SetProcessDPIAware()
BASE = Path(__file__).resolve().parents[2]
SC = BASE / "SerialController"
sys.path.insert(0, str(SC))
os.chdir(SC)

from PIL import ImageGrab
from pokecon.ui import WindowUtils, camera_panel

# 実ポート・実キャプチャボードへのフォールバックを確実に抑止する
WindowUtils.listComPorts = lambda: []
camera_panel.list_video_input_devices = lambda: []

from pokecon.app.Window import PokeControllerApp

outdir = BASE / ".tmp" / "gui-probe" / time.strftime("%Y%m%d-%H%M%S")
outdir.mkdir(parents=True, exist_ok=True)

app = PokeControllerApp(profile="probe")
root = app.root


def pump(steps: int = 8, delay: float = 0.05) -> None:
    for _ in range(steps):
        root.update_idletasks()
        root.update()
        time.sleep(delay)


def snap(name: str) -> dict[str, object]:
    pump(6, 0.05)
    x, y = root.winfo_rootx(), root.winfo_rooty()
    w, h = root.winfo_width(), root.winfo_height()
    shot = outdir / f"{name}.png"
    ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).save(shot)
    return {"name": name, "shot": str(shot), "geometry": [x, y, w, h], "title": root.title()}


pump(15, 0.08)
shots = []
# 必要な観点だけ有効化する（4 タブ: run / control / connect / device）
for tab in ("run", "control", "connect", "device"):
    app.select_tab(tab)
    shots.append(snap(f"light_{tab}"))

# ダークテーマ・コンパクト表示を確認したい場合
app.set_theme("dark")
app.select_tab("run")
shots.append(snap("dark_run"))

# コンパクト表示を確認する場合:
# app.toggle_compact_mode()
# shots.append(snap("dark_compact"))

(outdir / "report.json").write_text(
    json.dumps({"shots": shots}, ensure_ascii=False, indent=2),
    encoding="utf-8",
)
os._exit(0)
```

`print` は GUI のログ欄へリダイレクトされて標準出力へ出ないため、結果は `report.json` に書く。

## 落とし穴

- **カメラ無効化に `camera_id = 99` を使わない**: 現行 `device_service.resolve_camera_selection()` は範囲外 ID を `0` へ丸めて実カメラ 0 を開く。また個人 `settings.ini` をコピーすると `camera_key` で実ボードに一致してしまう。必ず `camera_panel.list_video_input_devices = lambda: []` で `Disable` へ落とす。
- **終了方法**: `app.exit()` は確認ダイアログを出すため probe では呼ばない。`root.destroy()` はカメラ/音声スレッドで待機することがあるため、撮影後は `os._exit(0)` で終える。
- **COM ポートのフォールバック**: `WindowUtils.listComPorts` を空にしないと、先頭の実ポートへフォールバック接続する恐れがある。必ず `PokeControllerApp` 生成前に差し替える。
- **個人設定の保護**: `PokeControllerApp` は起動・操作時に `settings.<profile>.ini` を保存する。必ず専用プロファイル `probe` を使い、完了後に `SerialController/settings.probe.ini` を削除する。
- **画像だけでは判定できないもの**: ホバー中のツールチップ、キーボードフォーカス、実機の入出力、Win32 GDI 仮想コンソールの高速スクロール体感は「未確認」と明記する。
