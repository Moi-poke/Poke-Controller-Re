# 配布パック書式 `format: 1`（`Packs/<name>/` 完結形式）

> 旧 `format: 0`（`SerialController/` 直下展開および `InstalledPacks/` 管理簿）は廃止されました。ファイル名 `PACK_FORMAT_v0.md` は既存リンク互換のため維持しています。

## パックディレクトリ配置

すべてのパックは `SerialController/Packs/<name>/` 配下で完結します。

- `pokecon.json`（`format: 1` 必須）
- `commands/*.py`（コマンド本体。隣接 `.blockly.json` も同梱可）
- `templates/*`（画像拡張子 `.png` / `.jpg` / `.jpeg` / `.bmp`）
- 任意: `SKILL.md` / `scenes.yaml` / `regions.yaml` / `blocks.yaml` / `watch/*.yaml` / `lib/<slug>/*.py`

検査の正本は [`pokecon/domain/pack_manifest.py`](../SerialController/pokecon/domain/pack_manifest.py) および [`pokecon/domain/pack_zip.py`](../SerialController/pokecon/domain/pack_zip.py) です。

## `pokecon.json` の主要項目

- `format`: `1`（必須）
- `name`: パック名（ディレクトリ名と一致）
- `version` / `author` / `description` / `minAppVersion`
- `kind`: `"core"` / `"task"` / `"script"`（既定 `"task"`）
- `requires`: 依存パック配列（例: `["swsh-core>=0.1.0"]`）
- `commands`: `commands/` からの相対 `.py` パス配列
- `templates`: `templates/` からの相対画像パス配列
- `skill` / `scenes` / `regions` / `blocks` / `watch` / `lib`: 相対パスのみ（絶対パス・`..`・`:` は禁止。`lib` は `lib/<pack_slug>/` 配下必須）

`commands` と `lib` の `import` 走査は相対 import と公開面外を異常とし、未知のトップレベルは追加の第三者依存確認として扱います（正本は [`pokecon/domain/user_api_allowlist.py`](../SerialController/pokecon/domain/user_api_allowlist.py)）。

## 対応する zip 構造

- **単体 zip**: ルート直下に `pokecon.json` を配置。
- **まとめ zip**: ルート直下に `<パック名>/pokecon.json` を複数配置。依存順（`requires`）に導入し、導入済みが同版または新版ならスキップ、旧版なら上書き確認を行います。書き込み前に全パックを検証し、導入途中で失敗した場合は全件を元の状態へロールバックします。
- **GitHub zipball**: 外側に単一ラッパーフォルダがある zip は、自動で 1 段剥がして単体またはまとめ zip として扱います。

## 記録・バックアップ・依存管理

- **記録と退避**: 導入メタ情報は `Packs/<name>/.installed.json`、更新前の退避は `Packs/.backup/<name>_<日時>/` に保存します。
- **逆依存チェック**: 他パックから `requires` で参照されているパックを削除しようとすると、影響を受けるパック一覧を表示して確認を求めます（強行削除後、影響パックは一覧で `⚠ 依存不足` と表示されます）。
- **URL 導入**: `https://` のみ許可し（非 `https` リダイレクト・認証情報埋め込み拒否、サイズ上限・ZIP シグネチャ検証あり）、導入前に取得元ホスト名を確認します。`github.com/<owner>/<repo>` は最新 Release の `.zip` 添付を解決し、添付 `.zip` が無い場合は zipball へフォールバックします。

## GUI と CLI

- **GUI**: **`ツール ▾ → コマンド → パックの管理...`** から一覧・詳細（依存先／被依存）・導入（zip / URL）・書き出し（`requires` あり時は依存同梱チェックボックス付き）・削除・`SKILL.md` / フォルダ起動を一括操作できます。
- **CLI**: `SerialController/pokecon/app/ScriptPackTool.py`（または `SerialController/ScriptPackTool.py`）を使用します。

```text
uv run --frozen python SerialController/ScriptPackTool.py pack <配置DIR> <出すZIP> [--with-deps --app-dir DIR]
uv run --frozen python SerialController/ScriptPackTool.py check <ZIP>
uv run --frozen python SerialController/ScriptPackTool.py install <ZIP または https URL> [--app-dir DIR] [--yes]
uv run --frozen python SerialController/ScriptPackTool.py uninstall <名前> [--app-dir DIR] [--yes]
uv run --frozen python SerialController/ScriptPackTool.py list [--app-dir DIR]
```

検証テストは `uv run --frozen pytest tests/test_pack_manifest.py tests/test_pack_distribution.py -q` で実行します。
