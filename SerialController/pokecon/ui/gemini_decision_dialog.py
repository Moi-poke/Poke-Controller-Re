#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gemini_decision_dialog.py - Gemini Decision 1 ライブ画面判定ダイアログ（tkinter）.

現在の Switch キャプチャ画面（または切り抜き範囲）に対して `gemini-decision-1`
をその場で試し、確率・信頼度・消費入力トークン数・Python スニペットを確認する。
Window 本体は import せず、フレーム取得は `frame_provider` 経由で受け取る。
"""

from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
import tkinter.ttk as ttk
from collections.abc import Callable
from typing import Any

import numpy as np
from pokecon.domain.gemini_decision import (
    DECISION_TEMPLATES,
    DEFAULT_RESOLUTION,
    DecisionChoice,
    DecisionNoul,
    DecisionScore,
    DecisionTemplate,
    GeminiDecisionClient,
    build_python_snippet,
    resolve_api_key,
    save_api_key,
)
from pokecon.ui.widgets.tooltip import Tooltip

_MODES: tuple[tuple[str, str], ...] = (
    ("noul", "Yes / No"),
    ("choice", "選択肢"),
    ("score", "スコア"),
)
_MODE_LABELS = {key: label for key, label in _MODES}
_LABEL_TO_MODE = {label: key for key, label in _MODES}
_RESOLUTIONS = ("low", "medium", "high", "ultra_high")


def parse_crop_text(text: str) -> list[int] | None:
    """`x1, y1, x2, y2` 形式の入力を 4 要素の整数リストへ変換する。空なら None。"""
    stripped = text.strip()
    if not stripped:
        return None
    parts = [p.strip() for p in stripped.replace(" ", ",").split(",") if p.strip()]
    if len(parts) != 4:
        raise ValueError("切り抜きは x1, y1, x2, y2 の 4 つの整数で入力してください。")
    try:
        vals = [int(p) for p in parts]
    except ValueError as e:
        raise ValueError("切り抜き座標は整数で入力してください。") from e
    if vals[0] >= vals[2] or vals[1] >= vals[3] or vals[0] < 0 or vals[1] < 0:
        raise ValueError("切り抜き座標の大小または負値指定が不正です。")
    return vals


def parse_choice_lines(text: str) -> dict[str, str]:
    """`key: 説明`（または `key` のみ）の複数行テキストを辞書へ変換する。"""
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if ":" in line:
            key, desc = line.split(":", 1)
        elif "：" in line:
            key, desc = line.split("：", 1)
        else:
            key, desc = line, ""
        k = key.strip()
        if k:
            out[k] = desc.strip()
    return out


def parse_score_lines(text: str) -> list[str]:
    """1 行 1 段階のテキストをリストへ変換する。"""
    return [line.strip() for line in text.splitlines() if line.strip()]


class GeminiDecisionDialog(tk.Toplevel):
    """ツールメニューから開く Gemini 画面判定の試用・キー設定ダイアログ。"""

    def __init__(
        self,
        master: tk.Misc,
        *,
        frame_provider: Callable[[], np.ndarray | None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self._frame_provider = frame_provider
        self._on_close = on_close
        self._result_queue: queue.SimpleQueue[tuple[str, Any, float]] = (
            queue.SimpleQueue()
        )
        self._poll_after_id: str | None = None
        self._running = False

        self.title("Gemini 画面判定 (gemini-decision-1)")
        self.resizable(True, True)
        self.minsize(540, 560)
        self.protocol("WM_DELETE_WINDOW", self.close)

        self._api_key_var = tk.StringVar()
        self._key_status_var = tk.StringVar()
        self._template_var = tk.StringVar()
        self._mode_label_var = tk.StringVar(value=_MODE_LABELS["noul"])
        self._resolution_var = tk.StringVar(value=DEFAULT_RESOLUTION)
        self._crop_var = tk.StringVar()
        self._instructions_var = tk.StringVar(
            value="画面にエラーダイアログまたは警告メッセージが表示されていますか？"
        )
        self._threshold_var = tk.DoubleVar(value=0.80)
        self._min_conf_var = tk.DoubleVar(value=0.60)
        self._true_desc_var = tk.StringVar()
        self._false_desc_var = tk.StringVar()
        self._status_var = tk.StringVar(value="待機中")

        self._build_ui()
        self._refresh_key_status()
        self._sync_mode_fields()

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(1, weight=1)

        # -- API キー設定 -------------------------------------------------
        key_frame = ttk.LabelFrame(outer, text="API キー", padding=8)
        key_frame.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        key_frame.columnconfigure(1, weight=1)

        ttk.Label(key_frame, text="キー").grid(row=0, column=0, sticky="w", padx=(0, 6))
        key_entry = ttk.Entry(key_frame, textvariable=self._api_key_var, show="*")
        key_entry.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        Tooltip(
            key_entry,
            "Google AI Studio の API キー。無料枠で安全に試す場合は Billing 未設定のプロジェクトを推奨します（200 RPM / 50k TPM / 10k RPD）。",
        )

        btn_save = ttk.Button(key_frame, text="保存", command=self._save_key)
        btn_save.grid(row=0, column=2, padx=(0, 4))
        btn_clear = ttk.Button(key_frame, text="削除", command=self._clear_key)
        btn_clear.grid(row=0, column=3)

        ttk.Label(key_frame, textvariable=self._key_status_var).grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(4, 0)
        )

        # -- 判定設定 -----------------------------------------------------
        cfg_frame = ttk.LabelFrame(outer, text="判定条件", padding=8)
        cfg_frame.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        cfg_frame.columnconfigure(1, weight=1)

        ttk.Label(cfg_frame, text="テンプレート").grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=2
        )
        tpl_cb = ttk.Combobox(
            cfg_frame,
            textvariable=self._template_var,
            values=[t.name for t in DECISION_TEMPLATES],
            state="readonly",
        )
        tpl_cb.grid(row=0, column=1, sticky="ew", pady=2)
        tpl_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_template_selected())
        Tooltip(
            tpl_cb,
            "想定シーンのプリセットを選ぶと、質問文・選択肢・しきい値などを自動入力します。",
        )

        ttk.Label(cfg_frame, text="判定形式").grid(
            row=1, column=0, sticky="w", padx=(0, 6), pady=2
        )
        top_row = ttk.Frame(cfg_frame)
        top_row.grid(row=1, column=1, sticky="ew", pady=2)
        mode_cb = ttk.Combobox(
            top_row,
            textvariable=self._mode_label_var,
            values=[label for _, label in _MODES],
            state="readonly",
            width=12,
        )
        mode_cb.pack(side="left")
        mode_cb.bind("<<ComboboxSelected>>", lambda _e: self._sync_mode_fields())

        ttk.Label(top_row, text="解像度").pack(side="left", padx=(12, 6))
        res_cb = ttk.Combobox(
            top_row,
            textvariable=self._resolution_var,
            values=list(_RESOLUTIONS),
            state="readonly",
            width=11,
        )
        res_cb.pack(side="left")
        Tooltip(
            res_cb,
            "low: 約280トークン/枚（無料枠推奨）、medium: 約560、high: 約1120、ultra_high: 約2240。",
        )

        ttk.Label(cfg_frame, text="切り抜き").grid(
            row=2, column=0, sticky="w", padx=(0, 6), pady=2
        )
        crop_entry = ttk.Entry(cfg_frame, textvariable=self._crop_var)
        crop_entry.grid(row=2, column=1, sticky="ew", pady=2)
        Tooltip(
            crop_entry,
            "任意。x1, y1, x2, y2 の形式で指定するとその範囲だけを切り抜いて送信します。空欄なら画面全体を送ります。",
        )

        ttk.Label(cfg_frame, text="質問文").grid(
            row=3, column=0, sticky="w", padx=(0, 6), pady=2
        )
        inst_entry = ttk.Entry(cfg_frame, textvariable=self._instructions_var)
        inst_entry.grid(row=3, column=1, sticky="ew", pady=2)

        # モード別入力エリア
        self._mode_area = ttk.Frame(cfg_frame)
        self._mode_area.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self._mode_area.columnconfigure(1, weight=1)

        # Yes/No 用
        self._noul_frame = ttk.Frame(self._mode_area)
        self._noul_frame.columnconfigure(1, weight=1)
        ttk.Label(self._noul_frame, text="しきい値").grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=2
        )
        th_spin = ttk.Spinbox(
            self._noul_frame,
            textvariable=self._threshold_var,
            from_=0.01,
            to=0.99,
            increment=0.05,
            width=8,
        )
        th_spin.grid(row=0, column=1, sticky="w", pady=2)
        Tooltip(th_spin, "Yes と判定する確率のしきい値（0.01〜0.99）。")

        ttk.Label(self._noul_frame, text="True 条件").grid(
            row=1, column=0, sticky="w", padx=(0, 6), pady=2
        )
        ttk.Entry(self._noul_frame, textvariable=self._true_desc_var).grid(
            row=1, column=1, sticky="ew", pady=2
        )
        ttk.Label(self._noul_frame, text="False 条件").grid(
            row=2, column=0, sticky="w", padx=(0, 6), pady=2
        )
        ttk.Entry(self._noul_frame, textvariable=self._false_desc_var).grid(
            row=2, column=1, sticky="ew", pady=2
        )

        # 選択肢用
        self._choice_frame = ttk.Frame(self._mode_area)
        self._choice_frame.columnconfigure(1, weight=1)
        ttk.Label(self._choice_frame, text="最低信頼度").grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=2
        )
        conf_spin = ttk.Spinbox(
            self._choice_frame,
            textvariable=self._min_conf_var,
            from_=0.00,
            to=1.00,
            increment=0.05,
            width=8,
        )
        conf_spin.grid(row=0, column=1, sticky="w", pady=2)
        Tooltip(conf_spin, "最も高い選択肢の確率がこの値未満なら None を返します。")

        ttk.Label(self._choice_frame, text="選択肢一覧").grid(
            row=1, column=0, sticky="nw", padx=(0, 6), pady=2
        )
        self._choice_text = tk.Text(self._choice_frame, height=4, width=40)
        self._choice_text.grid(row=1, column=1, sticky="ew", pady=2)
        self._choice_text.insert(
            "1.0",
            "field: フィールド探索画面\nbattle: バトル画面\nmenu: メニュー画面\nother: その他",
        )
        Tooltip(self._choice_text, "1 行に「選択肢ID: 説明」の形式で入力します。")

        # スコア用
        self._score_frame = ttk.Frame(self._mode_area)
        self._score_frame.columnconfigure(1, weight=1)
        ttk.Label(self._score_frame, text="段階定義").grid(
            row=0, column=0, sticky="nw", padx=(0, 6), pady=2
        )
        self._score_text = tk.Text(self._score_frame, height=4, width=40)
        self._score_text.grid(row=0, column=1, sticky="ew", pady=2)
        self._score_text.insert("1.0", "暗転・ロード中\n会話やメニュー\n戦闘中")
        Tooltip(self._score_text, "1 行に 1 段階（上から 0, 1, 2...）を記述します。")

        # -- 実行ボタン ---------------------------------------------------
        btn_row = ttk.Frame(outer)
        btn_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self._run_btn = ttk.Button(
            btn_row, text="現在の画面で判定", command=self._run_decision
        )
        self._run_btn.pack(side="left")
        ttk.Button(btn_row, text="コードをコピー", command=self._copy_snippet).pack(
            side="left", padx=(8, 0)
        )
        ttk.Label(btn_row, textvariable=self._status_var).pack(side="right")

        # -- 結果表示 -----------------------------------------------------
        res_frame = ttk.LabelFrame(outer, text="判定結果", padding=6)
        res_frame.grid(row=3, column=0, columnspan=2, sticky="nsew")
        outer.rowconfigure(3, weight=1)
        res_frame.rowconfigure(0, weight=1)
        res_frame.columnconfigure(0, weight=1)

        self._result_text = tk.Text(res_frame, height=10, state="disabled", wrap="word")
        self._result_text.grid(row=0, column=0, sticky="nsew")

    def _current_mode(self) -> str:
        return _LABEL_TO_MODE.get(self._mode_label_var.get(), "noul")

    def _on_template_selected(self) -> None:
        selected = self._template_var.get()
        for tpl in DECISION_TEMPLATES:
            if tpl.name == selected:
                self._apply_template(tpl)
                return

    def _apply_template(self, tpl: DecisionTemplate) -> None:
        self._mode_label_var.set(_MODE_LABELS.get(tpl.mode, _MODE_LABELS["noul"]))
        self._resolution_var.set(tpl.resolution)
        self._crop_var.set(
            ", ".join(str(v) for v in tpl.crop) if tpl.crop is not None else ""
        )
        self._instructions_var.set(tpl.instructions)
        self._threshold_var.set(tpl.threshold)
        self._min_conf_var.set(tpl.min_confidence)
        self._true_desc_var.set(tpl.true_description)
        self._false_desc_var.set(tpl.false_description)
        if tpl.choice_criteria:
            self._choice_text.delete("1.0", "end")
            lines = [f"{k}: {v}" if v else k for k, v in tpl.choice_criteria]
            self._choice_text.insert("1.0", "\n".join(lines))
        if tpl.score_levels:
            self._score_text.delete("1.0", "end")
            self._score_text.insert("1.0", "\n".join(tpl.score_levels))
        self._sync_mode_fields()
        if tpl.description:
            self._set_result(f"テンプレート適用: {tpl.name}\n{tpl.description}")
        self._status_var.set("テンプレート読込済み")

    def _sync_mode_fields(self) -> None:
        for frame in (self._noul_frame, self._choice_frame, self._score_frame):
            frame.grid_forget()
        mode = self._current_mode()
        if mode == "noul":
            self._noul_frame.grid(row=0, column=0, columnspan=2, sticky="ew")
        elif mode == "choice":
            self._choice_frame.grid(row=0, column=0, columnspan=2, sticky="ew")
        else:
            self._score_frame.grid(row=0, column=0, columnspan=2, sticky="ew")

    def _refresh_key_status(self) -> None:
        explicit = self._api_key_var.get().strip() or None
        _key, source = resolve_api_key(explicit)
        labels = {
            "explicit": "状態: 入力欄のキーを使用中",
            "env": "状態: 環境変数 GEMINI_API_KEY を使用中",
            "file": "状態: SerialController/gemini.yml を使用中",
            "none": "状態: 未設定（環境変数 GEMINI_API_KEY または保存が必要）",
        }
        self._key_status_var.set(labels.get(source, "状態: 未設定"))

    def _save_key(self) -> None:
        raw = self._api_key_var.get().strip()
        if not raw:
            self._set_result("保存する API キーを入力してください。")
            return
        path = save_api_key(raw)
        self._api_key_var.set("")
        self._refresh_key_status()
        self._set_result(f"API キーを保存しました: {path}")

    def _clear_key(self) -> None:
        save_api_key("")
        self._api_key_var.set("")
        self._refresh_key_status()
        self._set_result("保存済みの gemini.yml を削除しました。")

    def _set_result(self, text: str) -> None:
        self._result_text.configure(state="normal")
        self._result_text.delete("1.0", "end")
        self._result_text.insert("1.0", text)
        self._result_text.configure(state="disabled")

    def _copy_snippet(self) -> None:
        try:
            crop = parse_crop_text(self._crop_var.get())
            mode = self._current_mode()
            snippet = build_python_snippet(
                mode,
                self._instructions_var.get(),
                resolution=self._resolution_var.get(),
                crop=crop,
                threshold=float(self._threshold_var.get()),
                min_confidence=float(self._min_conf_var.get()),
                true_description=self._true_desc_var.get(),
                false_description=self._false_desc_var.get(),
                choice_criteria=parse_choice_lines(self._choice_text.get("1.0", "end")),
                score_levels=parse_score_lines(self._score_text.get("1.0", "end")),
            )
        except Exception as e:
            self._set_result(f"コード生成エラー: {e}")
            return
        self.clipboard_clear()
        self.clipboard_append(snippet)
        self._status_var.set("コードをコピーしました")

    def _run_decision(self) -> None:
        if self._running:
            return
        frame = self._frame_provider()
        if frame is None or getattr(frame, "size", 0) == 0:
            self._set_result(
                "カメラから画像を取得できません。カメラが接続・有効化されているか確認してください。"
            )
            return

        try:
            crop = parse_crop_text(self._crop_var.get())
            if crop is not None:
                x1, y1, x2, y2 = crop
                h, w = frame.shape[:2]
                if x2 > w or y2 > h:
                    raise ValueError(
                        f"切り抜き範囲 {crop} が画面サイズ ({w}x{h}) を超えています。"
                    )
                target_frame = frame[y1:y2, x1:x2].copy()
            else:
                target_frame = frame.copy()

            mode = self._current_mode()
            instructions = self._instructions_var.get().strip()
            resolution = self._resolution_var.get()
            explicit_key = self._api_key_var.get().strip() or None
            threshold = float(self._threshold_var.get())
            min_conf = float(self._min_conf_var.get())
            true_desc = self._true_desc_var.get()
            false_desc = self._false_desc_var.get()
            choice_map = parse_choice_lines(self._choice_text.get("1.0", "end"))
            score_levels = parse_score_lines(self._score_text.get("1.0", "end"))
        except Exception as e:
            self._set_result(f"入力エラー: {e}")
            return

        self._running = True
        self._run_btn.configure(state="disabled")
        self._status_var.set("判定中...")

        def _worker() -> None:
            started = time.monotonic()
            try:
                client = GeminiDecisionClient(api_key=explicit_key, min_interval=0.0)
                if mode == "noul":
                    res: Any = client.decide_yes_no(
                        target_frame,
                        instructions,
                        true_description=true_desc,
                        false_description=false_desc,
                        threshold=threshold,
                        resolution=resolution,
                    )
                elif mode == "choice":
                    res = client.decide_choice(
                        target_frame,
                        instructions,
                        choice_map,
                        min_confidence=min_conf,
                        resolution=resolution,
                    )
                else:
                    res = client.decide_score(
                        target_frame,
                        instructions,
                        score_levels,
                        resolution=resolution,
                    )
                elapsed_ms = (time.monotonic() - started) * 1000.0
                self._result_queue.put(("ok", res, elapsed_ms))
            except Exception as exc:
                elapsed_ms = (time.monotonic() - started) * 1000.0
                self._result_queue.put(("err", exc, elapsed_ms))

        threading.Thread(target=_worker, daemon=True).start()
        self._poll_after_id = self.after(100, self._poll_result)

    def _poll_result(self) -> None:
        self._poll_after_id = None
        try:
            kind, payload, elapsed_ms = self._result_queue.get_nowait()
        except queue.Empty:
            if self._running:
                self._poll_after_id = self.after(100, self._poll_result)
            return

        self._running = False
        self._run_btn.configure(state="normal")
        self._status_var.set(f"完了 ({elapsed_ms:.0f} ms)")
        self._refresh_key_status()

        if kind == "err":
            hint = getattr(payload, "hint", "")
            msg = f"判定エラー: {payload}"
            if hint:
                msg += f"\n\n対処: {hint}"
            self._set_result(msg)
            return

        self._set_result(self._format_result(payload, elapsed_ms))

    @staticmethod
    def _format_result(res: Any, elapsed_ms: float) -> str:
        lines: list[str] = []
        if isinstance(res, DecisionNoul):
            lines.append(f"判定: {'True (一致)' if res.passed else 'False (不一致)'}")
            lines.append(
                f"Yes 確率: {res.probability:.4f} (しきい値: {res.threshold:.2f})"
            )
            lines.append(f"信頼度: {res.confidence:.4f}")
        elif isinstance(res, DecisionChoice):
            lines.append(
                f"採用結果: {res.choice if res.choice is not None else 'None (信頼度不足)'}"
            )
            lines.append(f"最有力候補: {res.top_choice} (信頼度: {res.confidence:.4f})")
            lines.append("各選択肢の確率:")
            for k, p in sorted(
                res.probabilities.items(), key=lambda kv: kv[1], reverse=True
            ):
                lines.append(f"  - {k}: {p:.4f}")
        elif isinstance(res, DecisionScore):
            lines.append(f"期待スコア: {res.score:.4f} (信頼度: {res.confidence:.4f})")
            lines.append("各段階の確率:")
            for idx, p in res.probabilities.items():
                desc = res.legend.get(idx, "")
                label = f"{idx} ({desc})" if desc else idx
                lines.append(f"  - {label}: {p:.4f}")

        usage = getattr(res, "usage", None)
        if usage is not None:
            lines.append(
                f"\n消費トークン: input={usage.input_tokens}, total={usage.total_tokens}"
            )
        lines.append(f"所要時間: {elapsed_ms:.0f} ms")
        return "\n".join(lines)

    def close(self) -> None:
        """保留中のタイマーを止めてダイアログを閉じる。"""
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None
        self._running = False
        try:
            self.destroy()
        except tk.TclError:
            pass
        if self._on_close is not None:
            self._on_close()
