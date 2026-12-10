"""Gemini Decisions API presets and Python snippet generation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

DEFAULT_RESOLUTION = "low"


def build_python_snippet(
    mode: str,
    instructions: str,
    *,
    resolution: str = DEFAULT_RESOLUTION,
    crop: Sequence[int] | None = None,
    threshold: float = 0.8,
    min_confidence: float = 0.6,
    true_description: str = "",
    false_description: str = "",
    choice_criteria: Mapping[str, str] | None = None,
    score_levels: Sequence[str] | None = None,
) -> str:
    """`ImageProcPythonCommand` にそのまま貼れる Python コード片を生成する。"""
    crop_arg = f", crop={list(crop)}" if crop else ""
    res_arg = f", resolution={resolution!r}" if resolution != DEFAULT_RESOLUTION else ""

    if mode == "noul":
        extra = ""
        if true_description.strip():
            extra += f", true_description={true_description.strip()!r}"
        if false_description.strip():
            extra += f", false_description={false_description.strip()!r}"
        return (
            f"matched = self.decideYesNo(\n"
            f"    {instructions.strip()!r},\n"
            f"    threshold={threshold}{crop_arg}{res_arg}{extra},\n"
            f")\n"
            f"if matched:\n"
            f"    pass\n"
        )
    if mode == "choice":
        criteria_obj = dict(choice_criteria or {"option_a": "状態A", "other": "その他"})
        return (
            f"state = self.decideChoice(\n"
            f"    {instructions.strip()!r},\n"
            f"    {criteria_obj!r},\n"
            f"    min_confidence={min_confidence}{crop_arg}{res_arg},\n"
            f")\n"
            f"if state is not None:\n"
            f"    pass\n"
        )
    if mode == "score":
        levels = list(score_levels or ["悪い", "普通", "良い"])
        return (
            f"score = self.decideScore(\n"
            f"    {instructions.strip()!r},\n"
            f"    {levels!r}{crop_arg}{res_arg},\n"
            f")\n"
        )
    raise ValueError(f"未対応のモードです: {mode!r}")


@dataclass(frozen=True, slots=True)
class DecisionTemplate:
    """ライブ試用ダイアログやスクリプト生成で使う判定テンプレート。"""

    id: str
    name: str
    mode: str
    instructions: str
    resolution: str = DEFAULT_RESOLUTION
    crop: tuple[int, int, int, int] | None = None
    threshold: float = 0.8
    min_confidence: float = 0.6
    true_description: str = ""
    false_description: str = ""
    choice_criteria: tuple[tuple[str, str], ...] = ()
    score_levels: tuple[str, ...] = ()
    description: str = ""


DECISION_TEMPLATES: tuple[DecisionTemplate, ...] = (
    DecisionTemplate(
        id="za_story_phase",
        name="[ZA] ストーリー進行フェーズ分類",
        mode="choice",
        instructions="現在の Pokémon LEGENDS Z-A の画面はどの状態ですか？",
        resolution="low",
        min_confidence=0.6,
        choice_criteria=(
            (
                "dialog",
                "会話メッセージウィンドウが出ており、Aボタン等で読み進められる状態",
            ),
            (
                "choice_prompt",
                "会話やイベントの選択肢ウィンドウが表示され、選択待ちの状態",
            ),
            ("explore", "ミアレシティやワイルドゾーン等を自由に移動・探索できる状態"),
            ("battle", "リアルタイムバトル・トレーナー戦・野生戦などの戦闘中"),
            ("menu_or_map", "メニュー・マップ・ボックス・バッグ等のUI画面"),
            ("loading", "暗転やロード中アイコンのみが表示されている状態"),
            ("other", "タイトル画面・ムービー・上記以外の状態"),
        ),
        description="ストーリー自動進行ループの基本分岐に使う画面分類です。",
    ),
    DecisionTemplate(
        id="za_dialog_choice",
        name="[ZA] 会話の選択肢待ち検知",
        mode="noul",
        instructions="画面に会話またはイベントの選択肢ウィンドウが表示されていますか？",
        resolution="low",
        threshold=0.8,
        true_description="複数の選択肢から1つを選ぶ枠やカーソルが表示されている",
        false_description="通常の会話送り、探索、バトル、メニュー等の画面",
        description="A連打で進まない選択肢で一時停止・分岐するために使います。",
    ),
    DecisionTemplate(
        id="za_battle_mega_ready",
        name="[ZA] メガシンカ発動可能判定",
        mode="noul",
        instructions="現在のバトル画面でメガシンカが発動可能な状態（ゲージ満タンまたは発動アイコン表示）ですか？",
        resolution="low",
        threshold=0.8,
        true_description="メガシンカアイコンやゲージが点灯・発動可能になっている",
        false_description="まだ発動できない、すでにメガシンカ中、またはバトル画面ではない",
        description="強敵戦・ZAロワイヤル戦でメガシンカを切るタイミング判定に使います。",
    ),
    DecisionTemplate(
        id="za_day_night_cycle",
        name="[ZA] 昼/夜(ZAロワイヤル)/屋内判定",
        mode="choice",
        instructions="現在のミアレシティ周辺の時間帯または場所の区分はどれですか？",
        resolution="low",
        min_confidence=0.6,
        choice_criteria=(
            ("day_city", "昼間のミアレシティ屋外・ワイルドゾーン探索中"),
            ("night_royale", "夜のバトルゾーン（ZAロワイヤル）および夜間探索中"),
            ("indoor", "ホテルZやポケモンセンター等の屋内・施設内"),
            ("other", "メニュー・ロード中・判定不能な画面"),
        ),
        description="昼の探索・育成と夜のZAロワイヤルの切り替え判定に使います。",
    ),
    DecisionTemplate(
        id="za_capture_chance",
        name="[ZA] 捕獲チャンス判定",
        mode="noul",
        instructions="野生ポケモンに対してモンスターボールを投げて捕獲を狙えるチャンス状態ですか？",
        resolution="low",
        threshold=0.75,
        true_description="野生ポケモンがロックオン中・ダウン中・HP低下等で捕獲可能な状態",
        false_description="移動中・会話中・トレーナー戦中・捕獲できる対象がいない",
        description="ワイルドゾーンでの自動捕獲やストーリー中の捕獲タスクで使います。",
    ),
    DecisionTemplate(
        id="za_party_danger_score",
        name="[ZA] 手持ち消耗度スコア",
        mode="score",
        instructions="画面上の味方ポケモンのHP残量や状態から、回復の緊急度を評価してください。",
        resolution="low",
        score_levels=(
            "HPに十分余裕があり戦闘を続行できる",
            "やや消耗しているが直ちに危険ではない",
            "HPが低く回復や交代を推奨する状態",
            "瀕死寸前または複数体が消耗しており即回復が必要",
        ),
        description="期待スコア >= 2.0 ならポケモンセンターや回復アイテムへ分岐する用途です。",
    ),
    DecisionTemplate(
        id="za_mission_result",
        name="[ZA] ミッション達成・リザルト検知",
        mode="noul",
        instructions="画面にミッション達成、ランクアップ、またはバトル勝利のリザルト表示が出ていますか？",
        resolution="low",
        threshold=0.8,
        true_description="達成・クリア・ランクアップ・報酬獲得などの結果通知が表示されている",
        false_description="通常の探索や戦闘中などの画面",
        description="ストーリー・サブミッション・ZAロワイヤルの区切り検知に使います。",
    ),
    DecisionTemplate(
        id="system_error_dialog",
        name="[共通] Switch エラー・警告検知",
        mode="noul",
        instructions="画面中央に Switch 本体のエラーダイアログ、通信切断、または警告メッセージが表示されていますか？",
        resolution="low",
        crop=(200, 150, 1080, 570),
        threshold=0.85,
        true_description="枠付きのシステムエラー・通信エラー・確認警告ダイアログが出ている",
        false_description="通常のゲーム画面やゲーム内UIのみ",
        description="長時間放置時の異常停止・セーフティストップに使います。",
    ),
)


def get_decision_template(template_id: str) -> DecisionTemplate | None:
    """ID で判定テンプレートを取得する。無ければ None。"""
    for item in DECISION_TEMPLATES:
        if item.id == template_id:
            return item
    return None


def template_to_snippet(template: DecisionTemplate) -> str:
    """`DecisionTemplate` から `ImageProcPythonCommand` 用コード片を生成する。"""
    return build_python_snippet(
        template.mode,
        template.instructions,
        resolution=template.resolution,
        crop=template.crop,
        threshold=template.threshold,
        min_confidence=template.min_confidence,
        true_description=template.true_description,
        false_description=template.false_description,
        choice_criteria=dict(template.choice_criteria),
        score_levels=template.score_levels,
    )
