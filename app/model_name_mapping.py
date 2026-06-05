from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml


def load_model_name_mapping(mapping_file: str) -> dict[str, str]:
    path = Path(mapping_file)
    if not path.exists():
        return {}

    return _load_model_name_mapping_by_mtime(str(path), path.stat().st_mtime)


@lru_cache
def _load_model_name_mapping_by_mtime(mapping_file: str, mtime: float) -> dict[str, str]:
    path = Path(mapping_file)
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    if not isinstance(data, dict):
        return {}

    mapping = data.get("model_names", data)
    if not isinstance(mapping, dict):
        return {}

    return {
        str(key): str(value)
        for key, value in mapping.items()
        if value is not None
    }


def display_model_name(model_name: str, mapping_file: str | Path) -> str:
    mapping = load_model_name_mapping(str(mapping_file))
    return mapping.get(model_name, model_name)
