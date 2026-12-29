# Switch 2 画面判定・最速日付変更・サブコマンド再利用

Nintendo Switch 2 向けの画面判定 API（`self.switch2`）、型付きサブコマンド呼び出し（`self.use()`）、および同梱コマンド [`FastDateChangeSwitch2.py`](../SerialController/Commands/PythonCommands/FastDateChangeSwitch2.py) / [`Switch2HomeCursorSample.py`](../SerialController/Commands/PythonCommands/Switch2HomeCursorSample.py) の仕様と使い方をまとめます。

## 概要と前提条件

| 項目 | 条件 |
| --- | --- |
| 対象機種 | Nintendo Switch 2 専用（Switch 1 は画面レイアウトが異なるため非対応） |
| 本体 UI・言語 | Switch 2 OS 23.x 系、日本語 UI（`日付と時刻` の表記形式 `YYYY/MM/DD HH:MM`） |
| テーマ | ダーク／ライト両テーマをフレーム輝度から自動判定 |
| 対応解像度 | `1280×720`、`1920×1080`、`640×360`、および 4:3 スクイーズ画像（`640×480`） |
| 推奨通信方式 | `switch-bcon`（有線 USB ProCon、1 Mbps）。タイミング定数はこの構成で調整済み |
| カメラ映像 | キャプチャボード等による映像取得が必須（`ImageProcPythonCommand`） |

## `self.use()` による別コマンドの再利用

`PythonCommand.use()` は、別コマンドクラスを親コマンドの実行コンテキスト（カメラ・入力・停止制御）に紐づけて取得し、任意の公開メソッドを 1 行で呼び出すための API です（定義: [`SerialController/pokecon/app/python_command_base.py`](../SerialController/pokecon/app/python_command_base.py)）。

```python
def use(self, cmd_cls: type[_TCmd], *, fresh: bool = False) -> _TCmd
```

- **インスタンスのキャッシュ**: 親コマンドの 1 回の実行中は `cmd_cls` ごとにインスタンスをキャッシュし、OCR エンジンや追跡日時などの内部状態を再利用します。毎回新規インスタンスが必要な場合のみ `fresh=True` を指定します。
- **型の制約**: `cmd_cls` は `PythonCommand` のサブクラスである必要があります。画像処理コマンド（`ImageProcPythonCommand` サブクラス）を `use()` する場合は、親コマンドもカメラ付きである必要があります（満たさない場合は `TypeError`）。
- **`self.call_command()` との使い分け**: `self.call_command(name)` は登録名（`NAME`）で `do()` を呼び出すための仕組みで、パックからの疎結合呼び出し向けです。`self.use(cmd_cls)` はクラス指定により型補完と任意メソッド（例: `set_target_date()`）の直接呼び出しに向きます。

```python
from Commands.PythonCommandBase import ImageProcPythonCommand
from Commands.PythonCommands.FastDateChangeSwitch2 import FastDateChangeSwitch2


class MyRoutine(ImageProcPythonCommand):
    NAME = "日付変更を使う例"

    def do(self) -> None:
        date_cmd = self.use(FastDateChangeSwitch2)
        ok = date_cmd.change_date_once(1)
        if not ok:
            print("日付変更に失敗しました")
```

## `self.switch2`（`Switch2Handle`）API リファレンス

`ImageProcPythonCommand.switch2` プロパティは、副作用を持たない Switch 2 読み取り・判定窓口 [`Switch2Handle`](../SerialController/pokecon/runtime/switch2_handle.py) を返します。

- すべてのメソッドは `frame: np.ndarray | None = None` を受け取り、`None` のときは `self.camera.readFrame()` を自動取得します。
- カメラ未取得やフレーム取得失敗時は例外を投げず、`False` / `None` / `NONE_CURSOR` / `-1` を安全に返します。
- 内部の純粋判定ロジックは [`domain/switch_home.py`](../SerialController/pokecon/domain/switch_home.py) と [`domain/switch2_settings.py`](../SerialController/pokecon/domain/switch2_settings.py)（OpenCV + NumPy のみ）に分離されています。

### メソッド一覧（全 15 件）

| メソッド | 引数（`frame=None` 以外） | 戻り値 | 用途 |
| --- | --- | --- | --- |
| `theme()` | — | `UiTheme \| None` | 現在フレームのテーマ（`"dark"` / `"light"`）を自動判定 |
| `is_home()` | — | `bool` | Switch 2 ホーム画面か判定 |
| `home_cursor()` | `check_home: bool = True`, `max_users: int = 8` | `HomeCursor` | ホーム画面 3 行（`user` / `game` / `bottom`）のカーソル位置を検出 |
| `bottom_bar_index()` | — | `int` | 下部ピルバー 10 アイコンのフォーカス添字（`0..9`、未選択は `-1`） |
| `is_settings()` | — | `bool` | 設定の分割ペイン画面か判定 |
| `is_settings_left_sys()` | — | `bool` | 設定画面で左ペイン「本体」が選択状態か判定 |
| `is_settings_left_sys_box_lit()` | — | `bool` | 右ペイン描画を待たず左ペイン最下段「本体」枠の点灯だけを判定 |
| `is_settings_left_sys_focused()` | — | `bool` | 設定画面で左ペイン「本体」枠そのものにフォーカスがあるか判定 |
| `is_settings_top()` | — | `bool` | 設定画面で左ペイン最上段「機内モード」が選択状態か判定 |
| `is_dt_menu()` | — | `bool` | 「日付と時刻」サブメニュー画面か判定 |
| `is_dt_menu_row3_focused()` | — | `bool` | 「日付と時刻」メニューで 3 行目「現在の日付と時刻」が選択中か判定 |
| `is_auto_sync_on()` | — | `bool` | 「インターネットで時間をあわせる」トグルが ON か判定 |
| `is_date_edit()` | — | `bool` | 「現在の日付と時刻」編集画面か判定 |
| `read_dt_menu_datetime_fast()` | `min_score: float \| None = None`, `min_margin: float = 0.06` | `datetime \| None` | 内蔵数字テンプレート（`12×16`）で日時を高速読み取り |
| `read_dt_menu_datetime()` | `use_ocr_fallback: bool = True` | `datetime \| None` | 高速テンプレート優先＋低信頼時・自動取得 ON 時に Windows OCR へフォールバック |

### `HomeCursor` と下部ピルバー識別名

`home_cursor()` が返す `HomeCursor` は frozen dataclass で、以下のフィールドを持ちます。

| フィールド | 型 | 内容 |
| --- | --- | --- |
| `row` | `"user" \| "game" \| "bottom" \| "none"` | 検出した行 |
| `index` | `int` | 行内の添字（未検出時は `-1`）。中段右端「もっとみる」は `row="game"`, `index=4` |
| `score` | `float` | 検出スコア（生値） |
| `confidence` | `float` | 確信度 |
| `bbox` | `tuple[int, int, int, int] \| None` | 画像ピクセル座標の矩形 `(x1, y1, x2, y2)` |
| `center_x` | `float \| None` | 正規化中心 X 座標（`0.0〜1.0`） |
| `scrolled` | `bool` | 中段ゲーム行で標準スロット位置から横スクロールした状態か |
| `name` | `str` | 要素名（例: `"user_0"`, `"game_0"`, `"more"`, `"settings"`） |
| `found` | `bool`（property） | `row != "none" and index >= 0` |

下部ピルバー（`row="bottom"`）の添字 `0..9` と `BOTTOM_BAR_NAMES` の対応は次のとおりです。

| `index` | `0` | `1` | `2` | `3` | `4` | `5` | `6` | `7` | `8` | `9` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `name` | `online` | `game_chat` | `news` | `eshop` | `album` | `gameshare` | `controllers` | `virtual_game_card` | `settings` | `sleep` |

## 同梱コマンド ①: `FastDateChangeSwitch2.py`（最速日付変更 Switch2）

- **ファイル**: [`SerialController/Commands/PythonCommands/FastDateChangeSwitch2.py`](../SerialController/Commands/PythonCommands/FastDateChangeSwitch2.py)
- **表示名（`NAME`）**: `最速日付変更 Switch2（OBS映像確認・自動復帰）`
- **画面遷移**: ホーム画面 → 設定 → 本体 → 日付と時刻 → 現在の日付と時刻 → 日付変更＆確定 → ホーム画面

![最速日付変更の実行例（日付と時刻メニュー）](images/switch2-date-change.png)

ホーム画面の開始位置（上段ユーザー・中段ゲーム・下段バー・スクロール位置）を自動検出し、`設定` アイコンへ遷移します。編集画面では年・月変更時の Switch 2 固有の日付クランプ（例: 1/31 → 月+1 で 2/28）を再現し、月末・うるう年・年末跨ぎや任意日時へのジャンプに対応します。

### 動作モード（`MODE`）と主要クラス変数

| `MODE` | 動作 |
| --- | --- |
| `"step"`（既定） | `DELTA_DAYS` 日ずつ `REPEAT_COUNT` 回変更 |
| `"sequence"` | `DELTA_SEQUENCE`（例: `(1, -1)`）の増減列を「日付と時刻」画面に滞在したまま連続実行 |
| `"target_date"` | `TARGET_DATE` / `TARGET_TIME` の任意日時へ直接ジャンプ |
| `"auto_sync_on"` | 「インターネットで時間をあわせる」を ON にする |
| `"auto_sync_off"` | 「インターネットで時間をあわせる」を OFF にする |
| `"resync_off"` | インターネット同期で現在時刻へ戻してから自動取得を OFF にする |

| クラス変数 | 既定値 | 内容 |
| --- | --- | --- |
| `DELTA_DAYS` | `1` | `MODE="step"` 時の 1 回あたりの増減日数 |
| `DELTA_SEQUENCE` | `(1, -1)` | `MODE="sequence"` 時の増減日数タプル |
| `REPEAT_COUNT` | `1` | `MODE="step"` 時の繰り返し回数 |
| `RETURN_TO_HOME` | `True` | `False` かつ連続実行時は、2 回目以降ホームへ戻らず「日付と時刻」画面に滞在して高速化 |
| `TARGET_DATE` | `(2027, 1, 1)` | `MODE="target_date"` 時の `(年, 月, 日)` |
| `TARGET_TIME` | `None` | `MODE="target_date"` 時の `(時, 分)`（`None` なら時刻は維持） |
| `MAX_RETRIES` | `3` | 画面遷移失敗時の自動復帰・再試行上限回数 |

### 公開メソッド一覧（`self.use(FastDateChangeSwitch2)` 経由）

| メソッド | 主な引数 | 戻り値 | 用途 |
| --- | --- | --- | --- |
| `change_date_once()` | `delta_days=1, *, return_to_home=True, stay_in_dt_menu=False` | `bool` | 日付を `delta_days` 日変更（自動取得 ON 時は自動解除） |
| `advance_days_repeated()` | `delta_days=1, repeat_count=1, *, return_to_home_each=True` | `int` | `repeat_count` 回連続変更し、成功回数を返す |
| `run_delta_sequence()` | `deltas, *, return_to_home=True` | `int` | 異なる増減列（例: `(1, -1)`）を滞在実行し、成功回数を返す |
| `set_target_date()` | `year, month, day, hour=None, minute=None, *, return_to_home=True` | `bool` | 任意の日付・時刻へ直接ジャンプ |
| `set_auto_sync()` | `enabled, *, return_to_home=True` | `bool` | 「インターネットで時間をあわせる」を ON/OFF 切替 |
| `resync_and_turn_off()` | `*, return_to_home=True` | `bool` | インターネット同期後に自動取得を OFF に戻す |

```python
from Commands.PythonCommandBase import ImageProcPythonCommand
from Commands.PythonCommands.FastDateChangeSwitch2 import FastDateChangeSwitch2


class DateSeqExample(ImageProcPythonCommand):
    NAME = "日付+1から-1連続の例"

    def do(self) -> None:
        dc = self.use(FastDateChangeSwitch2)
        # 「日付と時刻」画面に滞在したまま +1 日 → -1 日を実行し、最後にホームへ戻る
        dc.run_delta_sequence((1, -1), return_to_home=True)
        # 任意の日付（時刻維持）へジャンプする例
        dc.set_target_date(2027, 3, 15, return_to_home=True)
```

### 実測目安（参考値）

測定環境: Switch 2（OS 23.0.0）、`switch-bcon` 有線 USB ProCon（COM3 / 1 Mbps）、Live Gamer EXTREME 3（1280×720）、Windows。

| 項目 | 目安 | 備考 |
| --- | --- | --- |
| 単発 `+1` 日（ホーム往復込み） | 約 `5.05〜5.08 s` | ダーク／ライト両テーマ（確定 `A` 後の直接 HOME 復帰を含む） |
| `(+1, -1)` 連続変更（滞在実行） | 約 `6.1〜6.2 s` | ダーク `6.187 s`（`4.687 s + 1.497 s`）、ライト `6.105 s`（`4.540 s + 1.563 s`） |
| 内蔵数字テンプレート認識 | `< 0.8 ms` | ダーク約 `0.51 ms`、ライト約 `0.74 ms`（自動取得 ON 時や低信頼時のみ Windows OCR へフォールバック） |

実際の所要時間はキャプチャ遅延、フレームレート、USB 接続環境によって前後します。

## 同梱コマンド ②: `Switch2HomeCursorSample.py`（ホームカーソル確認サンプル）

- **ファイル**: [`SerialController/Commands/PythonCommands/Switch2HomeCursorSample.py`](../SerialController/Commands/PythonCommands/Switch2HomeCursorSample.py)
- **表示名（`NAME`）**: `Switch2 ホームカーソル確認サンプル`（タグ: `Sample`, `Switch2`）
- **動作**: 読み取り専用（ボタン入力なし）。カーソル位置が変化したときだけログ出力し、プレビュー上に検出枠とラベルを重ね表示します。

![Switch 2 ホームカーソル検出オーバーレイ](images/switch2-home-cursor.png)

| クラス変数 | 既定値 | 内容 |
| --- | --- | --- |
| `DURATION_S` | `0.0` | 監視時間（秒）。`0` 以下なら「停止」ボタンを押すまで継続 |
| `POLL_INTERVAL_S` | `0.05` | 判定間隔（秒） |
| `SHOW_OVERLAY` | `True` | プレビュー画面上に検出枠（`user`: 緑、`game`: 黄、`bottom`: 水色）とラベルを表示 |

## 前提・制約と調整のヒント

- **Switch 1 は非対応**: アイコン座標・設定画面レイアウト・配色・日時表記が Switch 2 専用です。
- **日本語 UI 前提**: OCR フォールバックおよび日時テンプレートは日本語 UI（`YYYY/MM/DD HH:MM`）を想定しています。
- **自動取得 ON 時の挙動**: `FastDateChangeSwitch2` で「インターネットで時間をあわせる」が ON の場合、左下の白文字を Windows OCR で読み取った上で自動的に OFF へ切り替えて変更を行います。Windows OCR が利用できない環境では `read_dt_menu_datetime()` がフォールバックできず、ソフトウェア追跡値または失敗扱いになります。
- **通信方式・遅延差の調整**: `legacy_text` やキャプチャ遅延の大きい環境（OBS 仮想カメラ経由等）で入力抜け・早期判定が起きる場合は、`FastDateChangeSwitch2` の `S1_STEP_S` / `RIGHT_SETTLE_WAIT_S` / `EDIT_VERT_REPEAT_S` / `CONFIRM_HOME_DIRECT_WAIT_S` などのクラス変数を大きめに調整してください。
- **モジュール変更時の注意**: `Commands/PythonCommands/` 配下はライブ再読込（`F5`）できますが、`pokecon/domain/switch_*.py` や `pokecon/runtime/switch2_handle.py` の変更はアプリ本体の再起動が必要です。
