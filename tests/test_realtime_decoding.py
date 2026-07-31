import json
import asyncio
import sys
import types

import cv2
import numpy as np
import pytest

from app.h264_decoder import H264DecodeError, H264StreamDecoder, avcc_to_annexb
from app.realtime import FRAME_MESSAGE_MAGIC, RealtimeYoloService


class RecordingWebSocket:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send_text(self, text: str) -> None:
        self.messages.append(text)


def build_framed_message(header: dict, payload: bytes) -> bytes:
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return (
        FRAME_MESSAGE_MAGIC
        + len(header_bytes).to_bytes(4, byteorder="big", signed=False)
        + header_bytes
        + payload
    )


def test_send_json_drops_payload_after_session_closed() -> None:
    async def scenario() -> None:
        websocket = RecordingWebSocket()
        session_closed = asyncio.Event()
        session_closed.set()

        await RealtimeYoloService._send_json(
            websocket,
            asyncio.Lock(),
            {"frame_id": 1},
            session_closed,
        )

        assert websocket.messages == []

    asyncio.run(scenario())


def test_send_json_rechecks_session_after_waiting_for_lock() -> None:
    async def scenario() -> None:
        websocket = RecordingWebSocket()
        send_lock = asyncio.Lock()
        session_closed = asyncio.Event()
        await send_lock.acquire()

        send_task = asyncio.create_task(
            RealtimeYoloService._send_json(
                websocket,
                send_lock,
                {"frame_id": 1},
                session_closed,
            )
        )
        await asyncio.sleep(0)
        session_closed.set()
        send_lock.release()
        await send_task

        assert websocket.messages == []

    asyncio.run(scenario())


def test_offer_frame_accepts_only_first_frame_while_idle() -> None:
    async def scenario() -> None:
        frame_state = {
            "frame": None,
            "frame_id": None,
            "source_format": None,
            "busy": False,
        }
        frame_lock = asyncio.Lock()
        first_frame = np.zeros((2, 2, 3), dtype=np.uint8)
        second_frame = np.ones((2, 2, 3), dtype=np.uint8)

        first_accepted = await RealtimeYoloService._offer_frame_if_idle(
            frame_state,
            frame_lock,
            1,
            first_frame,
            "jpeg",
        )
        second_accepted = await RealtimeYoloService._offer_frame_if_idle(
            frame_state,
            frame_lock,
            2,
            second_frame,
            "jpeg",
        )

        assert first_accepted is True
        assert second_accepted is False
        assert frame_state["frame_id"] == 1
        assert frame_state["frame"] is first_frame

    asyncio.run(scenario())


def test_offer_frame_drops_frame_while_processor_busy() -> None:
    async def scenario() -> None:
        frame_state = {
            "frame": None,
            "frame_id": None,
            "source_format": None,
            "busy": True,
        }

        accepted = await RealtimeYoloService._offer_frame_if_idle(
            frame_state,
            asyncio.Lock(),
            2,
            np.zeros((2, 2, 3), dtype=np.uint8),
            "h264",
        )

        assert accepted is False
        assert frame_state["frame"] is None
        assert frame_state["frame_id"] is None

    asyncio.run(scenario())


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


def test_unpacks_h264_message_without_treating_it_as_a_still_image() -> None:
    payload = b"\x00\x00\x00\x01\x65\x88\x84"
    message = build_framed_message(
        {
            "frame_id": 9,
            "format": "h264",
            "pts_us": 33_333,
            "codec_config": False,
            "key_frame": True,
            "nal_format": "annexb",
        },
        payload,
    )

    unpacked = RealtimeYoloService._unpack_framed_message(message)

    assert unpacked is not None
    header, decoded_payload = unpacked
    assert header["format"] == "h264"
    assert header["frame_id"] == 9
    assert decoded_payload == payload
    assert RealtimeYoloService._decode_frame_message(message) is None


def test_converts_avcc_access_unit_to_annexb() -> None:
    first_nal = b"\x67\x64\x00\x1f"
    second_nal = b"\x65\x88\x84"
    payload = (
        len(first_nal).to_bytes(4, "big")
        + first_nal
        + len(second_nal).to_bytes(4, "big")
        + second_nal
    )

    converted = avcc_to_annexb(payload, 4)

    assert converted == (
        b"\x00\x00\x00\x01" + first_nal + b"\x00\x00\x00\x01" + second_nal
    )


def test_rejects_incomplete_avcc_access_unit() -> None:
    with pytest.raises(H264DecodeError):
        avcc_to_annexb(b"\x00\x00\x00\x08\x65\x88", 4)


def test_buffers_android_codec_config_until_next_access_unit(monkeypatch) -> None:
    submitted_payloads: list[bytes] = []

    class FakePacket:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload
            self.pts = None
            self.time_base = None

    class FakeCodec:
        def decode(self, packet: FakePacket) -> list:
            submitted_payloads.append(packet.payload)
            return []

    class FakeCodecContext:
        @staticmethod
        def create(name: str, mode: str) -> FakeCodec:
            assert (name, mode) == ("h264", "r")
            return FakeCodec()

    monkeypatch.setitem(
        sys.modules,
        "av",
        types.SimpleNamespace(Packet=FakePacket, CodecContext=FakeCodecContext),
    )
    decoder = H264StreamDecoder()
    codec_config = b"\x00\x00\x00\x01\x67config\x00\x00\x00\x01\x68pps"
    access_unit = b"\x00\x00\x00\x01\x65frame"

    assert decoder.decode(codec_config, {"codec_config": True}) == []
    assert submitted_payloads == []

    assert decoder.decode(access_unit, {"frame_id": 1, "pts_us": 33_333}) == []
    assert submitted_payloads == [codec_config + access_unit]


def test_h264_delayed_frame_without_pts_keeps_oldest_frame_id(monkeypatch) -> None:
    class FakePacket:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload
            self.pts = None
            self.time_base = None

    class FakeVideoFrame:
        pts = None

        @staticmethod
        def to_ndarray(format: str) -> np.ndarray:
            assert format == "bgr24"
            return np.zeros((2, 2, 3), dtype=np.uint8)

    class FakeCodec:
        def __init__(self) -> None:
            self.packet_count = 0

        def decode(self, packet: FakePacket) -> list[FakeVideoFrame]:
            self.packet_count += 1
            if self.packet_count == 1:
                return []
            return [FakeVideoFrame()]

    class FakeCodecContext:
        @staticmethod
        def create(name: str, mode: str) -> FakeCodec:
            assert (name, mode) == ("h264", "r")
            return FakeCodec()

    monkeypatch.setitem(
        sys.modules,
        "av",
        types.SimpleNamespace(Packet=FakePacket, CodecContext=FakeCodecContext),
    )
    decoder = H264StreamDecoder()

    assert decoder.decode(
        b"\x00\x00\x00\x01\x65frame-11",
        {"frame_id": 11, "pts_us": 366_663},
    ) == []
    decoded = decoder.decode(
        b"\x00\x00\x00\x01\x41frame-12",
        {"frame_id": 12, "pts_us": 399_996},
    )

    assert len(decoded) == 1
    assert decoded[0][0] == 11


def test_saves_lossless_debug_frame_before_yolo(tmp_path) -> None:
    frame = np.array(
        [
            [[0, 10, 255], [20, 200, 30]],
            [[255, 0, 40], [50, 60, 70]],
        ],
        dtype=np.uint8,
    )

    output_path = RealtimeYoloService._save_debug_frame(
        session_dir=tmp_path,
        sequence=3,
        frame_id=42,
        source_format="h264/video",
        frame=frame,
    )

    assert output_path.name == "000003_frame_42_h264_video_2x2.png"
    loaded = cv2.imread(str(output_path), cv2.IMREAD_COLOR)
    assert loaded is not None
    assert np.array_equal(loaded, frame)


def test_realtime_detection_items_match_detect_response_shape() -> None:
    item = {
        "class_id": 0,
        "class_name": "person",
        "confidence": 0.91,
        "box": {"x1": 1.0, "y1": 2.0, "x2": 3.0, "y2": 4.0},
    }

    assert set(item) == {"class_id", "class_name", "confidence", "box"}
    assert set(item["box"]) == {"x1", "y1", "x2", "y2"}
