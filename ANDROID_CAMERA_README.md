# Android 手机摄像头作为远程摄像头接入说明

本文档说明如何把 **Android 手机摄像头** 当作远程摄像头，通过 WebSocket 把实时画面推送到 `yolo-general-service`，由服务端运行 YOLO 目标检测并把检测框实时回传给手机。

协议的完整字节级定义见 [`WEBSOCKET_CLIENT_README.md`](WEBSOCKET_CLIENT_README.md)，本文只聚焦 Android 侧的接入方式和推荐做法。

如果 Android 使用 `MediaCodec` 编码 H264，请直接阅读
[`ANDROID_H264_CLIENT_README.md`](ANDROID_H264_CLIENT_README.md)。

## 整体流程

```text
+------------------+   binary frame    +----------------------+
|  Android 手机    | ----------------> |   yolo-general-      |
|  CameraX 采集帧  |    (WebSocket)     |   service (:9999)    |
|                  | <---------------- |   YOLO 推理           |
|  绘制检测框       |    JSON 检测结果   |                      |
+------------------+                    +----------------------+
```

- 手机负责采集摄像头帧并编码发送。
- 服务端没有帧等待队列；YOLO 忙碌或已有一帧被接受时，新到达的图像会直接丢弃。
- 服务端每处理完一帧就回传一条 JSON 检测结果。

## 连接地址

```text
ws://<服务器IP>:9999/ws/webcam?model_name=<模型名>
ws://<服务器IP>:9999/ws/webcam?model_name=<模型名>&version=<版本>
```

示例：

```text
ws://118.196.126.166:9999/ws/webcam?model_name=hit-yolo26s
ws://118.196.126.166:9999/ws/webcam?model_name=hit-yolo26s&version=0.2
```

查询参数：

| 参数 | 必填 | 示例 | 说明 |
| --- | --- | --- | --- |
| `model_name` | 是 | `hit-yolo26s` | 业务模型名称。 |
| `version` | 否 | `0.2` | 模型版本，不填则连接时自动使用最新版本。 |
| `conf` | 否 | `0.5` | 置信度阈值 `0~1`，不填用服务端默认 `0.7`。 |
| `iou` | 否 | `0.6` | NMS IoU 阈值 `0~1`，不填用服务端默认 `0.7`。 |
| `imgsz` | 否 | `960` | 推理图像尺寸，正整数，不填用服务端默认 `640`。 |
| `max_det` | 否 | `100` | 单帧最大检测框数，正整数，不填用服务端默认 `50`。 |

`conf`、`iou`、`imgsz`、`max_det` 是**连接级可选参数**，只对当前连接生效。想让手机端漏检少一点，把 `conf` 调低即可，例如：

```text
ws://118.196.126.166:9999/ws/webcam?model_name=hit-yolo26s&conf=0.4
```

同一条连接建立后这些参数就固定了，中途要改需要断开重连。取值越界（如 `conf` 不在 `0~1`）连接会在握手阶段被服务端拒绝。

> 注意：Android 明文 `ws://`（非 `wss://`）连接需要在 `AndroidManifest.xml` 的 `<application>` 上设置 `android:usesCleartextTraffic="true"`，否则连接会被系统拦截。

## Android 侧该发哪种格式

服务端支持三种帧格式，Android 推荐按下面顺序选择：

| 格式 | header `format` | 适用场景 | 优缺点 |
| --- | --- | --- | --- |
| framed JPEG | `jpeg` | 通用，最简单 | 需要 JPEG 编码，CPU 开销略高，但兼容性最好、体积小 |
| framed NV21 | `nv21` | 已经拿到 NV21 连续内存 | 免编码，需自己保证 NV21 布局 |
| framed YUV420 | `yuv420` | CameraX `ImageProxy` 原始三平面 | 免编码、免拷贝，但要正确传 `row_stride` / `pixel_stride` |

**建议**：首次接入用 framed JPEG 跑通链路；对帧率 / 功耗敏感时，再换 framed YUV420 直接传 CameraX 的原始平面。

所有 framed 消息的通用字节布局：

```text
+--------------+---------------------------+-------------------+----------------+
| Magic: YGS1  | 4-byte JSON header length | JSON header bytes | binary payload |
+--------------+---------------------------+-------------------+----------------+
```

## 关于旋转（rotation）

手机竖屏时，CameraX 输出的原始帧通常是横向的，需要在 header 里带上旋转角度，服务端会先旋转再推理，这样回传的检测框坐标才和你屏幕上看到的画面一致。

- 取值：`0`、`90`、`180`、`270`。
- 竖屏后置摄像头常见值是 `90`，前置常见 `270`。
- 具体角度用 CameraX 的 `imageProxy.imageInfo.rotationDegrees` 直接填最准确。

## 依赖

```gradle
dependencies {
    implementation "com.squareup.okhttp3:okhttp:4.12.0"
    def camerax = "1.3.4"
    implementation "androidx.camera:camera-camera2:$camerax"
    implementation "androidx.camera:camera-lifecycle:$camerax"
    implementation "androidx.camera:camera-view:$camerax"
}
```

`AndroidManifest.xml`：

```xml
<uses-permission android:name="android.permission.CAMERA" />
<uses-permission android:name="android.permission.INTERNET" />

<application
    android:usesCleartextTraffic="true"
    ...>
```

## 拼接连接 URL（含可选推理参数）

```kotlin
import android.net.Uri

fun buildWsUrl(
    host: String,
    port: Int = 9999,
    modelName: String,
    version: String? = null,
    conf: Float? = null,
    iou: Float? = null,
    imgsz: Int? = null,
    maxDet: Int? = null,
): String {
    val builder = Uri.Builder()
        .scheme("ws")
        .encodedAuthority("$host:$port")
        .path("/ws/webcam")
        .appendQueryParameter("model_name", modelName)
    version?.let { builder.appendQueryParameter("version", it) }
    conf?.let { builder.appendQueryParameter("conf", it.toString()) }
    iou?.let { builder.appendQueryParameter("iou", it.toString()) }
    imgsz?.let { builder.appendQueryParameter("imgsz", it.toString()) }
    maxDet?.let { builder.appendQueryParameter("max_det", it.toString()) }
    return builder.build().toString()
}

// 示例：把置信度调到 0.4
// buildWsUrl("118.196.126.166", modelName = "hit-yolo26s", conf = 0.4f)
```

## 建立 WebSocket 连接（OkHttp）

```kotlin
import okhttp3.*
import java.util.concurrent.TimeUnit

class DetectSocket(
    serverUrl: String,               // ws://<ip>:9999/ws/webcam?model_name=hit-yolo26s
    private val onResult: (String) -> Unit,
) {
    private val client = OkHttpClient.Builder()
        .readTimeout(0, TimeUnit.MILLISECONDS)   // 长连接，不超时
        .pingInterval(20, TimeUnit.SECONDS)      // 保活
        .build()

    @Volatile private var socket: WebSocket? = null
    @Volatile var isOpen = false; private set

    fun connect(url: String) {
        val request = Request.Builder().url(url).build()
        socket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                isOpen = true
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                // 服务端回传的检测结果 JSON
                onResult(text)
            }
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                isOpen = false
            }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                isOpen = false
            }
        })
    }

    /** 发送一条二进制帧消息 */
    fun sendFrame(bytes: ByteArray) {
        socket?.send(okio.ByteString.of(*bytes))
    }

    fun close() {
        socket?.close(1000, "bye")
        client.dispatcher.executorService.shutdown()
    }
}
```

## 构造 framed 消息

```kotlin
import org.json.JSONObject
import java.io.ByteArrayOutputStream

object FrameCodec {
    private val MAGIC = "YGS1".toByteArray(Charsets.US_ASCII)

    fun build(header: JSONObject, payload: ByteArray): ByteArray {
        val headerBytes = header.toString().toByteArray(Charsets.UTF_8)
        val out = ByteArrayOutputStream(4 + 4 + headerBytes.size + payload.size)
        out.write(MAGIC)
        out.write(intToBigEndian4(headerBytes.size))
        out.write(headerBytes)
        out.write(payload)
        return out.toByteArray()
    }

    private fun intToBigEndian4(v: Int) = byteArrayOf(
        (v ushr 24).toByte(),
        (v ushr 16).toByte(),
        (v ushr 8).toByte(),
        v.toByte(),
    )
}
```

## 方式一：framed JPEG（推荐先跑通）

用 CameraX 的 `ImageAnalysis` 拿帧，转成 JPEG 再发。

```kotlin
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import android.graphics.*
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicLong

class JpegFrameAnalyzer(
    private val socket: DetectSocket,
) : ImageAnalysis.Analyzer {

    private val frameId = AtomicLong(0)

    override fun analyze(image: ImageProxy) {
        try {
            if (!socket.isOpen) return

            val jpeg = yuvToJpeg(image, quality = 72)
            val header = JSONObject().apply {
                put("frame_id", frameId.incrementAndGet())
                put("format", "jpeg")
                put("width", image.width)
                put("height", image.height)
                put("rotation", image.imageInfo.rotationDegrees)
            }
            socket.sendFrame(FrameCodec.build(header, jpeg))
        } finally {
            image.close()   // 必须关闭，否则拿不到后续帧
        }
    }

    private fun yuvToJpeg(image: ImageProxy, quality: Int): ByteArray {
        val yBuffer = image.planes[0].buffer
        val uBuffer = image.planes[1].buffer
        val vBuffer = image.planes[2].buffer

        val ySize = yBuffer.remaining()
        val uSize = uBuffer.remaining()
        val vSize = vBuffer.remaining()

        val nv21 = ByteArray(ySize + uSize + vSize)
        yBuffer.get(nv21, 0, ySize)
        vBuffer.get(nv21, ySize, vSize)          // NV21 是 Y + VU
        uBuffer.get(nv21, ySize + vSize, uSize)

        val yuvImage = YuvImage(nv21, ImageFormat.NV21, image.width, image.height, null)
        val out = ByteArrayOutputStream()
        yuvImage.compressToJpeg(Rect(0, 0, image.width, image.height), quality, out)
        return out.toByteArray()
    }
}
```

> 上面 `yuvToJpeg` 是通用近似实现（适用于常见 pixelStride 情况）。追求严格正确或高帧率时，改用方式二直接传 YUV 平面，避免编码开销。

## 方式二：framed YUV420（CameraX ImageProxy 原始平面，高性能）

直接把 CameraX 三个 plane 的原始 buffer 拼接发送，`row_stride` / `pixel_stride` 如实上报，服务端负责去 padding 和转色。

```kotlin
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicLong

class Yuv420FrameAnalyzer(
    private val socket: DetectSocket,
) : ImageAnalysis.Analyzer {

    private val frameId = AtomicLong(0)

    override fun analyze(image: ImageProxy) {
        try {
            if (!socket.isOpen) return

            val payload = ByteArrayOutputStream()
            val planesMeta = JSONArray()
            var offset = 0

            for (plane in image.planes) {
                val buffer = plane.buffer.duplicate()
                val bytes = ByteArray(buffer.remaining())
                buffer.get(bytes)
                payload.write(bytes)

                planesMeta.put(JSONObject().apply {
                    put("offset", offset)
                    put("size", bytes.size)
                    put("row_stride", plane.rowStride)
                    put("pixel_stride", plane.pixelStride)
                })
                offset += bytes.size
            }

            val header = JSONObject().apply {
                put("frame_id", frameId.incrementAndGet())
                put("format", "yuv420")
                put("width", image.width)
                put("height", image.height)
                put("rotation", image.imageInfo.rotationDegrees)
                put("planes", planesMeta)   // 顺序必须是 Y、U、V
            }
            socket.sendFrame(FrameCodec.build(header, payload.toByteArray()))
        } finally {
            image.close()
        }
    }
}
```

关键点：

- `planes` 顺序必须是 **Y、U、V**，和 `image.planes[0/1/2]` 一致。
- 不要自己去掉 CameraX plane 的 padding，直接传原始 buffer + 真实 `row_stride`。
- `pixelStride == 2`（交错 UV）也直接传，服务端按 `pixel_stride` 抽取有效像素。

## 绑定 CameraX

```kotlin
import androidx.camera.core.*
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat

fun startCamera(
    context: android.content.Context,
    lifecycleOwner: androidx.lifecycle.LifecycleOwner,
    analyzer: ImageAnalysis.Analyzer,
) {
    val future = ProcessCameraProvider.getInstance(context)
    future.addListener({
        val provider = future.get()

        val analysis = ImageAnalysis.Builder()
            .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST) // 只保留最新帧
            .build()
            .also {
                it.setAnalyzer(ContextCompat.getMainExecutor(context), analyzer)
            }

        provider.unbindAll()
        provider.bindToLifecycle(
            lifecycleOwner,
            CameraSelector.DEFAULT_BACK_CAMERA,
            analysis,
        )
    }, ContextCompat.getMainExecutor(context))
}
```

`STRATEGY_KEEP_ONLY_LATEST` 可以减少 Android 采集侧积压；服务端同样不会缓存忙碌期间到达的
图像，只接受处理器空闲时到达的第一帧。

## 解析服务端返回

服务端每帧回传一条 JSON 文本：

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
      "box": { "x1": 10.2, "y1": 15.4, "x2": 200.8, "y2": 260.1 }
    }
  ]
}
```

Android 侧解析：

```kotlin
import org.json.JSONObject

data class Box(val x1: Float, val y1: Float, val x2: Float, val y2: Float)
data class Detection(val classId: Int, val className: String, val confidence: Float, val box: Box)

fun parseDetections(text: String): List<Detection> {
    val obj = JSONObject(text)
    if (obj.optString("type") == "error") return emptyList()   // 错误消息

    val arr = obj.optJSONArray("detections") ?: return emptyList()
    return (0 until arr.length()).map { i ->
        val d = arr.getJSONObject(i)
        val b = d.getJSONObject("box")
        Detection(
            classId = d.getInt("class_id"),
            className = d.getString("class_name"),
            confidence = d.getDouble("confidence").toFloat(),
            box = Box(
                b.getDouble("x1").toFloat(), b.getDouble("y1").toFloat(),
                b.getDouble("x2").toFloat(), b.getDouble("y2").toFloat(),
            ),
        )
    }
}
```

**坐标系说明**：检测框坐标基于服务端**解码并旋转后**的图像。也就是说，如果你传了 `rotation: 90`，那么框坐标对应的就是旋转后的“正立”图像尺寸（宽高互换后），在 UI 叠加时需要按这个尺寸做等比缩放到 PreviewView。

## 错误消息

```json
{ "type": "error", "frame_id": 12, "message": "Realtime inference failed" }
```

连接建立后如果模型 / 版本不存在，服务端会先回一条错误再关闭连接：

```json
{ "type": "error", "message": "Model hit-yolo26s version 9.9 not found" }
```

Android 侧在 `onMessage` 里先判断 `type == "error"`，再决定是否重连或提示用户。

## 性能与稳定性建议

- **控制帧率**：移动端建议 8~15 FPS。CameraX 用 `STRATEGY_KEEP_ONLY_LATEST` 后，多余帧会自动丢弃，无需手动限流。
- **优先免编码**：对功耗 / 延迟敏感时用 framed YUV420，省掉 JPEG 编码。
- **务必 `image.close()`**：`analyze` 结束不关闭 ImageProxy 会导致后续拿不到帧、画面卡死。
- **保活**：OkHttp 设置 `pingInterval`，`readTimeout` 设为 0（长连接）。
- **断线重连**：`onFailure` / `onClosed` 里做指数退避重连，重连时可复用同一个 `model_name` / `version`。
- **网络**：同一 WebSocket 连接建立后模型版本固定，切换模型需重建连接。
- **明文流量**：局域网 / 内网用 `ws://` 记得开 `usesCleartextTraffic`；公网建议在服务端前置反代做 `wss://`。

## 用电脑先验证服务端

在写 Android 之前，可以先用项目自带的 Python 客户端确认服务端和模型正常：

```bash
python scripts/websocket_camera_client.py \
  --model-name hit-yolo26s \
  --host <服务器IP> \
  --fps 12 \
  --show
```

跑通后，再用上面的 Android 代码接入即可。协议细节和更多帧格式（NV21 等）见 [`WEBSOCKET_CLIENT_README.md`](WEBSOCKET_CLIENT_README.md)。
