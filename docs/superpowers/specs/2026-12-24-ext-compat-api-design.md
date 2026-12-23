# Poke-Controller Modified Extension 互換 API 設計書（クリーンルーム実装）

- **作成日**: 2026-12-24
- **対象リポジトリ**: `Poke-Controller-Re`
- **参照仕様**: `futo030/Poke-Controller-Modified-Extension` の公開ドキュメント（`docs/command-guide.md`, `SerialController/assets/manual/scripting.md`）に定義された公開 API 仕様（関数名・引数・戻り値・外部挙動）

---

## 1. 目的とクリーンルーム方針

### 1.1 目的
`Poke-Controller-Re`（以下 **Re:**）は UI・GPU/GDI プレビュー・BCON バイナリ通信・Blockly・回復エラー制御・テスト基盤で先行している一方、コミュニティ配布スクリプトの多くは `Poke-Controller-Modified-Extension`（以下 **ext 版**）の豊富なコマンド基底クラス API に依存しており、Re: 上では `AttributeError` / `TypeError` / `ModuleNotFoundError` で実行できないケースが多い。

本設計では、**Re: の UI・アーキテクチャ・ゲート品質を一切崩さずに、ext 版向け Switch 自動化スクリプトをそのまま実行できる互換 API 面をクリーンルーム実装で段階的に整備する**。

### 1.2 クリーンルーム実装の原則
1. **仕様のみ参照・実装はゼロから**: ext 版の実装コードは移植しない。公開ドキュメント上の関数名・引数仕様・期待される外部挙動のみを契約とし、内部実装は Re: の層構造（`pokecon/domain/`, `pokecon/ui/`, `pokecon/app/`）にネイティブに書き起こす。
2. **ライセンス・保守性の分離**: ソース流用を避けることでライセンス混在リスクを排除し、Re: の型チェック（`mypy`）・リンタ（`ruff`）・層境界（`task bounds`）・公開 API 契約（`task api` / `task userapi`）を完全に維持する。
3. **既存 Re: / Modified / Blockly との 100% 後方互換**: 既存のメソッド名・既定挙動・位置引数呼び出しを壊さない。
4. **スレッド安全と 3 面プレビュー維持**:
   - ワーカースレッドから直接 Tkinter を触らない（`LogPane` キュー、`command_dialog._GUI_TASKS`、`overlay_spec` 経由）。
   - プレビュー描画は `SDL` / `GDI` / `PhotoImage` の 3 面すべてで動作する抽象層へ載せる。

### 1.3 明示的な非対象（スコープ外）
- ext 版の GUI レイアウト・メニュー・設定画面構成の再現
- Switch 以外の他機種（3DS / DS / GC、Qingpi / 3DS Controller / FTDI DS 基板、`Touch` / `TouchMove` / `Button.POWER` 等）のサポート（必要になれば別設計で追加）
- `LINE Notify` の実通信（サービス終了済みのため、スクリプトを落とさない互換スタブ＋任意フォールバックのみ提供）

---

## 2. 現行 Re: vs ext 版 公開 API 互換マトリクス

凡例:
- **OK**: そのまま互換動作
- **SIG**: メソッドはあるが ext 版の引数（キーワード引数・位置引数）が不足・不一致
- **MISS**: メソッドまたはモジュール自体が未実装
- **STUB**: 互換維持のため非破壊スタブまたは代替動作で実装

### 2.1 画像認識（`ImageProcPythonCommand` / `pokecon/domain/vision/`）

| ext 版 API | Re: 現状 | 状態 | 不足仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `isContainTemplate(template_path, threshold=0.7, ...)` | 実装済み（9引数） | **SIG** | `crop_fmt=""`, `BGR_range=None`, `threshold_binary=None`, `crop_template=None`, `color=None`, `not_show_false=None`, `use_gpu=False` を既存引数の後ろに追加。`crop_fmt` 指定時は 8 パターン座標変換を適用。 | 1 |
| `isContainTemplate_max(template_path_list, threshold=0.7, ...)` | 実装済み（9引数） | **SIG** | `isContainTemplate` 同様の `crop_fmt`, `BGR_range`, `threshold_binary`, `mask_path`, `color` 等の互換引数を追加。戻り値 `(argmax, max_val_list, judge_threshold_list)` を維持。 | 1 |
| `isContainTemplateGPU(template_path, ...)` | 実装済み（5引数） | **SIG** | `show_position`, `show_only_true_rect`, `ms`, `crop_fmt`, `crop`, `mask_path` 等の互換引数を受理。CUDA 無効時の明確なエラー（または明示オプション時の CPU フォールバック）を整理。 | 1 |
| `getCameraImage(crop_fmt="", crop=[])` | 未実装（内部 `_readFrameOrRaise` のみ） | **MISS** | カメラ最新フレーム（BGR `np.ndarray`、copy 返し）を取得し、`crop_fmt` / `crop` が指定されていれば切り抜いて返す。 | 1 |
| `getInterframeDiff(frame1, frame2, frame3, threshold)` | 実装済み | **OK** | 現行実装を維持。 | - |

#### `crop_fmt` 座標変換仕様（`pokecon/domain/vision/crop.py` へ新設）
`crop` は 4 要素の数値シーケンス。左上原点、戻り値は Re: 標準の `(x1, y1, x2, y2)`（整数）に正規化する。

| `crop_fmt` | `crop` 要素順 | `(x1, y1, x2, y2)` 変換 |
|---|---|---|
| `""` / `None`（未指定） | `[]` なら全画面、4要素なら `[x1, y1, x2, y2]` | Re: 既存互換のまま |
| `1` / `"1"` | `[x1, y1, x2, y2]` | `(x1, y1, x2, y2)` |
| `2` / `"2"` | `[x, y, w, h]` | `(x, y, x + w, y + h)` |
| `3` / `"3"` | `[x1, x2, y1, y2]` | `(x1, y1, x2, y2)` |
| `4` / `"4"` | `[x, w, y, h]` | `(x, y, x + w, y + h)` |
| `11` / `"11"` | `[y1, x1, y2, x2]` | `(x1, y1, x2, y2)` |
| `12` / `"12"` | `[y, x, h, w]` | `(x, y, x + w, y + h)` |
| `13` / `"13"` | `[y1, y2, x1, x2]` | `(x1, y1, x2, y2)` |
| `14` / `"14"` | `[y, h, x, w]` | `(x, y, x + w, y + h)` |

---

### 2.2 画像 I/O・テンプレートパス（`ImageProcPythonCommand` / `pokecon/domain/vision/`）

| ext 版 API | Re: 現状 | 状態 | 仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `setTemplateDir(path)` | 未実装 | **MISS** | インスタンス単位でテンプレート探索ルートを上書き可能にする（相対なら `Template/` 基準、絶対ならそのまま）。未設定時は従来どおり `TEMPLATE_PATH`。 | 1 |
| `get_filespec(filename, mode="t")` | 未実装 | **MISS** | `mode="t"` はテンプレート基準（`setTemplateDir` 反映）、`mode="c"` は `Captures/` 基準の実パスを返す。パス越境を安全に扱う。 | 1 |
| `openImage(filename, mode="t")` | 未実装 | **MISS** | `get_filespec(filename, mode)` で解決した画像を OpenCV BGR（日本語パス対応 `imdecode` 経路）で読み込む。 | 1 |
| `saveCapture(filename=None, crop_fmt="", crop=[], mode=True)` | 未実装（`saveFrame` のみ） | **MISS** | カメラ画像（必要なら `crop_fmt` / `crop` 切り抜き）を `Captures/` に保存。`filename=None` 時は日時ファイル名、拡張子 `.png` 自動補完。`mode=True` は日時ベース／上書き回避規約に従う。 | 1 |
| `popupImage(crop_fmt="", crop=[], title="image")` | 未実装 | **MISS** | GUI スレッド委譲（`Toplevel` + `Label`）で現在のカメラ画像（または切り抜き）を別窓表示。CUI/ヘッドレスではログ出力のみして安全に無視。 | 3 |

---

### 2.3 操作・キーボード入力（`PythonCommand` / `pokecon/domain/`）

| ext 版 API | Re: 現状 | 状態 | 仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `press`, `pressRep`, `hold`, `holdEnd`, `wait`, `short_wait`, `checkIfAlive`, `finish`, `timeLeap`, `direct_serial`, `reload_com_port` | 実装済み | **OK** | 現行実装を維持。 | - |
| `holdChange(buttons, wait=0.1)` | 未実装 | **MISS** | 押下中ホールド対象を切り替える（既存ホールドとの差分解放→新ホールド適用→`wait`→`checkIfAlive`）。`OperateMixin` に追加。 | 2 |
| `Commands.SwitchKeyboard` (`KEY`) | 未実装 | **MISS** | `SerialController/Commands/SwitchKeyboard.py` を新設し、`api_surface.py` / `user_api_allowlist.py` に登録。 | 3 |
| `KeyBoard_Init()` | 未実装 | **MISS** | キーボード送信状態の初期化（`bcon_keyboard` / テキストシリアル両対応の抽象入口）。 | 3 |
| `TypeString(text)` / `TypeStringln(text)` | 未実装（内部 `bcon_keyboard.send_text` あり） | **MISS** | 1文字ずつキー送出（`TypeStringln` は末尾に Enter）。BCON 接続時は `bcon_keyboard` を再利用、`legacy_text` 時は対応フォーマットまたは明確な警告。 | 3 |
| `TypeKey(key, show_value=False)` / `PressKey(key)` / `ReleaseKey(key)` | 未実装 | **MISS** | 単発打鍵・押しっぱなし・解放。コマンド終了時 `_cleanup` で押しっぱなしキーを必ず解放する。 | 3 |

---

### 2.4 出力・2 画面ログ（`PythonCommand` / `pokecon/ui/LogPane.py`）

| ext 版 API | Re: 現状 | 状態 | 仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `print(...)` | 標準出力リダイレクト | **OK** | Re: 標準ログ（Output#1 相当）へ出力。 | - |
| `print_t1(*args, sep=" ", end="\n")` | 未実装 | **MISS** | 標準ログ（Output#1）へ出力。 | 2 |
| `print_t2(*args, sep=" ", end="\n")` | 未実装（`print2` あり） | **MISS** | 副ログ（Output#2＝`print2` 経路）へ出力。 | 2 |
| `print_ts(*args, ...)` / `print_s(*args, ...)` | 未実装 | **MISS** | Stdout 選択側（Re: では標準ログ）へ出力。 | 2 |
| `print_t(*args, ...)` | 未実装 | **MISS** | Stdout 非選択側（Re: では副ログ `print2` 経路）へ出力。 | 2 |
| `print_t1b(mode, *args, ...)` / `print_t2b(mode, ...)` / `print_tb(mode, ...)` / `print_tbs(mode, ...)` | 未実装 | **MISS** | `mode="a"`（追記）、`mode="w"`（対象欄クリア後に書き込み）、`mode="d"`（対象欄クリアのみ）。`LogPane` にスレッド安全なクリア命令キューイベントを追加して実装。 | 2 |

---

### 2.5 入力ダイアログ（`PythonCommand` / `pokecon/ui/command_dialog.py`, `dialog_widgets.py`）

| ext 版 API | Re: 現状 | 状態 | 仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `dialogue(title, message, desc=None, need=list)` | `dialogue(title, message, need=list)` | **SIG** | `desc: str | None = None` を追加。**衝突回避**: 第 3 引数に `type`（`list` / `dict`）が位置渡しされた場合は `need` として解釈し、既存 Re: スクリプトを壊さない。`desc` が文字列ならタイトル下に説明ラベルを表示。 | 2 |
| `dialogue6widget(title, dialogue_list, desc=None, need=list)` | `dialogue6widget(title, dialogue_list, need=list)` | **SIG** | 同上（`desc` 追加＋位置引数 `type` 自動判別）。ウィジェット種別（`Entry`, `Check`, `Radio`, `Spin`, `Scale`, `Combo` の大文字小文字揺れ・初期値省略）を契約テストで保証。 | 2 |

---

### 2.6 通知（`PythonCommand` / `ImageProcPythonCommand` / `DiscordNotify.py`）

| ext 版 API | Re: 現状 | 状態 | 仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `discord_text(content="", index=0, keys="DISCORD_WEBHOOK", name=None)` | `discord_text(content="", index=0, name=None)` | **SIG** | `keys` を追加。Re: の `discord.yml` 運用を優先しつつ、`keys` 経由の呼び出しで `TypeError` を起こさない（`name` 未指定時に `keys` が既定以外の値で Webhook 名に一致すれば照合）。 | 2 |
| `discord_image(content="", index=0, crop_fmt="", crop=[], keys="DISCORD_WEBHOOK", name=None)` | `discord_image(content="", index=0, name=None)` | **SIG** | `crop_fmt`, `crop`, `keys` を追加。`crop` 指定時はフレームを切り抜いて PNG 化し Discord へ送信。 | 2 |
| `LINE_text(txt, token="token")` / `LINE_image(txt, crop_fmt="", crop=[], token="token")` | 未実装 | **STUB** | LINE Notify サービス終了済みのため、例外を出さず警告ログ＋任意で Discord へフォールバック転送する互換メソッドとして提供。 | 2 |

---

### 2.7 プレビュー描画（`ImageProcPythonCommand` / `pokecon/domain/preview/`, `pokecon/ui/preview/`）

| ext 版 API | Re: 現状 | 状態 | 仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `displayRectangle(max_loc, width, height, tag=None, ms=2000, color=["blue", "orange"])` | 未実装（`gui.ImgRect` は単一枠のみ） | **MISS** | `overlay_spec` と 3 面レンダラ（SDL / GDI / Photo）を複数タグ付き矩形対応に拡張し、コマンドスレッドから安全に積めるようにする。`color` の単色／2色リスト指定を吸収。 | 3 |
| `displayText(position, txt, tag=None, ms=2000, font=..., fontsize=20, color="black")` | 未実装（左上固定 `BadgeState` のみ） | **MISS** | 任意座標・タグ・寿命（`ms`）付きテキストオーバーレイを 3 面レンダラへ追加。 | 3 |
| `deleteRectangle(tag=None)` / `deleteText(tag=None)` | 未実装 | **MISS** | `ms=0` 常駐表示の明示消去・タグ指定消去用（`tag=None` は全消去）。 | 3 |

---

### 2.8 通信連携（`PythonCommand` / `pokecon/domain/comm/` 新設）

| ext 版 API | Re: 現状 | 状態 | 仕様・マッピング方針 | Phase |
|---|---|---|---|---|
| `socket_change_alive` / `socket_change_ipaddr` / `socket_change_port` / `socket_connect` / `socket_disconnect` / `socket_transmit_message` / `socket_receive_message` / `socket_receive_message2` | 未実装 | **MISS** | `pokecon/domain/comm/socket_mixin.py` として標準ライブラリ `socket` ベースでクリーンルーム実装。`stop_event` 連動でハング防止。 | 4 |
| `mqtt_change_broker_address` / `mqtt_change_id` / `mqtt_change_pub_token` / `mqtt_change_sub_token` / `mqtt_change_clientId` / `mqtt_transmit_message` / `mqtt_receive_message` | 未実装 | **MISS** | `pokecon/domain/comm/mqtt_mixin.py` として遅延 import（`paho.mqtt`）で実装。未導入環境では明確な `RecoverableError` で案内。 | 4 |

---

## 3. 位置引数・シグネチャ衝突の解決ルール

Re: 既存スクリプトと ext 版スクリプトの双方を壊さないため、以下の 3 ルールを徹底する。

1. **`dialogue` / `dialogue6widget`**:
   - シグネチャは `(self, title, message, desc=None, need=list)` とする。
   - 実行時に `isinstance(desc, type)`（例: `dialogue("題", ["A"], dict)`）を検知したら `need = desc; desc = None` へ自動補正する。
2. **`discord_text` / `discord_image`**:
   - Re: 側で `discord_text(content, index, name)` と位置引数 3 つで呼ばれるケースを想定し、キーワード優先で安全に処理する（`discord_image` の既存 3 引数呼び出し `discord_image("msg", 0, "hook")` も `crop_fmt` が `""`/数値以外かつ `crop` 空・`name` None の場合、Webhook 名に一致すれば `name` へフォールバックする等の安全弁を検討）。
3. **`isContainTemplate` / `isContainTemplate_max`**:
   - 既存の先頭 9 引数の順序は変更しない。ext 版固有引数（`crop_fmt`, `BGR_range`, `threshold_binary`, `crop_template`, `color`, `not_show_false`, `use_gpu`）はその後ろにデフォルト値付きで追加する。

---

## 4. フェーズ別実装計画と完了基準

| Phase | 対象範囲 | 主な変更ファイル | 完了基準（DoD） |
|---|---|---|---|
| **Phase 0** | 互換仕様書 + AST 監査ツール | `docs/superpowers/specs/2026-12-24-ext-compat-api-design.md`, `tools/probes/ext_compat_audit.py` | 現行差分レポート出力 + 任意スクリプトの AST 診断動作 + `ruff` / `mypy` / `docs` 通過 |
| **Phase 1** | 画像認識拡張 + 画像 I/O・パス | `pokecon/domain/vision/crop.py`, `template_matching.py`, `frame_pipeline.py`, `tests/test_ext_compat_vision.py` | `crop_fmt` 全 9 パターン、`BGR_range`、`threshold_binary`、`getCameraImage`、`setTemplateDir`、`get_filespec`、`openImage`、`saveCapture` の契約テスト + `task ci` 通過 |
| **Phase 2** | `holdChange` + 2 画面出力 + ダイアログ + Discord/LINE | `CommandOperate.py`, `python_command_base.py`, `LogPane.py`, `command_dialog.py`, `dialog_widgets.py`, `DiscordNotify.py`, `tests/test_ext_compat_core.py` | 全メソッドの単体テスト + 既存位置引数互換テスト + `task ci` 通過 |
| **Phase 3** | プレビュー描画 + `popupImage` + `SwitchKeyboard` | `overlay_spec.py`, `sdl_surface.py`, `gdi_surface.py`, `preview_overlay_tools.py`, `Commands/SwitchKeyboard.py`, `api_surface.py`, `user_api_allowlist.py` | 3 面レンダラ描画テスト + `task api` / `task userapi` / `task ci` 通過 |
| **Phase 4** | Socket / MQTT 通信 + サードパーティ許容整理 | `pokecon/domain/comm/`, `user_api_allowlist.py`, `tests/test_ext_compat_comm.py` | ローカルループバック通信テスト + Stop 割り込みテスト + `task ci` 通過 |
| **Phase 5** | `isContainedImage` + `show_image` + `ndarray` 直接渡し + `dialogue6widget(["Next"])` + `template_path_name` + 監査継承解決 | `frame_pipeline.py`, `template_matching.py`, `python_command_base.py`, `dialog_widgets.py`, `ext_compat_audit.py`, `tests/test_ext_compat_phase5.py` | 逆方向照合・`ndarray`・複数列ダイアログ・`template_path_name` 契約テスト + ext サンプル全件スキャン 0 件 + `task ci` 通過 |
