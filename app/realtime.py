from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import cv2
import numpy as np
from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from loguru import logger

from app.config import Settings
from app.detection_status import (
    create_detection_status_evaluator,
    resolve_detection_status,
)
from app.detection_status.types import DetectionStatusEvaluator
from app.h264_decoder import (
    H264DecodeError,
    H264DependencyError,
    H264StreamDecoder,
    H264_FORMATS,
)
from app.model_pool import ModelHandle, ModelNotFoundError, YoloModelPool

FRAME_MESSAGE_MAGIC = b"YGS1"
FRAME_HEADER_PREFIX_SIZE = 8


class RealtimeYoloService:
    def __init__(
        self,
        model_pool: YoloModelPool,
        settings: Settings,
    ) -> None:
        self.model_pool = model_pool
        self.settings = settings
        self.executor = ThreadPoolExecutor(
            max_workers=settings.realtime_yolo_workers,
            thread_name_prefix="realtime-yolo",
        )

    async def websocket_endpoint(
        self,
        websocket: WebSocket,
        model_name: str,
        version: str | None = None,
        predict_overrides: dict[str, Any] | None = None,
    ) -> None:
        await websocket.accept()

        predict_overrides = predict_overrides or {}

        try:
            model_info = self.model_pool.resolve_model_info(model_name, version)
        except ModelNotFoundError as exc:
            await websocket.send_json({"type": "error", "message": str(exc)})
            await websocket.close(code=1008)
            return

        client = websocket.client
        client_label = (
            f"{client.host}:{client.port}" if client is not None else "unknown"
        )
        logger.info(
            "Realtime client connected | client={} model_name={} version={} resolved_model={} predict_overrides={}",
            client_label,
            model_name,
            model_info.version,
            model_info.name,
            predict_overrides,
        )

        frame_state: dict[str, Any] = {
            "frame": None,
            "frame_id": None,
            "source_format": None,
            "busy": False,
        }
        frame_lock = asyncio.Lock()
        send_lock = asyncio.Lock()
        session_closed = asyncio.Event()
        h264_decoder: H264StreamDecoder | None = None
        debug_session_dir = self._create_debug_session_dir(
            model_name=model_name,
            client_label=client_label,
        )
        processor_task = asyncio.create_task(
            self._process_accepted_frame(
                websocket=websocket,
                frame_state=frame_state,
                frame_lock=frame_lock,
                send_lock=send_lock,
                session_closed=session_closed,
                model_name=model_name,
                version=model_info.version,
                predict_overrides=predict_overrides,
                debug_session_dir=debug_session_dir,
            )
        )

        try:
            while True:
                data = await websocket.receive_bytes()
                framed = self._unpack_framed_message(data)
                source_format = "legacy_jpeg"
                if framed:
                    source_format = str(framed[0].get("format", "framed")).lower()
                is_h264 = bool(
                    framed
                    and str(framed[0].get("format", "")).lower() in H264_FORMATS
                )

                if is_h264:
                    if h264_decoder is None:
                        h264_decoder = H264StreamDecoder()
                        logger.info(
                            "Realtime H.264 decoder initialized | client={} backend=pyav",
                            client_label,
                        )
                    header, payload = framed
                    decode_start = time.perf_counter()
                    try:
                        decoded_frames = await asyncio.to_thread(
                            h264_decoder.decode, payload, header
                        )
                    except H264DecodeError as exc:
                        logger.warning(
                            "Realtime H.264 packet dropped | client={} frame_id={} error={}",
                            client_label,
                            header.get("frame_id", 0),
                            exc,
                        )
                        await self._send_json(
                            websocket,
                            send_lock,
                            {
                                "type": "error",
                                "frame_id": int(header.get("frame_id", 0)),
                                "message": str(exc),
                            },
                            session_closed,
                        )
                        continue
                    decode_ms = (time.perf_counter() - decode_start) * 1000
                    if decoded_frames:
                        logger.debug(
                            "Realtime H.264 decoded | client={} input_frame_id={} output_frames={} decode_ms={:.2f}",
                            client_label,
                            header.get("frame_id", 0),
                            len(decoded_frames),
                            decode_ms,
                        )
                else:
                    decoded = self._decode_frame_message(data)
                    decoded_frames = [decoded] if decoded is not None else []

                for frame_id, frame in decoded_frames:
                    accepted = await self._offer_frame_if_idle(
                        frame_state=frame_state,
                        frame_lock=frame_lock,
                        frame_id=frame_id,
                        frame=frame,
                        source_format=source_format,
                    )
                    if not accepted:
                        logger.debug(
                            "Realtime decoded frame dropped while processor busy | client={} frame_id={} format={}",
                            client_label,
                            frame_id,
                            source_format,
                        )

        except WebSocketDisconnect:
            logger.info("Realtime client disconnected | client={}", client_label)
        except H264DependencyError as exc:
            logger.error("Realtime H.264 dependency error | client={} error={}", client_label, exc)
            await self._send_json(
                websocket,
                send_lock,
                {"type": "error", "message": str(exc)},
                session_closed,
            )
        except Exception:
            logger.exception("Realtime websocket error | client={}", client_label)
        finally:
            session_closed.set()
            processor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await processor_task
            async with frame_lock:
                frame_state["frame"] = None
                frame_state["frame_id"] = None
                frame_state["source_format"] = None
                frame_state["busy"] = False
            if h264_decoder is not None:
                h264_decoder.close()
            logger.info("Realtime websocket session ended | client={}", client_label)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)

    async def _process_accepted_frame(
        self,
        websocket: WebSocket,
        frame_state: dict[str, Any],
        frame_lock: asyncio.Lock,
        send_lock: asyncio.Lock,
        session_closed: asyncio.Event,
        model_name: str,
        version: str | None,
        predict_overrides: dict[str, Any] | None = None,
        debug_session_dir: Path | None = None,
    ) -> None:
        loop = asyncio.get_running_loop()
        processed_frame_index = 0
        status_evaluator = create_detection_status_evaluator(model_name)

        while True:
            await asyncio.sleep(0.01)

            async with frame_lock:
                if frame_state["frame"] is None or frame_state["busy"]:
                    continue

                frame = frame_state["frame"]
                frame_id = frame_state["frame_id"]
                source_format = frame_state["source_format"] or "unknown"
                frame_state["frame"] = None
                frame_state["frame_id"] = None
                frame_state["source_format"] = None
                frame_state["busy"] = True

            try:
                processed_frame_index += 1
                debug_save_ms = 0.0
                if debug_session_dir is not None:
                    debug_save_start = time.perf_counter()
                    try:
                        saved_path = await asyncio.to_thread(
                            self._save_debug_frame,
                            debug_session_dir,
                            processed_frame_index,
                            int(frame_id),
                            source_format,
                            frame,
                        )
                        logger.info(
                            "Realtime debug frame saved | frame_id={} format={} size={}x{} path={}",
                            frame_id,
                            source_format,
                            frame.shape[1],
                            frame.shape[0],
                            saved_path,
                        )
                    except Exception as exc:
                        logger.exception(
                            "Realtime debug frame save failed | frame_id={} error={}",
                            frame_id,
                            exc,
                        )
                    debug_save_ms = round(
                        (time.perf_counter() - debug_save_start) * 1000,
                        2,
                    )

                yolo_start = time.perf_counter()
                model_handle = self.model_pool.get_model_handle(model_name, version)
                detections = await loop.run_in_executor(
                    self.executor,
                    self._detect_objects_realtime,
                    model_handle,
                    frame,
                    predict_overrides,
                )
                yolo_ms = round((time.perf_counter() - yolo_start) * 1000, 2)

                response_payload = self._build_response_payload(
                    frame_id=frame_id,
                    model_handle=model_handle,
                    detections=detections,
                    status_evaluator=status_evaluator,
                )
                logger.info(
                    "Realtime detect response | frame_id={} model={} model_name={} version={} detections={} debug_save_ms={} yolo_ms={} payload={}",
                    frame_id,
                    model_handle.name,
                    model_handle.model_name,
                    model_handle.version,
                    len(detections),
                    debug_save_ms,
                    yolo_ms,
                    json.dumps(response_payload, ensure_ascii=False),
                )
                await self._send_json(
                    websocket,
                    send_lock,
                    response_payload,
                    session_closed,
                )

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "Realtime frame processing failed | frame_id={} error={}",
                    frame_id,
                    exc,
                )
                await self._send_json(
                    websocket,
                    send_lock,
                    {
                        "type": "error",
                        "frame_id": frame_id,
                        "message": "Realtime inference failed",
                    },
                    session_closed,
                )
            finally:
                async with frame_lock:
                    frame_state["busy"] = False

    @staticmethod
    async def _offer_frame_if_idle(
        frame_state: dict[str, Any],
        frame_lock: asyncio.Lock,
        frame_id: int,
        frame: np.ndarray,
        source_format: str,
    ) -> bool:
        async with frame_lock:
            if frame_state["busy"] or frame_state["frame"] is not None:
                return False
            frame_state["frame"] = frame
            frame_state["frame_id"] = frame_id
            frame_state["source_format"] = source_format
            return True

    def _create_debug_session_dir(
        self,
        model_name: str,
        client_label: str,
    ) -> Path | None:
        if not self.settings.debug:
            return None

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        session_name = "_".join(
            (
                timestamp,
                self._safe_filename_part(model_name),
                self._safe_filename_part(client_label),
                uuid4().hex[:8],
            )
        )
        session_dir = self.settings.debug_image_dir / "realtime" / session_name
        session_dir.mkdir(parents=True, exist_ok=False)
        logger.info("Realtime debug image saving enabled | directory={}", session_dir)
        return session_dir

    @staticmethod
    def _save_debug_frame(
        session_dir: Path,
        sequence: int,
        frame_id: int,
        source_format: str,
        frame: np.ndarray,
    ) -> Path:
        height, width = frame.shape[:2]
        safe_format = RealtimeYoloService._safe_filename_part(source_format)
        filename = (
            f"{sequence:06d}_frame_{frame_id}_{safe_format}_{width}x{height}.png"
        )
        output_path = session_dir / filename
        saved = cv2.imwrite(
            str(output_path),
            frame,
            [int(cv2.IMWRITE_PNG_COMPRESSION), 1],
        )
        if not saved:
            raise RuntimeError(f"OpenCV failed to write debug frame: {output_path}")
        return output_path

    @staticmethod
    def _safe_filename_part(value: str) -> str:
        sanitized = re.sub(r"[^0-9A-Za-z._-]+", "_", value).strip("._")
        return sanitized or "unknown"

    def _detect_objects_realtime(
        self,
        model_handle: ModelHandle,
        frame: np.ndarray,
        predict_overrides: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        detections: list[dict[str, Any]] = []
        results = model_handle.model.predict(
            frame, **self._predict_kwargs(predict_overrides)
        )

        for result in results:
            names = result.names
            boxes = result.boxes
            if boxes is None:
                continue

            cls_ids = boxes.cls.cpu().numpy()
            xyxy = boxes.xyxy.cpu().numpy()
            confidences = boxes.conf.cpu().numpy()
            for idx in range(len(cls_ids)):
                class_id = int(cls_ids[idx])
                x1, y1, x2, y2 = [float(value) for value in xyxy[idx]]
                detections.append(
                    {
                        "class_id": class_id,
                        "class_name": names[class_id],
                        "confidence": float(confidences[idx]),
                        "box": {
                            "x1": x1,
                            "y1": y1,
                            "x2": x2,
                            "y2": y2,
                        },
                    }
                )

        return detections

    @staticmethod
    def _build_response_payload(
        frame_id: int,
        model_handle: ModelHandle,
        detections: list[dict[str, Any]],
        status_evaluator: DetectionStatusEvaluator | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "frame_id": frame_id,
            "model": model_handle.name,
            "model_name": model_handle.model_name,
            "version": model_handle.version,
            "detections": detections,
        }
        if status_evaluator is None:
            status = resolve_detection_status(model_handle.model_name, detections)
        else:
            status = status_evaluator.resolve(detections)
        if status is not None:
            payload["status"] = status
        return payload

    def _predict_kwargs(
        self, overrides: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "conf": self.settings.realtime_confidence,
            "iou": self.settings.realtime_iou,
            "imgsz": self.settings.realtime_image_size,
            "max_det": self.settings.realtime_max_det,
            "save": False,
            "verbose": False,
        }

        if overrides:
            for key in ("conf", "iou", "imgsz", "max_det"):
                value = overrides.get(key)
                if value is not None:
                    kwargs[key] = value

        if self.settings.device == "cuda":
            kwargs["device"] = 0
            kwargs["half"] = True

        return kwargs

    @staticmethod
    def _decode_frame_message(data: bytes) -> tuple[int, np.ndarray] | None:
        if data.startswith(FRAME_MESSAGE_MAGIC):
            return RealtimeYoloService._decode_framed_message(data)

        if len(data) < 8:
            return None

        frame_id = int.from_bytes(data[:8], byteorder="big", signed=False)
        jpeg_bytes = data[8:]
        image_array = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        frame = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
        if frame is None:
            return None

        return frame_id, frame

    @staticmethod
    def _decode_framed_message(data: bytes) -> tuple[int, np.ndarray] | None:
        unpacked = RealtimeYoloService._unpack_framed_message(data)
        if unpacked is None:
            return None
        header, payload = unpacked
        frame_id = int(header.get("frame_id", 0))
        frame_format = str(header.get("format", "")).lower()

        try:
            if frame_format in {"jpeg", "jpg"}:
                frame = RealtimeYoloService._decode_jpeg_payload(payload)
            elif frame_format == "nv21":
                frame = RealtimeYoloService._decode_nv21_payload(payload, header)
            elif frame_format in {"yuv420", "yuv_420_888", "imageproxy"}:
                frame = RealtimeYoloService._decode_yuv420_payload(payload, header)
            else:
                return None
        except (KeyError, TypeError, ValueError):
            return None

        if frame is None:
            return None

        rotation = int(header.get("rotation", header.get("rotation_degrees", 0)))
        frame = RealtimeYoloService._rotate_frame(frame, rotation)
        return frame_id, frame

    @staticmethod
    def _unpack_framed_message(
        data: bytes,
    ) -> tuple[dict[str, Any], bytes] | None:
        if len(data) < FRAME_HEADER_PREFIX_SIZE or not data.startswith(
            FRAME_MESSAGE_MAGIC
        ):
            return None

        header_size = int.from_bytes(data[4:8], byteorder="big", signed=False)
        header_end = FRAME_HEADER_PREFIX_SIZE + header_size
        if header_size <= 0 or len(data) < header_end:
            return None

        try:
            header = json.loads(
                data[FRAME_HEADER_PREFIX_SIZE:header_end].decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(header, dict):
            return None
        return header, data[header_end:]

    @staticmethod
    def _decode_jpeg_payload(payload: bytes) -> np.ndarray | None:
        image_array = np.frombuffer(payload, dtype=np.uint8)
        return cv2.imdecode(image_array, cv2.IMREAD_COLOR)

    @staticmethod
    def _decode_nv21_payload(payload: bytes, header: dict[str, Any]) -> np.ndarray:
        width = int(header["width"])
        height = int(header["height"])
        expected_size = width * height * 3 // 2
        if len(payload) < expected_size:
            raise ValueError("NV21 payload is smaller than expected")

        yuv = np.frombuffer(payload[:expected_size], dtype=np.uint8)
        yuv = yuv.reshape((height * 3 // 2, width))
        return cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_NV21)

    @staticmethod
    def _decode_yuv420_payload(payload: bytes, header: dict[str, Any]) -> np.ndarray:
        width = int(header["width"])
        height = int(header["height"])
        planes = header.get("planes")
        if not isinstance(planes, list) or len(planes) != 3:
            raise ValueError("YUV420 payload requires three plane metadata entries")

        chroma_width = (width + 1) // 2
        chroma_height = (height + 1) // 2
        offsets = RealtimeYoloService._resolve_plane_offsets(payload, planes)
        y = RealtimeYoloService._extract_plane(
            payload=payload,
            offset=offsets[0],
            row_stride=int(planes[0]["row_stride"]),
            pixel_stride=int(planes[0].get("pixel_stride", 1)),
            width=width,
            height=height,
        )
        u = RealtimeYoloService._extract_plane(
            payload=payload,
            offset=offsets[1],
            row_stride=int(planes[1]["row_stride"]),
            pixel_stride=int(planes[1].get("pixel_stride", 1)),
            width=chroma_width,
            height=chroma_height,
        )
        v = RealtimeYoloService._extract_plane(
            payload=payload,
            offset=offsets[2],
            row_stride=int(planes[2]["row_stride"]),
            pixel_stride=int(planes[2].get("pixel_stride", 1)),
            width=chroma_width,
            height=chroma_height,
        )

        i420 = np.concatenate([y.reshape(-1), u.reshape(-1), v.reshape(-1)])
        i420 = i420.reshape((height * 3 // 2, width))
        return cv2.cvtColor(i420, cv2.COLOR_YUV2BGR_I420)

    @staticmethod
    def _resolve_plane_offsets(payload: bytes, planes: list[dict[str, Any]]) -> list[int]:
        offsets: list[int] = []
        current_offset = 0
        for plane in planes:
            if "offset" in plane:
                offset = int(plane["offset"])
            else:
                offset = current_offset

            size = int(plane.get("size", 0))
            if size <= 0:
                size = len(payload) - offset

            if offset < 0 or offset + size > len(payload):
                raise ValueError("YUV plane offset/size is outside payload")

            offsets.append(offset)
            current_offset = offset + size

        return offsets

    @staticmethod
    def _extract_plane(
        payload: bytes,
        offset: int,
        row_stride: int,
        pixel_stride: int,
        width: int,
        height: int,
    ) -> np.ndarray:
        if width <= 0 or height <= 0 or row_stride <= 0 or pixel_stride <= 0:
            raise ValueError("Invalid YUV plane shape or stride")

        plane = np.empty((height, width), dtype=np.uint8)
        buffer = np.frombuffer(payload, dtype=np.uint8)

        for row in range(height):
            row_start = offset + row * row_stride
            row_end = row_start + (width - 1) * pixel_stride + 1
            if row_start < 0 or row_end > len(buffer):
                raise ValueError("YUV plane row is outside payload")
            plane[row, :] = buffer[row_start:row_end:pixel_stride][:width]

        return plane

    @staticmethod
    def _rotate_frame(frame: np.ndarray, rotation: int) -> np.ndarray:
        normalized = rotation % 360
        if normalized == 0:
            return frame
        if normalized == 90:
            return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
        if normalized == 180:
            return cv2.rotate(frame, cv2.ROTATE_180)
        if normalized == 270:
            return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
        return frame

    @staticmethod
    async def _send_json(
        websocket: WebSocket,
        send_lock: asyncio.Lock,
        payload: dict[str, Any],
        session_closed: asyncio.Event | None = None,
    ) -> None:
        if session_closed is not None and session_closed.is_set():
            return
        text = json.dumps(payload, ensure_ascii=False)
        async with send_lock:
            if session_closed is not None and session_closed.is_set():
                return
            await websocket.send_text(text)


def register_realtime_routes(
    app: FastAPI,
    model_pool: YoloModelPool,
    settings: Settings,
) -> RealtimeYoloService:
    realtime_service = RealtimeYoloService(model_pool=model_pool, settings=settings)

    @app.websocket("/ws/webcam")
    async def ws_webcam_endpoint(
        websocket: WebSocket,
        model_name: str = Query(..., description="Business model name, such as hit-yolo26s"),
        version: str | None = Query(None, description="Optional model version, such as 0.2"),
        conf: float | None = Query(
            None, ge=0, le=1, description="Optional per-connection confidence threshold, 0-1"
        ),
        iou: float | None = Query(
            None, ge=0, le=1, description="Optional per-connection IoU threshold, 0-1"
        ),
        imgsz: int | None = Query(
            None, ge=1, description="Optional per-connection inference image size"
        ),
        max_det: int | None = Query(
            None, ge=1, description="Optional per-connection max detections"
        ),
    ) -> None:
        predict_overrides = {
            key: value
            for key, value in (
                ("conf", conf),
                ("iou", iou),
                ("imgsz", imgsz),
                ("max_det", max_det),
            )
            if value is not None
        }
        await realtime_service.websocket_endpoint(
            websocket, model_name, version, predict_overrides
        )

    return realtime_service
