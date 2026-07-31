from __future__ import annotations

from fractions import Fraction
from typing import Any

import cv2
import numpy as np

H264_FORMATS = {"h264", "avc", "video/avc"}


class H264DecodeError(Exception):
    """Raised when an H.264 access unit cannot be decoded."""


class H264DependencyError(H264DecodeError):
    """Raised when the optional H.264 runtime dependency is unavailable."""


class H264StreamDecoder:
    """Stateful H.264 decoder for one WebSocket connection."""

    def __init__(self) -> None:
        try:
            import av
        except ImportError as exc:
            raise H264DependencyError(
                "H.264 input requires PyAV; install service dependencies with "
                "`pip install -r requirements.txt`"
            ) from exc

        self._av = av
        self._codec = av.CodecContext.create("h264", "r")
        self._metadata_by_pts: dict[int, tuple[int, int]] = {}
        self._codec_config = b""

    def decode(
        self, payload: bytes, header: dict[str, Any]
    ) -> list[tuple[int, np.ndarray]]:
        if not payload:
            return []

        encoded = prepare_h264_payload(payload, header)
        frame_id = int(header.get("frame_id", 0))
        rotation = int(header.get("rotation", header.get("rotation_degrees", 0)))
        pts_us = int(header.get("pts_us", header.get("presentation_time_us", frame_id)))
        codec_config = bool(header.get("codec_config", False))

        # Android MediaCodec commonly emits SPS/PPS in a standalone
        # BUFFER_FLAG_CODEC_CONFIG output buffer. FFmpeg's H.264 decoder may
        # reject such a packet when it contains no slice, so retain it and
        # prepend it to the next access unit instead.
        if codec_config:
            self._codec_config = encoded
            return []

        packet_payload = self._codec_config + encoded if self._codec_config else encoded

        packet = self._av.Packet(packet_payload)
        packet.pts = pts_us
        packet.time_base = Fraction(1, 1_000_000)

        self._metadata_by_pts[pts_us] = (frame_id, rotation)
        if len(self._metadata_by_pts) > 256:
            del self._metadata_by_pts[next(iter(self._metadata_by_pts))]

        try:
            decoded_frames = self._codec.decode(packet)
        except Exception as exc:
            raise H264DecodeError(f"H.264 decode failed: {exc}") from exc
        else:
            self._codec_config = b""

        results: list[tuple[int, np.ndarray]] = []
        for video_frame in decoded_frames:
            output_frame_id, output_rotation = self._resolve_frame_metadata(
                video_frame.pts,
                fallback=(frame_id, rotation),
            )
            frame = video_frame.to_ndarray(format="bgr24")
            results.append((output_frame_id, rotate_frame(frame, output_rotation)))

        return results

    def _resolve_frame_metadata(
        self,
        output_pts: int | None,
        *,
        fallback: tuple[int, int],
    ) -> tuple[int, int]:
        if output_pts is not None:
            matched = self._metadata_by_pts.pop(int(output_pts), None)
            if matched is not None:
                return matched

        if self._metadata_by_pts:
            oldest_pts = next(iter(self._metadata_by_pts))
            return self._metadata_by_pts.pop(oldest_pts)
        return fallback

    def close(self) -> None:
        self._metadata_by_pts.clear()
        self._codec_config = b""


def prepare_h264_payload(payload: bytes, header: dict[str, Any]) -> bytes:
    nal_format = str(header.get("nal_format", "annexb")).lower()
    if nal_format in {"annexb", "byte_stream", "byte-stream"}:
        return payload
    if nal_format in {"avcc", "length_prefixed", "length-prefixed"}:
        return avcc_to_annexb(payload, int(header.get("nal_length_size", 4)))
    raise H264DecodeError(f"Unsupported H.264 NAL format: {nal_format}")


def avcc_to_annexb(payload: bytes, nal_length_size: int) -> bytes:
    if nal_length_size not in {1, 2, 4}:
        raise H264DecodeError(
            f"Unsupported AVCC NAL length field size: {nal_length_size}"
        )

    output = bytearray()
    offset = 0
    while offset < len(payload):
        length_end = offset + nal_length_size
        if length_end > len(payload):
            raise H264DecodeError("Incomplete AVCC NAL length field")

        nal_size = int.from_bytes(payload[offset:length_end], "big", signed=False)
        offset = length_end
        nal_end = offset + nal_size
        if nal_size <= 0 or nal_end > len(payload):
            raise H264DecodeError("Incomplete AVCC NAL payload")

        output.extend(b"\x00\x00\x00\x01")
        output.extend(payload[offset:nal_end])
        offset = nal_end

    return bytes(output)


def rotate_frame(frame: np.ndarray, rotation: int) -> np.ndarray:
    normalized = rotation % 360
    if normalized == 90:
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    if normalized == 180:
        return cv2.rotate(frame, cv2.ROTATE_180)
    if normalized == 270:
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return frame
