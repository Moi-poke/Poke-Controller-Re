# Poke-Controller Re:

Nintendo Switch 向けの操作・自動化ツールです。キャプチャ映像や音声の認識、Python スクリプト、Blockly によるビジュアルプログラミングで Switch を自動操作できます。

現在のバージョンは **`0.2.2`** です。Windows を主対象としつつ、OS 依存処理は他 OS でもクラッシュしないよう設計しています。

![メイン画面（ライトテーマ）](docs/images/main-window.png)

<details>
<summary>ダークテーマのスクリーンショット</summary>

![メイン画面（ダークテーマ）](docs/images/main-window-dark.png)

</details>

## プロジェクトの系譜

[KawaSwitch/Poke-Controller](https://github.com/KawaSwitch/Poke-Controller) を元にした [Poke-Controller Modified](https://github.com/Moi-poke/Poke-Controller-Modified) の `release/v4.0` からコミット履歴を引き継いだ独立リポジトリです。開発は [Moi-poke/Poke-Controller-Re](https://github.com/Moi-poke/Poke-Controller-Re) の `main` ブランチで行い、バージョン番号は Re: として `0.1.0` から管理しています。

- 自作スクリプトの公開 API（`Commands.*`）と `settings*.ini` の形式は従来から互換性を維持しています。
- 旧 Modified 版の `master` ブランチは従来版の保守用です（セキュリティ修正と重大な不具合修正に限定）。
- ライセンスと著作権表示（MIT）を引き継ぎます。

## 主な機能

| 分野 | 内容 | 詳細 |
| --- | --- | --- |
| GUI・テーマ | 単一ヘッダ＋4 タブ構成（`▶ コマンド` / `🎮 操作` / `🔌 接続` / `⚙ 機器`）。ライト／ダーク両対応、コンパクト表示、コマンド検索（`Ctrl+K`） | — |
| 高速ログ欄 | 同梱フォント `UDEV Gothic`（OFL 1.1）を採用。Windows では Win32 GDI 仮想コンソールで高速描画（非 Windows 等は `tk.Text` にフォールバック）。検索、`✕`/`▲` 絞り込み、同一行 `×N` まとめ、`Ctrl+ホイール` 拡大縮小に対応 | [LOG_VIEW.md](docs/LOG_VIEW.md) |
| 自動化スクリプト | Python クラス（`PythonCommand` / `ImageProcPythonCommand` / `AudioPythonCommand`）の自動読込・ライブ再読込、`self.use()` による別コマンド呼び出し。実行前入力（`POKECON_INPUTS`）、タグ絞り込み（2 行超過時は折りたたみ）に対応 | [使い方](#スクリプト作成と自動化) |
| Switch 2 対応 | ホーム画面 3 行（「もっとみる」含む）カーソル検出、ダーク／ライト両テーマ自動判定、`self.switch2` 判定・日時読取 API、最速日付変更コマンド（連続増減・任意日時・自動取得切替対応） | [SWITCH2.md](docs/SWITCH2.md) |
| Blockly エディタ | クリーンルーム刷新版。6 カテゴリ構成のブラウザエディタで Python コマンドを生成・試し実行。画像・音声認識、サブルーチン、ステップ実行、ポーズ即時同期、Control API / MCP 連携に対応 | [BLOCKLY_EDITOR.md](docs/BLOCKLY_EDITOR.md) |
| AI 連携（Control API / MCP） | オプトインのローカル制御 API（3 段階権限: 読取 / 書込・実行 / 直接入力）。CLI（`pokecon_ctl.py`）・stdio MCP サーバー（`pokecon_mcp.py`）・Windows OCR・シーン／領域判定・協調 `watch`・ヘッドレス再生（`replay`）・Gemini Decision 2 に対応 | [AI_MCP_SETUP.md](docs/AI_MCP_SETUP.md) / [AI_AGENT_PLAYBOOK.md](docs/AI_AGENT_PLAYBOOK.md) |
| 通信方式 | 従来方式（`legacy_text`）と Raspberry Pi Pico 2 W 向けバイナリ方式（`switch-bcon`、別プロセス送受信）に対応。ステータスバーで 1P–8P のプレイヤー LED を表示 | [BCON_TRANSPORT.md](docs/BCON_TRANSPORT.md) |
| 手動入力 | キーボード操作、ゲームパッド操作（XInput / Switch Pro コントローラ HID 直結＋ジャイロ）、フローティング可能な仮想コントローラ | [HIDHIDE.md](docs/HIDHIDE.md) / [IMU.md](docs/IMU.md) |
| 補助機能 | 音声モニター・トーン検知、シリアルモニタ、表示専用フィルタ、マクロ記録、Discord 通知、パック統合管理（`format: 1`・まとめ zip・HTTPS/GitHub URL 導入）、外部 AI での Blockly 作成 | [AUDIO.md](docs/AUDIO.md) / [SERIAL_MONITOR.md](docs/SERIAL_MONITOR.md) / [PACK_FORMAT_v0.md](docs/PACK_FORMAT_v0.md) / [AI_AUTOMATION.md](docs/AI_AUTOMATION.md) |

## 導入と起動

パッケージ管理には `uv`（`0.13.5` 以上）を使用します。依存関係は [`pyproject.toml`](pyproject.toml) と [`uv.lock`](uv.lock) が正本です（`requirements.txt` はありません）。Python は `3.12.15` 固定（[`.python-version`](.python-version) 参照）で、`uv sync` が自動で用意します。

### 1. 初回セットアップと起動

```cmd
pip install "uv>=0.13.5"
uv sync
uv run --frozen python .\SerialController\Window.py
```

### 2. 複数台の並列起動（ランチャー／プロファイル）

プロファイルごとに `SerialController/settings.<名前>.ini` が作成され、設定と起動ロックが分離されます。

![プロファイル選択ランチャー](docs/images/launcher.png)

```cmd
uv run --frozen python .\SerialController\launcher.py
uv run --frozen python .\SerialController\launcher.py --profile switch1 --control-api-write
uv run --frozen python .\SerialController\Window.py --profile switch1
uv run --frozen python .\SerialController\Window.py --profile switch1 --transport switch-bcon
```

ランチャーからはプロファイルごとに Local Control API の起動モード（`無効 / 読み取り (L0) / 書込・実行 (L1) / 直接入力 (L2)`）を切り替えて起動できます。選択内容は `SerialController/.runtime/launcher_prefs.json` に保存され（`settings*.ini` は変更しません）、CLI の `--control-api` / `--control-api-write` / `--control-api-direct-input` / `--no-control-api` で 1 回限りの上書きができます。

### 3. 通信方式の選択

`--transport` を省略すると、設定ファイルの `[Transport] name` が使われます。

- `legacy_text`: 本家 Arduino Leonardo 向けの従来テキスト方式
- `switch-bcon`: Raspberry Pi Pico 2 W 向けのバイナリ方式（別プロセス送受信が標準。旧名 `bcon` / `switch-bcon-proc` も互換別名として解決）

詳細は [docs/BCON_TRANSPORT.md](docs/BCON_TRANSPORT.md) を参照してください。

## 画面構成と操作

### メイン画面

- **ヘッダ**: プロファイル識別、`Ctrl+K` コマンド検索、実行状態／開始・一時停止、`🧩 Blockly`、`ツール ▾`、`◱ コンパクト`
- **左ペイン**: 16:9 プレビュー（表示サイズ・表示専用フィルタ・範囲保存）とログ欄（`出力ログ` / `問題・重要` / `入力ログ`）
- **右ペイン（4 タブ）**:
  - `▶ コマンド`: スクリプト一覧・実行履歴・タグ絞り込み・検索・`POKECON_INPUTS` 入力欄
  - `🎮 操作`: 仮想コントローラ（フローティング表示可）・キーボード／ゲームパッド切替・HidHide セットアップ
  - `🔌 接続`: 通信方式・COM ポート・接続／切断・一覧更新（BCON で Bluetooth 未確立時は Switch 再接続も要求）
  - `⚙ 機器`: カメラ・音声デバイス・外観テーマなどの設定
- **下部ステータスバー**: 実行状態、接続先と方式、手動入力 ON/OFF、選択中コマンド、BCON プレイヤー LED（1P–8P）、カメラ、音声モニター

従来のメニュー項目（ファイル／コマンド／表示／接続／ツール／ヘルプ）はヘッダ右上の **`ツール ▾`** にまとめています。

### プレビュー上の操作

- **`Ctrl+左クリック`**: クリック位置の座標を表示します。
- **`Ctrl+Shift+左クリック` ドラッグ**: 指定範囲を画像として保存します（保存先と結果はログ欄に表示されます）。
- **OBS などの配信・録画**: **`ツール ▾ → 表示 → 16:9 に固定`** を ON にすると、タイトルバーを含むウィンドウ外枠が 16:9 になります。OBS のウィンドウキャプチャでは「クライアント領域のみ」を OFF にしてください。

### キーボード操作

割り当ては **`ツール ▾ → ツール → キーコンフィグ...`** から変更できます（テンキー数字の区別とプロファイル別保存に対応）。

| Switch コントローラ | 既定キー |
| --- | --- |
| A / B / X / Y / L / R | `a` / `b` / `x` / `y` / `l` / `r` |
| ZL / ZR | `k` / `e` |
| MINUS / PLUS | `m` / `p` |
| LCLICK / RCLICK | `q` / `w` |
| HOME / CAPTURE | `h` / `c` |
| 左スティック | 矢印キー |

### ゲームパッド操作（Windows のみ）

**`🎮 操作`** タブの「ゲームパッドで操作」を ON にすると、PC に接続したコントローラの入力が Switch へ届きます。Xbox 系（XInput）と、Switch Pro コントローラなどの XInput 非対応品の両方に対応しています。

> **Switch Pro コントローラを HID 直結（ジャイロ含む）で使う場合**
> Steam / SDL との競合を防ぐため、[HidHide の設定](docs/HIDHIDE.md) が必要です。HidHide を導入後、**`ツール ▾ → ツール → HidHide 設定...`**（または `🎮 操作` タブの「HidHide セットアップ」）でセットアップしてください。再起動は不要です。HidHide 未設定のときはチェック自体が無効になります。通常経路は HID 直結のみで、SDL はデバッグ用（`POKECON_SDL_DEBUG`）です。

| Switch コントローラ | ゲームパッド |
| --- | --- |
| A / B / X / Y | A / B / X / Y ボタン |
| L / R | LB / RB ボタン |
| ZL / ZR | LT / RT トリガー |
| MINUS / PLUS | BACK / START ボタン |
| LCLICK / RCLICK | 左・右スティック押し込み |
| 十字キー / 左右スティック | 十字キー / 左右スティック |

## スクリプト作成と自動化

自作コマンドは [`SerialController/Commands/PythonCommands/`](SerialController/Commands/PythonCommands) 配下に配置します。サブフォルダでの整理や 1 ファイル複数クラスに対応し、起動したままリロードで再読込できます。

```python
# ボタン押下
self.press(Button.A)                       # A を押して離す
self.press(Button.A, 0.1, 1)               # 0.1 秒押した後、1 秒待機
self.pressEvery(Button.A, 0.09, 0.05)      # 0.09 秒周期で 0.05 秒押下

# スティック・十字キー（r は 0〜1 の傾き。省略時は 1.0）
self.press(Direction.RIGHT, 5)             # 左スティックを右へ 5 秒
self.press(Hat.LEFT)                       # 十字キー左

# 同時押し・ホールド
self.press([Button.A, Button.B])
self.hold([Direction.UP, Direction.R_DOWN], wait=1)
self.press(Button.A)
```

- **画像認識**: `self.isContainTemplate("status.png")` などで判定でき、一致箇所はプレビュー上に青枠で表示されます（`show_position=False` で非表示）。CUDA 対応 OpenCV が導入されていれば `isContainTemplateGPU` 系が自動で GPU を使用します（通常版 OpenCV には CUDA が含まれないため CPU で動作します）。
- **音声認識・モニタ**: `AudioPythonCommand` によるトーン・音声検知に対応しています（[docs/AUDIO.md](docs/AUDIO.md)）。
- **ログ出力の使い分け**: `print` / `print2` / 警告・エラー / `logger` の例は [`SerialController/Commands/PythonCommands/LoggingSample.py`](SerialController/Commands/PythonCommands/LoggingSample.py) と [docs/LOG_VIEW.md](docs/LOG_VIEW.md) を参照してください。
- **サブコマンド再利用（`self.use()`）**: `self.use(MyHelper)` で別コマンドクラスを親に紐づけて取得し、任意の公開メソッドを 1 行で呼び出せます（実行中はクラス単位でキャッシュ、`fresh=True` で新規生成）。
- **Switch 2 画面判定・最速日付変更**: `ImageProcPythonCommand.switch2` でホーム画面カーソル・設定画面・日時読み取り（ダーク／ライト両対応）を利用できます。同梱の [`FastDateChangeSwitch2.py`](SerialController/Commands/PythonCommands/FastDateChangeSwitch2.py) / [`Switch2HomeCursorSample.py`](SerialController/Commands/PythonCommands/Switch2HomeCursorSample.py) と詳細は [docs/SWITCH2.md](docs/SWITCH2.md) を参照してください。
- **Blockly / 外部 AI**: ヘッダ右上の **`🧩 Blockly`** からエディタを開けます（[docs/BLOCKLY_EDITOR.md](docs/BLOCKLY_EDITOR.md)）。Codex や Claude Code などから Blockly CLI で作品を作る手順は [docs/AI_AUTOMATION.md](docs/AI_AUTOMATION.md) にまとめています（本体への LLM 組込みは不要）。
- **その他の同梱機能**: ソフトウェアキーボード入力の最短経路サンプル（SciPy 利用）、Pokémon HOME 連携のフォルム CSV（[`SerialController/db/poke_form_name.csv`](SerialController/db/poke_form_name.csv)）、マクロ記録、Discord 通知も利用できます。

### Poke-Controller Modified Extension 互換 API

`Poke-Controller-Modified-Extension`（ext 版）向けの Switch 自動化スクリプトをそのまま動かせるよう、公開 API 仕様に基づく互換レイヤをクリーンルーム実装で備えています。従来の Modified / Re: スクリプトとの後方互換も維持しています。

#### 対応機能一覧

| 分野 | 対応 API・引数 | 内容 |
| --- | --- | --- |
| 画像認識 | `isContainTemplate` / `isContainTemplate_max` / `isContainTemplateGPU` / `isContainedImage` | `crop_fmt`（`""` / `1`〜`4` / `11`〜`14`）、`BGR_range`、`threshold_binary`、`crop_template`、`color`、`not_show_false`、`use_gpu`、`show_image` に対応。`template_path` / `mask_path` への `numpy.ndarray` 直接渡しと、事前画像に対する逆方向照合（`isContainedImage`）をサポート |
| 画像 I/O・パス | `getCameraImage` / `setTemplateDir` / `template_path_name` / `get_filespec` / `openImage` / `saveCapture` / `popupImage` | 切り抜き付きカメラ取得・保存、インスタンス単位のテンプレート参照先切替（実行開始時に既定 `Template/` へ自動リセット）、日本語パス対応の画像読込、別窓ポップアップ表示 |
| プレビュー描画 | `displayRectangle` / `deleteRectangle` / `displayText` / `deleteText` | タグ・表示時間（`ms=0` で常駐）・色指定付きの矩形・テキスト描画。`SDL` / `GDI` / `Photo` の 3 面レンダラすべてに対応 |
| 操作・キーボード | `holdChange`、`Commands.SwitchKeyboard`（`KEY`）、`KeyBoard_Init` / `PressKey` / `ReleaseKey` / `TypeKey` / `TypeString` / `TypeStringln` | ホールド対象の一括切替と、USB HID ベースの Switch キーボード入力（コマンド終了・停止時に押下中キーを自動解放） |
| 2 画面ログ出力 | `print_t1` / `print_t2` / `print_t` / `print_s` / `print_ts`、`print_t1b` / `print_t2b` / `print_tb` / `print_tbs` | 標準ログ（`出力ログ`）と副ログ（`問題・重要`）への振り分け出力、`a`（追記）／`w`（クリア後書込）／`d`（クリア）のモード指定に対応 |
| 入力ダイアログ | `dialogue` / `dialogue6widget` | `desc`（説明文ラベル）および `["Next"]` による複数列レイアウトに対応。従来の位置引数 `dialogue(title, message, dict)` も自動判別で維持 |
| 通知 | `discord_text` / `discord_image` / `LINE_text` / `LINE_image` | `discord_image` の `crop_fmt` / `crop` 切り抜き送信、Webhook 名を解決する `keys` 引数に対応。`LINE_*` は非破壊の互換スタブを提供 |
| 通信連携 | `socket_*`（接続・切断・送受信・ヘッダ絞込）、`mqtt_*`（設定・Publish・Subscribe） | 停止要求（Stop）で即座に割り込める TCP Socket 通信および MQTT 通信（終了時に開いているソケットを自動クローズ） |

#### ext 版からの移行時の注意点

- **LINE Notify（`LINE_text` / `LINE_image`）**: LINE Notify サービス終了に伴い、実送信は行いません。スクリプトが落ちないよう警告ログを記録して `False` を返す互換スタブとして動作します（通知が必要な場合は `discord_text()` / `discord_image()` へ移行してください）。
- **Discord 通知の `keys` 引数**: Re: は `SerialController/discord.yml` で Webhook を管理します。`name` 未指定時に `keys` が既定値（`"DISCORD_WEBHOOK"`）以外で `discord.yml` 内の Webhook 名と一致する場合、その Webhook へ送信します。
- **Switch キーボード入力（`Commands.SwitchKeyboard` / `TypeString` 系）**: 有線 `switch-bcon` 接続（USB HID キーボード対応ファームウェア）が必要です。非対応の通信方式（`legacy_text` 等）では例外で止めず、警告ログを出して `False` を返します。また、`TypeString` / `TypeStringln` は US 配列 ASCII 文字が対象です。
- **MQTT 通信（`mqtt_*`）**: `paho-mqtt` は既定の依存に含めず遅延 import しています。未導入環境で呼ぶと回復可能エラー（`MqttDependencyError`）で案内されるため、利用する場合のみ `uv pip install paho-mqtt` で導入してください（paho-mqtt v1 / v2 両対応）。
- **GPU 照合（`use_gpu=True`）**: `isContainTemplate(..., use_gpu=True)` は CUDA 対応 OpenCV が無い環境では警告ログを出して CPU 照合へ自動フォールバックします（`isContainTemplateGPU` を直接呼んだ場合は従来どおりエラーになります）。
- **2 画面ログの対応先**: `print_t1` / `print_s` / `print_ts` は「出力ログ」タブ、`print_t2` / `print_t` は「問題・重要」タブへ出力されます。
- **対象外スコープ**: ext 版独自の GUI レイアウト・メニュー構成、および Switch 以外の機種向け API（3DS / DS / GC 向け `Touch` 等）は対象外です。

#### 手元スクリプトの事前互換チェック

ext 版向けスクリプトを配置する前に、付属の AST 診断ツールで未対応の import・メソッド・引数を事前確認できます。

```cmd
uv run --frozen python tools/probes/ext_compat_audit.py scan "<スクリプトまたはフォルダのパス>"
```

## 設定・ログ・不具合報告

- **不具合の報告**: ヘッダ右上の **`ツール ▾ → ヘルプ → エラー報告をコピー...`** から、実行環境・エラー内容・ログ末尾をまとめた文面をコピーして [Issue](https://github.com/Moi-poke/Poke-Controller-Re/issues) へ貼り付けられます。`settings.ini` の中身や Discord Webhook URL などの機密情報は含まれません。
- **ログファイル**: 起動ごとに `log/` 直下へ `log_日時.log` が保存されます。古いファイルは自動削除しないため、不要なものは手動で削除してください。
- **破損した設定ファイルの保護**: `settings*.ini` を文字コード・構文エラーで読めない場合は、元の内容を `settings*.ini.invalid-<識別子>.bak` に退避してから既定値で起動します。退避できない場合は元ファイルを保護するため起動を中止します。

## 開発する方へ

開発用タスクは [`taskfile.yml`](taskfile.yml) に定義しています。`task` 本体（`winget install Task.Task`）を導入し、`task setup_dev` で Git フックを有効化してください。規約と層境界は [AGENTS.md](AGENTS.md)、全体構造は [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) にまとめています。

| コマンド | 用途 |
| --- | --- |
| `task app` | 本体を起動（`task app PROFILE=switch1` でプロファイル指定） |
| `task launcher` | プロファイル選択ランチャーを起動 |
| `task test` | 単体テストを実行（`task test -- -k <式> -q` で絞り込み） |
| `task ci` | `ruff check` / `format --check` / `mypy` / 層境界・公開 API・参照検査 / `pytest` を一括実行 |
| `task clean` | キャッシュや一時生成物を削除 |

`task` が無い環境では [`taskfile.yml`](taskfile.yml) の各 `uv run --frozen ...` コマンドを直接実行してください。

## 変更点

### ver0.2.2

- **Blockly ブロック表示テキストのリファクタリング**:
  - 検索用見出し（`label`）とブロック表示文テンプレート（`message`）を分離し、全コアブロックを自然な日本語文へ統一しました（語句重複の排除・単位統一・標準ブロックの「はい／いいえ」「文字をつなぐ」統一）。
  - 長い画像待機・連打系 3 ブロックを 2 行表示化し、1280×800 のフライアウトで全 6 カテゴリの見切れを解消しました。
- **Blockly エディタの操作性向上（5 機能）**:
  - **画像サムネイルピッカー**: ブロック表面をベース名表示へ短縮しつつ、クリックで検索・サムネイル一覧・拡大プレビュー付きポップオーバーから選べるようにしました（`GET /api/assets/template-image` 追加）。
  - **ブロック単体の「今の画面で判定テスト」**: 見る・待つ系 10 ブロックの右クリックから Switch への入力なしで一致度・色割合・OCR 結果を右パネル上部へ即表示できるようにしました。
  - **`範囲(CROP)` 実画面直接連携＆`色(HSV)` 色スウォッチ**: ブロック上の `範囲` 欄クリックで「実画面」モーダルを直接起動（既存範囲復元・`範囲を解除（全画面）` ボタン付き）し、`色がある` ブロック先頭に HSV 代表色スウォッチをリアルタイム表示しました。
  - **待機中ブロックのライブ進捗表示**: 試し実行中に `waitTemplate` / `waitTemplateGone` / `press_until` / `press_until_gone` の残り秒数と現在一致度・目標値を右パネルへリアルタイム表示するようにしました。
  - **「流れ」カテゴリの重複整理**: ツールボックスの繰り返しブロックを `controls_repeat_ext` に一本化しました（既存 `.blockly.json` の `controls_repeat` 読込互換は維持）。

### ver0.2.1

- **Blockly 忠実リプレイ（`.pinput`）とイベントドリブン編集 UI**:
  - ボタン・Hat・左右スティックの生入力を無劣化 JSONL（`.pinput`）で記録・再生する `pokecon_input_play` ブロックと自動トリム／手動トリム／2分割／ブロック展開を追加しました。
  - 記録時の 4 件のバグ（スティック＋ボタン重なり、Hat 切替順序、10ms ギャップ下限、非中立末尾解放）と、`controls_if` の `extraState.hasElse` 欠落・コメントのみスイートの構文エラー・診断重複・アイコン欠損（`gamepad.png`）を修正しました。
  - トリム／分割モーダルを縦並びイベント一覧（待機スロット・スティック8方向畳み込み・同時押し・連打まとめ）＋安全地帯スナップ＋Pro コン風 SVG パッド連動バーチャル再生＋詳細 ms 折りたたみへ刷新しました。
- **リアルタイム入力レイヤの再設計（Phase 1 / 2）**:
  - 薄い `InputFacade` / `OwnerSession` を導入し、`CommandOperate.input_play()`・`preview_stick_controller`（ドラッグ中のみの `<FocusOut>` / `<Unmap>` 安全解放付き）・`McuCommandBase`・`KeyPress.end()` を `Sender` 姿勢 API と制御チャネル（`send_control`）へ一本化しました。
  - 本番 `Sender` 経路での `KeyPress` 内 `SendFormat` 二重状態を廃止し、スティック片軸解除（`fixOtherAxis`）を `Sender.releaseStickAxes` のロック内原子的計算へ移設しました（`Commands.Keys.SendFormat` 公開 API 互換は維持）。
- **CLI / プラグイン / リプレイ拡張**:
  - `pokecon_ctl.py` に環境・Control API 診断用の `doctor` サブコマンドを追加しました。
  - ヘッドレス検証向けに動画サンプリング・フレーム記録の CLI / MCP エントリポイントを追加し、同梱 Recognizer サンプル・ONNX テンプレート・ガイドを整備しました。
  - `openDirectory`、Blockly バッジ表示、DirectShow COM 後始末、`.gitignore`（サブディレクトリの `pokecon_imu_mesh_cache`）を改善しました。

### ver0.2.0

- **AI ネイティブ制御基盤（Local Control API / CLI / MCP）**:
  - オプトインのローカル制御 API（`127.0.0.1`・Bearer 認証）を 3 段階の累積権限（`--control-api` 読取 / `--control-api-write` 書込・実行 / `--control-api-direct-input` 直接入力）で追加しました。
  - 高速 keep-alive CLI（[`tools/pokecon_ctl.py`](tools/pokecon_ctl.py)）、stdio MCP サーバー（[`tools/pokecon_mcp.py`](tools/pokecon_mcp.py)）、セットアップ手順（[docs/AI_MCP_SETUP.md](docs/AI_MCP_SETUP.md)）、運用プレイブック（[docs/AI_AGENT_PLAYBOOK.md](docs/AI_AGENT_PLAYBOOK.md)）を整備しました。
  - 観測層として Windows OCR、`scenes.yaml` / `regions.yaml` 判定、`describe` API、`GET /v1/frame` 差分・`diff_crop`、`hold` / `trajectory` / 中立強制解除 `neutral`、および Gemini Decision 2 連携を追加しました。
  - 自律実行・検証層として協調 `watch` 回復ルール、メモリ上ジョブキュー、通知連携、Switch なしで検証できるヘッドレス再生（`replay`）、`Recognizer` プラグイン登録簿を追加しました。
- **Blockly サブシステムのクリーンルーム全面刷新**:
  - 6 カテゴリ構成・アイコン刷新・スティック操作ポップオーバー・ダークテーマ改善・検索・外部 `.py` 編集保護・入力設定モーダル（`POKECON_INPUTS`）を実装し、Control API / MCP からのパッチ編集・試し実行連携に対応しました。
  - 本体 GUI と Blockly 間のポーズ／再開即時同期（`_cmd_lock` 排他）および記録中の直接入力・コマンド実行の双方向排他を強化しました。
  - Windows の Low 整合性レベル検出・事前案内、`os.startfile` 優先のフォルダ／ファイル起動、DirectShow COM STA 初期化への切替により起動時のブラウザ／フォルダ不開問題を修正しました。
- **配布パック `format: 1` と統合管理画面**:
  - `Packs/<name>/` 完結形式（`format: 1`）、`SKILL.md` 連携、`promote` 昇格、AST 公開 API 検証、既存コマンド合成（`self.call_command`）に対応しました。
  - **`ツール ▾ → コマンド`** の導入／削除を **`パックの管理...`** 1 画面に統合しました（一覧・詳細・逆依存警告・依存不足表示・`SKILL.md` / フォルダ起動）。
  - まとめ zip（`<name>/pokecon.json` × N、依存順導入・全件事前検証・途中失敗時ロールバック）、`requires` 依存パック込み書き出し（`--with-deps` / GUI チェックボックス）、`https://` / GitHub Release（添付 zip 選択＋zipball フォールバック）からの導入に対応しました。
- **ランチャーの Control API 対応**:
  - プロファイル選択ランチャー（[`SerialController/launcher.py`](SerialController/launcher.py)）に Control API モード列・4 択ラジオボタン（直接入力時の警告表示付き）・`.runtime/launcher_prefs.json` 永続化・CLI 上書きフラグを追加しました。

### ver0.1.0

- 旧 Modified 版から引き継いでいたバージョン番号（`4.0.2`）を、Re: として `0.1.0` に変更しました。transport プラグインとスクリプトパックの `min_app_version` / `minAppVersion` の基準も `0.1.0` に揃えました。
- Modified 版 `release/v4.0` から履歴を継承し、開発先を `main` へ移しました。CI の Python も [`.python-version`](.python-version)（`3.12.15`）を正本として `uv` で用意する構成にしています。
- メイン画面をライト／ダーク両対応の 4 タブ構成（`▶ コマンド` / `🎮 操作` / `🔌 接続` / `⚙ 機器`）、単一ヘッダ（`Ctrl+K` コマンド検索、実行操作、`🧩 Blockly`、`ツール ▾`）、下部ステータスバーへ刷新しました。
- ログ欄に `UDEV Gothic`（OFL 1.1）を同梱し、Windows では Win32 GDI 仮想コンソールを標準バックエンドとして採用しました（非 Windows やエラー時は `tk.Text` にフォールバック）。`Ctrl+ホイール` 拡大縮小と `✕`/`▲` のフィルタ切替・解除に対応しています。
- プレビュー時計・描画基盤（GDI / SDL）と BCON 通信（JSON IPC 別プロセス版）を再実装しました。
- 実行前入力（`POKECON_INPUTS`）の型と UI を拡張し（`float` / `bool` / `str`、`詳細...` ダイアログ、セッション内の前回値記憶）、タグ 2 行超過時の `+N 個 ▾` 折りたたみ、仮想コントローラのフローティング表示、操作ログの間引き設定を追加しました。
- 接続済み BCON のプレイヤー LED（1P–8P）を下部ステータスバーに表示し、Bluetooth タイムアウト時の消灯と「一覧更新」からの Switch 再接続要求に対応しました。
- 破損した設定ファイルの退避と、ランチャーのプロファイル複製時の文字コード・改行保持に対応しました。
- `Poke-Controller-Modified-Extension`（ext 版）向けの互換 API をクリーンルーム実装で追加しました（`crop_fmt` / `BGR_range` / 二値化 / `ndarray` 入力 / `isContainedImage` / 画像 I/O、3 面レンダラ対応の `displayRectangle`・`displayText`・`popupImage`、`Commands.SwitchKeyboard`、`holdChange`、2 画面ログ `print_*`、`dialogue` の `desc`・`["Next"]` 複数列、切り抜き付き Discord 通知、`LINE_*` 互換スタブ、Socket / MQTT 通信）。
- スクリプト互換性を事前診断する [`tools/probes/ext_compat_audit.py`](tools/probes/ext_compat_audit.py) を追加しました。

<details>
<summary>旧 Poke-Controller Modified 時代（ver4.0.2 以前）の変更履歴</summary>

### ver4.0.2

- BCON 設定を別ウィンドウから設定タブへ統合しました（`switch-bcon` / `switch-bcon-proc` 選択時）。
- 起動直後に画面全体が固まる不具合と、photo 描画時のマウススティック操作不具合を修正しました。
- `Ctrl+Shift+左クリック` ドラッグの範囲キャプチャで、保存結果と保存先をログ欄に表示するようにしました。
- Switch-bcon への再接続要求・BOOTSEL 要求を ACK が返るまで再送するようにしました。
- 新フレーム到着なしでもオーバーレイだけ再描画できるようにしました。

### ver4.0.1

- Blockly エディタを拡充しました（サブルーチン、スティック内蔵パッド、表示・スクショ・Discord 通知、保持・終了・連打、音声トーン検知、画像認識の複合操作・件数取得、経過時間、実行前設定ダイアログ、タグ、サンプル 11 種）。
- BCON 通信方式を追加しました（[docs/BCON_TRANSPORT.md](docs/BCON_TRANSPORT.md)）。
- キーコンフィグでテンキー数字を区別し、プロファイル別保存に対応しました。
- マクロ記録機能と、スクリプト配布時の不足依存承認ダイアログを追加しました。
- BCON 設定画面を拡充しました（BOOTSEL 再起動、RUMBLE・プレイヤーランプ表示、baud 切替、取込保存確認、有線接続中の拒否案内）。

### ver4.0.0

詳細は [docs/V4_CHANGES.md](docs/V4_CHANGES.md) を参照してください。

- 内部構造を `pokecon/runtime/`・`pokecon/ui/`・`pokecon/domain/serial/`・`pokecon/domain/transport/` に整理しました。
- Blockly エディタ、音声対応、シリアルモニタ、スクリプト zip 配布、表示フィルタを追加しました。
- シリアル通信の堅牢化、Pico 連携（有線／無線）、並列起動、起動高速化を行いました。
- 動作要件を Python 3.12 以降（当時は `3.12.10` 固定）へ引き上げました。

### ver3.6.0

- 開発基盤を整備し（`task` / ruff / mypy）、GUI 非依存部を `SerialController/pokecon/domain/` へ分離しました。
- LINE 通知を削除し Discord 連携へ移行、`requirements.txt` を廃止して `uv` に一本化しました。
- 複数台の並列起動と Pico ファーム連携に対応しました。

### ver3.1.0（2025/03/29）

- `uv` によるパッケージ管理、最新フレーム取得キュー、Discord 連携、`loguru` 導入、キュー経由のログ描画、Python 3.12 移行を行いました。

### ver3.0 以前

- ボタン入力・関数ログの画面表示とファイル出力、画像認識枠表示、サンプルスクリプト（ソフトウェアキーボード／シリアルコード／ログ出力）、FPS・表示サイズ変更、スティックの傾き強さ・マウス操作、範囲キャプチャ、キーコンフィグ、Pokémon HOME 連携（第 7 世代までのフォルム対応）を追加しました。

</details>

## 関連リンク

- [Poke-Controller Re: Wiki](https://github.com/Moi-poke/Poke-Controller-Re/wiki) / [リリース](https://github.com/Moi-poke/Poke-Controller-Re/releases) / [Issue](https://github.com/Moi-poke/Poke-Controller-Re/issues) / [Pull Requests](https://github.com/Moi-poke/Poke-Controller-Re/pulls)
- [旧 Modified 版のリリース](https://github.com/Moi-poke/Poke-Controller-Modified/releases)
- [本家 Poke-Controller Wiki](https://github.com/KawaSwitch/Poke-Controller/wiki) / [Q&A](https://github.com/KawaSwitch/Poke-Controller/wiki/Q&A) / [過去リリース](https://github.com/KawaSwitch/Poke-Controller/releases)

## 貢献

<!-- ALL-CONTRIBUTORS-BADGE:START - Do not remove or modify this section -->
[![All Contributors](https://img.shields.io/badge/all_contributors-4-orange.svg?style=flat-square)](#contributors-)
<!-- ALL-CONTRIBUTORS-BADGE:END -->

これらの貢献者の皆様に感謝いたします（[emoji key](https://allcontributors.org/docs/en/emoji-key)）。

<!-- ALL-CONTRIBUTORS-LIST:START - Do not remove or modify this section -->
<!-- prettier-ignore-start -->
<!-- markdownlint-disable -->
<table>
  <tr>
    <td align="center"><a href="https://github.com/KawaSwitch"><img src="https://avatars3.githubusercontent.com/u/41296626?v=4" width="100px;" alt=""/><br /><sub><b>KawaSwitch</b></sub></a><br /><a href="https://github.com/KawaSwitch/Poke-Controller/commits?author=KawaSwitch" title="Code">💻</a> <a href="#maintenance-KawaSwitch" title="Maintenance">🚧</a> <a href="https://github.com/KawaSwitch/Poke-Controller/commits?author=KawaSwitch" title="Documentation">📖</a> <a href="#question-KawaSwitch" title="Answering Questions">💬</a></td>
    <td align="center"><a href="https://github.com/Moi-poke"><img src="https://avatars1.githubusercontent.com/u/59233665?v=4" width="100px;" alt=""/><br /><sub><b>Moi-poke</b></sub></a><br /><a href="https://github.com/KawaSwitch/Poke-Controller/commits?author=Moi-poke" title="Code">💻</a> <a href="#question-Moi-poke" title="Answering Questions">💬</a></td>
    <td align="center"><a href="https://github.com/xv13"><img src="https://avatars2.githubusercontent.com/u/47322147?v=4" width="100px;" alt=""/><br /><sub><b>xv13</b></sub></a><br /><a href="https://github.com/KawaSwitch/Poke-Controller/issues?q=author%3Axv13" title="Bug reports">🐛</a></td>
	<td align="center"><a href="https://github.com/vyPeony"><img src="https://avatars0.githubusercontent.com/u/39150264?v=4" width="100px;" alt=""/><br /><sub><b>vyPeony</b></sub></a><br /><a href="https://github.com/KawaSwitch/Poke-Controller/commits?author=vyPeony" title="Code">💻</a></td>
  </tr>
</table>

<!-- markdownlint-enable -->
<!-- prettier-ignore-end -->
<!-- ALL-CONTRIBUTORS-LIST:END -->

このプロジェクトは [all-contributors](https://github.com/all-contributors/all-contributors) 仕様に準拠しています。どのような貢献も歓迎します。

## ライセンス

本プロジェクトは MIT ライセンスのもとで公開されています。詳細は [LICENSE](LICENSE) を参照してください。
