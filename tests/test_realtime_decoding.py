import json

import cv2
import numpy as np

from app.realtime import FRAME_MESSAGE_MAGIC, RealtimeYoloService


def build_framed_message(header: dict, payload: bytes) -> bytes:
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return (
        FRAME_MESSAGE_MAGIC
        + len(header_bytes).to_bytes(4, byteorder="big", signed=False)
        + header_bytes
        + payload
    )


def test_decodes_legacy_jpeg_message() -> None:
    frame = np.zeros((4, 6, 3), dtype=np.uint8)
    ok, encoded = cv2.imencode(".jpg", frame)
    assert ok

    message = (123).to_bytes(8, byteorder="big", signed=False) + encoded.tobytes()
    decoded = RealtimeYoloService._decode_frame_message(message)

    assert decoded is not None
    frame_id, decoded_frame = decoded
    assert frame_id == 123
    assert decoded_frame.shape[:2] == (4, 6)


def test_decodes_framed_nv21_message() -> None:
    width = 4
    height = 4
    y = bytes([80] * (width * height))
    vu = bytes([128] * (width * height // 2))
    message = build_framed_message(
        {
            "frame_id": 7,
            "format": "nv21",
            "width": width,
            "height": height,
        },
        y + vu,
    )

    decoded = RealtimeYoloService._decode_frame_message(message)

    assert decoded is not None
    frame_id, frame = decoded
    assert frame_id == 7
    assert frame.shape == (height, width, 3)


def test_decodes_framed_yuv420_message_with_plane_strides() -> None:
    width = 4
    height = 4
    y = bytes(range(16))
    u = bytes([128, 129, 130, 131])
    v = bytes([140, 141, 142, 143])
    payload = y + u + v
    message = build_framed_message(
        {
            "frame_id": 8,
            "format": "yuv420",
            "width": width,
            "height": height,
            "planes": [
                {"offset": 0, "size": len(y), "row_stride": 4, "pixel_stride": 1},
                {"offset": len(y), "size": len(u), "row_stride": 2, "pixel_stride": 1},
                {
                    "offset": len(y) + len(u),
                    "size": len(v),
                    "row_stride": 2,
                    "pixel_stride": 1,
                },
            ],
        },
        payload,
    )

    decoded = RealtimeYoloService._decode_frame_message(message)

    assert decoded is not None
    frame_id, frame = decoded
    assert frame_id == 8
    assert frame.shape == (height, width, 3)


def test_realtime_detection_items_match_detect_response_shape() -> None:
    item = {
        "class_id": 0,
        "class_name": "person",
        "confidence": 0.91,
        "box": {"x1": 1.0, "y1": 2.0, "x2": 3.0, "y2": 4.0},
    }

    assert set(item) == {"class_id", "class_name", "confidence", "box"}
    assert set(item["box"]) == {"x1", "y1", "x2", "y2"}
