# H264 服务端部署与本地测试

本文档分为两个相互独立的环境：

- **服务端环境**：运行 FastAPI、PyAV H264 解码和 YOLO CPU 推理。
- **本地测试客户端环境**：使用 FFmpeg 编码 H264，通过 WebSocket 模拟 Android `MediaCodec` 发送数据。

建议分别创建虚拟环境。服务端使用 `opencv-python-headless`，测试客户端为了摄像头和
`--show` 预览使用 `opencv-python`，不要把两者安装到同一个 Python 环境。

## 一、服务端：Ubuntu / Debian x86 CPU

### 1. 必需的 APT 包

```bash
sudo apt update
sudo apt install -y \
  python3 \
  python3-venv \
  python3-pip \
  libgomp1
```

用途：

| APT 包 | 用途 |
| --- | --- |
| `python3` | 运行服务。推荐 Python 3.10 或 3.11。 |
| `python3-venv` | 创建隔离虚拟环境。 |
| `python3-pip` | 安装 Python 依赖。 |
| `libgomp1` | PyTorch/Ultralytics CPU 并行计算所需的 OpenMP 运行库。 |

服务端使用 pip 安装的 PyAV wheel 解码 H264，一般不要求系统安装 FFmpeg 命令。
但强烈建议安装 FFmpeg 和 curl，便于排查码流与健康检查：

```bash
sudo apt install -y ffmpeg curl
```

### 2. 服务端 pip 依赖

在项目目录执行：

```bash
cd /path/to/yolo-general-service
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel
python -m pip install -r requirements.txt
```

`requirements.txt` 已包含：

| pip 包 | 用途 |
| --- | --- |
| `fastapi`、`uvicorn[standard]` | HTTP/WebSocket 服务。 |
| `ultralytics` | YOLO 模型加载和推理；会安装 PyTorch 等依赖。 |
| `opencv-python-headless` | JPEG/YUV/BGR 图像处理，无桌面 GUI 依赖。 |
| `av` | PyAV/FFmpeg H264 连续码流软件解码。 |
| `numpy` | 由 OpenCV/Ultralytics 依赖安装，用于图像数组。 |
| `pydantic-settings` | 环境变量配置。 |
| `loguru` | 服务日志。 |
| `python-multipart` | HTTP 图片上传。 |
| `PyYAML` | 模型名称配置文件。 |

服务器只有 CPU 时不需要安装 CUDA、cuDNN、NVIDIA 驱动或 GStreamer/NVDEC。

### 3. PyAV wheel 安装失败时的可选编译依赖

常见 x86_64 Linux + Python 3.10/3.11 通常会直接下载 wheel。只有 pip 提示正在从源码
编译 PyAV，或提示缺少 FFmpeg header 时，才安装下面这些包：

```bash
sudo apt install -y \
  build-essential \
  pkg-config \
  python3-dev \
  libavcodec-dev \
  libavdevice-dev \
  libavfilter-dev \
  libavformat-dev \
  libavutil-dev \
  libswresample-dev \
  libswscale-dev
```

然后重新执行：

```bash
python -m pip install av==16.1.0
python -m pip install -r requirements.txt
```

### 4. 检查服务端依赖

```bash
python - <<'PY'
import av
import cv2
import fastapi
import torch
import ultralytics

print("PyAV:", av.__version__)
print("OpenCV:", cv2.__version__)
print("FastAPI:", fastapi.__version__)
print("PyTorch:", torch.__version__)
print("Ultralytics:", ultralytics.__version__)
print("CUDA available:", torch.cuda.is_available())
PY
```

纯 CPU 服务器最后一行应为 `CUDA available: False`。

### 5. 启动服务

```bash
YOLO_SERVICE_DEVICE=cpu \
YOLO_SERVICE_REALTIME_YOLO_WORKERS=1 \
python server.py
```

检查服务：

```bash
curl http://127.0.0.1:9999/health
curl http://127.0.0.1:9999/models
```

## 二、本地 H264 WebSocket 测试客户端

测试脚本为：

```text
scripts/websocket_h264_client.py
```

它执行以下流程：

1. 使用 OpenCV 生成或读取 BGR 帧。
2. 调用 FFmpeg/libx264 编码 Annex-B H264，关闭 B 帧并生成 AUD/SPS/PPS。
3. 从裸码流中拆出 SPS/PPS codec-config 和每个 H264 Access Unit。
4. 连接 `/ws/webcam`，先发送 codec-config，再逐帧发送 H264 字节流。
5. 每发送一帧，等待服务端返回相同 `frame_id` 的检测结果。

### 1. 本地系统依赖

Ubuntu / Debian：

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip ffmpeg
```

如果使用 `--show` 遇到 OpenCV GUI 动态库错误，可额外安装：

```bash
sudo apt install -y libgl1 libglib2.0-0
```

macOS：

```bash
brew install python ffmpeg
```

验证 FFmpeg 包含 libx264 编码器：

```bash
ffmpeg -hide_banner -encoders | grep libx264
```

应能看到 `libx264`。如果没有，需更换为包含 libx264 的 FFmpeg 构建。

### 2. 本地 pip 依赖

创建独立客户端环境：

```bash
cd /path/to/yolo-general-service
python3 -m venv .venv-h264-client
source .venv-h264-client/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-h264-client.txt
```

客户端只需要：

| pip 包 | 用途 |
| --- | --- |
| `numpy` | 生成合成测试图像及图像数组操作。 |
| `opencv-python` | 图片、视频、摄像头读取和可选预览。 |
| `websockets` | 向服务端发送 WebSocket binary message。 |

本地测试客户端不需要安装 PyAV、Ultralytics、PyTorch、FastAPI 或服务端模型。

### 3. 先只测试本地 H264 编码

无需启动服务、无需准备图片，使用内置动态合成画面：

```bash
python scripts/websocket_h264_client.py \
  --model-name placeholder \
  --source synthetic \
  --frames 30 \
  --fps 10 \
  --encode-only \
  --save-h264 /tmp/yolo_h264_test.h264
```

成功时会输出编码尺寸、帧数、关键帧数、SPS/PPS 字节数和码流大小。可进一步检查：

```bash
ffprobe -hide_banner /tmp/yolo_h264_test.h264
ffplay /tmp/yolo_h264_test.h264
```

### 4. 连接本机服务做完整测试

先通过 `/models` 获取正确的 `model_name`，然后运行：

```bash
python scripts/websocket_h264_client.py \
  --host 127.0.0.1 \
  --port 9999 \
  --model-name sdu-household-circuit-switch-base-yolo26s \
  --source synthetic \
  --width 1280 \
  --height 720 \
  --frames 30 \
  --fps 10
```

测试真实视频：

```bash
python scripts/websocket_h264_client.py \
  --host 127.0.0.1 \
  --model-name sdu-household-circuit-switch-base-yolo26s \
  --source ./sample.mp4 \
  --frames 100 \
  --fps 10 \
  --show
```

测试摄像头：

```bash
python scripts/websocket_h264_client.py \
  --host 127.0.0.1 \
  --model-name sdu-household-circuit-switch-base-yolo26s \
  --source 0 \
  --frames 100 \
  --fps 10 \
  --show
```

测试远程服务器时将 `--host` 换成服务器 IP。如果服务前面启用了 TLS/WSS，增加
`--scheme wss`。

### 5. 成功输出示例

```text
[encode] size=1280x720 fps=10 frames=30 keyframes=3 codec_config=37 bytes ...
[connect] ws://127.0.0.1:9999/ws/webcam?model_name=...
[send] codec_config 1/1 payload=37 bytes
[send] frame=1 pts_us=0 key=True payload=... bytes
[recv] frame=1 model=... detections=2
...
[done] all H.264 frames were acknowledged by the server
```

如果 codec-config 能发送但第一帧一直超时，重点检查服务端是否已经安装 `av`，以及安卓或
测试客户端是否在重连后重新发送了 SPS/PPS 和关键帧。
