#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gemini Decision 1 を使った画面判定のサンプルスクリプト."""

from __future__ import annotations

from Commands.PythonCommandBase import ImageProcPythonCommand


class GeminiDecisionSample(ImageProcPythonCommand):
    NAME = "Gemini画面判定サンプル"

    def do(self) -> None:
        # 1. Yes/No 判定（無料枠の TPM 節約のため resolution='low' が既定）
        has_dialog = self.decideYesNo(
            "画面中央にエラーダイアログまたは確認メッセージが出ていますか？",
            threshold=0.8,
            crop=[200, 150, 1080, 570],
            true_description="枠付きのエラーまたは確認ダイアログが表示されている",
            false_description="通常のゲーム画面やメニューのみ",
        )
        print(f"[Gemini Yes/No] ダイアログ表示: {has_dialog}")

        # 2. 現在の画面状態を固定選択肢から分類
        scene = self.decideChoice(
            "現在のゲーム画面はどの状態ですか？",
            {
                "field": "フィールド探索・移動中",
                "battle": "戦闘・バトル画面",
                "menu": "メニューやボックス画面",
                "other": "タイトル画面・ロード中・その他",
            },
            min_confidence=0.6,
        )
        print(f"[Gemini Choice] 画面状態: {scene}")

        # 3. 1 回のリクエストで複数条件を同時判定（消費リクエスト数を節約）
        batch = self.decideMany(
            {
                "is_loading": {
                    "type": "noul",
                    "instructions": "暗転またはロード中アイコンが表示されていますか？",
                },
                "is_ready": {
                    "type": "noul",
                    "instructions": "プレイヤーが操作可能な状態ですか？",
                },
            }
        )
        print(
            "[Gemini Many] "
            f"loading={batch.answers['is_loading'].passed}, "
            f"ready={batch.answers['is_ready'].passed}"
        )
