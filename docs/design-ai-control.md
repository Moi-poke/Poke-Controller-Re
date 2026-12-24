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

## Phase 2: オプトイン Local Control API（読み取り専用）＋ 自動ディスカバリ ＋ `tools/pokecon_ctl.py`（実装済み）

Phase 2 では副作用ゼロ（読み取り専用）のローカル制御口を追加し、Blockly エディタを開かなくても起動中アプリの状態・ログ・最新フレーム・画像判定結果を取得できるようにしている。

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
| `GET /v1/frame` | `?format=jpeg\|png&max_width=640&quality=80&crop=x1,y1,x2,y2&diff_crop=1&diff_reset=1&diff_mode=auto\|bbox\|primary\|tile` | 画像バイナリ（`X-Frame-Width`, `X-Frame-Height`, `X-Source-Width`, `X-Source-Height`, `X-Frame-Ts`, `X-Camera-Opened`, `X-Frame-Blank`、差分時は `X-Diff-Crop`, `X-Diff-Mode`, `X-Diff-Ratio`, `X-Diff-Area-Ratio`, `X-Diff-Bbox`, `X-Diff-Regions`, `X-Diff-Tiles` ヘッダ付き） |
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

---

## Phase 3: 直接リアルタイム操作・コマンド制御 API ＆ 常駐 stdio MCP（実装済み）

起動中の PokeCon を AI から直接リアルタイム操作（ボタン・十字キー・左右スティック送出＋操作直後の画像同時取得）およびコマンド制御（`reload` / `run` / `stop`）するための層。HTTP Keep-Alive と常駐 stdio MCP サーバ（`tools/pokecon_mcp.py`）により、1 手ごとのプロセス起動・TCP 接続の遅延を排除する。

### 3.1 オプトイン境界と安全ガード

- `--control-api`（`mode: "readonly"`）は従来どおり読み取り専用を維持し、すべての書き込み・入力エンドポイントは `403 mode_readonly` で拒否する。
- `--control-api-write`（`mode: "readwrite"`）を指定した場合のみ、以下の 7 本を開放する。
- **所有者分離と調停統合**: 直接入力はすべて `Sender` へ `source="ai_control"` として投入し、`arbitration`（`human` モード時は `409 arbitration_rejected`）および live/legacy 送信経路と共存する。コマンド実行中や別の時間付き直接入力（`actions` / `hold` / `trajectory`）の実行中は `409 busy`、未接続時は `409 not_connected` で拒否する。
- **同意・時間上限・デッドマン・即時中断**: `commands/run`・`input/actions`・`input/posture`・`input/hold`・`input/trajectory` は `allow_input: true` 必須。`HOME` / `CAPTURE` は `allow_system_buttons: true` 無しで `403 forbidden_button`。`input/posture` は `ttl_ms`（50〜5000ms）必須で、更新途絶時に自動解放する。`input/hold` / `input/trajectory` は最大 60 秒で、内部デッドマン（1500ms）を 400ms 間隔で自動更新し、`finally` で必ず解放する。`AppControlAdapter` は `_input_lock` を `Sender` 反映・解放の瞬間のみ保持し、待機は `_active_abort`（`threading.Event`）＋世代カウンタ（`_active_op_gen`）で管理するため、どの入力中（`expect_change` 検証待機含む）でも `POST /v1/input/neutral` で即座に中断・解放できる。
- **GUI スレッド委譲**: コマンド実行・停止・リロードは `UiInbox.post`＋タイムアウト付き `Future`（5 秒上限）で GUI スレッドへ委譲し、HTTP サーバスレッドから Tk を直接触らない。

### 3.2 追加エンドポイント・CLI

| エンドポイント | CLI 例（`uv run --frozen python tools/pokecon_ctl.py ...`） | 動作・エラー契約 |
|---|---|---|
| `POST /v1/input/actions` | `input --press A,B --left-stick UP --duration-ms 80 --allow-input [--return-frame --out .tmp/f.jpg] --json` | 短い操作列（最大 32 件・合計 10 秒上限）を本体側で高精度実行し、終了後に `ai_control` を解放。`neutral` で即時中断可（`status: "interrupted"`）。`return_frame` 指定時は直後のフレームを 1 往復で同時返却。 |
| `POST /v1/input/posture` | `posture --ttl-ms 300 --buttons ZL --left-stick 90:1.0 --allow-input [--return-frame] --json` | デッドマンタイマー付きで姿勢保持（省略項目は中立）。更新が途絶えると自動解放。 |
| `POST /v1/input/hold` | `hold --duration-ms 12000 --buttons B --left-stick UP --allow-input [--return-frame] --json` | 指定姿勢を最大 60 秒保持（内部デッドマン自動更新）してから解放。途中 `neutral` で即時中断可。クライアント切断時は上限時間到達または `neutral` で解放。 |
| `POST /v1/input/trajectory` | `trajectory --waypoints-json '[...]' [--interpolate --interval-ms 20] --allow-input [--return-frame] --json` | ウェイポイント列（最大 128 件・合計最大 60 秒）を連続再生（任意線形補間・更新周期 8〜200ms、既定 20ms）してから解放。途中 `neutral` で即時中断可。 |
| `POST /v1/input/neutral` | `neutral [--all] [--return-frame] --json` | 進行中の時間付き入力を即時中断（`interrupted_active`）し、`ai_control`（`--all` で全所有者）を即時中立化（`allow_input` 不要）。 |
| `POST /v1/commands/run` | `run "MyScript" --max-seconds 30 --allow-input [--answers ans.json] [--input-policy fail\|default] --json` | `NAME` / `class_name` / 相対 `file` でコマンド解決。`POKECON_INPUTS` 不足時は `400 input_required`＋`details.missing`。上限到達で自動停止。 |
| `POST /v1/commands/control` | `control stop\|pause\|resume\|reload --json` | `stop` は最優先停止、`pause` / `resume` は冪等切替、`reload` は待機中のみモジュール再読込。 |

### 3.3 常駐 stdio MCP サーバ（`tools/pokecon_mcp.py`）

外部 SDK 依存ゼロ（標準ライブラリのみ）の JSON-RPC 2.0 over stdio サーバ。プロファイル別に Keep-Alive `ControlClient` を保持し、読み取り 7 本（既定）＋`--enable-write` 時に制御・直接入力 7 本（計 14 本）を公開する。`pokecon_frame` および `return_frame` 付き入力の結果は MCP `image` コンテンツブロックとして直接返却するため、一時ファイル経由の読み込みが不要になる。

```powershell
# 1. 本体起動（利用者が 1 回起動しておく）
uv run --frozen python SerialController/Window.py --profile switch1 --control-api-write

# 2. MCP クライアントからの常駐起動コマンド例（詳細な LLM 向け導入手順は docs/AI_MCP_SETUP.md を参照）
uv run --frozen python tools/pokecon_mcp.py --profile switch1 --enable-write
```

LLM / AI エージェントへの導入・各クライアント設定テンプレートは [docs/AI_MCP_SETUP.md](AI_MCP_SETUP.md) にまとめている。

### 3.4 検証付き入力と差分クロップ返却

`input/actions` の各ステップに `expect_change: true`、`expect_retries`（既定 1・最大 3）、`verify_settle_ms`（既定 350ms）を指定すると、画面変化を検証する閉ループになる。

- **保持中判定（P0-1）**: `AppControlAdapter`（`supports_step_verify = True`）はステップ実行前にフレーム署名（間引きグレースケール）を取り、**姿勢保持中（解放前）** に変化を監視してから解放する。これにより、スティック補正画面のように解放後に中央へ戻る一過性の変化も `changed: true, attempts: 1` で検証できる。保持中に未変化（短押し・離した瞬間に遷移する画面など）の場合のみ、解放後に `verify_settle_ms` 相当の検証を行う。なお `supports_step_verify` を持たない外部 write provider に対しては `control_server._dispatch_actions_verified` が後方互換フォールバックとして動作する。
- **フレーム世代待ち（P0-2）**: 検証時は `readFrameWithSeq` / `frame_seq` を使い、新しいフレーム世代が公開されるたびに署名比較する（`camera_thread` は `wait_for_frame()`、`camera_process` は短周期ポーリング、`seq` 非対応 provider は時間待機にフォールバック）。変化が見つからない場合は、キャプチャ遅延による誤再送（二重入力）を防ぐため再送前に 250ms の再確認ウィンドウを設け、それでも無変化ならバックオフ（200ms×試行回数）後に再送する。応答の `steps[{index, expect_change, attempts, changed}]` で結果を返し、フレーム未取得時は `changed: null` で再送しない。
- **共有メモリ上書き防止**: 差分クロップのベースラインと検証用フレームはコピー取得する（`camera_process` のリング面巡回による破壊を防止）。
- 判読が安定しない画面（小さい文字・密集したキー配置など）は、再送回数を増やす前に `max_width: 1280` の取得や差分クロップで読み直す方が安全である（検証判定自体は返却画像サイズに依らず元フレームで行われる）。
- `expect_change` は入力なしステップには指定できない。再送の最悪ケース時間（押下＋待機＋検証待機の試行倍＋バックオフ合計＋再確認）は従来の合計 10 秒上限に算入される。
- 画面に変化が現れない入力（例: ボタンテスト画面でのスティック傾け）は `false` になるため、検証は画面変化が期待できる操作に使う。

`return_frame` オプション `diff_crop: true` および `GET /v1/frame?diff_crop=1`（P1-4 / P2-1）は、ベースラインとの差分領域だけを切り出して返し、画像トークンを削減する。

- **AE 変動補正と連結成分クラスタリング**: 画面全体の明るさ変動（±35 以内）を符号付き中央値シフトで相殺し、MAD ベースの適応しきい値（16〜64）で微小ノイズを除去したうえで 8 近傍連結成分（`cv2.connectedComponentsWithStats`）を抽出し、pad 24px 付与後に重なりを統合する。
- **`diff_mode`（`auto` / `bbox` / `primary` / `tile`）**: 既定の `auto` では、遠隔した複数領域により単一外接矩形が画面の 40% を超える場合に上位最大 4 領域を最小面積配置（横・縦・2 列グリッド）で 1 枚にタイル合成する（`diff_mode: "tile"`、`diff_regions` / `diff_tiles` に元座標と配置先座標を返却）。`primary` は最大クラスタのみ切り出し、`bbox` は単一外接矩形、`tile` は強制タイル合成。変化なしまたは面積 85% 超時は全体フレームへフォールバックし、`crop` との同時指定は不可。
- **GET `/v1/frame` 差分クロップ（P2-1）**: `ControlServer` インスタンス（1 プロファイル）単位で `threading.Lock` 保護下の前回返却グレースケール画像を保持する。初回または `diff_reset=1`・解像度変化時は全体フレームを返しつつベースラインを更新（`X-Diff-Crop: false`, `X-Diff-Mode: baseline`）し、次回から差分領域のみを返す（`X-Diff-*` ヘッダにメタ情報を付与）。

通信タイムアウト（P2-2）は、起動時引数（`pokecon_mcp.py --timeout` / `pokecon_ctl.py --timeout`）に加えて、全書き込みツール（`pokecon_input_actions` / `pokecon_input_posture` / `pokecon_hold` / `pokecon_input_trajectory` / `pokecon_input_neutral` / `pokecon_run_command` / `pokecon_control_command`）の `timeout_s` で統一的に指定できる。`timeout_s` を明示した場合は**短縮指定も含めてそのまま尊重**し（省略時のみ実行時間の自動見積り＋既定値を使用）、POST がタイムアウトした場合は二重実行を防ぐため再送せず `code: "timeout"` と `details.may_have_executed: true`（`timeout_s` 同梱）を返す。5 秒を超える長押し（B ダッシュの溜め等）は `POST /v1/input/hold`（`pokecon_hold`、最大 60 秒・内部デッドマン自動更新）を使い、連続回転等の軌跡操作は `POST /v1/input/trajectory`（`pokecon_input_trajectory`、最大 128 ウェイポイント・合計 60 秒・線形補間可）を使う。いずれも別接続からの `POST /v1/input/neutral` で即時中断・解放できる。

フレーム応答には出所識別メタ `camera_opened` / `blank` を含める（GET `/v1/frame` では `X-Camera-Opened` / `X-Frame-Blank` ヘッダ）。プロセス版カメラは初フレーム前に共有メモリの黒画像を返すため、`blank: true` かつ `camera_opened: false` のフレームは実画面ではない。`camera_opened: true` での全面黒は接続確立済みだが信号がない状態を疑う。

スティック方向の表示対応（実機確認済み）: アプリ側の `UP`（`ly=255`）はスティック補正画面で画面下に、`DOWN`（`ly=0`）は画面上に表示される（Y 軸のみ逆）。X 軸はそのまま（`LEFT`→画面左）。方向入力の定義自体は従来どおりで、補正画面の描画対応である。

検証画面の対応（実機確認済み）:

| 入力種別 | 検証に適した画面 | 注意 |
|---|---|---|
| ボタン・スティッククリック | コントローラー入力テスト画面 | 履歴に最新 10 件まで表示され順序で確認する |
| 十字キー | コントローラー入力テスト画面 | アイコンは十字形のみで方向は区別できない（件数で確認） |
| スティック傾け | スティック補正画面 | `input/actions`（`expect_change: true` 保持中判定）または `input/posture` で保持中に `return_frame` を取得する。入力テスト画面には表示されない |
