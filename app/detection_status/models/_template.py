from __future__ import annotations

from collections.abc import Sequence

from app.detection_status.conditions import count_detections
from app.detection_status.registry import register_model_statuses
from app.detection_status.types import Detection, DetectionStatusRule

MODEL_NAME = "replace-with-model-name"


def _matches_example_combination(detections: Sequence[Detection]) -> bool:
    return (
        count_detections(
            detections,
            class_name="first-target",
            min_confidence=0.5,
        )
        >= 1
        and count_detections(detections, class_name="second-target") >= 1
    )


register_model_statuses(
    MODEL_NAME,
    [
        DetectionStatusRule(
            status_id="example-status-id",
            status_name="示例状态",
            status_description="同时检测到 first-target 和 second-target",
            matcher=_matches_example_combination,
        ),
    ],
)
