from pydantic import BaseModel


class DetectionBox(BaseModel):
    x1: float
    y1: float
    x2: float
    y2: float


class Detection(BaseModel):
    class_id: int
    class_name: str
    confidence: float
    box: DetectionBox


class DetectResponse(BaseModel):
    model: str
    model_name: str
    version: str
    detections: list[Detection]


class ModelStatus(BaseModel):
    name: str
    model_name: str
    version: str
    loaded: bool
    path: str
    last_used_at: float | None = None
    expires_at: float | None = None


class ModelsResponse(BaseModel):
    standby_count: int
    max_standby: int
    ttl_seconds: int
    models: list[ModelStatus]


class HealthResponse(BaseModel):
    status: str
