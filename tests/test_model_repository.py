import hashlib
from pathlib import Path

import pytest

from util.model_repository import (
    calculate_md5_prefix,
    get_next_minor_version,
    import_model_to_repository,
    iter_model_file_metadata,
    resolve_model_file,
)


def test_import_model_uses_expected_name_and_next_minor_version(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    source = tmp_path / "source.pt"
    source.write_bytes(b"fake model weights")
    expected_md5 = hashlib.md5(b"fake model weights").hexdigest()[:8]

    first = import_model_to_repository(
        source_pt_path=source,
        model_name="helmet-detect",
        major_version="v1",
        models_dir=models_dir,
    )
    second = import_model_to_repository(
        source_pt_path=source,
        model_name="helmet-detect",
        major_version="v1",
        models_dir=models_dir,
    )

    assert first.filename == f"helmet-detect_v1_0_{expected_md5}.pt"
    assert second.filename == f"helmet-detect_v1_1_{expected_md5}.pt"
    assert Path(first.destination_path).read_bytes() == b"fake model weights"
    assert Path(second.destination_path).read_bytes() == b"fake model weights"


@pytest.mark.parametrize(
    "model_name",
    ["helmet2", "helmet-2-detect", "1helmet", "helmet--detect", "-helmet"],
)
def test_accepts_model_names_with_lowercase_digits_and_hyphens(
    tmp_path: Path,
    model_name: str,
) -> None:
    source = tmp_path / "source.pt"
    source.write_bytes(b"weights")

    imported = import_model_to_repository(
        source_pt_path=source,
        model_name=model_name,
        major_version="v1",
        models_dir=tmp_path / "models",
    )

    assert imported.model_name == model_name
    assert imported.filename.startswith(f"{model_name}_v1_0_")


def test_minor_version_is_independent_for_each_major_version(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "helmet-detect_v1_0_12345678.pt").write_text("v1")
    (models_dir / "helmet-detect_v2_0_12345678.pt").write_text("v2")

    assert get_next_minor_version("helmet-detect", "v1", models_dir) == 1
    assert get_next_minor_version("helmet-detect", "v2", models_dir) == 1
    assert get_next_minor_version("helmet-detect", "v3", models_dir) == 0


def test_resolves_specific_or_latest_model_version(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "hit-yolo26s_v0_0_d6e9d8bf.pt").write_text("v0.0")
    (models_dir / "hit-yolo26s_v0_1_d65c1c54.pt").write_text("v0.1")
    (models_dir / "hit-yolo26s_v0_2_6c057274.pt").write_text("v0.2")
    (models_dir / "hit-yolo26s_v1_0_1d243fa2.pt").write_text("v1.0")

    latest = resolve_model_file("hit-yolo26s", models_dir=models_dir)
    specific = resolve_model_file("hit-yolo26s", "0.2", models_dir)

    assert latest.version == "1.0"
    assert latest.filename_stem == "hit-yolo26s_v1_0_1d243fa2"
    assert specific.version == "0.2"
    assert specific.filename_stem == "hit-yolo26s_v0_2_6c057274"


def test_major_version_can_be_an_integer(tmp_path: Path) -> None:
    source = tmp_path / "source.pt"
    source.write_bytes(b"weights")

    imported = import_model_to_repository(
        source_pt_path=source,
        model_name="smoke-detect",
        major_version=2,
        models_dir=tmp_path / "models",
    )

    assert imported.major_version == "v2"
    assert imported.filename.startswith("smoke-detect_v2_0_")


@pytest.mark.parametrize(
    "model_name",
    ["Helmet", "helmet_detect", "helmet.detect", "helmet detect", ""],
)
def test_rejects_invalid_model_names(tmp_path: Path, model_name: str) -> None:
    source = tmp_path / "source.pt"
    source.write_bytes(b"weights")

    with pytest.raises(ValueError):
        import_model_to_repository(source, model_name, "v1", tmp_path / "models")


@pytest.mark.parametrize("major_version", ["1", "V1", "v01", "v-1", -1])
def test_rejects_invalid_major_versions(tmp_path: Path, major_version: str | int) -> None:
    source = tmp_path / "source.pt"
    source.write_bytes(b"weights")

    with pytest.raises(ValueError):
        import_model_to_repository(source, "helmet-detect", major_version, tmp_path)


def test_ignores_pt_files_that_do_not_match_repository_pattern(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    (models_dir / "random.pt").write_text("random")
    (models_dir / "helmet-detect_v1_3_12345678.pt").write_text("valid")

    metadata = iter_model_file_metadata(models_dir)

    assert len(metadata) == 1
    assert metadata[0]["minor_version"] == 3


def test_calculate_md5_prefix_reads_file_content(tmp_path: Path) -> None:
    source = tmp_path / "source.pt"
    source.write_bytes(b"abc")

    assert calculate_md5_prefix(source) == "90015098"
