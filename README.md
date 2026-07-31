# yolo-general-service

基于 FastAPI 的 YOLO 通用目标检测服务，支持多个 YOLO `.pt` 模型的统一管理、按需加载、HTTP 图片检测，以及 WebSocket 实时视频帧检测。

## 功能特性

- 自动发现模型目录下符合规范的 `.pt` 模型文件。
- 支持将外部 `.pt` 模型按统一命名规则入库到 `models/`。
- 模型懒加载：只有首次被请求时才加载。
- 模型待机缓存：默认使用后保留 1 小时。
- 重复调用同一模型会刷新待机时间。
- 默认最多允许 3 个模型同时处于待机状态。
- 超过待机上限时，自动淘汰最久未使用的模型。
- 支持 HTTP 图片检测。
- 支持 WebSocket 实时 YOLO 检测。
- WebSocket 支持 JPEG、NV21、CameraX `ImageProxy` / `YUV_420_888` 原始帧和安卓 `MediaCodec` H.264 连续码流。

## 项目结构

```text
app/
  config.py       # 环境变量配置
  main.py         # FastAPI 路由
  model_pool.py   # 模型懒加载、TTL 刷新、LRU 淘汰
  realtime.py     # WebSocket 实时识别
  schemas.py      # 响应模型
models/
  .gitkeep        # 模型文件放在这里
config/
  model_names.yaml # 模型名称中文映射表
tests/
  test_model_pool.py
util/
  general_utils.py
  model_repository.py
```

## 快速开始

纯 CPU x86 服务器的 APT/pip 依赖以及 H264 本地测试步骤见
[H264_SETUP_AND_TEST.md](H264_SETUP_AND_TEST.md)。

Android `MediaCodec` H264 客户端接入见
[ANDROID_H264_CLIENT_README.md](ANDROID_H264_CLIENT_README.md)。

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

将模型文件放入 `models/`，例如：

```text
models/
  hit-yolo26s_v0_0_d6e9d8bf.pt
  hit-yolo26s_v0_1_d65c1c54.pt
  hit-yolo26s_v0_2_6c057274.pt
  hit-yolo26s_v1_0_1d243fa2.pt
```

启动服务：

```bash
python server.py
```

打开 Swagger 文档：

```text
http://localhost:9999/docs
```

## 模型命名规范

`models/` 下的模型文件应使用如下格式：

```text
model-name_v1_0_md5.pt
```

文件名由四部分组成：

- `model-name`：模型名称，支持小写字母、数字和短横线 `-` 的任意组合。
- `v1`：主版本号，格式为 `v0`、`v1`、`v2` 等。
- `0`：子版本号，从 `0` 开始递增。
- `md5`：模型文件 MD5 值的前 8 位。

外部模型入库示例：

```python
from util.model_repository import import_model_to_repository

result = import_model_to_repository(
    source_pt_path="/external/path/best.pt",
    model_name="helmet-detect",
    major_version="v1",
)

print(result.destination_path)
```

如果 `helmet-detect_v1_0_xxxxxxxx.pt` 已存在，那么下一次入库同一 `model_name` 和主版本 `v1` 时，会自动生成子版本 `1`。

## API

### 健康检查

```bash
curl http://localhost:9999/health
```

### 查看模型列表

```bash
curl http://localhost:9999/models
```

响应中会包含可用模型文件，以及每个模型当前是否已加载。

`model_name` 会优先读取 `config/model_names.yaml` 中配置的中文映射；如果没有配置映射，则返回原始模型名称。

映射表示例：

```yaml
model_names:
  jcet-ar-yolo26s: 集成电路 AR 检测模型
```

响应示例：

```json
{
  "standby_count": 0,
  "max_standby": 3,
  "ttl_seconds": 3600,
  "models": [
    {
      "model_file": "jcet-ar-yolo26s_v0_0_6ad9d9f5.pt",
      "model_name": "集成电路 AR 检测模型",
      "version": "0.0",
      "loaded": false,
      "last_used_at": null,
      "expires_at": null
    }
  ]
}
```

### 图片检测

不指定版本时，默认使用该模型名称下的最新版本：

```bash
curl -X POST http://localhost:9999/detect \
  -F "model_name=hit-yolo26s" \
  -F "file=@/path/to/image.jpg"
```

指定版本：

```bash
curl -X POST http://localhost:9999/detect \
  -F "model_name=hit-yolo26s" \
  -F "version=0.2" \
  -F "file=@/path/to/image.jpg"
```

参数说明：

- `model_name`：必填，业务模型名称，例如 `hit-yolo26s`。
- `version`：选填，格式为 `主版本.子版本`，例如 `0.2`。
- `file`：必填，待检测图片文件。

如果不传 `version`，服务会按数值版本选择最新模型。例如 `v1_0` 会比 `v0_2` 更新。

响应示例：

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

### 手动卸载模型

```bash
curl -X DELETE "http://localhost:9999/models/hit-yolo26s?version=1.0"
```

## WebSocket 实时检测

客户端详细接入说明见 [WEBSOCKET_CLIENT_README.md](/Users/well/Documents/PyCharmProjects/yolo-general-service/WEBSOCKET_CLIENT_README.md)。

连接地址需要带上必填的 `model_name` 查询参数，`version` 可选。

```text
ws://localhost:9999/ws/webcam?model_name=hit-yolo26s
ws://localhost:9999/ws/webcam?model_name=hit-yolo26s&version=0.2
```

模型选择策略与 `/detect` 一致：

- `model_name` 必填。
- `version` 可选。
- 不传 `version` 时，连接建立时选择当前最新版本。
- 同一条 WebSocket 连接建立后，使用的模型版本会固定，不会因为模型库新增版本而中途切换。

### 旧版 JPEG 二进制协议

兼容旧版 JPEG 帧格式：

```text
8-byte unsigned big-endian frame_id + JPEG bytes
```

### 新版 framed 二进制协议

WebSocket 同时支持 framed 协议，用于传输 JPEG、NV21、CameraX `ImageProxy` / `YUV_420_888` 数据。

```text
"YGS1" magic bytes
4-byte unsigned big-endian JSON header length
UTF-8 JSON header
binary payload
```

framed JPEG header 示例：

```json
{
  "frame_id": 1,
  "format": "jpeg",
  "width": 1280,
  "height": 720,
  "rotation": 0
}
```

NV21 header 示例：

```json
{
  "frame_id": 1,
  "format": "nv21",
  "width": 1280,
  "height": 720,
  "rotation": 90
}
```

NV21 payload 应为标准连续内存布局：

```text
Y + interleaved VU
```

数据长度为：

```text
width * height * 3 / 2
```

CameraX `ImageProxy` / `YUV_420_888` header 示例：

```json
{
  "frame_id": 1,
  "format": "yuv420",
  "width": 1280,
  "height": 720,
  "rotation": 90,
  "planes": [
    {"offset": 0, "size": 921600, "row_stride": 1280, "pixel_stride": 1},
    {"offset": 921600, "size": 230400, "row_stride": 640, "pixel_stride": 1},
    {"offset": 1152000, "size": 230400, "row_stride": 640, "pixel_stride": 1}
  ]
}
```

对于 `YUV_420_888`，payload 按如下顺序拼接：

```text
Y plane bytes + U plane bytes + V plane bytes
```

如果 CameraX 的 plane 使用了 `pixelStride=2` 或存在 `rowStride` padding，请保留原始 plane buffer，并在 header 中正确提供每个 plane 的：

- `row_stride`
- `pixel_stride`
- `offset`
- `size`

### WebSocket 返回格式

每帧返回结构在 HTTP `/detect` 的 `DetectResponse` 基础上增加 `frame_id`：

```json
{
  "frame_id": 1,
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

服务端会使用 `loguru` 输出每帧 WebSocket 识别结果日志。日志包含：

- `frame_id`
- `model`
- `model_name`
- `version`
- 检测目标数量
- YOLO 推理耗时
- 完整的 `DetectResponse` payload

## 配置项

环境变量统一使用 `YOLO_SERVICE_` 前缀。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `YOLO_SERVICE_MODEL_DIR` | `models` | 模型文件目录。 |
| `YOLO_SERVICE_MODEL_NAME_MAPPING_FILE` | `config/model_names.yaml` | 模型名称中文映射 YAML 文件。 |
| `YOLO_SERVICE_MAX_STANDBY_MODELS` | `3` | 最多保留多少个待机模型。 |
| `YOLO_SERVICE_STANDBY_TTL_SECONDS` | `3600` | 模型每次使用后的待机时间，单位秒。 |
| `YOLO_SERVICE_DEVICE` | `auto` | 推理设备。可设置为 `auto`、`cuda`、`cpu`、`mps`。 |
| `YOLO_SERVICE_IMAGE_SIZE` | 未设置 | HTTP 检测使用的 YOLO `imgsz`。 |
| `YOLO_SERVICE_CONFIDENCE` | 未设置 | HTTP 检测置信度阈值。 |
| `YOLO_SERVICE_IOU` | 未设置 | HTTP 检测 IoU 阈值。 |
| `YOLO_SERVICE_REALTIME_CONFIDENCE` | `0.7` | WebSocket 实时检测置信度阈值。 |
| `YOLO_SERVICE_REALTIME_IOU` | `0.7` | WebSocket 实时检测 IoU 阈值。 |
| `YOLO_SERVICE_REALTIME_IMAGE_SIZE` | `640` | WebSocket 实时检测 YOLO `imgsz`。 |
| `YOLO_SERVICE_REALTIME_MAX_DET` | `50` | WebSocket 每帧最大检测目标数。 |
| `YOLO_SERVICE_REALTIME_YOLO_WORKERS` | `1` | WebSocket 推理线程数。 |
| `YOLO_SERVICE_DEBUG` | `false` | 是否保存实际送入 YOLO 前的 WebSocket 解码帧。 |
| `YOLO_SERVICE_DEBUG_IMAGE_DIR` | `debug_images` | Debug 帧保存根目录，相对路径基于项目启动目录。 |

## Debug 模式：保存 YOLO 输入帧

Debug 模式会把 WebSocket 收到的数据完成 JPEG/NV21/YUV420/H264 解码和
`rotation` 旋转后、调用 `model.predict()` 之前的 BGR 图像保存为无损 PNG。

也就是说，保存的是 YOLO API 实际收到的原始图像，可用于检查：

- H264/YUV 解码是否正确。
- BGR/RGB 色彩是否异常。
- 图像是否偏色、花屏或通道交换。
- `rotation` 方向是否正确。
- 图像宽高和客户端预期是否一致。

注意：Ultralytics 在 `model.predict()` 内部还会执行 resize、letterbox、归一化等预处理；
Debug PNG 保存的是进入 Ultralytics 之前的图像，不是模型内部最终 tensor。

使用 `start.sh` 启用：

```bash
cd /root/yolo-general-service

YOLO_SERVICE_DEBUG=true \
YOLO_SERVICE_DEBUG_IMAGE_DIR=/root/yolo-general-service/debug_images \
bash start.sh
```

也可以写入 `.env`：

```env
YOLO_SERVICE_DEBUG=true
YOLO_SERVICE_DEBUG_IMAGE_DIR=/root/yolo-general-service/debug_images
```

默认关闭 Debug：

```bash
YOLO_SERVICE_DEBUG=false bash start.sh
```

保存目录按 WebSocket 连接隔离：

```text
debug_images/
└── realtime/
    └── 20260725_103000_123456_<model>_<client>_<session>/
        ├── 000001_frame_1_h264_1280x720.png
        ├── 000002_frame_2_h264_1280x720.png
        └── 000003_frame_5_h264_1280x720.png
```

序号或 `frame_id` 不连续是正常现象：YOLO 忙碌或已有一帧等待处理时，新解码出的图像会
直接丢弃；只有处理器空闲时到达的第一帧会送入 YOLO 并保存。

日志示例：

```text
Realtime debug image saving enabled | directory=...
Realtime debug frame saved | frame_id=1 format=h264 size=1280x720 path=...
Realtime detect response | ... debug_save_ms=12.34 yolo_ms=67.89 ...
```

PNG 写盘会增加磁盘占用和处理延迟，且当前不会自动清理旧图片。Debug 模式只建议短时间
核查使用；验证完成后应关闭并按需删除目录：

```bash
YOLO_SERVICE_DEBUG=false bash stop.sh
YOLO_SERVICE_DEBUG=false bash start.sh

du -sh /root/yolo-general-service/debug_images
```

## GPU 使用

如果希望明确使用 CUDA GPU 推理，在 `.env` 中设置：

```env
YOLO_SERVICE_DEVICE=cuda
```

如果希望明确使用 CPU：

```env
YOLO_SERVICE_DEVICE=cpu
```

`auto` 模式下，项目不会主动指定 GPU 或 CPU，而是交给 Ultralytics / PyTorch 自行选择。生产环境建议显式设置 `cuda` 或 `cpu`。

## 开发与测试

安装开发依赖：

```bash
pip install -r requirements-dev.txt
```

运行测试：

```bash
pytest
```

只测试 WebSocket 帧解码：

```bash
pytest -q tests/test_realtime_decoding.py
```

测试 H264 编码及 WebSocket 连续码流：

```bash
python -m venv .venv-h264-client
source .venv-h264-client/bin/activate
pip install -r requirements-h264-client.txt

python scripts/websocket_h264_client.py \
  --model-name sdu-household-circuit-switch-base-yolo26s \
  --source synthetic \
  --frames 30 \
  --fps 10
```

完整安装和排查说明见 [H264_SETUP_AND_TEST.md](H264_SETUP_AND_TEST.md)。

## 实时摄像头测试客户端

启动服务后，可以使用本机摄像头向 WebSocket 发送测试帧：

```bash
python scripts/websocket_camera_client.py \
  --model-name hit-yolo26s \
  --version 0.2 \
  --camera 0 \
  --fps 12 \
  --show
```

不传 `--version` 时，使用最新模型版本。

使用 framed JPEG 协议测试：

```bash
python scripts/websocket_camera_client.py \
  --model-name hit-yolo26s \
  --wire-format framed-jpeg
```
