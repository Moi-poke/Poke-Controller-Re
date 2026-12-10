"""Gemini Decision API integration mixin for VisionMixin."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, TypeVar, overload

import numpy as np
from pokecon.domain.gemini_decision import (
    DEFAULT_RESOLUTION,
    DecisionBatch,
    DecisionChoice,
    DecisionNoul,
    DecisionScore,
    GeminiDecisionClient,
    validate_confidence,
    validate_noul_threshold,
    validate_resolution,
)
from pokecon.domain.recovery import RecoveryAdvice, retry_with_recovery

_T = TypeVar("_T")


class VisionGeminiMixin:
    """Gemini Decisions API helpers (decideYesNo / decideChoice / decideScore / decideMany)."""

    if TYPE_CHECKING:
        _gemini_decision_client: GeminiDecisionClient | None

        def _readCameraFrame(self, camera: Any) -> Any: ...
        def _cropOrRaise(self, frame: np.ndarray, crop: Any) -> np.ndarray: ...
        def _prepareSrc(
            self, crop: Any = None, use_gray: bool = True, retain: bool = False
        ) -> np.ndarray: ...
        def _askRecoveryMidOperation(
            self, exc: BaseException, advice: RecoveryAdvice
        ) -> bool | None: ...
        def _recoverySleep(self, seconds: float) -> None: ...

    def _geminiClient(self) -> GeminiDecisionClient:
        client = getattr(self, "_gemini_decision_client", None)
        if client is None:
            client = GeminiDecisionClient()
            self._gemini_decision_client = client
        return client

    def _captureForDecision(self, crop: Any = None) -> np.ndarray:
        camera = getattr(self, "camera", None)
        if camera is None:
            raise RuntimeError("カメラが割り当てられていません。")
        frame = self._readCameraFrame(camera)
        return self._cropOrRaise(frame, crop)

    def _runDecisionWithRecovery(self, op: Callable[[], _T]) -> _T:
        return retry_with_recovery(
            op,
            ask=self._askRecoveryMidOperation,
            sleep=self._recoverySleep,
        )

    @staticmethod
    def _validateCropSpec(crop: Any) -> None:
        if not crop:
            return
        if len(crop) != 4:
            raise ValueError(f"crop は [x1, y1, x2, y2] の4要素です: {crop}")
        x1, y1, x2, y2 = (int(v) for v in crop)
        if x1 >= x2 or y1 >= y2 or x1 < 0 or y1 < 0:
            raise ValueError(f"crop の範囲指定が不正です: {crop}")

    @overload
    def decideYesNo(
        self,
        instructions: str,
        *,
        threshold: float = ...,
        crop: Any = ...,
        resolution: str = ...,
        true_description: str = ...,
        false_description: str = ...,
        context_text: str = ...,
        return_detail: Literal[False] = ...,
    ) -> bool: ...

    @overload
    def decideYesNo(
        self,
        instructions: str,
        *,
        threshold: float = ...,
        crop: Any = ...,
        resolution: str = ...,
        true_description: str = ...,
        false_description: str = ...,
        context_text: str = ...,
        return_detail: Literal[True],
    ) -> DecisionNoul: ...

    def decideYesNo(
        self,
        instructions: str,
        *,
        threshold: float = 0.8,
        crop: Any = None,
        resolution: str = DEFAULT_RESOLUTION,
        true_description: str = "",
        false_description: str = "",
        context_text: str = "",
        return_detail: bool = False,
    ) -> bool | DecisionNoul:
        """現在の画面が条件を満たすかを `gemini-decision-1` で Yes/No 判定する。"""
        if not instructions.strip():
            raise ValueError("instructions（判定内容）は空にできません。")
        th = validate_noul_threshold(threshold)
        res = validate_resolution(resolution)
        self._validateCropSpec(crop)
        client = self._geminiClient()

        def _call() -> DecisionNoul:
            frame = self._captureForDecision(crop)
            return client.decide_yes_no(
                frame,
                instructions,
                true_description=true_description,
                false_description=false_description,
                threshold=th,
                resolution=res,
                context_text=context_text,
                sleep=self._recoverySleep,
            )

        detail = self._runDecisionWithRecovery(_call)
        return detail if return_detail else detail.passed

    @overload
    def decideChoice(
        self,
        instructions: str,
        criteria: Mapping[str, str] | Sequence[str],
        *,
        min_confidence: float = ...,
        crop: Any = ...,
        resolution: str = ...,
        context_text: str = ...,
        return_detail: Literal[False] = ...,
    ) -> str | None: ...

    @overload
    def decideChoice(
        self,
        instructions: str,
        criteria: Mapping[str, str] | Sequence[str],
        *,
        min_confidence: float = ...,
        crop: Any = ...,
        resolution: str = ...,
        context_text: str = ...,
        return_detail: Literal[True],
    ) -> DecisionChoice: ...

    def decideChoice(
        self,
        instructions: str,
        criteria: Mapping[str, str] | Sequence[str],
        *,
        min_confidence: float = 0.6,
        crop: Any = None,
        resolution: str = DEFAULT_RESOLUTION,
        context_text: str = "",
        return_detail: bool = False,
    ) -> str | None | DecisionChoice:
        """現在の画面がどの状態に当てはまるかを `gemini-decision-1` で分類する。"""
        if not instructions.strip():
            raise ValueError("instructions（判定内容）は空にできません。")
        conf = validate_confidence(min_confidence)
        res = validate_resolution(resolution)
        self._validateCropSpec(crop)
        client = self._geminiClient()

        def _call() -> DecisionChoice:
            frame = self._captureForDecision(crop)
            return client.decide_choice(
                frame,
                instructions,
                criteria,
                min_confidence=conf,
                resolution=res,
                context_text=context_text,
                sleep=self._recoverySleep,
            )

        detail = self._runDecisionWithRecovery(_call)
        return detail if return_detail else detail.choice

    @overload
    def decideScore(
        self,
        instructions: str,
        criteria: Sequence[str],
        *,
        crop: Any = ...,
        resolution: str = ...,
        context_text: str = ...,
        return_detail: Literal[False] = ...,
    ) -> float: ...

    @overload
    def decideScore(
        self,
        instructions: str,
        criteria: Sequence[str],
        *,
        crop: Any = ...,
        resolution: str = ...,
        context_text: str = ...,
        return_detail: Literal[True],
    ) -> DecisionScore: ...

    def decideScore(
        self,
        instructions: str,
        criteria: Sequence[str],
        *,
        crop: Any = None,
        resolution: str = DEFAULT_RESOLUTION,
        context_text: str = "",
        return_detail: bool = False,
    ) -> float | DecisionScore:
        """現在の画面を `gemini-decision-1` で段階評価（期待値スコア）する。"""
        if not instructions.strip():
            raise ValueError("instructions（判定内容）は空にできません。")
        res = validate_resolution(resolution)
        self._validateCropSpec(crop)
        client = self._geminiClient()

        def _call() -> DecisionScore:
            frame = self._captureForDecision(crop)
            return client.decide_score(
                frame,
                instructions,
                criteria,
                resolution=res,
                context_text=context_text,
                sleep=self._recoverySleep,
            )

        detail = self._runDecisionWithRecovery(_call)
        return detail if return_detail else detail.score

    def decideMany(
        self,
        questions: Mapping[str, Mapping[str, Any]],
        *,
        crop: Any = None,
        resolution: str = DEFAULT_RESOLUTION,
        context_text: str = "",
        noul_threshold: float = 0.8,
        min_confidence: float = 0.6,
    ) -> DecisionBatch:
        """1 枚の画面に対して複数の質問を 1 リクエストで一括判定する。"""
        if not questions:
            raise ValueError("questions は 1 件以上指定してください。")
        res = validate_resolution(resolution)
        th = validate_noul_threshold(noul_threshold)
        conf = validate_confidence(min_confidence)
        self._validateCropSpec(crop)
        client = self._geminiClient()

        def _call() -> DecisionBatch:
            frame = self._captureForDecision(crop)
            return client.decide_many(
                frame,
                questions,
                resolution=res,
                context_text=context_text,
                noul_threshold=th,
                min_confidence=conf,
                sleep=self._recoverySleep,
            )

        return self._runDecisionWithRecovery(_call)
