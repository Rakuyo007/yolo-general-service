from __future__ import annotations

from collections.abc import Sequence

from app.detection_status.types import Detection


def count_detections(
    detections: Sequence[Detection],
    *,
    class_name: str | None = None,
    class_id: int | None = None,
    min_confidence: float = 0.0,
) -> int:
    return sum(
        1
        for detection in detections
        if (class_name is None or detection.get("class_name") == class_name)
        and (class_id is None or detection.get("class_id") == class_id)
        and float(detection.get("confidence", 0.0)) >= min_confidence
    )
