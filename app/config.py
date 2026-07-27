from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="YOLO_SERVICE_")

    model_dir: Path = Field(default=Path("models"))
    model_name_mapping_file: Path = Field(default=Path("config/model_names.yaml"))
    max_standby_models: int = Field(default=3, ge=1)
    standby_ttl_seconds: int = Field(default=3600, ge=1)
    device: str = "auto"
    image_size: int | None = Field(default=None, ge=1)
    confidence: float | None = Field(default=None, ge=0, le=1)
    iou: float | None = Field(default=None, ge=0, le=1)
    realtime_confidence: float = Field(default=0.7, ge=0, le=1)
    realtime_iou: float = Field(default=0.7, ge=0, le=1)
    realtime_image_size: int = Field(default=640, ge=1)
    realtime_max_det: int = Field(default=50, ge=1)
    realtime_yolo_workers: int = Field(default=1, ge=1)
    debug: bool = False
    debug_image_dir: Path = Field(default=Path("debug_images"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
