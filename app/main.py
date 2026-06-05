from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

from app.config import get_settings
from app.model_name_mapping import display_model_name
from app.model_pool import ModelNotFoundError, YoloModelPool
from app.realtime import RealtimeYoloService, register_realtime_routes
from app.schemas import (
    DetectResponse,
    Detection,
    DetectionBox,
    HealthResponse,
    ModelsResponse,
    ModelStatus,
)

settings = get_settings()

model_pool = YoloModelPool(
    model_dir=settings.model_dir,
    max_standby_models=settings.max_standby_models,
    standby_ttl_seconds=settings.standby_ttl_seconds,
    device=settings.device,
)
realtime_service: RealtimeYoloService | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    cleanup_task = asyncio.create_task(_periodic_cleanup())
    try:
        yield
    finally:
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass
        if realtime_service is not None:
            realtime_service.shutdown()
        model_pool.unload_all()


app = FastAPI(
    title="YOLO General Service",
    description="A generic object detection service for multiple YOLO .pt models.",
    version="0.1.0",
    lifespan=lifespan,
)
realtime_service = register_realtime_routes(app, model_pool, settings)


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok")


@app.get("/models", response_model=ModelsResponse)
def list_models() -> ModelsResponse:
    models = [
        ModelStatus(
            model_file=Path(item.path).name,
            model_name=display_model_name(
                item.model_name,
                settings.model_name_mapping_file,
            ),
            version=item.version,
            loaded=item.loaded,
            last_used_at=item.last_used_at,
            expires_at=item.expires_at,
        )
        for item in model_pool.list_models()
    ]

    return ModelsResponse(
        standby_count=model_pool.cache_size(),
        max_standby=settings.max_standby_models,
        ttl_seconds=settings.standby_ttl_seconds,
        models=models,
    )


@app.post("/detect", response_model=DetectResponse)
async def detect(
    model_name: str = Form(..., description="Business model name, such as hit-yolo26s"),
    version: str | None = Form(None, description="Optional model version, such as 0.0"),
    file: UploadFile = File(...),
) -> DetectResponse:
    try:
        model_handle = model_pool.get_model_handle(model_name, version)
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    image = await _read_image(file)
    predict_kwargs = _build_predict_kwargs()
    try:
        results = model_handle.model.predict(image, **predict_kwargs)
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Model inference failed") from exc

    return DetectResponse(
        model=model_handle.name,
        model_name=model_handle.model_name,
        version=model_handle.version,
        detections=_serialize_detections(results),
    )


@app.delete("/models/{model_name}")
def unload_model(
    model_name: str,
    version: str | None = None,
) -> dict[str, bool | str]:
    try:
        model_info = model_pool.resolve_model_info(model_name, version)
        unloaded = model_pool.unload(model_name, version)
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "model": model_info.name,
        "model_name": model_info.model_name,
        "version": model_info.version,
        "unloaded": unloaded,
    }


async def _read_image(file: UploadFile) -> np.ndarray:
    content = await file.read()
    image_array = np.frombuffer(content, dtype=np.uint8)
    image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)

    if image is None:
        raise HTTPException(status_code=400, detail="Invalid image file")

    return image


def _build_predict_kwargs() -> dict[str, float | int | bool]:
    kwargs: dict[str, float | int | bool] = {"verbose": False}

    if settings.image_size is not None:
        kwargs["imgsz"] = settings.image_size
    if settings.confidence is not None:
        kwargs["conf"] = settings.confidence
    if settings.iou is not None:
        kwargs["iou"] = settings.iou

    return kwargs


def _serialize_detections(results: object) -> list[Detection]:
    detections: list[Detection] = []

    for result in results:
        names = result.names
        boxes = result.boxes
        for box in boxes:
            class_id = int(box.cls[0])
            x1, y1, x2, y2 = [float(value) for value in box.xyxy[0]]
            detections.append(
                Detection(
                    class_id=class_id,
                    class_name=names[class_id],
                    confidence=float(box.conf[0]),
                    box=DetectionBox(x1=x1, y1=y1, x2=x2, y2=y2),
                )
            )

    return detections


async def _periodic_cleanup() -> None:
    interval = min(60, settings.standby_ttl_seconds)
    while True:
        await asyncio.sleep(interval)
        model_pool.remove_expired()
