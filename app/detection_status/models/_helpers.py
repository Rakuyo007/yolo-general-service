from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.detection_status.types import Detection


def matching_detections(
    detections: Sequence[Detection],
    class_name: str,
) -> list[Detection]:
    return [detection for detection in detections if detection.get("class_name") == class_name]


def box_center(detection: Detection) -> tuple[float, float]:
    box = detection["box"]
    return (
        (float(box["x1"]) + float(box["x2"])) / 2,
        (float(box["y1"]) + float(box["y2"])) / 2,
    )


def box_bounds(detection: Detection) -> tuple[float, float, float, float]:
    box = detection["box"]
    return (
        float(box["x1"]),
        float(box["y1"]),
        float(box["x2"]),
        float(box["y2"]),
    )


def detections_inside_box(
    detections: Sequence[Detection],
    container: Detection,
    class_name: str,
) -> list[Detection]:
    x1, y1, x2, y2 = box_bounds(container)
    return [
        detection
        for detection in matching_detections(detections, class_name)
        if x1 <= box_center(detection)[0] <= x2
        and y1 <= box_center(detection)[1] <= y2
    ]


def sorted_class_names(detections: Sequence[Detection]) -> list[str]:
    return [
        detection.get("class_name", "")
        for detection in sorted(detections, key=lambda item: box_center(item)[0])
    ]
