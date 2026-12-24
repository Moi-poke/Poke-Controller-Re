# AGENTS.md — Poke-Controller Re:

Nintendo Switch 向け操作・自動化デスクトップアプリ（tkinter + シリアル通信 + キャプチャ映像・音声認識）。Windows 主対象だが mac/Linux でも起動・OS 依存経路は例外で落とさず劣化する。Python >=3.12（[`.python-version`](.python-version) で 3.12.15 固定、`uv` 管理）。

> **運用方針**: このファイルは「全タスク共通の憲法＋地図（マップ）」に留める。モジュール固有の制約は該当サブディレクトリの `AGENTS.md` または `docs/` に置く。

## 必須コマンド

```cmd
uv sync                          # 依存同期（正本: pyproject.toml + uv.lock）
task fast                        # 開発ループ用（静的ゲート 7 種を並列実行）
task test -- -k <式> -q          # 単体テスト絞り込み
task ci                          # 最終ゲート（静的 7 種 + pytest 全件）
task gui-probe -- --json         # 実機を掴まずに実画面を撮影・クリッピング検査
```

`task` が無い環境では [`taskfile.yml`](taskfile.yml) の `uv run --frozen ...` を直接実行する。

## 全タスク共通の絶対ルール

- **配置と import**: アプリ本体は [`SerialController/pokecon/`](SerialController/pokecon)（`app/`・`domain/`・`runtime/`・`ui/`・`plugins/`）、実行時ルートは [`SerialController/`](SerialController)。相対 import 禁止（`SerialController/` 起点の絶対 import）。リソースパスは `BASE_DIR` から解決し、cwd に依存しない。
- **日本語・型・境界**: コメントとユーザー向け文字列は日本語。`ruff` / `mypy` / `task bounds` / `task api` / `task userapi` / `task docs` を常に緑に保つ。tkinter / `cv2` スタブ摩擦は `Any` 境界と理由付き `type: ignore` で扱う。
- **凍結契約**: 利用者スクリプト公開面（`Commands.*` 7 経路）と `settings*.ini` の既存書式は破壊しない。`settings*.ini` は終了時に上書きされるため起動中の手編集禁止。`pokecon[.profile].lock` は手動編集・コミットしない。
- **検証の誠実さ**: 未実行チェックを「通った」と報告しない（実機・GPU・ホバー等が必要な項目は「未確認」と理由を明記）。新規計測スクリプトは [`tools/probes/`](tools/probes) に置き、リポジトリルートに散らかさない。
- **ハーネス更新順**: 同じミスが 2 回起きたら再発防止策を入れる。優先順位は **① 機械ゲート（`tools/gates/`・テスト）→ ② サブディレクトリ `AGENTS.md` → ③ ルート `AGENTS.md`**。2 回修正しても解決しない場合は止まって原因と不足を報告する。

## タスク別・最小読込マップ

全ファイルを読まず、担当領域の正本だけを開く。

| 作業テーマ | 最初に読む正本 | 主な検証 |
|---|---|---|
| 全体構成・層責務・Python 方針 | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | `task bounds` |
| `domain/`（Camera・Sender・Transport・回復・OS 分岐） | [`SerialController/pokecon/domain/AGENTS.md`](SerialController/pokecon/domain/AGENTS.md) | `task fast` / `task test -- -k domain` |
| `ui/`（Tk・プレビュー・pynput・ラベル方針） | [`SerialController/pokecon/ui/AGENTS.md`](SerialController/pokecon/ui/AGENTS.md) | `task fast` / `task gui-probe -- --json` |
| テスト設計・実機非依存の規約 | [`tests/AGENTS.md`](tests/AGENTS.md) | `task test` |
| ext 互換 API・公開面監査 | [`SerialController/pokecon/app/python_command_base.py`](SerialController/pokecon/app/python_command_base.py), [`SerialController/pokecon/domain/user_api_allowlist.py`](SerialController/pokecon/domain/user_api_allowlist.py), [`tools/probes/ext_compat_audit.py`](tools/probes/ext_compat_audit.py) | `task api` / `task userapi` |
| BCON 通信（Pico 2 W） | [`docs/BCON_TRANSPORT.md`](docs/BCON_TRANSPORT.md) | `task test -- -k bcon` |
| IMU / ジャイロ / HidHide | [`docs/IMU.md`](docs/IMU.md), [`docs/HIDHIDE.md`](docs/HIDHIDE.md) | `task test -- -k imu` |
| ログ欄（Win32 GDI / `log_model`） | [`docs/LOG_VIEW.md`](docs/LOG_VIEW.md) | `task test -- -k log` |
| 音声モニター・トーン検知 | [`docs/AUDIO.md`](docs/AUDIO.md) | `task test -- -k audio` |
| Blockly 自動作成・部分編集・ライブ編集 | [`docs/AI_AUTOMATION.md`](docs/AI_AUTOMATION.md), [`docs/blockly-agent/README.md`](docs/blockly-agent/README.md), [`tools/blockly_agent.py`](tools/blockly_agent.py) | `task test -- -k blockly` |
| AI 操作効率化（Control API / `pokecon_ctl` / MCP） | [`docs/AI_MCP_SETUP.md`](docs/AI_MCP_SETUP.md), [`docs/design-ai-control.md`](docs/design-ai-control.md), [`tools/pokecon_mcp.py`](tools/pokecon_mcp.py) | `task fast` / `task test -- -k "control or pokecon_ctl or pokecon_mcp"` |
| 実画面確認・独立レビュー | [`.opencode/skills/gui-probe/SKILL.md`](.opencode/skills/gui-probe/SKILL.md), [`.opencode/agents/gui-verifier.md`](.opencode/agents/gui-verifier.md), [`.opencode/agents/project-reviewer.md`](.opencode/agents/project-reviewer.md) | `task gui-probe -- --json` |
| リリース・Wiki 同期 | [`.opencode/skills/pokecon-release-workflow/SKILL.md`](.opencode/skills/pokecon-release-workflow/SKILL.md) | `task ci` |
| Orca 統括・作業役（`docs/tasks/Txx.md` 時のみ） | [`docs/agents/coordinator.md`](docs/agents/coordinator.md), [`docs/agents/orca-worker.md`](docs/agents/orca-worker.md) | `task ci` |

## ドキュメント配置ルール

- 現在の設計根拠は `docs/superpowers/specs/` および `docs/design-*.md` に残す。
- 完了した実装計画・レビュー往復は [`docs/archive/`](docs/archive/README.md) に退避する（削除しない・通常作業では読まない）。
