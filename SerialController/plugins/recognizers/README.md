# Recognizer プラグイン（`SerialController/plugins/recognizers/`）

本体に重い依存（ONNX Runtime / YOLO 等）を入れず、独自の画像認識器をドロップインで追加するためのフォルダです。

## 読み込みルール

- アプリ起動時に `SerialController/plugins/recognizers/*.py` が自動走査され、各モジュールの `register(register_fn)` が呼ばれます。
- ファイル名が **`_` で始まるファイル**（例: `_onnx_yolo_template.py`）はひな形扱いとなり、起動時はスキップされます。
- 読み込みはファイル単位で隔離されているため、1 本のプラグインで例外が出ても起動や他のプラグインは止まりません。

## 同梱サンプル（すぐ使える）

`sample_brightness_color.py` により、起動時から以下の 2 つが利用できます。

| ID | 用途 | 主なパラメータ |
|---|---|---|
| `sample_blackout` | 暗転・フェードアウト・白飛び判定 | `max_luma`（既定 `20.0`）、白飛び時は `min_luma` |
| `sample_dominant_bgr` | 指定 BGR 色の占有率による状態変化判定 | `target_bgr`（`[B, G, R]`）、`tolerance`（既定 `30`）、`min_ratio`（既定 `0.5`） |

### `scenes.yaml` からの呼び出し例

```yaml
scenes:
  loading_blackout:
    priority: 90
    when:
      kind: plugin
      recognizer: sample_blackout
      max_luma: 18.0
```

### Python コマンドからの呼び出し例

```python
res = self.screen.recognize("sample_blackout", max_luma=18.0)
if res["matched"]:
    self.wait(0.5)

hp_red = self.screen.recognize(
    "sample_dominant_bgr",
    region="hp_bar",
    target_bgr=[40, 40, 220],
    tolerance=35,
    min_ratio=0.4,
)
```

## ONNX / YOLO などを後付けする手順

1. `_onnx_yolo_template.py` を同じフォルダ内にコピーし、先頭の `_` を外した名前にします（例: `my_detector.py`）。
2. 必要な推論ライブラリを各自の仮想環境へ追加します（例: `uv pip install onnxruntime`）。
3. `register(register_fn)` で登録する ID と推論処理を自分のモデルに合わせて編集し、アプリを再起動します。
4. 戻り値は `(matched: bool, score: float)` または `{"matched": bool, "score": float, ...}` の辞書を返してください。
