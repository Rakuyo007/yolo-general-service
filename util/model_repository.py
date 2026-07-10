from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from util.general_utils import get_project_base_directory

MODEL_NAME_PATTERN = re.compile(r"^[a-z0-9-]+$")
MAJOR_VERSION_PATTERN = re.compile(r"^v(?:0|[1-9]\d*)$")
MODEL_VERSION_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)$")
MODEL_FILE_PATTERN = re.compile(
    r"^(?P<model_name>[a-z0-9-]+)_"
    r"(?P<major_version>v(?:0|[1-9]\d*))_"
    r"(?P<minor_version>0|[1-9]\d*)_"
    r"(?P<md5>[0-9a-f]{8})\.pt$"
)


@dataclass(frozen=True)
class ImportedModel:
    source_path: str
    destination_path: str
    filename: str
    model_name: str
    major_version: str
    minor_version: int
    md5_prefix: str


@dataclass(frozen=True)
class RepositoryModel:
    model_name: str
    major_version: int
    minor_version: int
    md5_prefix: str
    path: str

    @property
    def version(self) -> str:
        return f"{self.major_version}.{self.minor_version}"

    @property
    def filename_stem(self) -> str:
        return Path(self.path).stem


def import_model_to_repository(
    source_pt_path: str | Path,
    model_name: str,
    major_version: str | int,
    models_dir: str | Path | None = None,
) -> ImportedModel:
    """Copy an external .pt file into models/ using the repository naming rule."""

    source_path = Path(source_pt_path).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Model file does not exist: {source_pt_path}")
    if source_path.suffix != ".pt":
        raise ValueError("Model file must use the .pt suffix")

    normalized_name = _normalize_model_name(model_name)
    normalized_major = _normalize_major_version(major_version)
    target_dir = _resolve_models_dir(models_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    minor_version = get_next_minor_version(
        model_name=normalized_name,
        major_version=normalized_major,
        models_dir=target_dir,
    )
    md5_prefix = calculate_md5_prefix(source_path)
    filename = (
        f"{normalized_name}_{normalized_major}_{minor_version}_{md5_prefix}.pt"
    )
    destination_path = target_dir / filename

    if destination_path.exists():
        raise FileExistsError(f"Target model already exists: {destination_path}")

    shutil.copy2(source_path, destination_path)

    return ImportedModel(
        source_path=str(source_path),
        destination_path=str(destination_path),
        filename=filename,
        model_name=normalized_name,
        major_version=normalized_major,
        minor_version=minor_version,
        md5_prefix=md5_prefix,
    )


def get_next_minor_version(
    model_name: str,
    major_version: str | int,
    models_dir: str | Path | None = None,
) -> int:
    normalized_name = _normalize_model_name(model_name)
    normalized_major = _normalize_major_version(major_version)
    target_dir = _resolve_models_dir(models_dir)

    existing_minor_versions = [
        metadata["minor_version"]
        for metadata in iter_model_file_metadata(target_dir)
        if metadata["model_name"] == normalized_name
        and metadata["major_version"] == normalized_major
    ]

    if not existing_minor_versions:
        return 0

    return max(existing_minor_versions) + 1


def resolve_model_file(
    model_name: str,
    version: str | None = None,
    models_dir: str | Path | None = None,
) -> RepositoryModel:
    normalized_name = _normalize_model_name(model_name)
    requested_version = _normalize_model_version(version) if version else None

    matched_models = [
        model
        for model in list_repository_models(models_dir)
        if model.model_name == normalized_name
    ]

    if requested_version is not None:
        major_version, minor_version = requested_version
        matched_models = [
            model
            for model in matched_models
            if model.major_version == major_version
            and model.minor_version == minor_version
        ]

    if not matched_models:
        version_text = f" version {version}" if version else ""
        raise FileNotFoundError(f"Model {model_name}{version_text} not found")

    return max(
        matched_models,
        key=lambda model: (model.major_version, model.minor_version),
    )


def list_repository_models(models_dir: str | Path | None = None) -> list[RepositoryModel]:
    return [
        RepositoryModel(
            model_name=metadata["model_name"],
            major_version=int(metadata["major_version"].removeprefix("v")),
            minor_version=metadata["minor_version"],
            md5_prefix=metadata["md5"],
            path=metadata["path"],
        )
        for metadata in iter_model_file_metadata(models_dir)
    ]


def iter_model_file_metadata(models_dir: str | Path | None = None) -> list[dict]:
    target_dir = _resolve_models_dir(models_dir)
    if not target_dir.exists():
        return []

    metadata = []
    for path in sorted(target_dir.glob("*.pt")):
        match = MODEL_FILE_PATTERN.fullmatch(path.name)
        if match is None:
            continue

        item = match.groupdict()
        item["minor_version"] = int(item["minor_version"])
        item["path"] = str(path)
        metadata.append(item)

    return metadata


def calculate_md5_prefix(file_path: str | Path, prefix_length: int = 8) -> str:
    if prefix_length < 1 or prefix_length > 32:
        raise ValueError("prefix_length must be between 1 and 32")

    md5 = hashlib.md5()
    with Path(file_path).open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            md5.update(chunk)

    return md5.hexdigest()[:prefix_length]


def _normalize_model_name(model_name: str) -> str:
    if not MODEL_NAME_PATTERN.fullmatch(model_name):
        raise ValueError(
            "model_name must only contain lowercase letters, digits, and hyphens"
        )
    return model_name


def _normalize_major_version(major_version: str | int) -> str:
    if isinstance(major_version, int):
        if major_version < 0:
            raise ValueError("major_version must be greater than or equal to 0")
        major_version = f"v{major_version}"

    if not MAJOR_VERSION_PATTERN.fullmatch(major_version):
        raise ValueError("major_version must look like v0, v1, v2, ...")

    return major_version


def _normalize_model_version(version: str) -> tuple[int, int]:
    match = MODEL_VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError("version must look like 0.0, 0.1, 1.0, ...")

    return int(match.group(1)), int(match.group(2))


def _resolve_models_dir(models_dir: str | Path | None) -> Path:
    if models_dir is not None:
        return Path(models_dir).expanduser().resolve()

    return Path(get_project_base_directory("models")).resolve()




if __name__ == "__main__":
    import_model_to_repository(source_pt_path="/Users/well/Documents/PyCharmProjects/yolo-model-train/runs/train/SDU_household_circuit_3_yolo26s_v1/weights/best.pt",
                               model_name="sdu-household-circuit-switch-base-yolo26s",
                               major_version=0
                               )

# python scripts/websocket_camera_client.py --model-name jcet-ar-yolo26s --camera 0 --fps 15 --show