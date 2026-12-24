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

次のワンライナーで `initialize` と `tools/list` が返ることを確認する（`--enable-write` 指定時は 14 ツール、省略時は 7 ツールが返る）。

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

- **リアルタイム操作＋コマンド制御を有効化**: 引数に `"--enable-write"` を含める（14 ツール公開）。
- **読み取り専用（監視・画像取得のみ）**: `"--enable-write"` を外す（7 ツール公開）。
- **複数プロファイル運用時**: `"--profile", "switch1"` を追加する（1 台のみ起動している場合は省略可）。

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

# リアルタイム操作・コマンド制御を許可して起動（--enable-write と対になる）
uv run --frozen python SerialController/Window.py --control-api-write

# 読み取り専用で起動する場合
# uv run --frozen python SerialController/Window.py --control-api

# 複数台をプロファイル分離して起動する場合
# uv run --frozen python SerialController/Window.py --profile switch1 --control-api-write
```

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

#### 読み取りツール（既定 7 本）

| ツール名 | 用途 | 主な引数 |
|---|---|---|
| `pokecon_instances` | 稼働中の本体一覧 | なし |
| `pokecon_state` | 接続・カメラ・実行状態 | `profile?` |
| `pokecon_commands` | 読込済みスクリプト一覧 | `profile?`, `tag?`, `q?` |
| `pokecon_logs` | ログ差分取得（単調増加 `seq`） | `profile?`, `tab?` (`main`/`problem`/`input`), `since?`, `limit?` |
| `pokecon_frame` | 最新画面を MCP `image` ブロックで取得（メタに `camera_opened` / `blank`、差分時は `diff_*` を含む） | `profile?`, `format?` (`jpeg`/`png`), `max_width?` (`640`), `quality?` (`80`), `crop?` (`[x1,y1,x2,y2]`), `diff_crop?`, `diff_reset?`, `diff_mode?` (`auto`/`bbox`/`primary`/`tile`) |
| `pokecon_vision_template` | `Template/` 画像照合スコア取得 | `profile?`, `template`, `threshold?`, `use_gray?`, `crop?` |
| `pokecon_vision_hsv` | HSV 色範囲の画素割合判定 | `profile?`, `lower` (`[h,s,v]`), `upper` (`[h,s,v]`), `ratio?`, `crop?` |

#### 直接リアルタイム操作・コマンド制御ツール（`--enable-write` 時 +7 本）

| ツール名 | 用途 | 主な引数 |
|---|---|---|
| `pokecon_input_actions` | 単発・短い連続操作（最大 32 ステップ・合計 10 秒上限）。`expect_change: true` で保持中（解放前）＋`frame_seq` 待ち検証と自動リトライ | `actions`（`expect_change?`, `expect_retries?`, `verify_settle_ms?` 含む）, `allow_input: true`, `allow_system_buttons?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_input_posture` | `ttl_ms`（50〜5000ms）デッドマン付き姿勢保持 | `ttl_ms`, `buttons?`, `hat?`, `left_stick?`, `right_stick?`, `allow_input: true`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_hold` | 指定姿勢を最大 60 秒間サーバ側で保持（内部デッドマン自動更新）してから解放。別接続の `pokecon_input_neutral` で即時中断可 | `duration_ms` (`1..60000`), `buttons?`, `hat?`, `left_stick?`, `right_stick?`, `allow_input: true`, `allow_system_buttons?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_input_trajectory` | ウェイポイント列（最大 128 件・合計最大 60 秒）をサーバ側で連続再生してから解放。`interpolate: true` で線形補間可、`neutral` で即時中断可 | `waypoints`, `interpolate?`, `interval_ms?` (`8..200`, 既定 `20`), `allow_input: true`, `allow_system_buttons?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_input_neutral` | 進行中の時間付き入力を即時中断し、`ai_control` の入力を即時中立・解放（`allow_input` 不要） | `all?`, `timeout_s?`, `return_frame?`（`diff_crop?`, `diff_mode?` 可）, `settle_ms?` |
| `pokecon_run_command` | 既存スクリプトを上限秒数つきで実行 | `target`, `max_seconds` (`0.5..3600`), `allow_input: true`, `answers?`, `input_policy?` (`fail`/`default`), `timeout_s?` |
| `pokecon_control_command` | 実行中コマンドの制御 | `action` (`stop`/`pause`/`resume`/`reload`), `timeout_s?` |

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

- **スティック Y 軸の描画対応**: アプリ側の `UP`（`ly=255`）はスティック補正画面で**画面下**、`DOWN`（`ly=0`）は**画面上**に表示される（Y 軸のみ逆、X 軸は `LEFT`→画面左のまま）。方向入力の定義自体は従来どおり。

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
- Blockly 作品の自動生成・編集: [docs/AI_AUTOMATION.md](AI_AUTOMATION.md)
- MCP サーバ実装: [tools/pokecon_mcp.py](../tools/pokecon_mcp.py)
- CLI クライアント実装: [tools/pokecon_ctl.py](../tools/pokecon_ctl.py)
