from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, TypedDict

Detection = Mapping[str, Any]
DetectionMatcher = Callable[[Sequence[Detection]], bool]


class DetectionStatusPayload(TypedDict):
    status_id: str
    status_name: str
    status_description: str


class DetectionStatusEvaluator(Protocol):
    def resolve(
        self,
        detections: Sequence[Detection],
        now: float | None = None,
    ) -> DetectionStatusPayload | None:
        ...


@dataclass(frozen=True)
class DetectionStatusRule:
    status_id: str
    status_name: str
    status_description: str
    matcher: DetectionMatcher

    def matches(self, detections: Sequence[Detection]) -> bool:
        return self.matcher(detections)

    def to_payload(self) -> DetectionStatusPayload:
        return {
            "status_id": self.status_id,
            "status_name": self.status_name,
            "status_description": self.status_description,
        }
