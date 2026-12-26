# Poke-Controller Re: LLM インストール・リアルタイム操作 MCP セットアップガイド

この文書は **LLM / AI コーディングエージェント（Claude Code / OpenCode / Codex / Cursor / Antigravity 等）へそのまま渡して、Poke-Controller Re: の MCP サーバ（`tools/pokecon_mcp.py`）をインストール・設定・疎通確認させるための手順書** です。

利用者がこのファイルへのパスまたは内容を LLM へ提示して「この手順に従ってセットアップして」と依頼すれば、エージェントが環境構築から MCP 登録・検証までを一貫して実行できます。

---

## エージェント向け実行ルール（必読）

このファイルに従ってセットアップを行う AI エージェントは、以下を厳守すること。

1. **既存設定を破壊しない**: `opencode.json` / `claude_desktop_config.json` / `~/.codex/config.toml` / `.mcp.json` 等を編集する際は、既存のエントリを残したまま `pokecon` だけを追加・マージする。
2. **モード確認**: 書き込み・リアルタイム直接入力を有効にする（`--enable-write`）か、読み取り専用（フラグなし）にするかが不明な場合は、設定前に利用者へ 1 問だけ確認する（明示指示があれば従う）。
3. **セキュリティ境界**: Local Control API は `127.0.0.1` 限定・Bearer トークン必須で動作する。`SerialController/.runtime/control.*.json` の `token` 値をログやチャットへ転記しない。プロキシやポート転送で LAN 公開しない。
4. **実機入力の禁止（セットアップ中）**: 疎通確認で `pokecon_input_actions` / `pokecon_input_posture` / `pokecon_run_command` を使わない。書き込み経路の疎通確認には安全な `pokecon_ctl.py neutral` のみを使う。
5. **パスは絶対パスへ置換**: 以下のテンプレート中の `<REPO_DIR>` は、実際のリポジトリルート絶対パス（例: Windows なら `C:\\PokeCon\\Poke-Controller-Re`、macOS/Linux なら `/path/to/Poke-Controller-Re`）へ必ず書き換えて登録する。

---

## Step 1: リポジトリと Python 環境（`.venv`）の準備

`tools/pokecon_mcp.py` は **Python 標準ライブラリのみ（外部 MCP SDK 依存ゼロ）** で動作する。本体と共通の `.venv` を `uv` で用意するだけでよい。

### 1.1 環境確認・依存同期

リポジトリルート（`<REPO_DIR>`）で次を実行する。

```powershell
# リポジトリ未取得の場合のみ（GitHub CLI または git clone で取得）
gh repo clone Moi-poke/Poke-Controller-Re
Set-Location Poke-Controller-Re

# Python 3.12.15 + 依存同期（pyproject.toml + uv.lock 準拠）
uv sync --frozen
```

### 1.2 MCP 起動に使う Python 実行ファイルを確認

`.venv` の Python を直接指定すると、`uv` の起動オーバーヘッドなしで高速に常駐起動できる。

- **Windows**: `<REPO_DIR>\.venv\Scripts\python.exe`
- **macOS / Linux**: `<REPO_DIR>/.venv/bin/python`

### 1.3 MCP サーバ単体の動作チェック（本体未起動でも可）

次のワンライナーで `initialize` と `tools/list` が返ることを確認する（既定 14 ツール、`--enable-write` 指定時 23 ツール、`--enable-direct-input` 指定時 27 ツールが返る）。

```powershell
$payload = @(
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}}'
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
) -join "`n"
$payload | .\.venv\Scripts\python.exe .\tools\pokecon_mcp.py --enable-write
```

---

## Step 2: MCP クライアントへの登録

利用中のクライアントに合わせて以下を設定する。

- **Level 0 読み取り専用（既定）**: 引数なし（14 ツール公開：`describe` / `wait` / `report` / `queue_list` / `vision_*` 含む）。
- **Level 1 実験ループ（推奨）**: `"--enable-write"` を含める（23 ツール公開：`run_command` / `control_command` / `queue_add` / `queue_clear` / `template_add` / `region_add` / `promote` / `log_write` / 安全解除用 `input_neutral` を追加）。
- **Level 2 直接入力（偵察・分類 D）**: `"--enable-direct-input"` を含める（27 ツール公開：Level 1 を自動包含し、`input_actions` / `input_posture` / `hold` / `input_trajectory` を追加）。
- **複数プロファイル運用時**: `"--profile", "switch1"` を追加する（1 台のみ起動している場合は省略可）。
- **MCP 呼び出しトレース記録**: `"--log-file", "<LOG_PATH>"`（または環境変数 `POKECON_MCP_LOG`、`stderr` 指定可）でツール呼び出しごとの所要時間・エラー・`request_id` を JSONL 記録する。

### OpenCode（`opencode.json`）

```json
{
  "mcp": {
    "pokecon": {
      "type": "local",
      "command": [
        "<REPO_DIR>\\.venv\\Scripts\\python.exe",
        "<REPO_DIR>\\tools\\pokecon_mcp.py",
        "--enable-write"
      ],
      "enabled": true
    }
  }
}
```

### Claude Code（CLI 追加）

```powershell
claude mcp add pokecon -- "<REPO_DIR>\.venv\Scripts\python.exe" "<REPO_DIR>\tools\pokecon_mcp.py" --enable-write
```

### Claude Desktop / Cursor / Windsurf / 一般的な `mcpServers` 形式

```json
{
  "mcpServers": {
    "pokecon": {
      "command": "<REPO_DIR>\\.venv\\Scripts\\python.exe",
      "args": [
        "<REPO_DIR>\\tools\\pokecon_mcp.py",
        "--enable-write"
      ]
    }
  }
}
```

### Codex CLI（`~/.codex/config.toml`）

```toml
[mcp_servers.pokecon]
command = "<REPO_DIR>\\.venv\\Scripts\\python.exe"
args = [
  "<REPO_DIR>\\tools\\pokecon_mcp.py",
  "--enable-write",
]
```

> **macOS / Linux の場合**: パス区切りを `/` にし、Python 実行ファイルを `<REPO_DIR>/.venv/bin/python` へ置き換える。

設定後は MCP クライアントを再起動（または MCP 設定を再読込）し、`pokecon_state` / `pokecon_frame`（`--enable-write` 時は `pokecon_input_actions` 等も）がツール一覧に現れることを確認する。

---

## Step 3: Poke-Controller Re: 本体の起動（利用者操作）

MCP から操作するには、Poke-Controller Re: 本体を **オプトインのフラグ付き** で起動しておく必要がある。

```powershell
Set-Location <REPO_DIR>

# Level 1: 実験ループ・コマンド制御・ログ書込・中立解放（--enable-write と対になる）
uv run --frozen python SerialController/Window.py --control-api-write

# Level 2: 直接リアルタイム入力も許可する場合（--enable-direct-input と対になる、Level 1 を自動包含）
# uv run --frozen python SerialController/Window.py --control-api-direct-input

# Level 0: 読み取り専用で起動する場合
# uv run --frozen python SerialController/Window.py --control-api

# 複数台をプロファイル分離して起動する場合
# uv run --frozen python SerialController/Window.py --profile switch1 --control-api-write
```

GUI ランチャー（`task launcher` または `uv run --frozen python SerialController/launcher.py`）からも、プロファイル単位で Control API モード（`無効 / 読み取り (L0) / 書込・実行 (L1) / 直接入力 (L2)`）を切り替えて起動できます。選択内容は `SerialController/.runtime/launcher_prefs.json` に保存され（`settings*.ini` は変更しない）、`--profile` 起動時も同じ記憶値を使います（`--control-api*` / `--no-control-api` で 1 回限りの上書きが可能）。

起動したら GUI 上で次を準備する。

1. **`⚙ 機器` タブ**: キャプチャカメラを選択して映像を表示する。
2. **`🔌 接続` タブ**: 通信方式（`switch-bcon` / `legacy_text`）と COM ポートを選んで接続する。

---

## Step 4: 実機疎通確認チェックリスト

本体起動後に、次の 4 コマンドを順に実行して疎通を確認する（いずれもボタン押下は発生しない）。

```powershell
# 1. インスタンス検出（mode が "readwrite" であること）
uv run --frozen python tools/pokecon_ctl.py instances --json

# 2. 接続・カメラ・実行状態（connection.opened と camera.opened が true であること）
uv run --frozen python tools/pokecon_ctl.py state --json

# 3. キャプチャフレーム取得確認
uv run --frozen python tools/pokecon_ctl.py frame --max-width 640 --out .tmp/verify.jpg --json

# 4. 書き込み・入力経路の安全疎通（中立解放のみ・実機ボタンは押されない）
uv run --frozen python tools/pokecon_ctl.py neutral --json
```

| チェック項目 | 期待結果 |
|---|---|
| `instances` | `ok: true` かつ `data` に 1 件以上（`mode: "readwrite"`） |
| `state` | `connection.opened: true` / `camera.opened: true` / `execution.busy: false` |
| `frame` | `ok: true` かつ `.tmp/verify.jpg` が生成される |
| `neutral` | `ok: true` かつ `data.status: "neutral"` |

---

## Step 5: LLM 向けツールリファレンスとリアルタイム操作のコツ

### 公開ツール一覧

#### Level 0: 読み取りツール（既定 14 本、`[read]`）

| ツール名 | 用途 | 主な引数 |
|---|---|---|
| `pokecon_instances` | 稼働中の本体一覧 | なし |
| `pokecon_state` | 接続・カメラ・実行状態 | `profile?` |
| `pokecon_commands` | 読込済みスクリプト一覧 | `profile?`, `tag?`, `q?` |
| `pokecon_logs` | ログ差分取得（単調増加 `seq`） | `profile?`, `tab?` (`main`/`problem`/`input`), `since?`, `limit?` |
| `pokecon_request_status` | 書き込み POST の完了状態を `request_id` で照会（`timeout` / `connection_error` 後の反映確認用） | `profile?`, `id?`（省略で直近一覧） |
| `pokecon_wait` | ジョブ状態イベントを最大 30 秒待機（時間切れ時は `200 OK` + `timed_out=true` と次回 `cursor`） | `profile?`, `job_id?`, `cursor?`, `on?`, `timeout_s?` (`<=30`) |
| `pokecon_report` | `runs/<run_id>/` の構造化レポートまたは一覧を取得 | `profile?`, `run_id?` (`latest` 可), `sections?`, `table?`, `limit?` |
| `pokecon_queue_list` | メモリ上ジョブキューの一覧・一時停止状態を取得 | `profile?` |
| `pokecon_describe` | `scenes.yaml` / `regions.yaml` / Windows 標準 OCR で最新画面をテキスト要約（画像ゼロ） | `profile?`, `pack?`, `regions?` |
| `pokecon_frame` | 最新画面を MCP `image` ブロックで取得（メタに `camera_opened` / `blank`、差分時は `diff_*` を含む） | `profile?`, `format?` (`jpeg`/`png`), `max_width?` (`640`), `quality?` (`80`), `crop?` (`[x1,y1,x2,y2]`), `diff_crop?`, `diff_reset?`, `diff_mode?` (`auto`/`bbox`/`primary`/`tile`) |
| `pokecon_vision_template` | `Packs/` / `Template/` 画像照合スコア取得（1280×720 正規化） | `profile?`, `pack?`, `template`, `threshold?`, `use_gray?`, `crop?` |
| `pokecon_vision_template_multi` | `Packs/` / `Template/` 複数画像の一括照合（最大 20 件） | `profile?`, `pack?`, `templates`, `threshold?`, `use_gray?`, `crop?` |
| `pokecon_vision_hsv` | HSV 色範囲の画素割合判定 | `profile?`, `lower` (`[h,s,v]`), `upper` (`[h,s,v]`), `ratio?`, `crop?` |
| `pokecon_replay` | 静止画ディレクトリで `scenes`/`regions`/`watch`/M7 分布をオフライン検証 | `frames_dir`, `pack?` |

> **オプトイン（`--enable-gemini` 時 +1 本、`[read/external]`）**: `pokecon_vision_gemini`（外部クラウド送信・課金発生のため既定無効、自動リトライなし、`timeout_s` 既定 `30.0`、`crop?` 対応）。Windows 標準 OCR は OS 側の「日本語 OCR 言語機能」が導入されている必要があります。

#### Level 1: 実験ループ・コマンド制御ツール（`--enable-write` 時 +10 本、`[write]`）

| ツール名 | 用途 | 主な引数 |
|---|---|---|
| `pokecon_input_neutral` | 進行中の時間付き入力を即時中断し、`ai_control` の入力を即時中立・解放（`all=true` は Level 2 限定） | `all?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_log_write` | GUI ログエリア（`LogPane.sub_log_queue` → 結果欄＋時系列欄＋`CONTROL_LOG_RING`）へ進捗・メモを書き込む | `message`, `level?` (`info`/`result`/`warning`/`error`), `timeout_s?` |
| `pokecon_template_add` | 最新フレーム（または `crop`）を `Packs/<pack or _draft>/Template/<pack or _draft>/<name>.png` へ登録（1280×720 正規化） | `name`, `pack?`, `crop?`, `timeout_s?` |
| `pokecon_region_add` | 名前付き領域（1280×720 基準 `rect` と任意 OCR 前処理）を `Packs/<pack or _draft>/regions.yaml` へ登録 | `name`, `rect`, `pack?`, `ocr?`, `ocr_opts?`, `note?`, `timeout_s?` |
| `pokecon_queue_add` | メモリ上ジョブキューへコマンドを追加（異常・手動停止時は自動で一時停止） | `target`, `max_seconds`, `allow_input: true`, `answers?`, `input_policy?`, `resume_from?`, `timeout_s?` |
| `pokecon_queue_clear` | メモリ上ジョブキューの未実行ジョブを消去 | `timeout_s?` |
| `pokecon_queue_resume` | 異常・手動停止で一時停止したメモリ上ジョブキューを再開 | `timeout_s?` |
| `pokecon_promote` | `_draft` 資産と任意スクリプトを `Packs/<pack_name>/`（`format: 1`、`SKILL.md` 雛形つき）へ昇格（既存上書きは `overwrite: true` 必須） | `pack_name`, `version?`, `kind?`, `entry_source?`, `requires?`, `source_pack?`, `overwrite?` |
| `pokecon_run_command` | 既存スクリプトを上限秒数つきで実行（応答に `job_id` と初期 `cursor` を返す） | `target`, `max_seconds` (`0.5..3600`), `allow_input: true`, `answers?`, `input_policy?` (`fail`/`default`), `resume_from?`, `timeout_s?` |
| `pokecon_control_command` | 実行中コマンドの制御 | `action` (`stop`/`pause`/`resume`/`reload`), `timeout_s?` |

#### Level 2: 直接リアルタイム操作ツール（`--enable-direct-input` 時 +4 本、`[direct-input]`、Level 1 を自動包含）

| ツール名 | 用途 | 主な引数 |
|---|---|---|
| `pokecon_input_actions` | 単発・短い連続操作（最大 32 ステップ・合計 10 秒上限）。`expect_change: true` で保持中（解放前）＋`frame_seq` 待ち検証と自動リトライ | `actions`（`expect_change?`, `expect_retries?`, `verify_settle_ms?` 含む）, `allow_input: true`, `allow_system_buttons?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_input_posture` | `ttl_ms`（50〜5000ms）デッドマン付き姿勢保持 | `ttl_ms`, `buttons?`, `hat?`, `left_stick?`, `right_stick?`, `allow_input: true`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_hold` | 指定姿勢を最大 60 秒間サーバ側で保持（内部デッドマン自動更新）してから解放。別接続の `pokecon_input_neutral` で即時中断可 | `duration_ms` (`1..60000`), `buttons?`, `hat?`, `left_stick?`, `right_stick?`, `allow_input: true`, `allow_system_buttons?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_input_trajectory` | ウェイポイント列（最大 128 件・合計最大 60 秒）をサーバ側で連続再生してから解放。`interpolate: true` で線形補間可、`neutral` で即時中断可 | `waypoints`, `interpolate?`, `interval_ms?` (`8..200`, 既定 `20`), `allow_input: true`, `allow_system_buttons?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |

### 用途別の使い分け早見表

| やりたいこと | 推奨ツール | 備考 |
|---|---|---|
| 1〜数ボタンの短押し・操作列 | `pokecon_input_actions` | `return_frame: true` / `expect_change: true` と併用 |
| 5 秒超の長押し（移動・チャージ） | `pokecon_hold` | 最大 60 秒、1 コールで完結 |
| スティックの滑らかな軌跡・回転 | `pokecon_input_trajectory` | `interpolate: true` で線形補間 |
| 外部ループで毎フレーム姿勢更新 | `pokecon_input_posture` | `ttl_ms` デッドマン付き（50〜5000ms） |
| 画面状態が複数候補のどれか判定 | `pokecon_vision_template_multi` | 1 フレームに対して一括照合 |
| テンプレートで表現しにくい意味判定 | `pokecon_vision_gemini` | `gemini-decision-2`・`resolution: "low"` 既定 |
| タイムアウト／切断後の反映確認 | `pokecon_request_status` | エラー `details.request_id` をそのまま渡す |
| 進捗・判定理由を GUI に残す | `pokecon_log_write` | 結果欄＋時系列欄の両方に記録 |

### フレーム取得の組み合わせレシピ

- **低コスト監視**: `pokecon_frame(max_width=640, format="jpeg", diff_crop=true, diff_mode="auto")` で変化領域のみ取得し、初回や画面切替後だけ `diff_reset=true` でベースラインを更新する。
- **操作→即確認**: `pokecon_input_actions(..., return_frame={"diff_crop": true, "max_width": 640}, settle_ms=150)` で往復回数を 1 回に抑える。
- **文字・小 UI 読取**: `diff_bbox` を参考に `pokecon_frame(crop=[x1,y1,x2,y2], max_width=1280, format="png")` で再取得する。

### 拡張方針（汎用ブリッジ禁止・3 層追加）

内部関数を任意名で呼び出す汎用ブリッジは設けず、新機能は次の 3 層で型・権限・検証を揃えて追加する。

1. **プロトコル／ドメイン層**（`SerialController/pokecon/domain/control_protocol.py`）: 入出力検証・定数・`source='ai_control'` 境界
2. **アダプタ／サーバ層**（`app/control_adapter.py` + `runtime/control_server.py` + `runtime/control_client.py`）: 実処理・HTTP ルート・`X-Request-Id` 追跡
3. **MCP 層**（`tools/pokecon_mcp.py`）: `[read]` / `[write]` 区分・厳格な `inputSchema`・トレース出力

### 入力値の書式

- **ボタン（`buttons` / `press`）**: `A`, `B`, `X`, `Y`, `L`, `R`, `ZL`, `ZR`, `MINUS`, `PLUS`, `LCLICK`, `RCLICK`（`HOME` / `CAPTURE` は `allow_system_buttons: true` が必要）
- **十字キー（`hat`）**: `UP`/`TOP`, `DOWN`/`BTM`, `LEFT`, `RIGHT`, `UP_RIGHT`, `DOWN_RIGHT`, `DOWN_LEFT`, `UP_LEFT`, `CENTER`（または `0`〜`8`）
- **スティック（`left_stick` / `right_stick`）**:
  - 方向名: `"UP"`, `"DOWN"`, `"LEFT"`, `"RIGHT"`, `"UP_RIGHT"`, `"DOWN_RIGHT"`, `"DOWN_LEFT"`, `"UP_LEFT"`, `"CENTER"`
  - 座標: `{"x": 128, "y": 255}`（`0`〜`255`・中央 `128`）
  - 角度＋強度: `{"angle": 90, "mag": 1.0}`（`0°=RIGHT`, `90°=UP`, `-90°=DOWN`, `-180°=LEFT`）

### 低遅延・高信頼に動かすベストプラクティス

1. **1 往復で「操作 → 結果確認」を完結させる**: `pokecon_input_actions` に `return_frame: true`（または `{"diff_crop": true, "diff_mode": "auto", "max_width": 640}`）と `settle_ms: 150`〜`300` を付けると、操作後の画面（または変化領域のみ・`diff_bbox` / `diff_regions` / `diff_tiles` / `diff_area_ratio` 付き）が MCP `image` ブロックで同時に返る。AE による全体輝度変動は自動補正され、離れた複数箇所が変わった場合（単一矩形が 40% 超）は上位領域が自動でタイル合成される。単体確認の `pokecon_frame` でも `diff_crop: true`（初回または `diff_reset: true` でベースライン更新）が使える。変化なしや面積 85% 超時は全体フレームへフォールバックし、`crop` とは同時指定できない。
2. **検証付き入力（`expect_change`）で二重入力を防ぐ**: 各ステップに `expect_change: true`（`expect_retries` 既定 1・最大 3、`verify_settle_ms` 既定 350ms）を付けると、本体アダプタが**保持中（解放前）＋新フレーム世代（`frame_seq`）待ち**で変化を判定する。スティック傾けのように解放後に元へ戻る入力も検証でき、遅延フレーム時は 250ms の再確認を挟んでからバックオフ再送する（応答 `steps[{index, expect_change, attempts, changed}]`）。入力なしステップには指定不可で、再送の最悪時間も合計 10 秒上限へ算入される。
3. **文字や細かい UI は `crop` / 高解像度で切り出す**: 全体確認は `max_width: 640` + `jpeg`、小さい文字や密集 UI は `max_width: 1280` や `[x1, y1, x2, y2]`・`diff_crop`（最大領域のみ見たいときは `diff_mode: "primary"`）で読み直す（検証判定自体は元フレームで実施）。
4. **長押し・連続軌跡・`timeout_s` 運用**: 5 秒超の長押し（最大 60 秒）は `pokecon_hold`（内部でデッドマン自動更新→終了後解放）を 1 コールで使い、スティックの連続回転などの軌跡操作は `pokecon_input_trajectory`（`interpolate: true` / `interval_ms` 既定 20ms）を使う。短時間の細かい手動更新が必要な場合のみ `pokecon_input_posture`（`ttl_ms` 最大 5 秒）を使う。全書き込みツールの `timeout_s` は明示時に短縮指定も含めそのまま尊重され（省略時のみ自動見積り）、POST タイムアウト時は再送せず `code: "timeout"` と `details.may_have_executed: true` を返す。
5. **フレーム出所メタ（`camera_opened` / `blank`）を確認する**: GET `/v1/frame` では `X-Camera-Opened` / `X-Frame-Blank` ヘッダが付く。プロセス版カメラは初フレーム前に黒画像を返すため、`blank: true` かつ `camera_opened: false` は未取得の黒、`camera_opened: true` での全面黒は無信号を疑う。
6. **作業終了時・中断時は `pokecon_input_neutral` を呼ぶ**: 進行中の `actions`（`expect_change` 待機含む）/ `hold` / `trajectory` を即時中断し、押しっぱなしを確実に解除できる（応答 `interrupted_active: true`）。別の時間付き入力がすでに実行中のときは `409 busy` で拒否される。

### 実機検証画面の対応とスティック Y 軸表示（実機確認済み）

- **スティック Y 軸の反転吸収済み**: プロトコル／MCP 層は `UP`=`y=255`・`DOWN`=`y=0`（Y 上向き正）で統一し、`control_adapter` が `Sender.setStick` へ渡す直前に `UP`→`ly=0`・`DOWN`→`ly=255`（`CENTER=128` は維持）へ変換するため、スティック補正画面でも `UP` が上・`DOWN` が下に表示される。斜め方向（`UP_RIGHT` 等）も 128 基準の対称変換に揃えている。

| 入力種別 | 検証に適した画面 | 注意 |
|---|---|---|
| ボタン・スティッククリック | コントローラー入力テスト画面 | 履歴に最新 10 件まで表示され順序で確認する |
| 十字キー | コントローラー入力テスト画面 | アイコンは十字形のみで方向は区別できない（件数で確認） |
| スティック傾け | スティック補正画面 | `pokecon_input_actions`（`expect_change: true` 保持中判定）または `pokecon_input_posture` で保持中に `return_frame` を取得する。入力テスト画面には表示されない |

---

## トラブルシューティング

| エラーコード | 原因 | 対処 |
|---|---|---|
| `discovery_failed` | 本体が未起動、または `--control-api` / `--control-api-write` なしで起動している | Step 3 のコマンドで本体を起動し直す（複数台時は `--profile` を合わせる） |
| `mode_readonly` (403) | 本体が `--control-api`（読み取り専用）で起動している | `--control-api-write` を付けて本体を再起動する |
| `write_disabled` | `pokecon_mcp.py` に `--enable-write` が付いていない | Step 2 の MCP 設定へ `--enable-write` を追加しクライアントを再読込する |
| `not_connected` (409) | シリアル / Switch-bcon が未接続 | GUI の `🔌 接続` タブから Switch へ接続する |
| `busy` (409) | Python/MCU コマンドが実行中 | 先に `pokecon_control_command(action="stop")` で停止する |
| `arbitration_rejected` (409) | 入力調停が `human` モードで、人の手動操作が直前にあった | 手動操作を止めてクールダウンを待つか、調停設定を確認する |
| `forbidden_button` (403) | `HOME` または `CAPTURE` を許可フラグなしで送った | 意図した操作であれば `allow_system_buttons: true` を付ける |
| `no_frame` (404) | キャプチャカメラが未接続または停止中 | GUI の `⚙ 機器` タブでカメラを開く |
| `timeout` | 明示 `timeout_s`（または既定タイムアウト）内に応答が返らなかった | POST 時は `details.may_have_executed: true` が付く。二重入力を避けるため、まず `pokecon_frame` / `pokecon_state` で反映状態を確認し、必要なら `pokecon_input_neutral` を呼ぶ |

---

## 関連ドキュメント

- 設計・API 詳細仕様: [docs/design-ai-control.md](design-ai-control.md)
- AI 自動化運用プレイブック: [docs/AI_AGENT_PLAYBOOK.md](AI_AGENT_PLAYBOOK.md)
- 汎用 v1 パックサンプル: [docs/pack_sample_v1/pokecon.json](pack_sample_v1/pokecon.json)
- Blockly 作品の自動生成・編集: [docs/AI_AUTOMATION.md](AI_AUTOMATION.md)
- MCP サーバ実装: [tools/pokecon_mcp.py](../tools/pokecon_mcp.py)
- CLI クライアント実装: [tools/pokecon_ctl.py](../tools/pokecon_ctl.py)
