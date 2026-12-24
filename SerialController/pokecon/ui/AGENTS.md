# ui/ — tkinter の部品

ここは Tk を触る層。1つのスレッド（GUI スレッド）からしか widget を触れない。
ワーカーからは [`domain/ui_inbox.py`](../domain/ui_inbox.py) の `UiInbox` へ積むだけにし、描画は GUI 側で行う。

## 触る前に知ること

- `pokecon.app.Window` を import しない（循環になる）。部品は Window を知らず、
  必要な値は呼び出し側が渡す。
- **UI ラベル方針**: 主ラベルだけで説明し、セカンダリラベル（`回数（1〜100）` のような範囲・単位・補足の重ね書き）を可能な限り避ける。範囲はスピンボックスの上下限、意味は配置・アイコン・プレースホルダ・ツールチップに持たせる（Blockly のフィールド名も同じ）。
- **カメラ描画**: [`domain/preview_renderer.py`](../domain/preview_renderer.py) の裏にある。OS 固有の描画をこの層に直接書かない（`SdlSurfaceApi` か新しい surface へ）。終了時は `stopCapture` で `preview_pump` を止めてから `surface.release()` する。
- **タイマー制約**: `after(1)` の自前チェーンを足さない。Tk が数秒おきに最大 ~265ms 止まる原因になる（3 本以上の 1ms タイマーで発生）。周期処理は `PreviewClock.set_poll_hook` に乗る。
- **`pynput` フォーカス限定**: キーボード監視は **PokeCon の窓がフォーカスされている間だけ**持つ（`serial_panel._syncKeyboardFocus` が `FocusOut` で `stop_keyboard()`、`FocusIn` で再生成）。`WH_KEYBOARD_LL` フックを窓外に残すと他アプリの打鍵を落とすため、起動時に張りっぱなしにしない。
- **設定キー凍結**: 設定値は `pokecon.app.Settings` / `pokecon.domain.config` 経由で読む。ini のキー名は既存利用者のファイルが凍結面なので、勝手に改名しない。

## 検査

```
task fast                 # 静的ゲート全種（ui → Window 禁止など）
task gui-probe -- --json  # 実機を掴まずに実画面を撮影・クリッピング検査
task app                  # 実画面で対話確認（ヘッドレスでは描画を確かめられない）
```

実画面の確認手順は [`gui-probe`](../../../.opencode/skills/gui-probe/SKILL.md) を参照する。
確認していない見た目（ホバー中ツールチップ・フォーカス・実機入出力）を「確認した」と書かない。
