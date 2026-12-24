---
name: pokecon-blockly
description: Poke-Controller Re: (v0.1.0+) の Blockly プログラムを、コンパクトな JSON 仕様または保存済み workspace からヘッドレスに組み立て、ライブ編集・画像認識の準備/照合・POKECON_INPUTS 付き限定試行まで行って `.blockly.json` と `.py` の対として保存する手順。新しい Blockly マクロの作成、既存 Blockly 保存物の部分編集、開いたエディタとの共同編集、画像認識・音声・ジャイロ再生（.pgyro）・サブルーチンを含む自動化の組み立てに使う。
---

# Poke-Controller Blockly

新しい Blockly マクロの作成、保存済み `.blockly.json` の部分編集、開いた Blockly エディタへのライブ編集（`live status` / `live patch`）、画像認識・音声・ジャイロ再生（`.pgyro`）・`POKECON_INPUTS`・サブルーチンを含む自動化の組み立てに使う。

作業前に共通の [Blockly 作成・編集手順](../../../docs/blockly-agent/README.md) を読み、その権限境界・保存・検証手順に従う。
導入と全体像は [外部 AI の利用手順](../../../docs/AI_AUTOMATION.md)、各サブコマンドの引数・操作 JSON・`POKECON_INPUTS`（`--answers` / `input_required`）は [CLI 契約](../../../docs/blockly-agent/references/cli.md) を参照する。
最新のブロック一覧とテンプレートは対象 clone の `tools/blockly_agent.py catalog` で確認し、この skill に製品別の手順・作例は複製しない。

画面認識を伴うマクロの作成・検証では、共通の [画像認識ガイド](../../../docs/blockly-agent/references/vision.md) を読む。
操作の前提条件、操作前後の状態変化、証拠画像の保存、試行の合否判定を同ガイドで扱う。
共通手順には再利用できる判断基準と実装上の制約を書き、個別画面の座標・操作対象・測定結果は作業記録に分ける。

本体との連携（`frame` / `live` / `trial --allow-input`）が必要なときは、利用者に本体ヘッダ右上の **`🧩 Blockly`** からエディタを開いてもらい、起動ダイアログの「URLをコピー」から得た origin を `--server` に渡す。

実画面のレイアウト確認が必要な場合だけ、OpenCode 固有の任意補助として [gui-probe](../gui-probe/SKILL.md) を使える。
