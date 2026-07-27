from __future__ import annotations

import importlib
import pkgutil

from app.detection_status import models


def load_model_status_modules() -> None:
    prefix = f"{models.__name__}."
    for module_info in pkgutil.iter_modules(models.__path__, prefix):
        module_name = module_info.name.rsplit(".", maxsplit=1)[-1]
        if module_name.startswith("_"):
            continue
        importlib.import_module(module_info.name)
