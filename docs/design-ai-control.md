# AI 操作効率化 設計書（Phase 1 / Phase 2）

Poke-Controller Re: に対する AI エージェントの操作（開発・検証・起動中アプリの観測）を、画面クリックや毎回の一時スクリプト生成に頼らず、再現性の高い CLI とローカル API で行えるようにするための設計書である。

## 設計方針と層境界

既存のゲート（`task bounds` / `task api` / `task userapi` / `task docs`）および [`docs/AI_AUTOMATION.md`](AI_AUTOMATION.md) の「本体へ LLM や重い外部依存を混ぜない」方針を維持する。

- **依存方向**:
  - `pokecon/domain/`: `tkinter` / `pygubu` / `app` / `ui` / `runtime` / `Commands` 禁止（純粋データ型・検証・プロトコル）。
  - `pokecon/runtime/`: `tkinter` / `pygubu` / `ui` / `app` / `Commands` 禁止（`domain` のみ参照可）。
  - `pokecon/app/`: `domain` / `runtime` / `ui` の組み立て。
- **共通規約**: 相対 import 禁止、`cv2.imread`/`imwrite` 直呼び禁止（`Camera.imread`/`imwrite` 経由）、テキスト I/O は `encoding="utf-8"` 明示、`tools/` も `ruff` / `mypy` 完全準拠。
- **凍結契約**: `Commands.*` 公開面と `settings*.ini` の既存書式は変更しない。

---

## Phase 1: 開発・検証 AI の即効ブースト（実装済み）

### 1.1 `tools/probes/gui_probe.py` の常設 CLI 化

従来 [`.opencode/skills/gui-probe/SKILL.md`](../.opencode/skills/gui-probe/SKILL.md) で都度生成していた一時スクリプトを常設 CLI へ昇格し、スキル側は「呼び方と判断基準」だけの薄いアダプタにする。

- **配置**: [`tools/probes/gui_probe.py`](../tools/probes/gui_probe.py)（`probes/` 配下のため `pytest` 非収集、`ruff` / `mypy` 対象）
- **主なオプション**:
  - `--tabs run,control,connect,device`: 撮影対象タブ（カンマ区切り）
  - `--themes light,dark`: 撮影対象テーマ（カンマ区切り）
  - `--compact`: コンパクト表示ショットを追加撮影
  - `--size WxH`: ウィンドウサイズ指定（例: `1280x720`）
  - `--timeout SEC`: 強制終了タイムアウト秒（既定 `20`）
  - `--outdir DIR`: 出力先（既定 `.tmp/gui-probe/<YYYYMMDD-HHMMSS>`）
  - `--json`: 結果 JSON を元の標準出力へ出力（`PokeControllerApp` の `sys.stdout` リダイレクト前に確保）
- **内蔵安全ガード**:
  1. `PokeControllerApp` 生成前に `WindowUtils.listComPorts = lambda: []` と `camera_panel.list_video_input_devices = lambda: []` を強制適用し、実 COM ポート・実キャプチャボードを掴まない。
  2. 専用プロファイル `probe` 固定とし、終了時・タイムアウト時に `SerialController/settings.probe.ini` と `SerialController/pokecon.probe.lock` を自動削除する。
  3. 各ショットで表示中ウィジェット（`winfo_ismapped()`）の `winfo_reqwidth() > winfo_width() + 4` 等を検出し、`warnings` 配列として `report.json` および `--json` 出力に含める。

### 1.2 `taskfile.yml` の開発ループ高速化

- `task fast`: 静的ゲート 7 種（`lint` / `format --check` / `typecheck` / `bounds` / `userapi` / `api` / `docs`）を並列実行する高速ゲート。実装ループ中は `task fast` + `task test -- -k <expr>` を回し、最終確認で `task ci` を実行する。
- `task gui-probe`: `uv run --frozen python tools/probes/gui_probe.py {{.CLI_ARGS}}` の薄いラッパー。

### 1.3 `AGENTS.md` のマップ型スリム化

ルートの [`AGENTS.md`](../AGENTS.md) を「全タスク共通の憲法 ＋ サブシステムへのルーティング表」に絞り込み、モジュール固有の制約は以下へ再配置する。

- ドメイン固有制約（`Camera`・`Sender`/`Transport`・`RecoverableError`・旧互換経緯）→ [`SerialController/pokecon/domain/AGENTS.md`](../SerialController/pokecon/domain/AGENTS.md)
- UI 固有制約（`pynput` フォーカス限定・UI ラベル方針・`preview_pump` 解放順）→ [`SerialController/pokecon/ui/AGENTS.md`](../SerialController/pokecon/ui/AGENTS.md)
- 全体構成・Python バージョン運用方針 → [`docs/ARCHITECTURE.md`](ARCHITECTURE.md)

---

## Phase 2: オプトイン Local Control API（読み取り専用）＋ 自動ディスカバリ ＋ `tools/pokecon_ctl.py`

> 🚧 In-progress: 以下は Phase 2 の設計仕様であり、未実装である。

Phase 2 では副作用ゼロ（読み取り専用）のローカル制御口を追加し、Blockly エディタを開かなくても起動中アプリの状態・ログ・最新フレーム・画像判定結果を取得できるようにする。

### 2.1 モジュール配置と層分離

| 層 | パス | 責務 |
|---|---|---|
| `domain` | `SerialController/pokecon/domain/control_protocol.py` | エンドポイント型定義、ディスカバリ JSON スキーマ、トークン比較、フレーム出力パラメータ検証、スレッドセーフなログリングバッファ `ControlLogRing`（単調増加 `seq` 付き） |
| `runtime` | `SerialController/pokecon/runtime/control_discovery.py` | `SerialController/.runtime/control.<profile>.json` の原子的書込（`os.replace`）・削除・生存確認・stale ファイル掃除 |
| `runtime` | `SerialController/pokecon/runtime/control_server.py` | ループバック専用（`127.0.0.1`、OS 割当ポート、`SO_EXCLUSIVEADDRUSE`）の `ThreadingHTTPServer`。Bearer トークン検証・`Origin` 拒否、`ControlReadProvider` Protocol 経由の読み取り処理（Tk 非依存） |
| `runtime` | `SerialController/pokecon/runtime/control_client.py` | 標準ライブラリ `urllib.request`（リダイレクト禁止）のみの HTTP クライアント。`--profile` から `.runtime/` を自動解決 |
| `app` | `SerialController/pokecon/app/control_adapter.py` | `PokeControllerApp` / `AppController` から `ControlReadProvider` を実装（スレッドセーフ参照または `UiInbox` 経由） |
| `app` | `SerialController/pokecon/app/Window.py` | オプトイン引数 `--control-api` を追加し、起動／終了で `ControlServer` のライフサイクルを管理 |
| `ui` | `SerialController/pokecon/ui/LogPane.py` | `LogEntry` 投入時に `ControlLogRing.append(tab, entry)` を 1 行フック |
| `tools` | `tools/pokecon_ctl.py` | 統一 CLI（全サブコマンド `--json` 契約、終了コード `0`=成功 / `1`=失敗 / `2`=引数エラー） |

`.gitignore` には `SerialController/.runtime/` を追加する。

### 2.2 自動ディスカバリとセキュリティ

- **配置先**: `SerialController/.runtime/control.<profile>.json`（無指定プロファイルは `default`、プロファイル名は `sanitize_profile` で正規化）。
- **JSON スキーマ**:
  ```json
  {
    "version": 1,
    "pid": 12345,
    "profile": "switch1",
    "host": "127.0.0.1",
    "port": 54321,
    "token": "<secrets.token_urlsafe(32)>",
    "mode": "readonly",
    "started_at": "2026-12-24T13:05:00+09:00"
  }
  ```
- **防御境界**:
  - バインドは `127.0.0.1` 固定。POSIX 環境ではディスカバリファイルに `chmod 0o600` を適用（`os.name != "nt"` ガード）。
  - 全エンドポイントで `Authorization: Bearer <token>` を `hmac.compare_digest` 検証。ブラウザ経由の CSRF を防ぐため `Origin` ヘッダ付きリクエストは 403 で拒否。

### 2.3 読み取り専用エンドポイント

応答エンベロープは `{"ok": true, "data": ...}` / `{"ok": false, "error": {"code": "...", "message": "..."}}` に統一する。

| メソッド・パス | 主な入力 | 返却内容 |
|---|---|---|
| `GET /v1/health` | — | `version`, `profile`, `pid`, `mode`, `uptime_s` |
| `GET /v1/state` | — | 接続状態（`phase`, `port`, `transport`, `bcon_player_led`）、カメラ状態、実行中コマンド・`paused`、手動入力 ON/OFF |
| `GET /v1/commands` | `?tag=&q=` | 読込済み全コマンドの `name`, `kind`, `tags`, `inputs`（`POKECON_INPUTS`）, `file` |
| `GET /v1/logs` | `?tab=main\|problem\|input&since=0&limit=200` | `next_seq`, `dropped`, `entries`（`seq`, `ts`, `level`, `text`, `pin`） |
| `GET /v1/frame` | `?format=jpeg\|png&max_width=640&quality=80&crop=x1,y1,x2,y2` | 画像バイナリ（`X-Frame-Width`, `X-Frame-Height`, `X-Source-Width`, `X-Source-Height`, `X-Frame-Ts` ヘッダ付き） |
| `POST /v1/vision/eval` | `kind`（`template` / `hsv` / `gemini`）+ パラメータ | 既存認識器による数値・判定結果 JSON（生画像を AI へ渡さず判定可能） |

### 2.4 `tools/pokecon_ctl.py` 想定コマンド

- `instances --json`: 生存確認済みの稼働インスタンス一覧
- `state [--profile P] --json`: 稼働中状態スナップショット（1 件稼働時は `--profile` 省略可）
- `commands [--tag T] [--q Q] --json`: コマンド一覧
- `logs [--tab main|problem|input] [--since N] [--limit N] --json`: ログ差分取得
- `frame [--max-width 640] [--crop x1,y1,x2,y2] --out PATH --json`: 最新フレーム保存
- `vision template|hsv|gemini ... --json`: 最新フレームに対する認識評価

### 2.5 Phase 2 検証計画（ヘッドレス完結）

- `tests/test_control_protocol.py`: `ControlLogRing` の増分・溢れ、フレーム引数検証。
- `tests/test_control_discovery.py`: 原子的書込・stale PID 掃除・複数プロファイル分離。
- `tests/test_control_server.py`: ダミー `ControlReadProvider` での実ソケット検証（401 認証拒否、403 `Origin` 拒否、全エンドポイント正常系・異常系）。
- `tests/test_pokecon_ctl.py`: CLI の `--json` 契約と終了コード（0 / 1 / 2）。
- 全実装後に `task ci` を通過させる。
