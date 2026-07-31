from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import time
from functools import lru_cache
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
FONT_PATHS = (
    os.environ.get("YOLO_CLIENT_FONT_PATH", ""),
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "C:/Windows/Fonts/msyh.ttc",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send local camera frames to the YOLO realtime WebSocket endpoint."
    )
    parser.add_argument("--host", default="localhost", help="Server host.")
    parser.add_argument("--port", type=int, default=9999, help="Server port.")
    parser.add_argument("--model-name", required=True, help="Business model name.")
    parser.add_argument("--version", default=None, help="Optional model version, such as 0.2.")
    parser.add_argument("--conf", type=float, default=None, help="Optional per-connection confidence threshold, 0-1.")
    parser.add_argument("--iou", type=float, default=None, help="Optional per-connection IoU threshold, 0-1.")
    parser.add_argument("--imgsz", type=int, default=None, help="Optional per-connection inference image size.")
    parser.add_argument("--max-det", type=int, default=None, help="Optional per-connection max detections.")
    parser.add_argument("--camera", type=int, default=0, help="OpenCV camera index.")
    parser.add_argument("--fps", type=float, default=12.0, help="Frames per second to send.")
    parser.add_argument("--jpeg-quality", type=int, default=72, help="JPEG quality, 1-100.")
    parser.add_argument("--width", type=int, default=None, help="Optional capture width.")
    parser.add_argument("--height", type=int, default=None, help="Optional capture height.")
    parser.add_argument("--show", action="store_true", help="Show the local camera preview.")
    parser.add_argument(
        "--wire-format",
        choices=["legacy-jpeg", "framed-jpeg"],
        default="legacy-jpeg",
        help="Binary frame protocol to use.",
    )
    return parser.parse_args()


def build_ws_url(args: argparse.Namespace) -> str:
    query = {"model_name": args.model_name}
    if args.version:
        query["version"] = args.version
    if args.conf is not None:
        query["conf"] = args.conf
    if args.iou is not None:
        query["iou"] = args.iou
    if args.imgsz is not None:
        query["imgsz"] = args.imgsz
    if args.max_det is not None:
        query["max_det"] = args.max_det

    return f"ws://{args.host}:{args.port}/ws/webcam?{urlencode(query)}"


async def receive_loop(websocket, state: dict) -> None:
    async for message in websocket:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            print(f"[server] {message}")
            continue

        if "detections" in payload:
            detections = payload.get("detections", [])
            # Publish latest detections so the send/display loop can overlay them.
            state["detections"] = detections
            state["status"] = payload.get("status")

            print(
                "[frame] "
                f"model={payload.get('model')} "
                f"targets={len(detections)}"
            )
            status = payload.get("status")
            if status:
                print(
                    "[status] "
                    f"id={status.get('status_id')} "
                    f"name={status.get('status_name')} "
                    f"description={status.get('status_description')}"
                )
            for idx, det in enumerate(detections):
                print(
                    f"  #{idx + 1} {det.get('class_name')} "
                    f"conf={float(det.get('confidence', 0.0)):.2f} "
                    f"box={_format_box(det.get('box'))}"
                )
        else:
            print(f"[server] {payload}")


def _format_box(box) -> str:
    if not box:
        return "-"
    return (
        f"({box.get('x1', 0):.0f},{box.get('y1', 0):.0f})-"
        f"({box.get('x2', 0):.0f},{box.get('y2', 0):.0f})"
    )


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


def draw_detections(frame, detections: list) -> None:
    """Draw bounding boxes with class name and confidence onto the frame in place."""
    for det in detections:
        box = det.get("box") or {}
        x1 = int(box.get("x1", 0))
        y1 = int(box.get("y1", 0))
        x2 = int(box.get("x2", 0))
        y2 = int(box.get("y2", 0))
        class_name = str(det.get("class_name", "?"))
        confidence = float(det.get("confidence", 0.0))

        color = (0, 200, 0)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)

        label = f"{class_name} {confidence:.2f}"
        (text_w, text_h), baseline = cv2.getTextSize(
            label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1
        )
        top = max(y1 - text_h - baseline, 0)
        cv2.rectangle(
            frame,
            (x1, top),
            (x1 + text_w, top + text_h + baseline),
            color,
            thickness=-1,
        )
        cv2.putText(
            frame,
            label,
            (x1, top + text_h),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (0, 0, 0),
            1,
            cv2.LINE_AA,
        )


def draw_status(frame, status: dict | None) -> None:
    if not status:
        return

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


async def send_camera_loop(args: argparse.Namespace, websocket, state: dict) -> None:
    capture = cv2.VideoCapture(args.camera)
    if not capture.isOpened():
        raise RuntimeError(f"Cannot open camera index {args.camera}")

    if args.width:
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    if args.height:
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)

    frame_id = 0
    interval = 1.0 / max(args.fps, 0.1)
    encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), args.jpeg_quality]

    try:
        while True:
            start = time.perf_counter()
            ok, frame = capture.read()
            if not ok:
                print("Failed to read camera frame")
                await asyncio.sleep(interval)
                continue

            ok, encoded = cv2.imencode(".jpg", frame, encode_params)
            if not ok:
                print("Failed to encode camera frame")
                continue

            frame_id += 1
            message = build_frame_message(
                frame_id=frame_id,
                jpeg_bytes=encoded.tobytes(),
                frame=frame,
                wire_format=args.wire_format,
            )
            await websocket.send(message)

            if args.show:
                display = frame.copy()
                draw_detections(display, state.get("detections", []))
                draw_status(display, state.get("status"))
                cv2.imshow("websocket camera client", display)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break

            elapsed = time.perf_counter() - start
            await asyncio.sleep(max(0.0, interval - elapsed))
    finally:
        capture.release()
        if args.show:
            cv2.destroyAllWindows()


async def main() -> None:
    args = parse_args()
    url = build_ws_url(args)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    # Shared state: latest detections published by the receiver, overlaid by the sender.
    state: dict = {"detections": [], "status": None}

    print(f"Connecting to {url}")
    async with websockets.connect(url, max_size=None) as websocket:
        receiver = asyncio.create_task(receive_loop(websocket, state))
        sender = asyncio.create_task(send_camera_loop(args, websocket, state))
        stopper = asyncio.create_task(stop_event.wait())

        done, pending = await asyncio.wait(
            {receiver, sender, stopper},
            return_when=asyncio.FIRST_COMPLETED,
        )

        for task in pending:
            task.cancel()
        for task in pending:
            try:
                await task
            except asyncio.CancelledError:
                pass

        for task in done:
            task.result()


def build_frame_message(
    frame_id: int,
    jpeg_bytes: bytes,
    frame,
    wire_format: str,
) -> bytes:
    if wire_format == "legacy-jpeg":
        return frame_id.to_bytes(8, byteorder="big", signed=False) + jpeg_bytes

    header = {
        "frame_id": frame_id,
        "format": "jpeg",
        "width": int(frame.shape[1]),
        "height": int(frame.shape[0]),
    }
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return (
        FRAME_MESSAGE_MAGIC
        + len(header_bytes).to_bytes(4, byteorder="big", signed=False)
        + header_bytes
        + jpeg_bytes
    )


if __name__ == "__main__":
    asyncio.run(main())

# python scripts/websocket_camera_client.py --model-name jcet-ar-yolo26s --camera 0 --fps 15 --show --host 118.196.126.166
# python scripts/websocket_camera_client.py --model-name sdu-edu-cut-yolo26s --camera 0 --fps 15 --show --host 118.196.126.166
# python scripts/websocket_camera_client.py --model-name sdu-household-circuit-cb-yolo26s --camera 0 --fps 15 --show --host 118.196.126.166
# python scripts/websocket_camera_client.py --model-name sdu-household-circuit-electroprobe-yolo26s --camera 0 --fps 15 --show --host 118.196.126.166
# python scripts/websocket_camera_client.py --model-name sdu-household-circuit-switch-base-yolo26s --camera 0 --fps 15 --show --host 118.196.126.166
