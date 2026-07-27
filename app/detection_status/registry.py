from __future__ import annotations

from collections.abc import Callable, Sequence

from app.detection_status.types import (
    Detection,
    DetectionStatusPayload,
    DetectionStatusEvaluator,
    DetectionStatusRule,
)

StatusEvaluatorFactory = Callable[[], DetectionStatusEvaluator]


class _RuleStatusEvaluator:
    def __init__(self, rules: Sequence[DetectionStatusRule]) -> None:
        self._rules = tuple(rules)

    def resolve(
        self,
        detections: Sequence[Detection],
        now: float | None = None,
    ) -> DetectionStatusPayload | None:
        del now
        for rule in self._rules:
            if rule.matches(detections):
                return rule.to_payload()
        return None


class DetectionStatusRegistry:
    def __init__(self) -> None:
        self._rules_by_model: dict[str, tuple[DetectionStatusRule, ...]] = {}
        self._evaluators_by_model: dict[str, StatusEvaluatorFactory] = {}

    def register(
        self,
        model_name: str,
        rules: Sequence[DetectionStatusRule],
    ) -> None:
        if not model_name:
            raise ValueError("model_name must not be empty")
        if model_name in self._rules_by_model or model_name in self._evaluators_by_model:
            raise ValueError(f"Status rules already registered for model {model_name}")
        if not rules:
            raise ValueError("At least one status rule is required")

        self._rules_by_model[model_name] = tuple(rules)

    def register_evaluator(
        self,
        model_name: str,
        factory: StatusEvaluatorFactory,
    ) -> None:
        if not model_name:
            raise ValueError("model_name must not be empty")
        if model_name in self._rules_by_model or model_name in self._evaluators_by_model:
            raise ValueError(f"Status rules already registered for model {model_name}")
        self._evaluators_by_model[model_name] = factory

    def resolve(
        self,
        model_name: str,
        detections: Sequence[Detection],
    ) -> DetectionStatusPayload | None:
        for rule in self._rules_by_model.get(model_name, ()):
            if rule.matches(detections):
                return rule.to_payload()
        return None

    def create_evaluator(self, model_name: str) -> DetectionStatusEvaluator | None:
        factory = self._evaluators_by_model.get(model_name)
        if factory is not None:
            return factory()

        rules = self._rules_by_model.get(model_name)
        if rules is not None:
            return _RuleStatusEvaluator(rules)
        return None


status_registry = DetectionStatusRegistry()


def register_model_statuses(
    model_name: str,
    rules: Sequence[DetectionStatusRule],
) -> None:
    status_registry.register(model_name, rules)


def register_model_status_evaluator(
    model_name: str,
    factory: StatusEvaluatorFactory,
) -> None:
    status_registry.register_evaluator(model_name, factory)


def resolve_detection_status(
    model_name: str,
    detections: Sequence[Detection],
) -> DetectionStatusPayload | None:
    return status_registry.resolve(model_name, detections)


def create_detection_status_evaluator(
    model_name: str,
) -> DetectionStatusEvaluator | None:
    return status_registry.create_evaluator(model_name)
