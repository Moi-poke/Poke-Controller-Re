#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pokémon LEGENDS Z-A ストーリー進行を想定した Gemini Decision 1 サンプル."""

from __future__ import annotations

from Commands.Keys import Button
from Commands.PythonCommandBase import ImageProcPythonCommand


class GeminiZAStorySample(ImageProcPythonCommand):
    NAME = "Gemini画面判定サンプル(ZAストーリー)"

    def do(self) -> None:
        # 1 ループで「画面フェーズ分類」と「システムエラー検知」を同時判定（1 リクエスト消費）
        max_steps = 30
        for step in range(1, max_steps + 1):
            batch = self.decideMany(
                {
                    "phase": {
                        "type": "choice",
                        "instructions": "現在の Pokémon LEGENDS Z-A の画面はどの状態ですか？",
                        "criteria": {
                            "dialog": "会話メッセージウィンドウが出ており、Aボタン等で読み進められる状態",
                            "choice_prompt": "会話やイベントの選択肢ウィンドウが表示され、選択待ちの状態",
                            "explore": "ミアレシティやワイルドゾーン等を自由に移動・探索できる状態",
                            "battle": "リアルタイムバトル・トレーナー戦・野生戦などの戦闘中",
                            "menu_or_map": "メニュー・マップ・ボックス・バッグ等のUI画面",
                            "loading": "暗転やロード中アイコンのみが表示されている状態",
                            "other": "タイトル画面・ムービー・上記以外の状態",
                        },
                    },
                    "has_error": {
                        "type": "noul",
                        "instructions": "画面中央に Switch 本体のエラーダイアログまたは通信切断が表示されていますか？",
                    },
                }
            )
            error_ans = batch.answers["has_error"]
            phase_ans = batch.answers["phase"]
            print(
                f"[{step}/{max_steps}] phase={phase_ans.choice} "
                f"(conf={phase_ans.confidence:.2f}), error={error_ans.passed}"
            )

            if error_ans.passed:
                print("エラーダイアログを検知したため安全停止します。")
                break

            phase = phase_ans.choice
            if phase == "dialog":
                self.press(Button.A, duration=0.1, wait=0.6)
            elif phase == "choice_prompt":
                print("会話の選択肢待ちを検知しました。選択後に再開してください。")
                break
            elif phase == "battle":
                mega_ready = self.decideYesNo(
                    "現在のバトル画面でメガシンカが発動可能な状態（ゲージ満タンまたは発動アイコン表示）ですか？",
                    threshold=0.8,
                )
                danger = self.decideScore(
                    "画面上の味方ポケモンのHP残量や状態から、回復の緊急度を評価してください。",
                    [
                        "HPに十分余裕があり戦闘を続行できる",
                        "やや消耗しているが直ちに危険ではない",
                        "HPが低く回復や交代を推奨する状態",
                        "瀕死寸前または複数体が消耗しており即回復が必要",
                    ],
                )
                print(f"  [Battle] mega_ready={mega_ready}, danger_score={danger:.2f}")
                if danger >= 2.0:
                    print("  手持ちが消耗しているため注意してください。")
                self.wait(1.0)
            elif phase == "explore":
                time_zone = self.decideChoice(
                    "現在のミアレシティ周辺の時間帯または場所の区分はどれですか？",
                    {
                        "day_city": "昼間のミアレシティ屋外・ワイルドゾーン探索中",
                        "night_royale": "夜のバトルゾーン（ZAロワイヤル）および夜間探索中",
                        "indoor": "ホテルZやポケモンセンター等の屋内・施設内",
                        "other": "その他",
                    },
                )
                print(f"  [Explore] time_zone={time_zone}")
                self.wait(1.0)
            elif phase == "loading":
                self.wait(1.0)
            else:
                self.wait(1.0)
