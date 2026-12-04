#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gemini_decision.py - Gemini Decision 1 を使った画面状態判定（GUI 非依存）.

Switch のキャプチャ画面（OpenCV BGR 配列）を `gemini-decision-1`（Decisions API / v1beta）
へ送り、較正済みの Yes/No 確率・選択肢分類・段階スコアを取得する。

設計上の要点:
  - 無料枠（200 RPM / 50,000 TPM / 10,000 RPD）で TPM 超過を防ぐため、
    画像解像度パラメータの既定値を `low`（約 280 トークン/枚）にしている。
  - `google-genai` SDK は初回呼び出し時まで遅延 import し、通常起動を重くしない。
  - SDK 内部のリトライ（`retry_options={"attempts": 1}`）を無効化し、待機や再試行は
    呼び出し側の `sleep`（スクリプト実行時は `self._recoverySleep`）へ委ねることで、
    `Esc` 停止や一時停止を即座に効かせる。
  - API キー平文はログや例外メッセージへ絶対に出さない。
"""

from __future__ import annotations

import base64
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml
from loguru import logger
from pokecon.domain.recovery import RecoverableError, RecoveryAdvice
from pokecon.paths import BASE_DIR

DECISION_MODEL = "gemini-decision-1"
DECISION_API_VERSION = "v1beta"
VALID_RESOLUTIONS = frozenset({"low", "medium", "high", "ultra_high"})
DEFAULT_RESOLUTION = "low"
DEFAULT_TIMEOUT_MS = 10_000
DEFAULT_MIN_INTERVAL = 0.5
DEFAULT_CONFIG_FILENAME = "gemini.yml"
ENV_API_KEY = "GEMINI_API_KEY"


@dataclass(frozen=True, slots=True)
class DecisionUsage:
    """Decisions API のトークン使用量。"""

    input_tokens: int
    total_tokens: int


@dataclass(frozen=True, slots=True)
class DecisionNoul:
    """Yes/No（noul）判定の結果。"""

    probability: float
    confidence: float
    passed: bool
    threshold: float
    usage: DecisionUsage | None = None


@dataclass(frozen=True, slots=True)
class DecisionChoice:
    """選択肢（choice）判定の結果。"""

    choice: str | None
    top_choice: str
    confidence: float
    probabilities: dict[str, float]
    min_confidence: float
    usage: DecisionUsage | None = None


@dataclass(frozen=True, slots=True)
class DecisionScore:
    """段階評価（score）判定の結果。"""

    score: float
    confidence: float
    probabilities: dict[str, float]
    legend: dict[str, str]
    usage: DecisionUsage | None = None


DecisionAnswer = DecisionNoul | DecisionChoice | DecisionScore


@dataclass(frozen=True, slots=True)
class DecisionBatch:
    """1 回のリクエストで複数質問を同時判定した結果。"""

    answers: dict[str, DecisionAnswer]
    usage: DecisionUsage | None = None


class GeminiApiKeyError(RecoverableError):
    """Gemini API キーが未設定または無効。"""

    title = "Gemini API キーが未設定または無効です"
    auto_attempts = 0

    def advice(self) -> RecoveryAdvice:
        return RecoveryAdvice(
            title=self.title,
            detail=str(self),
            hint=self.hint
            or (
                "環境変数 GEMINI_API_KEY を設定するか、メニューの「ツール > "
                "Gemini 画面判定...」から API キーを保存したあと再試行してください。"
            ),
            auto_attempts=self.auto_attempts,
        )


class GeminiRateLimitError(RecoverableError):
    """Gemini API のレート制限（429 RESOURCE_EXHAUSTED）に到達。"""

    title = "Gemini API のレート制限に達しました"
    auto_attempts = 1

    def advice(self) -> RecoveryAdvice:
        return RecoveryAdvice(
            title=self.title,
            detail=str(self),
            hint=self.hint
            or (
                "無料枠の 1 分間/1 日あたりの上限に達した可能性があります。"
                "少し待ってから再試行するか、判定間隔・resolution='low'・crop 範囲を見直してください。"
            ),
            auto_attempts=self.auto_attempts,
            initial_delay=1.5,
            multiplier=2.0,
            max_delay=3.0,
        )


class GeminiServiceError(RecoverableError):
    """Gemini API との一時的な通信・サーバーエラー。"""

    title = "Gemini API との通信に失敗しました"
    auto_attempts = 1

    def advice(self) -> RecoveryAdvice:
        return RecoveryAdvice(
            title=self.title,
            detail=str(self),
            hint=self.hint
            or "インターネット接続と Google AI Studio の状態を確認して再試行してください。",
            auto_attempts=self.auto_attempts,
            initial_delay=0.5,
            multiplier=2.0,
            max_delay=2.0,
        )


def mask_secret(text: str, api_key: str | None) -> str:
    """ログやエラー文に API キー平文が残らないようマスクする。"""
    if not text or not api_key:
        return text
    key = api_key.strip()
    if not key:
        return text
    return text.replace(key, "***")


def default_config_path() -> Path:
    """`SerialController/gemini.yml` の既定パスを返す。"""
    return Path(BASE_DIR) / DEFAULT_CONFIG_FILENAME


def load_api_key(config_path: str | Path | None = None) -> str | None:
    """`gemini.yml` から API キーを読み込む。無ければ None。"""
    path = Path(config_path) if config_path is not None else default_config_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        logger.warning(f"gemini.yml の解析に失敗しました: {e}")
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("api_key")
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped if stripped else None


def save_api_key(api_key: str, config_path: str | Path | None = None) -> Path:
    """`gemini.yml` へ API キーを保存する。空文字なら設定ファイルを削除する。"""
    path = Path(config_path) if config_path is not None else default_config_path()
    key = api_key.strip()
    if not key:
        if path.exists():
            path.unlink()
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump({"api_key": key}, f, allow_unicode=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def resolve_api_key(
    explicit_key: str | None = None,
    *,
    config_path: str | Path | None = None,
) -> tuple[str | None, str]:
    """API キーを優先順（明示引数 > 環境変数 > gemini.yml）で解決する。"""
    if explicit_key is not None and explicit_key.strip():
        return explicit_key.strip(), "explicit"
    env_key = os.environ.get(ENV_API_KEY, "").strip()
    if env_key:
        return env_key, "env"
    file_key = load_api_key(config_path)
    if file_key:
        return file_key, "file"
    return None, "none"


def validate_noul_threshold(threshold: float) -> float:
    """Yes/No しきい値を 0.01〜0.99 の範囲で検証する。

    Decisions API の noul 確率は仕様上 [0.01, 0.99] に収まるため、
    1.0 以上を指定すると永久に True にならずバグの原因になる。
    """
    if isinstance(threshold, bool):
        raise ValueError(f"threshold は数値で指定してください: {threshold!r}")
    try:
        value = float(threshold)
    except (TypeError, ValueError) as e:
        raise ValueError(f"threshold は数値で指定してください: {threshold!r}") from e
    if not (0.01 <= value <= 0.99):
        raise ValueError(
            "threshold は 0.01〜0.99 の範囲で指定してください"
            f"（Decisions API の確率は 0.01〜0.99 のため）: {value}"
        )
    return value


def validate_confidence(min_confidence: float) -> float:
    """最低信頼度を 0.0〜1.0 の範囲で検証する。"""
    if isinstance(min_confidence, bool):
        raise ValueError(f"min_confidence は数値で指定してください: {min_confidence!r}")
    try:
        value = float(min_confidence)
    except (TypeError, ValueError) as e:
        raise ValueError(
            f"min_confidence は数値で指定してください: {min_confidence!r}"
        ) from e
    if not (0.0 <= value <= 1.0):
        raise ValueError(
            f"min_confidence は 0.0〜1.0 の範囲で指定してください: {value}"
        )
    return value


def validate_resolution(resolution: str) -> str:
    """画像解像度パラメータを検証する。"""
    value = str(resolution).strip()
    if value not in VALID_RESOLUTIONS:
        allowed = ", ".join(sorted(VALID_RESOLUTIONS))
        raise ValueError(f"resolution は {allowed} のいずれかです: {resolution!r}")
    return value


def encode_frame_jpeg_b64(
    frame: np.ndarray,
    *,
    max_side: int = 1280,
    quality: int = 85,
) -> str:
    """OpenCV 画像配列を JPEG base64 文字列へ変換する。"""
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        raise ValueError("入力画像が空です。")
    if frame.ndim == 2:
        bgr = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    elif frame.ndim == 3 and frame.shape[2] == 4:
        bgr = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
    elif frame.ndim == 3 and frame.shape[2] == 3:
        bgr = frame
    else:
        raise ValueError(f"対応していない画像配列の形状です: {frame.shape}")

    if max_side <= 0:
        raise ValueError(f"max_side は正の整数で指定してください: {max_side}")
    if not (1 <= quality <= 100):
        raise ValueError(f"quality は 1〜100 で指定してください: {quality}")

    height, width = bgr.shape[:2]
    longest = max(height, width)
    if longest > max_side:
        scale = max_side / float(longest)
        new_w = max(1, int(round(width * scale)))
        new_h = max(1, int(round(height * scale)))
        bgr = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)

    ok, encoded = cv2.imencode(
        ".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]
    )
    if not ok:
        raise RuntimeError("画像の JPEG エンコードに失敗しました。")
    return base64.b64encode(encoded.tobytes()).decode("ascii")


def _default_client_factory(api_key: str, *, timeout_ms: int) -> Any:
    """`google-genai` クライアントを遅延 import して生成する。"""
    from google import genai

    return genai.Client(
        api_key=api_key,
        http_options={
            "api_version": DECISION_API_VERSION,
            "timeout": timeout_ms,
            # SDK 内部の長いバックオフを止め、Esc 停止や Recovery 制御を効かせる。
            "retry_options": {"attempts": 1},
        },
    )


def _attr_or_key(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _parse_usage(raw_usage: Any) -> DecisionUsage | None:
    if raw_usage is None:
        return None
    input_tokens = _attr_or_key(raw_usage, "total_input_tokens", None)
    total_tokens = _attr_or_key(raw_usage, "total_tokens", None)
    if input_tokens is None and total_tokens is None:
        return None
    return DecisionUsage(
        input_tokens=int(input_tokens or 0),
        total_tokens=int(total_tokens or input_tokens or 0),
    )


def _parse_answer(
    q_key: str,
    q_spec: Mapping[str, Any],
    raw: Any,
    *,
    usage: DecisionUsage | None,
    noul_threshold: float,
    min_confidence: float,
) -> DecisionAnswer:
    q_type = str(_attr_or_key(raw, "type", q_spec.get("type", "")))
    confidence = float(_attr_or_key(raw, "confidence", 0.0))

    if q_type == "noul":
        prob = float(_attr_or_key(raw, "noul", 0.0))
        return DecisionNoul(
            probability=prob,
            confidence=confidence,
            passed=prob >= noul_threshold,
            threshold=noul_threshold,
            usage=usage,
        )
    if q_type == "choice":
        top = str(_attr_or_key(raw, "choice", ""))
        raw_probs = _attr_or_key(raw, "probabilities", {}) or {}
        probs = {str(k): float(v) for k, v in dict(raw_probs).items()}
        picked = top if (top and confidence >= min_confidence) else None
        return DecisionChoice(
            choice=picked,
            top_choice=top,
            confidence=confidence,
            probabilities=probs,
            min_confidence=min_confidence,
            usage=usage,
        )
    if q_type == "score":
        score = float(_attr_or_key(raw, "score", 0.0))
        raw_probs = _attr_or_key(raw, "probabilities", {}) or {}
        raw_legend = _attr_or_key(raw, "legend", {}) or {}
        probs = {str(k): float(v) for k, v in dict(raw_probs).items()}
        legend = {str(k): str(v) for k, v in dict(raw_legend).items()}
        return DecisionScore(
            score=score,
            confidence=confidence,
            probabilities=probs,
            legend=legend,
            usage=usage,
        )
    raise GeminiServiceError(f"質問 {q_key!r} の応答形式が不明です: type={q_type!r}")


def _classify_api_exception(
    exc: BaseException, *, api_key: str | None
) -> RecoverableError:
    """SDK/通信例外を PokeCon の RecoverableError へ変換する。"""
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    safe_msg = mask_secret(str(exc), api_key)
    upper = safe_msg.upper()

    if (
        status_code in (401, 403)
        or "API_KEY_INVALID" in upper
        or "API KEY" in upper
        or "PERMISSION_DENIED" in upper
        or "UNAUTHENTICATED" in upper
    ):
        return GeminiApiKeyError(f"API キーが拒否されました: {safe_msg}")
    if status_code == 429 or "429" in safe_msg or "RESOURCE_EXHAUSTED" in upper:
        return GeminiRateLimitError(f"レート制限に到達しました: {safe_msg}")
    return GeminiServiceError(f"API 呼び出しに失敗しました: {safe_msg}")


class GeminiDecisionClient:
    """`gemini-decision-1`（Decisions API）の呼び出しとペーシングを担当する。"""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        config_path: str | Path | None = None,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        client_factory: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._explicit_key = api_key
        self._config_path = config_path
        self._timeout_ms = int(timeout_ms)
        self._min_interval = max(0.0, float(min_interval))
        self._client_factory = client_factory
        self._clock = clock
        self._cached_key: str | None = None
        self._cached_client: Any = None
        self._last_call_at: float | None = None

    def _get_client(self) -> tuple[Any, str]:
        key, _source = resolve_api_key(
            self._explicit_key, config_path=self._config_path
        )
        if not key:
            raise GeminiApiKeyError("Gemini API キーが設定されていません。")
        if self._cached_client is not None and self._cached_key == key:
            return self._cached_client, key
        if self._client_factory is not None:
            client = self._client_factory(key)
        else:
            client = _default_client_factory(key, timeout_ms=self._timeout_ms)
        self._cached_key = key
        self._cached_client = client
        return client, key

    def _pace(self, sleep: Callable[[float], None]) -> None:
        if self._min_interval <= 0.0 or self._last_call_at is None:
            return
        elapsed = self._clock() - self._last_call_at
        remaining = self._min_interval - elapsed
        if remaining > 0.0:
            sleep(remaining)

    def decide_many(
        self,
        frame: np.ndarray,
        questions: Mapping[str, Mapping[str, Any]],
        *,
        resolution: str = DEFAULT_RESOLUTION,
        context_text: str = "",
        max_side: int = 1280,
        jpeg_quality: int = 85,
        noul_threshold: float = 0.8,
        min_confidence: float = 0.6,
        sleep: Callable[[float], None] = time.sleep,
    ) -> DecisionBatch:
        """1 枚のフレームに対して複数の質問を一括判定する。"""
        if not questions:
            raise ValueError("questions は 1 件以上指定してください。")
        res = validate_resolution(resolution)
        validate_noul_threshold(noul_threshold)
        validate_confidence(min_confidence)
        image_b64 = encode_frame_jpeg_b64(
            frame, max_side=max_side, quality=jpeg_quality
        )
        client, api_key = self._get_client()

        input_blocks: list[dict[str, Any]] = []
        if context_text.strip():
            input_blocks.append({"type": "text", "text": context_text.strip()})
        input_blocks.append(
            {
                "type": "image",
                "data": image_b64,
                "mime_type": "image/jpeg",
                "resolution": res,
            }
        )

        self._pace(sleep)
        self._last_call_at = self._clock()
        try:
            response = client.decisions.create(
                model=DECISION_MODEL,
                input=input_blocks,
                questions=dict(questions),
            )
        except RecoverableError:
            raise
        except Exception as exc:
            raise _classify_api_exception(exc, api_key=api_key) from exc

        usage = _parse_usage(_attr_or_key(response, "usage", None))
        raw_answers = _attr_or_key(response, "answers", None) or {}
        answers: dict[str, DecisionAnswer] = {}
        for q_key, q_spec in questions.items():
            if q_key not in raw_answers:
                raise GeminiServiceError(
                    f"Decisions API の応答に質問 {q_key!r} の結果が含まれていません。"
                )
            answers[q_key] = _parse_answer(
                q_key,
                q_spec,
                raw_answers[q_key],
                usage=usage,
                noul_threshold=noul_threshold,
                min_confidence=min_confidence,
            )
        return DecisionBatch(answers=answers, usage=usage)

    def decide_yes_no(
        self,
        frame: np.ndarray,
        instructions: str,
        *,
        true_description: str = "",
        false_description: str = "",
        threshold: float = 0.8,
        resolution: str = DEFAULT_RESOLUTION,
        context_text: str = "",
        max_side: int = 1280,
        jpeg_quality: int = 85,
        sleep: Callable[[float], None] = time.sleep,
    ) -> DecisionNoul:
        """画面が条件を満たすかを Yes/No（確率付き）で判定する。"""
        text = instructions.strip()
        if not text:
            raise ValueError("instructions（判定内容）は空にできません。")
        th = validate_noul_threshold(threshold)
        question: dict[str, Any] = {"type": "noul", "instructions": text}
        criteria: dict[str, str] = {}
        if true_description.strip():
            criteria["true_description"] = true_description.strip()
        if false_description.strip():
            criteria["false_description"] = false_description.strip()
        if criteria:
            question["criteria"] = criteria

        batch = self.decide_many(
            frame,
            {"result": question},
            resolution=resolution,
            context_text=context_text,
            max_side=max_side,
            jpeg_quality=jpeg_quality,
            noul_threshold=th,
            sleep=sleep,
        )
        ans = batch.answers["result"]
        assert isinstance(ans, DecisionNoul)
        return ans

    def decide_choice(
        self,
        frame: np.ndarray,
        instructions: str,
        criteria: Mapping[str, str] | Sequence[str],
        *,
        min_confidence: float = 0.6,
        resolution: str = DEFAULT_RESOLUTION,
        context_text: str = "",
        max_side: int = 1280,
        jpeg_quality: int = 85,
        sleep: Callable[[float], None] = time.sleep,
    ) -> DecisionChoice:
        """画面がどの状態に当てはまるかを固定選択肢から選ぶ。"""
        text = instructions.strip()
        if not text:
            raise ValueError("instructions（判定内容）は空にできません。")
        conf = validate_confidence(min_confidence)
        if isinstance(criteria, Mapping):
            criteria_map = {str(k).strip(): str(v).strip() for k, v in criteria.items()}
        elif isinstance(criteria, Sequence) and not isinstance(criteria, (str, bytes)):
            criteria_map = {str(k).strip(): "" for k in criteria if str(k).strip()}
        else:
            raise ValueError("criteria は選択肢の辞書またはリストで指定してください。")
        criteria_map = {k: v for k, v in criteria_map.items() if k}
        if not criteria_map:
            raise ValueError("criteria には 1 つ以上の選択肢を指定してください。")

        batch = self.decide_many(
            frame,
            {
                "result": {
                    "type": "choice",
                    "instructions": text,
                    "criteria": criteria_map,
                }
            },
            resolution=resolution,
            context_text=context_text,
            max_side=max_side,
            jpeg_quality=jpeg_quality,
            min_confidence=conf,
            sleep=sleep,
        )
        ans = batch.answers["result"]
        assert isinstance(ans, DecisionChoice)
        return ans

    def decide_score(
        self,
        frame: np.ndarray,
        instructions: str,
        criteria: Sequence[str],
        *,
        resolution: str = DEFAULT_RESOLUTION,
        context_text: str = "",
        max_side: int = 1280,
        jpeg_quality: int = 85,
        sleep: Callable[[float], None] = time.sleep,
    ) -> DecisionScore:
        """画面の状態を段階評価（0〜N-1 の期待値スコア）で採点する。"""
        text = instructions.strip()
        if not text:
            raise ValueError("instructions（判定内容）は空にできません。")
        if isinstance(criteria, (str, bytes)) or not isinstance(criteria, Sequence):
            raise ValueError("criteria は段階説明のリストで指定してください。")
        levels = [str(item).strip() for item in criteria if str(item).strip()]
        if len(levels) < 2:
            raise ValueError("criteria には 2 段階以上の説明を指定してください。")

        batch = self.decide_many(
            frame,
            {
                "result": {
                    "type": "score",
                    "instructions": text,
                    "criteria": levels,
                }
            },
            resolution=resolution,
            context_text=context_text,
            max_side=max_side,
            jpeg_quality=jpeg_quality,
            sleep=sleep,
        )
        ans = batch.answers["result"]
        assert isinstance(ans, DecisionScore)
        return ans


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
