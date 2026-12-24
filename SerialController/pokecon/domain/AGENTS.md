# domain/ — GUI 非依存の中核

ここは tkinter を import しない層。画面の都合（Tk の変数・ウィジェット・
スレッド制約）を持ち込まない。`task bounds` が違反を落とす。

## 触る前に知ること

- [`Commands/*.py`](../../Commands/) は後方互換の再公開口で、実体はここにある。
  新しいコードは `pokecon.domain` から読み、`Commands` 側へ実装を足さない。
- ここでファイルを移すときは、旧位置に同じファイル名の再輸出 shim を残す
  （`from pokecon.domain.X import Y as Y`）。利用者スクリプトの import 経路を守るため。
- 公開名は消さない。約束した一覧は [`api_surface.py`](api_surface.py)、
  凍結 / 暫定の区分は [`user_api_allowlist.py`](user_api_allowlist.py) が持つ。
  `task api` / `task userapi` が違反を落とす。
- 実行時の基準ディレクトリは [`paths.py`](../paths.py) の `BASE_DIR`
  （= `SerialController/`）。`__file__` から `..` を数えない。
- **OS 依存の劣化**: Windows 専用経路（`timeBeginPeriod`、`dshow_devices.py` の ctypes COM DirectShow 列挙、`chmod 0o600` の POSIX ガード等）は `os.name == "nt"` で分岐し、mac/Linux でも例外で落ちずに `False` + ログで劣化する。
- **Camera**: `LatestFrame` は最新 1 枚のみ保持（キューを持たない）。USB 2.0 帯域のため MJPG FourCC は解像度より**先**に設定する。画像読み書きは `Camera.imread` / `imwrite` を使う（`cv2.imread`/`imwrite` 直呼び禁止）。
- **Sender / Transport**: `Sender` は状態・入力ログ、`transport/` はワイヤ層で混在させない。`Transport.MIN_SEND_INTERVAL` はボーレート由来・0.02s 上限（フロー制御なしのため不用意に下げない）。新方式は `Transport` 派生 + `register_transport()`（ワーカー型は `LIVE_WORKER_CAPABILITIES` に追加、未知 `capability` は legacy 等価、`open/openSerial` は `**extra` 受容）。
- **回復可能エラー**: [`recovery.py`](recovery.py) で型分類する（`RecoverableError` / `SerialException` / `ConnectionError` / `TimeoutError`）。新規外部 I/O の回復可能な失敗は `RecoverableError(hint=...)` にし、自動再試行は冪等な読み取りのみ（ボタン送信等の副作用は繰り返さない）。
- **旧互換メモ**: `export_py.py`・AVR LUFA 用 `makefile`・旧 `pico_firmware/`（アンダースコア）は削除済み。現行 `pico-firmware/`（ハイフン）は設計枠。旧 `Moi-poke/pico-wakeCon` 参考仕様は UART0 115200 8N1 + USB CDC / CRLF / `S <6 hex>` / 200ms watchdog（9600 ではなく 115200。BCON は 1 Mbps）。

## 触るときに読む文書

- 層の向きと責務: [`docs/ARCHITECTURE.md`](../../../docs/ARCHITECTURE.md)
- ジャイロ・HID: [`docs/IMU.md`](../../../docs/IMU.md)
- 通信方式を足す: [`docs/BCON_TRANSPORT.md`](../../../docs/BCON_TRANSPORT.md)

## 検査

```
task fast        # 静的ゲート全種（bounds / api / userapi / mypy / ruff）
task test -- -k domain
```
