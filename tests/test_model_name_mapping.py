from pathlib import Path

from app.model_name_mapping import (
    _load_model_name_mapping_by_mtime,
    display_model_name,
    load_model_name_mapping,
)


def test_loads_model_name_mapping_from_yaml(tmp_path: Path) -> None:
    mapping_file = tmp_path / "model_names.yaml"
    mapping_file.write_text(
        "model_names:\n  jcet-ar-yolo26s: 集成电路 AR 检测模型\n",
        encoding="utf-8",
    )

    _load_model_name_mapping_by_mtime.cache_clear()

    assert load_model_name_mapping(str(mapping_file)) == {
        "jcet-ar-yolo26s": "集成电路 AR 检测模型"
    }
    assert display_model_name("jcet-ar-yolo26s", mapping_file) == "集成电路 AR 检测模型"


def test_display_model_name_falls_back_to_raw_name(tmp_path: Path) -> None:
    mapping_file = tmp_path / "model_names.yaml"
    mapping_file.write_text("model_names: {}\n", encoding="utf-8")

    _load_model_name_mapping_by_mtime.cache_clear()

    assert display_model_name("unknown-model", mapping_file) == "unknown-model"
