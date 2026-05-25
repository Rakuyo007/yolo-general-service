from pathlib import Path

import pytest

from app.model_pool import ModelNotFoundError, YoloModelPool


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeModel:
    def __init__(self, path: str) -> None:
        self.path = path
        self.device = None

    def to(self, device: str) -> "FakeModel":
        self.device = device
        return self


@pytest.fixture
def model_dir(tmp_path: Path) -> Path:
    for name in ("helmet", "fire", "smoke", "vehicle"):
        (tmp_path / f"{name}-detect_v1_0_12345678.pt").write_text("fake")
    return tmp_path


def test_loads_model_only_when_requested(model_dir: Path) -> None:
    loaded_paths: list[str] = []

    def factory(path: str) -> FakeModel:
        loaded_paths.append(path)
        return FakeModel(path)

    pool = YoloModelPool(model_dir, model_factory=factory)

    assert loaded_paths == []
    model = pool.get_model("helmet-detect")

    assert isinstance(model, FakeModel)
    assert loaded_paths == [str(model_dir / "helmet-detect_v1_0_12345678.pt")]


def test_reuses_loaded_model_and_refreshes_ttl(model_dir: Path) -> None:
    clock = FakeClock()
    pool = YoloModelPool(
        model_dir,
        standby_ttl_seconds=3600,
        model_factory=FakeModel,
        clock=clock,
    )

    first = pool.get_model("helmet-detect")
    clock.advance(3500)
    second = pool.get_model("helmet-detect")
    clock.advance(3500)

    assert second is first
    assert pool.cache_size() == 1


def test_unloads_model_after_ttl(model_dir: Path) -> None:
    clock = FakeClock()
    pool = YoloModelPool(
        model_dir,
        standby_ttl_seconds=3600,
        model_factory=FakeModel,
        clock=clock,
    )

    pool.get_model("helmet-detect")
    clock.advance(3600)

    assert pool.cache_size() == 0


def test_evicts_least_recently_used_when_cache_is_full(model_dir: Path) -> None:
    pool = YoloModelPool(
        model_dir,
        max_standby_models=3,
        model_factory=FakeModel,
    )

    pool.get_model("helmet-detect")
    pool.get_model("fire-detect")
    pool.get_model("smoke-detect")
    pool.get_model("helmet-detect")
    pool.get_model("vehicle-detect")

    loaded = {item.name for item in pool.list_models() if item.loaded}
    assert loaded == {
        "helmet-detect_v1_0_12345678",
        "smoke-detect_v1_0_12345678",
        "vehicle-detect_v1_0_12345678",
    }


def test_gets_specific_model_version(tmp_path: Path) -> None:
    (tmp_path / "hit-yolo26s_v0_0_d6e9d8bf.pt").write_text("v0.0")
    (tmp_path / "hit-yolo26s_v0_1_d65c1c54.pt").write_text("v0.1")
    (tmp_path / "hit-yolo26s_v0_2_6c057274.pt").write_text("v0.2")
    (tmp_path / "hit-yolo26s_v1_0_1d243fa2.pt").write_text("v1.0")
    pool = YoloModelPool(tmp_path, model_factory=FakeModel)

    model = pool.get_model("hit-yolo26s", version="0.2")

    assert isinstance(model, FakeModel)
    assert model.path == str(tmp_path / "hit-yolo26s_v0_2_6c057274.pt")


def test_gets_latest_model_version_when_version_is_omitted(tmp_path: Path) -> None:
    (tmp_path / "hit-yolo26s_v0_0_d6e9d8bf.pt").write_text("v0.0")
    (tmp_path / "hit-yolo26s_v0_1_d65c1c54.pt").write_text("v0.1")
    (tmp_path / "hit-yolo26s_v0_2_6c057274.pt").write_text("v0.2")
    (tmp_path / "hit-yolo26s_v1_0_1d243fa2.pt").write_text("v1.0")
    pool = YoloModelPool(tmp_path, model_factory=FakeModel)

    handle = pool.get_model_handle("hit-yolo26s")

    assert isinstance(handle.model, FakeModel)
    assert handle.name == "hit-yolo26s_v1_0_1d243fa2"
    assert handle.version == "1.0"
    assert handle.model.path == str(tmp_path / "hit-yolo26s_v1_0_1d243fa2.pt")


def test_ignores_files_that_do_not_match_repository_pattern(tmp_path: Path) -> None:
    (tmp_path / "helmet.pt").write_text("fake")
    (tmp_path / "helmet-detect_v1_0_12345678.pt").write_text("fake")
    pool = YoloModelPool(tmp_path, model_factory=FakeModel)

    model = pool.get_model("helmet-detect")

    assert isinstance(model, FakeModel)
    assert [item.name for item in pool.list_models()] == [
        "helmet-detect_v1_0_12345678"
    ]


def test_rejects_unknown_or_path_like_model_names(model_dir: Path) -> None:
    pool = YoloModelPool(model_dir, model_factory=FakeModel)

    with pytest.raises(ModelNotFoundError):
        pool.get_model("../helmet-detect")

    with pytest.raises(ModelNotFoundError):
        pool.get_model("missing")

    with pytest.raises(ModelNotFoundError):
        pool.get_model("helmet-detect", version="1")
