from __future__ import annotations

import time
from collections.abc import Callable, Sequence

from app.detection_status.types import (
    Detection,
    DetectionStatusEvaluator,
    DetectionStatusPayload,
)

CandidateResolver = Callable[[Sequence[Detection]], str | None]
PayloadFactory = Callable[[str], DetectionStatusPayload]


class TimedMajorityEvaluator(DetectionStatusEvaluator):
    def __init__(
        self,
        candidate_resolver: CandidateResolver,
        payload_factory: PayloadFactory,
        *,
        window_seconds: float = 2.0,
        success_candidate: str,
        success_count: int = 3,
    ) -> None:
        self._candidate_resolver = candidate_resolver
        self._payload_factory = payload_factory
        self._window_seconds = window_seconds
        self._success_candidate = success_candidate
        self._success_count = success_count
        self._started_at: float | None = None
        self._success_count_seen = 0
        self._candidate_count = 0

    def resolve(
        self,
        detections: Sequence[Detection],
        now: float | None = None,
    ) -> DetectionStatusPayload | None:
        candidate = self._candidate_resolver(detections)
        if candidate is None:
            return None

        current_time = time.monotonic() if now is None else now
        if self._started_at is None:
            self._started_at = current_time

        if current_time - self._started_at >= self._window_seconds:
            return self._finish(
                self._success_candidate
                if self._success_count_seen >= self._success_count
                else "failure"
            )

        self._candidate_count += 1
        if candidate == self._success_candidate:
            self._success_count_seen += 1

        if self._success_count_seen >= self._success_count:
            return self._finish(self._success_candidate)
        return None

    def _finish(self, result: str) -> DetectionStatusPayload:
        payload = self._payload_factory(result)
        self._started_at = None
        self._success_count_seen = 0
        self._candidate_count = 0
        return payload


class ImmediateThenTimedEvaluator(DetectionStatusEvaluator):
    def __init__(
        self,
        immediate_resolver: CandidateResolver,
        immediate_payload_factory: PayloadFactory,
        timed_evaluator: DetectionStatusEvaluator,
    ) -> None:
        self._immediate_resolver = immediate_resolver
        self._immediate_payload_factory = immediate_payload_factory
        self._timed_evaluator = timed_evaluator

    def resolve(
        self,
        detections: Sequence[Detection],
        now: float | None = None,
    ) -> DetectionStatusPayload | None:
        immediate_result = self._immediate_resolver(detections)
        if immediate_result is not None:
            timed_result = self._timed_evaluator.resolve(detections, now)
            if timed_result is not None:
                return timed_result
            return self._immediate_payload_factory(immediate_result)
        return self._timed_evaluator.resolve(detections, now)
