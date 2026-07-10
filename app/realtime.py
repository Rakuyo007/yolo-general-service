from __future__ import annotations

import asyncio
import contextlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cv2
import numpy as np
from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from loguru import logger

from app.config import Settings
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
        }
        frame_lock = asyncio.Lock()
        send_lock = asyncio.Lock()
        processor_task = asyncio.create_task(
            self._process_latest_frame(
                websocket=websocket,
                frame_state=frame_state,
                frame_lock=frame_lock,
                send_lock=send_lock,
                model_name=model_name,
                version=model_info.version,
                predict_overrides=predict_overrides,
            )
        )

        try:
            while True:
                data = await websocket.receive_bytes()
                decoded = self._decode_frame_message(data)
                if decoded is None:
                    continue

                frame_id, frame = decoded
                async with frame_lock:
                    frame_state["frame"] = frame
                    frame_state["frame_id"] = frame_id

        except WebSocketDisconnect:
            logger.info("Realtime client disconnected | client={}", client_label)
        except Exception:
            logger.exception("Realtime websocket error | client={}", client_label)
        finally:
            processor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await processor_task
            logger.info("Realtime websocket session ended | client={}", client_label)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)

    async def _process_latest_frame(
        self,
        websocket: WebSocket,
        frame_state: dict[str, Any],
        frame_lock: asyncio.Lock,
        send_lock: asyncio.Lock,
        model_name: str,
        version: str | None,
        predict_overrides: dict[str, Any] | None = None,
    ) -> None:
        loop = asyncio.get_running_loop()

        while True:
            await asyncio.sleep(0.01)

            async with frame_lock:
                if frame_state["frame"] is None:
                    continue

                frame = frame_state["frame"]
                frame_id = frame_state["frame_id"]
                frame_state["frame"] = None
                frame_state["frame_id"] = None

            try:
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

                response_payload = {
                    "model": model_handle.name,
                    "model_name": model_handle.model_name,
                    "version": model_handle.version,
                    "detections": detections,
                }
                logger.info(
                    "Realtime detect response | frame_id={} model={} model_name={} version={} detections={} yolo_ms={} payload={}",
                    frame_id,
                    model_handle.name,
                    model_handle.model_name,
                    model_handle.version,
                    len(detections),
                    yolo_ms,
                    json.dumps(response_payload, ensure_ascii=False),
                )
                await self._send_json(
                    websocket,
                    send_lock,
                    response_payload,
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
                )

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
        if len(data) < FRAME_HEADER_PREFIX_SIZE:
            return None

        header_size = int.from_bytes(data[4:8], byteorder="big", signed=False)
        header_start = FRAME_HEADER_PREFIX_SIZE
        header_end = header_start + header_size
        if header_size <= 0 or len(data) < header_end:
            return None

        try:
            header = json.loads(data[header_start:header_end].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

        payload = data[header_end:]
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
    ) -> None:
        text = json.dumps(payload, ensure_ascii=False)
        async with send_lock:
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
