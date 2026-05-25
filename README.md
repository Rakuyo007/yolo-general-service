# yolo-general-service

A FastAPI service that supports multiple YOLO `.pt` models for object detection.

## Features

- Discovers all `.pt` files under the configured model directory.
- Imports external `.pt` files into `models/` with a standard repository filename.
- Lazy-loads a model only when it is first requested.
- Keeps loaded models in standby for a configurable TTL, defaulting to 1 hour.
- Refreshes the standby TTL whenever a loaded model is reused.
- Keeps at most 3 models in standby by default.
- Evicts the least recently used standby model when a new model needs to load.

## Project Layout

```text
app/
  config.py       # environment-based settings
  main.py         # FastAPI routes
  model_pool.py   # lazy loading, TTL refresh, LRU eviction
  schemas.py      # response models
models/
  .gitkeep        # put your .pt model files here
tests/
  test_model_pool.py
util/
  general_utils.py
  model_repository.py
```

## Quick Start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Put model files into `models/`, for example:

```text
models/
  hit-yolo26s_v0_0_d6e9d8bf.pt
  hit-yolo26s_v0_1_d65c1c54.pt
  hit-yolo26s_v0_2_6c057274.pt
  hit-yolo26s_v1_0_1d243fa2.pt
```

## Model Repository Naming

Model files in `models/` should use:

```text
model-name_v1_0_md5.pt
```

The filename has four parts:

- `model-name`: any combination of lowercase letters, digits, and hyphens.
- `v1`: major version, written as `v0`, `v1`, `v2`, ...
- `0`: minor version, starting from `0`.
- `md5`: the first 8 characters of the model file MD5.

To import an external `.pt` file:

```python
from util.model_repository import import_model_to_repository

result = import_model_to_repository(
    source_pt_path="/external/path/best.pt",
    model_name="helmet-detect",
    major_version="v1",
)

print(result.destination_path)
```

If `helmet-detect_v1_0_xxxxxxxx.pt` already exists, the next imported `helmet-detect`
model with major version `v1` will automatically become minor version `1`.

Start the service:

```bash
python server.py
```

Open the API docs:

```text
http://localhost:9999/docs
```

## API

### Health Check

```bash
curl http://localhost:9999/health
```

### List Models

```bash
curl http://localhost:9999/models
```

The response includes available model files and whether each model is currently loaded.

### Detect

```bash
curl -X POST http://localhost:9999/detect \
  -F "model_name=hit-yolo26s" \
  -F "file=@/path/to/image.jpg"
```

`model_name` is required. `version` is optional and uses the `major.minor` format.
If `version` is omitted, the service uses the latest model by numeric major and minor version.

```bash
curl -X POST http://localhost:9999/detect \
  -F "model_name=hit-yolo26s" \
  -F "version=0.2" \
  -F "file=@/path/to/image.jpg"
```

Example response:

```json
{
  "model": "hit-yolo26s_v1_0_1d243fa2",
  "model_name": "hit-yolo26s",
  "version": "1.0",
  "detections": [
    {
      "class_id": 0,
      "class_name": "person",
      "confidence": 0.91,
      "box": {
        "x1": 10.2,
        "y1": 15.4,
        "x2": 200.8,
        "y2": 260.1
      }
    }
  ]
}
```

### Unload One Model Manually

```bash
curl -X DELETE "http://localhost:9999/models/hit-yolo26s?version=1.0"
```

## Configuration

Environment variables use the `YOLO_SERVICE_` prefix.

| Variable | Default | Description |
| --- | --- | --- |
| `YOLO_SERVICE_MODEL_DIR` | `models` | Directory containing `.pt` files. |
| `YOLO_SERVICE_MAX_STANDBY_MODELS` | `3` | Maximum number of loaded standby models. |
| `YOLO_SERVICE_STANDBY_TTL_SECONDS` | `3600` | Standby TTL after each use. |
| `YOLO_SERVICE_DEVICE` | `auto` | Use Ultralytics default device selection. Set `cuda`, `cpu`, or `mps` if needed. |
| `YOLO_SERVICE_IMAGE_SIZE` | unset | Optional YOLO `imgsz`. |
| `YOLO_SERVICE_CONFIDENCE` | unset | Optional YOLO confidence threshold. |
| `YOLO_SERVICE_IOU` | unset | Optional YOLO IoU threshold. |

## Development

```bash
pip install -r requirements-dev.txt
pytest
```
