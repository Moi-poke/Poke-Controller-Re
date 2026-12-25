"""gemini_decision.py と VisionMixin の Gemini Decision 1 連携テスト（実通信なし）."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from Commands.PythonCommandBase import (
    DecisionBatch,
    DecisionChoice,
    DecisionNoul,
    DecisionScore,
    GeminiApiKeyError,
    GeminiRateLimitError,
    GeminiServiceError,
)
from pokecon.domain import gemini_decision as gd
from pokecon.domain.CommandVision import VisionMixin
from pokecon.domain.recovery import RecoveryAdvice


class _FakeDecisionsEndpoint:
    def __init__(
        self,
        response: Any = None,
        error: BaseException | None = None,
    ) -> None:
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._response


class _FakeGenAIClient:
    def __init__(self, endpoint: _FakeDecisionsEndpoint) -> None:
        self.decisions = endpoint


class _FakeCamera:
    def __init__(self, frame: np.ndarray | None) -> None:
        self._frame = frame

    def readFrame(self) -> np.ndarray | None:
        return self._frame


class _DummyVision(VisionMixin):
    def __init__(self, cam: Any) -> None:
        self._initVision(cam, None)
        self.sleep_calls: list[float] = []
        self.recovery_calls: list[RecoveryAdvice] = []
        self.recovery_decision: bool | None = None

    def wait(self, seconds: float) -> None:
        self.sleep_calls.append(seconds)

    def ask_recovery(self, advice: RecoveryAdvice) -> bool | None:
        self.recovery_calls.append(advice)
        return self.recovery_decision


def _sample_frame(height: int = 720, width: int = 1280) -> np.ndarray:
    return np.zeros((height, width, 3), dtype=np.uint8)


def test_validate_noul_threshold_rejects_out_of_range_and_accepts_bounds() -> None:
    # Given: Decisions API の noul 確率範囲 [0.01, 0.99] の境界値と範囲外値
    # When / Then: 境界内は通過し、0.0・1.0・70・bool は ValueError で止まる
    assert gd.validate_noul_threshold(0.01) == pytest.approx(0.01)
    assert gd.validate_noul_threshold(0.8) == pytest.approx(0.8)
    assert gd.validate_noul_threshold(0.99) == pytest.approx(0.99)

    for bad in (0.0, 1.0, 70, -0.5, True):
        with pytest.raises(ValueError):
            gd.validate_noul_threshold(bad)


def test_validate_confidence_and_resolution_enforce_allowed_values() -> None:
    # Given: 信頼度・解像度の正常値と異常値
    # When / Then: 範囲外は ValueError
    assert gd.validate_confidence(0.0) == 0.0
    assert gd.validate_confidence(1.0) == 1.0
    with pytest.raises(ValueError):
        gd.validate_confidence(1.2)
    with pytest.raises(ValueError):
        gd.validate_confidence(False)

    assert gd.validate_resolution("low") == "low"
    assert gd.validate_resolution("ultra_high") == "ultra_high"
    with pytest.raises(ValueError):
        gd.validate_resolution("4k")


def test_encode_frame_jpeg_b64_handles_gray_bgra_resize_and_empty() -> None:
    # Given: 大きい BGR 画像・グレースケール・BGRA・空画像
    # When: JPEG base64 エンコードを実行する
    # Then: 空以外は非空 ASCII 文字列を返し、空画像は ValueError
    big_bgr = _sample_frame(2160, 3840)
    gray = np.zeros((120, 160), dtype=np.uint8)
    bgra = np.zeros((120, 160, 4), dtype=np.uint8)

    assert gd.encode_frame_jpeg_b64(big_bgr, max_side=640).isascii()
    assert gd.encode_frame_jpeg_b64(gray).isascii()
    assert gd.encode_frame_jpeg_b64(bgra).isascii()

    with pytest.raises(ValueError):
        gd.encode_frame_jpeg_b64(np.zeros((0, 0, 3), dtype=np.uint8))


def test_api_key_resolution_priority_and_yaml_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given: gemini.yml・環境変数・明示引数の組み合わせ
    cfg = tmp_path / "gemini.yml"
    monkeypatch.delenv(gd.ENV_API_KEY, raising=False)

    # When / Then: 未設定時は (None, "none")
    assert gd.resolve_api_key(config_path=cfg) == (None, "none")

    # When: ファイルへ保存する
    gd.save_api_key("file-secret-key", config_path=cfg)
    assert gd.load_api_key(cfg) == "file-secret-key"
    assert gd.resolve_api_key(config_path=cfg) == ("file-secret-key", "file")

    # When: 環境変数を設定する（ファイルより優先）
    monkeypatch.setenv(gd.ENV_API_KEY, "env-secret-key")
    assert gd.resolve_api_key(config_path=cfg) == ("env-secret-key", "env")

    # When: 明示引数を渡す（最優先）
    assert gd.resolve_api_key("explicit-key", config_path=cfg) == (
        "explicit-key",
        "explicit",
    )

    # When: 空文字で保存するとファイルが削除される
    gd.save_api_key("", config_path=cfg)
    assert not cfg.exists()


def test_client_decide_yes_no_choice_score_and_batch_with_fake_sdk() -> None:
    # Given: noul・choice・score の各応答を返す偽 Decisions SDK
    fake_resp = SimpleNamespace(
        answers={
            "is_error": SimpleNamespace(type="noul", noul=0.92, confidence=0.92),
            "scene": SimpleNamespace(
                type="choice",
                choice="battle",
                confidence=0.55,
                probabilities={"battle": 0.55, "field": 0.40, "other": 0.05},
            ),
            "progress": SimpleNamespace(
                type="score",
                score=1.75,
                confidence=0.70,
                probabilities={"0": 0.05, "1": 0.20, "2": 0.75},
                legend={"0": "開始前", "1": "進行中", "2": "完了"},
            ),
        },
        usage=SimpleNamespace(total_input_tokens=310, total_tokens=310),
    )
    endpoint = _FakeDecisionsEndpoint(response=fake_resp)
    client = gd.GeminiDecisionClient(
        api_key="dummy-key",
        min_interval=0.0,
        client_factory=lambda _k: _FakeGenAIClient(endpoint),
    )
    frame = _sample_frame(240, 320)

    # When: 複数質問を一括送信する（min_confidence=0.6 で scene は信頼度不足）
    batch = client.decide_many(
        frame,
        {
            "is_error": {"type": "noul", "instructions": "エラーか？"},
            "scene": {
                "type": "choice",
                "instructions": "どの画面か？",
                "criteria": {"battle": "", "field": "", "other": ""},
            },
            "progress": {
                "type": "score",
                "instructions": "進捗は？",
                "criteria": ["開始前", "進行中", "完了"],
            },
        },
        context_text="Switch 画面",
        noul_threshold=0.8,
        min_confidence=0.6,
    )

    # Then: 各型・確率・信頼度・トークン数・既定解像度 low が正しく渡される
    assert isinstance(batch, DecisionBatch)
    assert batch.usage is not None
    assert batch.usage.input_tokens == 310
    noul = batch.answers["is_error"]
    assert isinstance(noul, DecisionNoul)
    assert noul.passed is True
    assert noul.probability == pytest.approx(0.92)

    choice = batch.answers["scene"]
    assert isinstance(choice, DecisionChoice)
    assert choice.choice is None
    assert choice.top_choice == "battle"

    score = batch.answers["progress"]
    assert isinstance(score, DecisionScore)
    assert score.score == pytest.approx(1.75)
    assert score.legend["2"] == "完了"

    sent = endpoint.calls[0]
    assert sent["model"] == "gemini-decision-2"
    assert sent["input"][0] == {"type": "text", "text": "Switch 画面"}
    assert sent["input"][1]["resolution"] == "low"
    assert sent["input"][1]["mime_type"] == "image/jpeg"


def test_client_enforces_min_interval_pacing() -> None:
    # Given: min_interval=0.5 のクライアントと単調時計の偽物
    now = [10.0]
    slept: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(sec: float) -> None:
        slept.append(sec)
        now[0] += sec

    resp = SimpleNamespace(
        answers={"result": SimpleNamespace(type="noul", noul=0.9, confidence=0.9)},
        usage=None,
    )
    endpoint = _FakeDecisionsEndpoint(response=resp)
    client = gd.GeminiDecisionClient(
        api_key="dummy-key",
        min_interval=0.5,
        client_factory=lambda _k: _FakeGenAIClient(endpoint),
        clock=fake_clock,
    )
    frame = _sample_frame(120, 160)

    # When: 0.1 秒後に 2 回目を呼ぶ
    client.decide_yes_no(frame, "テスト1", sleep=fake_sleep)
    now[0] += 0.1
    client.decide_yes_no(frame, "テスト2", sleep=fake_sleep)

    # Then: 1 回目は待たず、2 回目は残り 0.4 秒だけ待機する
    assert len(slept) == 1
    assert slept[0] == pytest.approx(0.4)


def test_client_maps_errors_and_masks_api_key() -> None:
    # Given: 生の API キーを含むエラーを送出する偽 SDK
    secret = "AIzaSySecretTestKey12345"

    class _HttpErr(RuntimeError):
        def __init__(self, code: int, msg: str) -> None:
            super().__init__(msg)
            self.code = code

    for code, expected_cls in (
        (401, GeminiApiKeyError),
        (429, GeminiRateLimitError),
        (503, GeminiServiceError),
    ):
        endpoint = _FakeDecisionsEndpoint(
            error=_HttpErr(code, f"failed with key={secret}")
        )
        client = gd.GeminiDecisionClient(
            api_key=secret,
            min_interval=0.0,
            client_factory=lambda _k, ep=endpoint: _FakeGenAIClient(ep),
        )
        # When / Then: 対応する RecoverableError に変換され、キー平文が消える
        with pytest.raises(expected_cls) as exc_info:
            client.decide_yes_no(_sample_frame(100, 100), "確認")
        assert secret not in str(exc_info.value)
        assert "***" in str(exc_info.value)


def test_vision_mixin_decide_methods_crop_and_recover() -> None:
    # Given: 偽カメラと偽 Decisions クライアントを載せた VisionMixin
    vision = _DummyVision(_FakeCamera(_sample_frame(720, 1280)))
    resp = SimpleNamespace(
        answers={
            "result": SimpleNamespace(
                type="choice",
                choice="menu",
                confidence=0.95,
                probabilities={"menu": 0.95, "other": 0.05},
            )
        },
        usage=SimpleNamespace(total_input_tokens=280, total_tokens=280),
    )
    endpoint = _FakeDecisionsEndpoint(response=resp)
    vision._gemini_decision_client = gd.GeminiDecisionClient(
        api_key="dummy-key",
        min_interval=0.0,
        client_factory=lambda _k: _FakeGenAIClient(endpoint),
    )

    # When: crop 指定で decideChoice を呼ぶ
    picked = vision.decideChoice(
        "メニュー画面か？",
        {"menu": "メニュー", "other": "その他"},
        crop=[10, 20, 210, 120],
    )
    detail = vision.decideChoice(
        "メニュー画面か？",
        ["menu", "other"],
        return_detail=True,
    )

    # Then: 選択値と詳細の両方が返る
    assert picked == "menu"
    assert isinstance(detail, DecisionChoice)
    assert detail.confidence == pytest.approx(0.95)

    # When: しきい値ミス（1.0）はリトライせず即 ValueError
    with pytest.raises(ValueError):
        vision.decideYesNo("エラーか？", threshold=1.0)

    # When: API キー未設定エラーは ask_recovery を呼んで判断を仰ぎ、中止なら RecoveryAborted
    from pokecon.domain.recovery import RecoveryAborted

    vision._gemini_decision_client = gd.GeminiDecisionClient(
        api_key=None,
        config_path=Path("nonexistent_gemini_test.yml"),
        min_interval=0.0,
    )
    vision.recovery_decision = False
    with pytest.raises(RecoveryAborted) as exc_info:
        vision.decideYesNo("エラーか？")
    assert isinstance(exc_info.value.cause, GeminiApiKeyError)
    assert len(vision.recovery_calls) == 1


def test_build_python_snippet_generates_valid_ast() -> None:
    # Given: 各モードのパラメータ
    # When: Python スニペットを生成する
    # Then: ast.parse が通り、self.decide* 呼び出しを含む
    for mode in ("noul", "choice", "score"):
        code = gd.build_python_snippet(
            mode,
            "エラー画面が出ていますか？",
            crop=[100, 100, 500, 400],
            resolution="medium",
        )
        tree = ast.parse(code)
        assert isinstance(tree, ast.Module)
        assert "self.decide" in code


def test_decision_templates_are_valid_and_generate_parseable_snippets() -> None:
    # Given: 組み込みの判定テンプレート一覧（ZAストーリー想定プリセット含む）
    templates = gd.DECISION_TEMPLATES
    assert len(templates) >= 8

    # When / Then: ID が重複せず、全パラメータ検証とスニペット AST 構文解析を通る
    seen_ids: set[str] = set()
    for tpl in templates:
        assert tpl.id and tpl.name and tpl.instructions.strip()
        assert tpl.id not in seen_ids
        seen_ids.add(tpl.id)
        assert gd.get_decision_template(tpl.id) == tpl
        gd.validate_resolution(tpl.resolution)
        gd.validate_noul_threshold(tpl.threshold)
        gd.validate_confidence(tpl.min_confidence)
        if tpl.mode == "choice":
            assert len(tpl.choice_criteria) >= 2
        elif tpl.mode == "score":
            assert len(tpl.score_levels) >= 2
        code = gd.template_to_snippet(tpl)
        tree = ast.parse(code)
        assert isinstance(tree, ast.Module)
        assert "self.decide" in code

    assert gd.get_decision_template("nonexistent_template_id") is None
