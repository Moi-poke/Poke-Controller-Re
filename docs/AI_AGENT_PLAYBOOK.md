# Poke-Controller Re: AI エージェント運用プレイブック

ゲーム固有の知識や自動化スクリプトを AI エージェント（Claude Code / Codex / Antigravity 等）で安全・低トークンに作成・検証するための共通手順です。

---

## 1. 権限の 3 段階（累積階層）

| レベル | 起動フラグ（本体 / MCP） | 用途 |
|---|---|---|
| **Level 0（読み取り）** | `--control-api` / なし | 状態確認・`describe`・`wait`・`report`・`vision_*` |
| **Level 1（標準推奨）** | `--control-api-write` / `--enable-write` | **分類 A（自動化スクリプト作成） / 分類 C（整理作業）**。ジョブ実行・キュー・資産登録・`promote`・ログ書込・安全解除 `neutral` |
| **Level 2（直接入力）** | `--control-api-direct-input` / `--enable-direct-input` | 初期偵察・軸確認・分類 D（探索補助）。Level 1 を自動包含 |

> **原則**: 実行中のリアルタイム判断ループに AI を入れない。スクリプトを書いて `pokecon_run_command` → `pokecon_wait` → `pokecon_report` で回す。

---

## 2. 段階的観測（画像トークン節約）

1. **まずテキスト**: `pokecon_describe(pack=...)` で `scene`・候補一覧・登録済み領域の Windows OCR 結果を取得する（画像ゼロ・数十トークン）。
   - 小文字や白抜き文字で濁点落ち・空文字が起きる場合は `ocr_opts` で `binarize: true`（黒背景白文字なら `invert: true`）を指定する。OCR 単独でシーン判定せず、不変テンプレートや HSV 条件と併用する。
   - テンプレート照合・保存は 1280×720 に自動正規化される（OCR は元フレームから切り出して文字精細度を維持）。
2. **分からなければ縮小画像**: `pokecon_frame(max_width=640, diff_crop=true)` で差分領域のみ見る。
3. **細部確認**: `pokecon_frame(crop=[x1,y1,x2,y2], max_width=1280, format="png")` で必要箇所だけ高解像度取得する。
4. **知識の資産化**: 見て分かった目印や文字領域は `pokecon_template_add` / `pokecon_region_add` で `Packs/<pack or _draft>/` へ登録し、次回から段階 1 で済ませる。

---

## 3. 標準実験ループ（分類 A）

1. 要件確認（開始画面・終了条件・回数・許容失敗率）
2. 偵察（`describe` → 必要に応じて `frame`）と資産登録（`_draft` に `templates` / `regions` / `scenes.yaml` / `watch/*.yaml`）
3. スクリプト作成（`ImageProcPythonCommand` に `self.report` / `self.state` / `self.screen` を使う）
4. **オフライン検証（Switch 不要）**:
   ```powershell
   uv run --frozen python tools/pokecon_ctl.py replay <frames_dir> --pack _draft --json
   ```
   M7 しきい値余裕（目安: `min_margin >= 0.05`）と `watch` 誤発火ゼロを確認する。
5. 実機の少数試行：`pokecon_run_command` → `pokecon_wait` → `pokecon_report`
6. 失敗原因ごとに `watch/*.yaml` または手順を修正し、合格基準（連続 20 回 or 30 分 / 成功率 95%+）を満たしたら昇格:
   ```powershell
   uv run --frozen python tools/pokecon_ctl.py promote <pack_name> --entry-source <script.py>
   ```
7. 配布が必要なら `ScriptPackTool.py pack` で zip 化する。

---

## 4. 承認が必要な操作（安全ガード）

以下の操作は必ずユーザー確認を取ってから実行する。

- 取り消せないゲーム内操作（上書きセーブ・逃がす・売却・重要アイテム使用など）
- オンライン通信を伴う操作
- 長時間の本番放置実行の開始
- 配布用パックの `SKILL.md` / `macros` 確定更新
- 設定ファイル（上限・通知 Webhook）の変更

---

## 5. SKILL × Script Pack の配置規約（単一 SSOT）

- ゲーム固有の知識・定義・テンプレート・コマンドはすべて `SerialController/Packs/<pack_name>/` に一元配置する（`SerialController/Packs/` は `.gitignore` 対象）。
- Windows での権限問題や誤削除事故を防ぐため、**シンボリックリンク／ジャンクションは作成しない**。AI エージェントは `SerialController/Packs/*/SKILL.md` を直接参照する。
- 基盤パック（`kind: "core"`）は `entry` なしでも構成でき、作業パック（`kind: "task"`）から `"requires": ["<core_name>"]` で共有できる。
- ヘルパーモジュールは衝突防止のため `lib/<pack_slug>/...`（`pack_slug = name.replace("-", "_")`）配下に置く。
- スコープ解決順: **① 明示 `pack` → ② 実行中コマンド所属パック → ③ `requires` 依存パック → ④ `_draft`**。

---

## 6. 認識・判断手段の使い分け（ローカル / Gemini Decision 2 / Recognizer プラグイン）

本体は汎用ツールのままとし、対象ゲームのテンポや対象物に応じて以下の 3 層を使い分けます。

| 手段 | レイテンシ / コスト | 向いている用途 | 向かない用途 |
|---|---|---|---|
| **ローカル OpenCV / HSV / Windows OCR** | 約 15 ms / 無料（0 トークン） | 固定 UI・メニュー・HP バー・文字・アイコン判定。リアルタイム性が要るアクション系（例: Pokémon LEGENDS Z-A の技クールダウン・ゲージ・ロックオン判定） | 見た目や角度が大きく変化する 3D フィールド上の対象理解 |
| **`gemini-decision-2`（ステートレス補助）** | 数百 ms〜数秒 / 無料枠の範囲 | 戦闘の選択・色違い確認・稀な異常画面など、意味理解が必要な低頻度の判断 | 毎フレーム判定・高速な入力ループ内 |
| **Recognizer プラグイン（`plugins/recognizers/*.py`）** | 実装依存（ONNX CPU 等） / ローカル完結 | 本体依存を増やさずに後付けしたい軽量物体検出（YOLO/ONNX 等）やカスタム特徴量判定 | 単純なテンプレート一致や HSV で十分な UI 判定 |

- プラグインは `SerialController/plugins/recognizers/<name>.py` に `def register(register_fn): register_fn("<id>", fn)` を置くだけで起動時に隔離ロードされます（1 本の失敗は他に波及しません）。
- `fn(frame, params)` は `(matched, score)` または `{"matched": bool, "score": float, ...}` を返します。`scenes.yaml` では `kind: plugin` と `recognizer: <id>` を指定し、スクリプト内からは `self.screen.recognize("<id>", region=..., ...)` で呼び出せます。
- 同梱サンプル（`sample_blackout` / `sample_dominant_bgr`）と ONNX/YOLO 後付けひな形・手順は [SerialController/plugins/recognizers/README.md](../SerialController/plugins/recognizers/README.md) を参照してください。

---

## 7. GUI 単体実行と既存コマンドの合成（`self.call_command`）

- AI が作成した最終成果品（`.py` スクリプト / パック）は、**MCP・CLI・AI なしでアプリの GUI「Start」ボタンから単体実行できる形**で仕上げます。
- 既存の配布コマンドやパック内コマンドを再利用したい場合は、直接 `import` せず **`self.call_command("コマンド名", inputs={...})`** で `NAME` 呼び出しします。
  - 呼出先の `POKECON_INPUTS` が自動検証・解決され（`input_policy="default"` / `"fail"`）、親の `keys`・停止要求（`StopThread`）・`WatchTriggeredError`・`RunContext` が安全に引き継がれます。
  - 子コマンドが途中で `self.finish()` を呼んでも親の実行や `keys` 所有権は壊れません（再帰深さ上限あり）。
- 配布パックの検証（`validate_staged` / `promote_pack`）では AST 走査により、`pokecon.*`・`Window` などのアプリ内部モジュール、相対 import、公開 API 面外の `Commands.*`（`Commands.PythonCommands.*` を含む）が**エラーとして拒否**されます。利用可能なのは標準ライブラリ、許可済み第三者ライブラリ、`Commands.*` の公開面、および自パック／`requires` 依存パックの名前空間（`lib/<pack_slug>/`）のみです。
