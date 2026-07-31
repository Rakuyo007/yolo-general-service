# WebSocket 实时目标检测客户端接入说明

本文档面向客户端开发者，说明如何通过 WebSocket 接入实时目标检测服务，包括连接方式、请求体二进制格式，以及服务端实时返回的数据结构。

## 连接地址

```text
ws://<host>:9999/ws/webcam?model_name=<model_name>
ws://<host>:9999/ws/webcam?model_name=<model_name>&version=<version>
```

示例：

```text
ws://localhost:9999/ws/webcam?model_name=hit-yolo26s
ws://localhost:9999/ws/webcam?model_name=hit-yolo26s&version=0.2
```

查询参数：

| 参数 | 是否必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `model_name` | 是 | `hit-yolo26s` | 业务模型名称。 |
| `version` | 否 | `0.2` | 模型版本，格式为 `主版本.子版本`。 |
| `conf` | 否 | `0.5` | 本连接置信度阈值，范围 `0~1`。不传则用服务端默认（`0.7`）。 |
| `iou` | 否 | `0.6` | 本连接 NMS IoU 阈值，范围 `0~1`。不传则用服务端默认（`0.7`）。 |
| `imgsz` | 否 | `960` | 本连接推理图像尺寸，正整数。不传则用服务端默认（`640`）。 |
| `max_det` | 否 | `100` | 本连接单帧最大检测框数，正整数。不传则用服务端默认（`50`）。 |

带推理参数的连接示例：

```text
ws://localhost:9999/ws/webcam?model_name=hit-yolo26s&conf=0.5
ws://localhost:9999/ws/webcam?model_name=hit-yolo26s&version=0.2&conf=0.4&iou=0.6&imgsz=960&max_det=100
```

推理参数说明：

- `conf`、`iou`、`imgsz`、`max_det` 均为**连接级可选覆盖**，只对当前 WebSocket 连接生效，不影响其他连接和全局配置。
- 任一参数不传时，回退到服务端全局默认（对应 `.env` 的 `YOLO_SERVICE_REALTIME_*` 或 `config.py` 默认值）。
- 取值超出范围（如 `conf` 不在 `0~1`、`imgsz` 小于 `1`）时，连接会在握手阶段被拒绝。
- 同一条连接建立后推理参数固定，中途不会变化；需要调整请重新建立连接。

模型选择规则：

- 如果指定 `version`，服务端使用指定版本模型。
- 如果不指定 `version`，服务端在连接建立时选择当前最新版本模型。
- 同一条 WebSocket 连接建立后，使用的模型版本固定，不会中途自动切换。

## 发送数据总览

客户端通过 WebSocket 发送 **binary message**，每条消息代表一帧图像。

服务端支持两类请求体：

- 旧版 JPEG 请求体：`8 字节 frame_id + JPEG bytes`
- framed 请求体：支持 JPEG、NV21、CameraX `ImageProxy` / `YUV_420_888`

推荐移动端使用 framed 请求体，尤其是 Android CameraX 直接传 NV21 或 YUV 原始数据时。

## 请求体 1：旧版 JPEG 二进制格式

字节布局：

```text
+----------------------+------------------+
| 8-byte frame_id      | JPEG bytes       |
+----------------------+------------------+
```

字段说明：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `frame_id` | unsigned big-endian uint64 | 客户端生成的帧 ID。 |
| `JPEG bytes` | bytes | JPEG 编码后的图像数据。 |

Python 构造示例：

```python
message = frame_id.to_bytes(8, byteorder="big", signed=False) + jpeg_bytes
await websocket.send(message)
```

## 请求体 2：framed 二进制格式

framed 格式用于传输带元信息的帧数据。

字节布局：

```text
+--------------+-----------------------------+-------------------+----------------+
| Magic: YGS1  | 4-byte JSON header length   | JSON header bytes | binary payload |
+--------------+-----------------------------+-------------------+----------------+
```

字段说明：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `Magic` | bytes | 固定为 ASCII 字符串 `YGS1`。 |
| `JSON header length` | unsigned big-endian uint32 | JSON header 的字节长度。 |
| `JSON header bytes` | UTF-8 JSON | 描述帧格式、宽高、旋转角度、plane 元信息等。 |
| `binary payload` | bytes | 图像数据。 |

Python 构造示例：

```python
import json

header = {
    "frame_id": 1,
    "format": "jpeg",
    "width": 1280,
    "height": 720,
    "rotation": 0,
}
header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")

message = (
    b"YGS1"
    + len(header_bytes).to_bytes(4, byteorder="big", signed=False)
    + header_bytes
    + payload
)
await websocket.send(message)
```

## framed JPEG

header：

```json
{
  "frame_id": 1,
  "format": "jpeg",
  "width": 1280,
  "height": 720,
  "rotation": 0
}
```

payload：

```text
JPEG bytes
```

说明：

- `format` 可填 `jpeg` 或 `jpg`。
- `rotation` 可选，支持 `0`、`90`、`180`、`270`。

## framed NV21

header：

```json
{
  "frame_id": 1,
  "format": "nv21",
  "width": 1280,
  "height": 720,
  "rotation": 90
}
```

payload：

```text
Y plane + interleaved VU plane
```

数据长度：

```text
width * height * 3 / 2
```

说明：

- 这是 Android 常见的 NV21 连续内存布局。
- 服务端会使用 OpenCV 将 NV21 转为 BGR 后推理。
- 如果图像来自竖屏设备，通常需要传 `rotation: 90` 或 `rotation: 270`。

## framed CameraX ImageProxy / YUV_420_888

header：

```json
{
  "frame_id": 1,
  "format": "yuv420",
  "width": 1280,
  "height": 720,
  "rotation": 90,
  "planes": [
    {
      "offset": 0,
      "size": 921600,
      "row_stride": 1280,
      "pixel_stride": 1
    },
    {
      "offset": 921600,
      "size": 230400,
      "row_stride": 640,
      "pixel_stride": 1
    },
    {
      "offset": 1152000,
      "size": 230400,
      "row_stride": 640,
      "pixel_stride": 1
    }
  ]
}
```

payload：

```text
Y plane bytes + U plane bytes + V plane bytes
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `format` | 可填 `yuv420`、`yuv_420_888` 或 `imageproxy`。 |
| `width` | 原始图像宽度。 |
| `height` | 原始图像高度。 |
| `rotation` | 图像旋转角度，支持 `0`、`90`、`180`、`270`。 |
| `planes` | 三个 plane 的元信息，顺序必须是 Y、U、V。 |
| `offset` | 当前 plane 在 payload 中的起始位置。 |
| `size` | 当前 plane 在 payload 中的字节长度。 |
| `row_stride` | CameraX plane 的 `rowStride`。 |
| `pixel_stride` | CameraX plane 的 `pixelStride`。 |

注意事项：

- 不要自行去掉 CameraX plane 中的 padding，除非你也同步修改 `row_stride` 和 `size`。
- 如果 `pixelStride=2`，仍然可以直接传原始 plane buffer，服务端会按 `pixel_stride` 抽取有效像素。
- payload 必须按 `Y + U + V` 顺序拼接。

## H.264 连续码流协议（Android MediaCodec）

H.264 使用与 framed JPEG/YUV 相同的 `YGS1` 外层封装，但解码器是按 WebSocket
连接维护的有状态解码器。SPS/PPS 配置和后续访问单元必须通过同一条连接按顺序发送，
断线重连后必须重新发送 codec config，并等待关键帧。

header 示例：

```json
{
  "format": "h264",
  "mime": "video/avc",
  "frame_id": 12,
  "pts_us": 399996,
  "rotation": 90,
  "key_frame": false,
  "codec_config": false,
  "nal_format": "annexb"
}
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `format` | `h264`、`avc` 或 `video/avc`。 |
| `frame_id` | 客户端帧编号；服务端使用 PTS 将解码输出映射回该编号。 |
| `pts_us` | `MediaCodec.BufferInfo.presentationTimeUs`。 |
| `rotation` | 顺时针旋转角度：`0/90/180/270`。 |
| `codec_config` | `BUFFER_FLAG_CODEC_CONFIG` 时为 `true`；该消息通常只包含 SPS/PPS，不产生检测结果。 |
| `key_frame` | `BUFFER_FLAG_KEY_FRAME` 时为 `true`，用于日志和客户端状态管理。 |
| `nal_format` | 推荐 `annexb`；也支持 `avcc` / `length_prefixed`。 |
| `nal_length_size` | AVCC NAL 长度字段字节数，默认 `4`，可选 `1/2/4`。 |

外层二进制消息仍为：

```text
"YGS1" + 4-byte big-endian header length + JSON header + H.264 payload
```

服务端使用 PyAV/FFmpeg 软件解码。在纯 CPU x86 服务器上，建议安卓编码器关闭 B 帧、
关键帧间隔设为 1~2 秒，并采用“收到一个检测结果后再发送下一帧”或客户端只保留最新帧，
以免 YOLO 推理速度低于摄像头帧率时产生无意义的网络和解码负载。

## 服务端实时返回数据

服务端每处理一帧，会返回一个 JSON 文本消息。

返回结构在 HTTP `/detect` 的 `DetectResponse` 基础上增加 `frame_id`：

```json
{
  "frame_id": 12,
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

字段说明：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `frame_id` | int | 当前检测结果对应的客户端帧编号。 |
| `model` | string | 实际使用的模型文件名，不含 `.pt`。 |
| `model_name` | string | 业务模型名称。 |
| `version` | string | 实际使用的模型版本。 |
| `detections` | array | 检测结果列表。 |
| `detections[].class_id` | int | 类别 ID。 |
| `detections[].class_name` | string | 类别名称。 |
| `detections[].confidence` | float | 置信度。 |
| `detections[].box` | object | 检测框，格式为 `xyxy`。 |
| `box.x1` | float | 左上角 X 坐标。 |
| `box.y1` | float | 左上角 Y 坐标。 |
| `box.x2` | float | 右下角 X 坐标。 |
| `box.y2` | float | 右下角 Y 坐标。 |

如果当前模型注册了状态规则，并且本帧检测结果命中其中一条规则，响应还会追加可选的
`status` 字段：

```json
{
  "status": {
    "status_id": "ready",
    "status_name": "准备完成",
    "status_description": "目标组合满足准备条件"
  }
}
```

未注册状态规则或没有规则命中时，不返回 `status`，响应结构与原来完全相同。状态规则按模型
分别放在 `app/detection_status/models/` 下，具体注册方式见 `app/detection_status/README.md`。

坐标说明：

- 坐标基于服务端解码并旋转后的图像。
- 检测框格式为 `xyxy`，不是 `xywh`。

## 错误消息

如果模型不存在、版本格式错误、推理失败等，服务端可能返回错误消息：

```json
{
  "type": "error",
  "frame_id": 12,
  "message": "Realtime inference failed"
}
```

模型不存在或版本不存在时，服务端会在连接建立后返回错误并关闭连接：

```json
{
  "type": "error",
  "message": "Model hit-yolo26s version 9.9 not found"
}
```

## 客户端处理建议

- 客户端可以持续发送帧，但 YOLO 忙碌或已有一帧被接受时，后续到达的图像会直接丢弃，
  不会进入等待队列。
- 建议根据网络和设备性能控制帧率，例如 8 到 15 FPS。
- 移动端如果已经能高效拿到 NV21，优先传 NV21，避免额外 JPEG 编码开销。
- 如果使用 CameraX `ImageProxy` 原始三平面数据，请务必传正确的 `row_stride` 和 `pixel_stride`。
- 客户端收到返回后，可以直接按 `DetectResponse` 结构解析，与 HTTP `/detect` 复用同一套数据模型。
- 如果漏检偏多或误检偏多，可在连接 URL 上用 `conf` 调整置信度阈值，无需改动服务端全局配置。

## Python 测试客户端

H264/Android MediaCodec 协议测试：

```bash
pip install -r requirements-h264-client.txt

python scripts/websocket_h264_client.py \
  --host 127.0.0.1 \
  --model-name hit-yolo26s \
  --source synthetic \
  --frames 30 \
  --fps 10
```

测试脚本会调用系统 FFmpeg/libx264，先发送 SPS/PPS codec-config，再逐帧发送 H264
Access Unit，并等待相同 `frame_id` 的服务端结果。完整依赖说明见
[H264_SETUP_AND_TEST.md](H264_SETUP_AND_TEST.md)。

项目内置了一个本机摄像头测试客户端：

```bash
python scripts/websocket_camera_client.py \
  --model-name hit-yolo26s \
  --version 0.2 \
  --camera 0 \
  --fps 12 \
  --show
```

使用 framed JPEG 协议：

```bash
python scripts/websocket_camera_client.py \
  --model-name hit-yolo26s \
  --wire-format framed-jpeg
```

指定连接级推理参数（置信度、IoU、尺寸、最大检测框数）：

```bash
python scripts/websocket_camera_client.py \
  --model-name hit-yolo26s \
  --conf 0.4 \
  --iou 0.6 \
  --imgsz 960 \
  --max-det 100 \
  --show
```
