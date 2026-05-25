from __future__ import annotations

import gc
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from util.model_repository import list_repository_models, resolve_model_file

logger = logging.getLogger(__name__)


class ModelLike(Protocol):
    def to(self, device: str) -> ModelLike:
        ...


ModelFactory = Callable[[str], ModelLike]
Clock = Callable[[], float]


@dataclass(frozen=True)
class ModelInfo:
    name: str
    model_name: str
    version: str
    path: str
    loaded: bool
    last_used_at: float | None = None
    expires_at: float | None = None


@dataclass(frozen=True)
class ModelHandle:
    model: ModelLike
    name: str
    model_name: str
    version: str
    path: str


@dataclass
class _CacheEntry:
    model: ModelLike
    path: Path
    last_used_at: float


class ModelNotFoundError(ValueError):
    pass


class YoloModelPool:
    """Lazy-loading model pool with TTL refresh and LRU eviction."""

    def __init__(
        self,
        model_dir: str | Path,
        max_standby_models: int = 3,
        standby_ttl_seconds: int = 3600,
        device: str = "auto",
        model_factory: ModelFactory | None = None,
        clock: Clock = time.time,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.max_standby_models = max_standby_models
        self.standby_ttl_seconds = standby_ttl_seconds
        self.device = device
        self._model_factory = model_factory or self._default_model_factory
        self._clock = clock
        self._lock = threading.RLock()
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()

        if self.max_standby_models < 1:
            raise ValueError("max_standby_models must be greater than 0")
        if self.standby_ttl_seconds < 1:
            raise ValueError("standby_ttl_seconds must be greater than 0")

    def get_model(self, model_name: str, version: str | None = None) -> ModelLike:
        return self.get_model_handle(model_name, version).model

    def get_model_handle(
        self,
        model_name: str,
        version: str | None = None,
    ) -> ModelHandle:
        with self._lock:
            self._remove_expired_locked()
            try:
                repository_model = resolve_model_file(
                    model_name=model_name,
                    version=version,
                    models_dir=self.model_dir,
                )
            except (FileNotFoundError, ValueError) as exc:
                raise ModelNotFoundError(str(exc)) from exc

            cache_key = repository_model.filename_stem
            now = self._clock()
            if cache_key in self._cache:
                entry = self._cache.pop(cache_key)
                entry.last_used_at = now
                self._cache[cache_key] = entry
                return ModelHandle(
                    model=entry.model,
                    name=cache_key,
                    model_name=repository_model.model_name,
                    version=repository_model.version,
                    path=repository_model.path,
                )

            while len(self._cache) >= self.max_standby_models:
                evicted_name, evicted_entry = self._cache.popitem(last=False)
                self._release_model(evicted_name, evicted_entry.model)

            model_path = Path(repository_model.path)
            model = self._model_factory(str(model_path))
            if self.device != "auto":
                model = model.to(self.device)

            self._cache[cache_key] = _CacheEntry(
                model=model,
                path=model_path,
                last_used_at=now,
            )
            logger.info("Loaded model %s from %s", cache_key, model_path)
            return ModelHandle(
                model=model,
                name=cache_key,
                model_name=repository_model.model_name,
                version=repository_model.version,
                path=repository_model.path,
            )

    def discover_models(self) -> dict[str, Path]:
        return {
            model.filename_stem: Path(model.path)
            for model in list_repository_models(self.model_dir)
        }

    def list_models(self) -> list[ModelInfo]:
        with self._lock:
            self._remove_expired_locked()
            repository_models = list_repository_models(self.model_dir)

            infos: list[ModelInfo] = []
            for model in repository_models:
                cache_key = model.filename_stem
                entry = self._cache.get(cache_key)
                infos.append(
                    ModelInfo(
                        name=cache_key,
                        model_name=model.model_name,
                        version=model.version,
                        path=model.path,
                        loaded=entry is not None,
                        last_used_at=entry.last_used_at if entry else None,
                        expires_at=(
                            entry.last_used_at + self.standby_ttl_seconds
                            if entry
                            else None
                        ),
                    )
                )

            return sorted(infos, key=lambda item: (not item.loaded, item.name))

    def unload(self, model_name: str, version: str | None = None) -> bool:
        with self._lock:
            repository_model = self.resolve_model_info(model_name, version)
            cache_key = repository_model.name
            entry = self._cache.pop(cache_key, None)
            if entry is None:
                return False
            self._release_model(cache_key, entry.model)
            return True

    def resolve_model_info(
        self,
        model_name: str,
        version: str | None = None,
    ) -> ModelInfo:
        try:
            repository_model = resolve_model_file(
                model_name=model_name,
                version=version,
                models_dir=self.model_dir,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise ModelNotFoundError(str(exc)) from exc

        cache_key = repository_model.filename_stem
        with self._lock:
            entry = self._cache.get(cache_key)
            return ModelInfo(
                name=cache_key,
                model_name=repository_model.model_name,
                version=repository_model.version,
                path=repository_model.path,
                loaded=entry is not None,
                last_used_at=entry.last_used_at if entry else None,
                expires_at=(
                    entry.last_used_at + self.standby_ttl_seconds
                    if entry
                    else None
                ),
            )

    def unload_all(self) -> None:
        with self._lock:
            entries = list(self._cache.items())
            self._cache.clear()

        for name, entry in entries:
            self._release_model(name, entry.model)

    def cache_size(self) -> int:
        with self._lock:
            self._remove_expired_locked()
            return len(self._cache)

    def remove_expired(self) -> int:
        with self._lock:
            before = len(self._cache)
            self._remove_expired_locked()
            return before - len(self._cache)

    def _remove_expired_locked(self) -> None:
        now = self._clock()
        expired_names = [
            name
            for name, entry in self._cache.items()
            if now - entry.last_used_at >= self.standby_ttl_seconds
        ]

        for name in expired_names:
            entry = self._cache.pop(name)
            self._release_model(name, entry.model)

    @staticmethod
    def _default_model_factory(model_path: str) -> ModelLike:
        from ultralytics import YOLO

        return YOLO(model_path)

    @staticmethod
    def _release_model(model_name: str, model: ModelLike) -> None:
        logger.info("Unloading model %s", model_name)
        del model
        gc.collect()

        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass
