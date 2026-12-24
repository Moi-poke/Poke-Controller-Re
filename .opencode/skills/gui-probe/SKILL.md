---
name: gui-probe
description: Poke-Controller Re: (v0.1.0+) の tkinter GUI を、実機シリアル/キャプチャボードを掴まずに起動してスクリーンショットとウィジェット geometry・クリッピング警告を .tmp/gui-probe/ に保存する手順。4 タブ構成（▶ コマンド / 🎮 操作 / 🔌 接続 / ⚙ 機器）、ライト/ダークテーマ、コンパクト表示、ラベル、スクロールバーの実画面確認に使う。Windows のデスクトップセッション専用。
---

# GUI probe

「実画面を確認したい」「スクショで見せて」と言われたとき、または UI のレイアウト・テーマ・表示条件を変えたときに使う。ヘッドレスでは確認できない見た目だけを対象にする。

常設 CLI [`tools/probes/gui_probe.py`](../../../tools/probes/gui_probe.py) が、実 COM ポート／実カメラの抑止、`profile="probe"` の固定、`settings.probe.ini` / `pokecon.probe.lock` の自動削除、タイムアウト強制終了を内蔵している。毎回一時スクリプトを書き直さない。

## 手順

1. リポジトリルートで常設 CLI を実行する（`task` が使える場合は `task gui-probe -- ...`）。
   ```powershell
   # 基本（4 タブ・ライトテーマ）
   task gui-probe -- --json

   # テーマ・コンパクト・サイズ指定の例
   task gui-probe -- --tabs run,control,connect,device --themes light,dark --compact --size 1280x720 --json
   ```
   `task` が無い環境:
   ```powershell
   uv run --frozen python tools/probes/gui_probe.py --tabs run,control,connect,device --themes light,dark --json
   ```
2. 標準出力の JSON（および `.tmp/gui-probe/<日時>/report.json`）を確認する。
   - `shots[].warnings` に `clipped_width` / `clipped_height` が出ているショットを優先的に確認する。
   - `shots[].path` の PNG 画像を開き、文字切れ・重なり・コントラスト不足・不要なスクロールバー・英語のままの表示を目視確認する。
3. 問題があれば、画像ファイル名・ウィンドウ `geometry`・崩れの座標または相対位置を添えて報告する。
4. `.tmp/gui-probe/` は gitignore 済みなのでコミットしない。`SerialController/settings.probe.ini` は CLI が自動削除するが、万一残っていれば消す。

## 主なオプション

| オプション | 既定値 | 用途 |
|---|---|---|
| `--tabs` | `run,control,connect,device` | 撮影対象タブ（カンマ区切り） |
| `--themes` | `light` | 撮影対象テーマ（`light,dark`） |
| `--compact` | 無効 | 各テーマでコンパクト表示ショットも追加撮影 |
| `--size` | 既定サイズ | ウィンドウサイズ指定（例: `1280x720`） |
| `--timeout` | `20.0` | ハング時の強制終了タイムアウト秒（終了コード 124） |
| `--outdir` | `.tmp/gui-probe/<日時>` | 出力先ディレクトリ |
| `--json` | 無効 | 結果サマリを JSON 形式で標準出力へ出力 |

## 確認範囲の境界

- **画像だけでは判定できないもの**: ホバー中のツールチップ、キーボードフォーカス、実機の入出力、Win32 GDI 仮想コンソールの高速スクロール体感は「未確認」と明記し、推測で「問題なし」と書かない。
- **個人設定の保護**: 実プロファイル（`settings.ini` 等）は一切読み書きしない。
