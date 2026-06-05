from __future__ import annotations

import argparse
import asyncio
import json
import signal
import time
from urllib.parse import urlencode

import cv2
import websockets

FRAME_MESSAGE_MAGIC = b"YGS1"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send local camera frames to the YOLO realtime WebSocket endpoint."
    )
    parser.add_argument("--host", default="localhost", help="Server host.")
    parser.add_argument("--port", type=int, default=9999, help="Server port.")
    parser.add_argument("--model-name", required=True, help="Business model name.")
    parser.add_argument("--version", default=None, help="Optional model version, such as 0.2.")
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

    return f"ws://{args.host}:{args.port}/ws/webcam?{urlencode(query)}"


async def receive_loop(websocket) -> None:
    async for message in websocket:
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            print(f"[server] {message}")
            continue

        if "detections" in payload:
            detections = payload.get("detections", [])
            print(
                "[frame] "
                f"model={payload.get('model')} "
                f"targets={len(detections)} "
            )
        else:
            print(f"[server] {payload}")


async def send_camera_loop(args: argparse.Namespace, websocket) -> None:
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
                cv2.imshow("websocket camera client", frame)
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

    print(f"Connecting to {url}")
    async with websockets.connect(url, max_size=None) as websocket:
        receiver = asyncio.create_task(receive_loop(websocket))
        sender = asyncio.create_task(send_camera_loop(args, websocket))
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
