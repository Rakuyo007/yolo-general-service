from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable
from urllib.parse import urlencode

import cv2
import numpy as np
import websockets

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None


FRAME_MESSAGE_MAGIC = b"YGS1"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
FONT_PATHS = (
    os.environ.get("YOLO_CLIENT_FONT_PATH", ""),
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "C:/Windows/Fonts/msyh.ttc",
)


@dataclass
class AccessUnit:
    payload: bytes
    key_frame: bool
    pts_us: int


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Encode local frames as Android-style Annex-B H.264 and send them "
            "to the yolo-general-service WebSocket endpoint."
        )
    )
    parser.add_argument("--host", default="localhost", help="YOLO server host.")
    parser.add_argument("--port", type=int, default=9999, help="YOLO server port.")
    parser.add_argument(
        "--scheme", choices=["ws", "wss"], default="ws", help="WebSocket scheme."
    )
    parser.add_argument("--model-name", required=True, help="Business model name.")
    parser.add_argument("--version", default=None, help="Optional model version.")
    parser.add_argument("--conf", type=float, default=None)
    parser.add_argument("--iou", type=float, default=None)
    parser.add_argument("--imgsz", type=int, default=None)
    parser.add_argument("--max-det", type=int, default=None)
    parser.add_argument(
        "--source",
        default="synthetic",
        help="synthetic, camera index, image path, or video path.",
    )
    parser.add_argument("--frames", type=int, default=30, help="Frames to encode/send.")
    parser.add_argument("--fps", type=float, default=10.0, help="H.264 frame rate.")
    parser.add_argument("--width", type=int, default=1280, help="Encoded width.")
    parser.add_argument("--height", type=int, default=720, help="Encoded height.")
    parser.add_argument(
        "--rotation", type=int, choices=[0, 90, 180, 270], default=0
    )
    parser.add_argument(
        "--send-interval",
        type=float,
        default=0.0,
        help="Seconds to sleep after each response; default sends next frame immediately.",
    )
    parser.add_argument("--result-timeout", type=float, default=30.0)
    parser.add_argument(
        "--codec-config-count",
        type=int,
        default=1,
        help="How many times to send the SPS/PPS codec-config message.",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg", help="FFmpeg executable.")
    parser.add_argument("--save-h264", default="", help="Save generated Annex-B stream.")
    parser.add_argument("--show", action="store_true", help="Show sent frames; q exits.")
    parser.add_argument(
        "--encode-only",
        action="store_true",
        help="Only encode and inspect H.264; do not connect to the server.",
    )
    return parser.parse_args()


class FrameSource:
    def __init__(self, source: str) -> None:
        self.capture: cv2.VideoCapture | None = None
        self.image: np.ndarray | None = None
        self.synthetic_index = 0

        if source.lower() == "synthetic":
            self.kind = "synthetic"
        elif source.isdigit():
            self.kind = "camera"
            self.capture = cv2.VideoCapture(int(source))
        elif Path(source).suffix.lower() in IMAGE_EXTENSIONS:
            self.kind = "image"
            self.image = cv2.imread(source)
            if self.image is None:
                raise RuntimeError(f"Cannot read image: {source}")
        else:
            self.kind = "video"
            self.capture = cv2.VideoCapture(source)

        if self.capture is not None and not self.capture.isOpened():
            raise RuntimeError(f"Cannot open input source: {source}")

    def read(self) -> tuple[bool, np.ndarray | None]:
        if self.kind == "synthetic":
            frame = np.zeros((720, 1280, 3), dtype=np.uint8)
            frame[:, :, 0] = np.linspace(20, 180, frame.shape[1], dtype=np.uint8)
            x = (self.synthetic_index * 31) % (frame.shape[1] - 180)
            cv2.rectangle(frame, (x, 220), (x + 180, 400), (30, 220, 80), -1)
            cv2.putText(
                frame,
                f"H264 test frame {self.synthetic_index + 1}",
                (40, 90),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.4,
                (255, 255, 255),
                3,
                cv2.LINE_AA,
            )
            self.synthetic_index += 1
            return True, frame

        if self.kind == "image":
            return True, self.image.copy() if self.image is not None else None

        if self.capture is None:
            return False, None
        ok, frame = self.capture.read()
        if not ok and self.kind == "video":
            self.capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.capture.read()
        return ok, frame

    def close(self) -> None:
        if self.capture is not None:
            self.capture.release()


def even_size(value: int) -> int:
    result = value // 2 * 2
    if result <= 0:
        raise ValueError("H.264 width and height must be positive even numbers")
    return result


def rotate_frame(frame: np.ndarray, rotation: int) -> np.ndarray:
    if rotation == 90:
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    if rotation == 180:
        return cv2.rotate(frame, cv2.ROTATE_180)
    if rotation == 270:
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return frame


def encode_h264(
    args: argparse.Namespace,
) -> tuple[bytes, list[AccessUnit], int, int, list[bytes]]:
    ffmpeg = shutil.which(args.ffmpeg)
    if ffmpeg is None:
        raise RuntimeError(
            f"FFmpeg executable not found: {args.ffmpeg}. Install FFmpeg first."
        )
    if args.frames <= 0 or args.fps <= 0:
        raise ValueError("--frames and --fps must be greater than zero")

    width = even_size(args.width)
    height = even_size(args.height)
    source = FrameSource(args.source)
    process: subprocess.Popen | None = None
    try:
        bitrate = max(2_000_000, int(width * height * args.fps / 8))
        gop = max(1, int(round(args.fps)))
        command = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-video_size",
            f"{width}x{height}",
            "-framerate",
            str(args.fps),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            str(bitrate),
            "-maxrate",
            str(bitrate),
            "-bufsize",
            str(bitrate),
            "-g",
            str(gop),
            "-keyint_min",
            str(gop),
            "-sc_threshold",
            "0",
            "-bf",
            "0",
            "-x264-params",
            "aud=1:repeat-headers=1",
            "-frames:v",
            str(args.frames),
            "-f",
            "h264",
            "pipe:1",
        ]
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if process.stdin is None or process.stdout is None or process.stderr is None:
            raise RuntimeError("Failed to create FFmpeg pipes")

        encoded = bytearray()
        preview_frames: list[bytes] = []

        def drain_stdout() -> None:
            while True:
                chunk = process.stdout.read(64 * 1024)
                if not chunk:
                    return
                encoded.extend(chunk)

        reader = threading.Thread(target=drain_stdout, daemon=True)
        reader.start()
        for index in range(args.frames):
            ok, frame = source.read()
            if not ok or frame is None:
                raise RuntimeError(f"Cannot read source frame {index + 1}")
            if frame.shape[:2] != (height, width):
                frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_LINEAR)
            if args.show:
                preview = rotate_frame(frame, args.rotation)
                ok, preview_data = cv2.imencode(".jpg", preview)
                if ok:
                    preview_frames.append(preview_data.tobytes())
            process.stdin.write(frame.tobytes())

        process.stdin.close()
        stderr = process.stderr.read().decode("utf-8", errors="replace")
        return_code = process.wait()
        reader.join(timeout=5.0)
        if return_code != 0:
            raise RuntimeError(f"FFmpeg encoding failed: {stderr.strip()}")

        codec_config, access_units = parse_annexb(bytes(encoded), args.fps)
        if not codec_config:
            raise RuntimeError("No SPS/PPS codec config found in encoded H.264")
        if not access_units:
            raise RuntimeError("No H.264 access units found")
        return codec_config, access_units, width, height, preview_frames
    finally:
        source.close()
        if process is not None and process.poll() is None:
            process.terminate()


def iter_nalus(data: bytes) -> Iterable[bytes]:
    starts: list[tuple[int, int]] = []
    offset = 0
    while offset + 3 <= len(data):
        if data[offset : offset + 4] == b"\x00\x00\x00\x01":
            starts.append((offset, 4))
            offset += 4
        elif data[offset : offset + 3] == b"\x00\x00\x01":
            starts.append((offset, 3))
            offset += 3
        else:
            offset += 1

    for index, (start, prefix_size) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(data)
        payload = data[start + prefix_size : end]
        if payload:
            yield b"\x00\x00\x00\x01" + payload


def nal_type(nal: bytes) -> int:
    return nal[4] & 0x1F if len(nal) > 4 else -1


def parse_annexb(data: bytes, fps: float) -> tuple[bytes, list[AccessUnit]]:
    codec_nals: list[bytes] = []
    current: list[bytes] = []
    access_units: list[AccessUnit] = []

    def flush() -> None:
        types = {nal_type(nal) for nal in current}
        if 1 in types or 5 in types:
            access_units.append(
                AccessUnit(
                    payload=b"".join(current),
                    key_frame=5 in types,
                    pts_us=int(len(access_units) * 1_000_000 / fps),
                )
            )
        current.clear()

    for nal in iter_nalus(data):
        current_type = nal_type(nal)
        if current_type == 9:
            flush()
        if current_type in {7, 8}:
            if nal not in codec_nals:
                codec_nals.append(nal)
        else:
            current.append(nal)
    flush()
    return b"".join(codec_nals), access_units


def build_message(
    frame_id: int,
    rotation: int,
    payload: bytes,
    pts_us: int,
    key_frame: bool,
    codec_config: bool,
) -> bytes:
    header = {
        "format": "h264",
        "mime": "video/avc",
        "frame_id": frame_id,
        "pts_us": pts_us,
        "rotation": rotation,
        "key_frame": key_frame,
        "codec_config": codec_config,
        "nal_format": "annexb",
    }
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return (
        FRAME_MESSAGE_MAGIC
        + len(header_bytes).to_bytes(4, "big")
        + header_bytes
        + payload
    )


def build_ws_url(args: argparse.Namespace) -> str:
    query: dict[str, str | float | int] = {"model_name": args.model_name}
    for name in ("version", "conf", "iou", "imgsz", "max_det"):
        value = getattr(args, name)
        if value is not None:
            query[name] = value
    return f"{args.scheme}://{args.host}:{args.port}/ws/webcam?{urlencode(query)}"


def summarize_response(message: str | bytes) -> str:
    if isinstance(message, bytes):
        return f"binary response ({len(message)} bytes)"
    try:
        payload = json.loads(message)
    except json.JSONDecodeError:
        return message

    if payload.get("type") == "error":
        return f"error frame={payload.get('frame_id')} message={payload.get('message')}"
    detections = payload.get("detections") or []
    summary = (
        f"frame={payload.get('frame_id')} model={payload.get('model')} "
        f"detections={len(detections)}"
    )
    status = payload.get("status")
    if status:
        summary += (
            f" status_id={status.get('status_id')}"
            f" status_name={status.get('status_name')}"
            f" status_description={status.get('status_description')}"
        )
    return summary


@lru_cache(maxsize=8)
def _load_font(size: int):
    if ImageFont is None:
        return None
    for font_path in FONT_PATHS:
        if font_path and os.path.isfile(font_path):
            try:
                return ImageFont.truetype(font_path, size)
            except OSError:
                continue
    return None


def _draw_unicode_text(
    frame: np.ndarray,
    text: str,
    position: tuple[int, int],
    *,
    font_size: int,
    color: tuple[int, int, int],
) -> bool:
    font = _load_font(font_size)
    if Image is None or ImageDraw is None or font is None:
        return False

    image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    ImageDraw.Draw(image).text(position, text, font=font, fill=color)
    frame[:] = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    return True


async def wait_for_frame_result(websocket, frame_id: int, timeout: float) -> dict:
    while True:
        message = await asyncio.wait_for(websocket.recv(), timeout=timeout)
        print(f"[recv] {summarize_response(message)}")
        if isinstance(message, bytes):
            continue
        payload = json.loads(message)
        if payload.get("type") == "error":
            raise RuntimeError(payload.get("message") or message)
        if int(payload.get("frame_id", -1)) == frame_id:
            return payload


def show_preview(encoded_frame: bytes, status: dict | None = None) -> bool:
    frame = cv2.imdecode(np.frombuffer(encoded_frame, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return True
    if status:
        status_text = (
            f"STATUS {status.get('status_id', '')}: "
            f"{status.get('status_name', '')}"
        )
        status_box = (10, 10, min(frame.shape[1] - 10, 900), 55)
        cv2.rectangle(frame, status_box[:2], status_box[2:], (0, 0, 0), -1)
        if not _draw_unicode_text(
            frame,
            status_text,
            (20, 16),
            font_size=28,
            color=(255, 255, 0),
        ):
            cv2.putText(
                frame,
                f"STATUS {status.get('status_id', '')}",
                (20, 40),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 255),
                2,
                cv2.LINE_AA,
            )
    cv2.imshow("yolo-general-service H.264 client", frame)
    return cv2.waitKey(1) & 0xFF != ord("q")


async def run(args: argparse.Namespace) -> None:
    codec_config, access_units, width, height, previews = await asyncio.to_thread(
        encode_h264, args
    )
    raw_stream = codec_config + b"".join(unit.payload for unit in access_units)
    if args.save_h264:
        Path(args.save_h264).write_bytes(raw_stream)
        print(f"[save] {args.save_h264} ({len(raw_stream)} bytes)")

    print(
        f"[encode] size={width}x{height} fps={args.fps:g} "
        f"frames={len(access_units)} keyframes="
        f"{sum(unit.key_frame for unit in access_units)} "
        f"codec_config={len(codec_config)} bytes stream={len(raw_stream)} bytes"
    )
    if args.encode_only:
        print("[done] encode-only validation succeeded")
        return

    url = build_ws_url(args)
    print(f"[connect] {url}")
    async with websockets.connect(url, max_size=None) as websocket:
        for index in range(max(1, args.codec_config_count)):
            message = build_message(0, args.rotation, codec_config, 0, False, True)
            await websocket.send(message)
            print(
                f"[send] codec_config {index + 1}/{max(1, args.codec_config_count)} "
                f"payload={len(codec_config)} bytes"
            )

        try:
            for frame_id, unit in enumerate(access_units, start=1):
                message = build_message(
                    frame_id,
                    args.rotation,
                    unit.payload,
                    unit.pts_us,
                    unit.key_frame,
                    False,
                )
                await websocket.send(message)
                print(
                    f"[send] frame={frame_id} pts_us={unit.pts_us} "
                    f"key={unit.key_frame} payload={len(unit.payload)} bytes"
                )
                payload = await wait_for_frame_result(
                    websocket, frame_id, args.result_timeout
                )
                if args.show and frame_id <= len(previews):
                    if not show_preview(previews[frame_id - 1], payload.get("status")):
                        print("[stop] q pressed")
                        break
                if args.send_interval > 0:
                    await asyncio.sleep(args.send_interval)
        finally:
            if args.show:
                cv2.destroyAllWindows()

    print("[done] all H.264 frames were acknowledged by the server")


def main() -> None:
    args = parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\n[stop] interrupted")
    except Exception as exc:
        raise SystemExit(f"[error] {exc}") from exc


if __name__ == "__main__":
    main()


# =============================================================================
# 服务端 H264 测试示例
# =============================================================================
#
# 0. 开发电脑首次准备客户端环境：
#
#   cd /Users/well/Documents/PyCharmProjects/yolo-general-service
#   python3 -m venv .venv-h264-client
#   source .venv-h264-client/bin/activate
#   pip install -r requirements-h264-client.txt
#
#   macOS 安装 FFmpeg：
#   brew install ffmpeg
#
#   Ubuntu / Debian 安装 FFmpeg：
#   sudo apt update && sudo apt install -y ffmpeg
#
# 1. 只验证本地能否生成 H264，不连接服务端：
#
#   python scripts/websocket_h264_client.py \
#     --model-name placeholder \
#     --source synthetic \
#     --width 640 \
#     --height 360 \
#     --frames 10 \
#     --fps 5 \
#     --encode-only \
#     --save-h264 /tmp/yolo_h264_test.h264
#
#   可使用 ffprobe 检查生成的码流：
#   ffprobe -hide_banner /tmp/yolo_h264_test.h264
#
# 2. 测试本机启动的 yolo-general-service：
#
#   python scripts/websocket_h264_client.py \
#     --host 127.0.0.1 \
#     --port 9999 \
#     --model-name sdu-household-circuit-switch-base-yolo26s \
#     --source synthetic \
#     --width 640 \
#     --height 360 \
#     --frames 10 \
#     --fps 5 \
#     --result-timeout 60
#
# 3. 测试远程服务器，将 <SERVER_IP> 和 <MODEL_NAME> 替换为实际值：
#
#   python scripts/websocket_h264_client.py \
#     --host <SERVER_IP> \
#     --port 9999 \
#     --model-name <MODEL_NAME> \
#     --source synthetic \
#     --width 1280 \
#     --height 720 \
#     --frames 30 \
#     --fps 10 \
#     --result-timeout 60
#
# 4. 使用本地视频模拟安卓 H264 连续码流：
#
#   python scripts/websocket_h264_client.py \
#     --host <SERVER_IP> \
#     --port 9999 \
#     --model-name <MODEL_NAME> \
#     --source ./sample.mp4 \
#     --width 1280 \
#     --height 720 \
#     --frames 100 \
#     --fps 10 \
#     --show \
#     --result-timeout 60
#
# 5. 使用本地摄像头，0 是默认摄像头序号：
#
#   python scripts/websocket_h264_client.py \
#     --host <SERVER_IP> \
#     --port 9999 \
#     --model-name <MODEL_NAME> \
#     --source 0 \
#     --width 1280 \
#     --height 720 \
#     --frames 100 \
#     --fps 10 \
#     --show \
#     --result-timeout 60
#
# 6. 模拟 Android 重复发送两次 SPS/PPS codec-config：
#
#   python scripts/websocket_h264_client.py \
#     --host <SERVER_IP> \
#     --port 9999 \
#     --model-name <MODEL_NAME> \
#     --source synthetic \
#     --frames 30 \
#     --fps 10 \
#     --codec-config-count 2 \
#     --result-timeout 60
#
# 7. 测试旋转信息，检测框坐标应对应服务端旋转后的图像：
#
#   python scripts/websocket_h264_client.py \
#     --host <SERVER_IP> \
#     --port 9999 \
#     --model-name <MODEL_NAME> \
#     --source synthetic \
#     --rotation 90 \
#     --frames 10 \
#     --fps 5 \
#     --show
#
# 8. 指定连接级 YOLO 参数：
#
#   python scripts/websocket_h264_client.py \
#     --host <SERVER_IP> \
#     --port 9999 \
#     --model-name <MODEL_NAME> \
#     --conf 0.4 \
#     --iou 0.6 \
#     --imgsz 640 \
#     --max-det 50 \
#     --source synthetic \
#     --frames 30 \
#     --fps 10
#
# 9. 服务端使用 WSS 时：
#
#   python scripts/websocket_h264_client.py \
#     --scheme wss \
#     --host example.com \
#     --port 443 \
#     --model-name <MODEL_NAME> \
#     --source synthetic \
#     --frames 10 \
#     --fps 5
#
# 测试成功时，客户端最后会输出：
#   [done] all H.264 frames were acknowledged by the server
#
# 服务端 nohup.log 中应能看到：
#   Realtime H.264 decoder initialized
#   Realtime H.264 decoded
#   Realtime detect response
