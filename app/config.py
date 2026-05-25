from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="YOLO_SERVICE_")

    model_dir: Path = Field(default=Path("models"))
    max_standby_models: int = Field(default=3, ge=1)
    standby_ttl_seconds: int = Field(default=3600, ge=1)
    device: str = "auto"
    image_size: int | None = Field(default=None, ge=1)
    confidence: float | None = Field(default=None, ge=0, le=1)
    iou: float | None = Field(default=None, ge=0, le=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
