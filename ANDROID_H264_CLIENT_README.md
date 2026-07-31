# Android H264 WebSocket 客户端接入说明

本文档面向 Android 客户端开发者，说明如何使用 `MediaCodec` 将摄像头画面编码为
H264，通过 OkHttp WebSocket 发送到 `yolo-general-service`，并接收 YOLO 检测结果。

本文只描述 H264 接入。JPEG、NV21、CameraX `YUV_420_888` 接入见：

- [`ANDROID_CAMERA_README.md`](ANDROID_CAMERA_README.md)
- [`WEBSOCKET_CLIENT_README.md`](WEBSOCKET_CLIENT_README.md)

Python 版 Android H264 协议模拟器见：

- [`scripts/websocket_h264_client.py`](scripts/websocket_h264_client.py)

## 1. 接入目标

Android 客户端需要完成以下流程：

```text
Camera2 / CameraX
        ↓
MediaCodec video/avc 编码
        ↓
取得 SPS/PPS codec-config 和 H264 Access Unit
        ↓
封装 YGS1 WebSocket binary message
        ↓
yolo-general-service 解码并执行 YOLO
        ↓
接收带 frame_id 的 JSON 检测结果
        ↓
在 PreviewView / SurfaceView 上绘制检测框
```

服务端 H264 解码是**有状态的**：同一条 WebSocket 连接上的 SPS/PPS、关键帧和后续
P 帧必须保持顺序，不能将不同编码器实例或不同摄像头的码流混入同一连接。

## 2. 联调前需要向服务端确认的信息

Android 开发开始前，应取得一张实际环境配置表：

| 配置项 | 示例 | 说明 |
| --- | --- | --- |
| WebSocket scheme | `ws` | 生产环境通常使用 `wss`。 |
| 主机 | `192.168.1.100` | 服务器 IP 或域名。 |
| 端口 | `9999` | 使用反向代理时可能是 `443`。 |
| 路径 | `/ws/webcam` | 当前服务端固定路径。 |
| `model_name` | `sdu-household-circuit-switch-base-yolo26s` | 必填。 |
| `version` | `0.0` 或不传 | 不传时连接建立时选择最新版本。 |
| `conf` | `0.4` | 可选，范围 `0~1`。 |
| `iou` | `0.6` | 可选，范围 `0~1`。 |
| `imgsz` | `640` | 可选，影响 CPU 推理速度。 |
| `max_det` | `50` | 可选，单帧最大检测数。 |
| 鉴权 | 无 / Token / Header | 当前应用代码本身未实现鉴权；如有反向代理鉴权需另行说明。 |
| 推荐输入 | `1280x720 @ 5~10 FPS` | 初次联调建议从 `640x360 @ 5 FPS` 开始。 |

## 3. WebSocket 连接地址

最小连接地址：

```text
ws://<HOST>:9999/ws/webcam?model_name=<MODEL_NAME>
```

完整示例：

```text
ws://192.168.1.100:9999/ws/webcam
  ?model_name=sdu-household-circuit-switch-base-yolo26s
  &version=0.0
  &conf=0.4
  &iou=0.6
  &imgsz=640
  &max_det=50
```

同一条连接建立后，模型版本和推理参数固定。修改参数需要断开并创建新连接。

### 3.1 Kotlin URL 构造

```kotlin
import android.net.Uri

fun buildYoloWebSocketUrl(
    scheme: String,
    host: String,
    port: Int,
    modelName: String,
    version: String? = null,
    conf: Float? = null,
    iou: Float? = null,
    imgsz: Int? = null,
    maxDet: Int? = null,
): String {
    return Uri.Builder()
        .scheme(scheme)
        .encodedAuthority("$host:$port")
        .path("/ws/webcam")
        .appendQueryParameter("model_name", modelName)
        .apply {
            version?.let { appendQueryParameter("version", it) }
            conf?.let { appendQueryParameter("conf", it.toString()) }
            iou?.let { appendQueryParameter("iou", it.toString()) }
            imgsz?.let { appendQueryParameter("imgsz", it.toString()) }
            maxDet?.let { appendQueryParameter("max_det", it.toString()) }
        }
        .build()
        .toString()
}
```

## 4. Android 工程依赖

示例使用 OkHttp WebSocket。版本应与现有 Android 工程统一；以下 API 兼容 OkHttp 4.x。

```kotlin
dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0")

    // 如果应用使用 CameraX 显示预览，可按项目当前版本引入：
    val cameraxVersion = "<PROJECT_CAMERAX_VERSION>"
    implementation("androidx.camera:camera-camera2:$cameraxVersion")
    implementation("androidx.camera:camera-lifecycle:$cameraxVersion")
    implementation("androidx.camera:camera-view:$cameraxVersion")
}
```

H264 编码使用 Android Framework 自带的 `android.media.MediaCodec`，不需要额外编解码库。

## 5. Manifest 与网络安全

```xml
<uses-permission android:name="android.permission.CAMERA" />
<uses-permission android:name="android.permission.INTERNET" />
```

测试环境如果使用明文 `ws://`，Android 9 及以上需要允许明文流量。简单联调可使用：

```xml
<application
    android:usesCleartextTraffic="true"
    ... />
```

生产环境建议使用 `wss://`，或者用 Network Security Config 只对指定测试域名/IP 放行
明文流量，不建议长期全局允许明文网络。

## 6. H264 编码建议

建议的初始配置：

| 编码项 | 推荐值 |
| --- | --- |
| MIME | `video/avc` |
| 分辨率 | 首次 `640x360`，稳定后 `1280x720` |
| 帧率 | 首次 `5 FPS`，稳定后 `8~10 FPS` |
| 码率 | 720p 建议从 `2~4 Mbps` 开始 |
| GOP | 1 秒左右 |
| B 帧 | 关闭 |
| 输入模式 | 性能优先使用 `COLOR_FormatSurface` |
| NAL 格式 | 优先 Annex-B |

编码器示例：

```kotlin
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Bundle
import android.view.Surface

fun createAvcEncoder(
    width: Int,
    height: Int,
    fps: Int,
    bitrate: Int,
): Pair<MediaCodec, Surface> {
    val format = MediaFormat.createVideoFormat(
        MediaFormat.MIMETYPE_VIDEO_AVC,
        width,
        height,
    ).apply {
        setInteger(
            MediaFormat.KEY_COLOR_FORMAT,
            MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface,
        )
        setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
        setInteger(MediaFormat.KEY_FRAME_RATE, fps)
        setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
    }

    val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
    codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
    val inputSurface = codec.createInputSurface()
    codec.start()
    return codec to inputSurface
}

fun requestKeyFrame(codec: MediaCodec) {
    codec.setParameters(Bundle().apply {
        putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0)
    })
}
```

推荐将编码器输入 `Surface` 加入 Camera2 capture session，与预览 `Surface` 同时输出：

```text
Camera2 CaptureSession
    ├── Preview Surface
    └── MediaCodec input Surface
```

如果现有应用必须使用 CameraX `ImageAnalysis`，也可以把 `YUV_420_888` 转换后送入
MediaCodec ByteBuffer 输入，但需要处理设备相关的颜色格式、stride 和额外拷贝，性能与兼容性
通常不如 Surface 输入方案。首次 H264 接入建议优先使用 Camera2 + MediaCodec Surface。

## 7. YGS1 二进制协议

每条 WebSocket binary message 的结构：

```text
+----------------+------------------------+-------------------+------------------+
| 4 bytes YGS1   | 4 bytes header length  | JSON header       | H264 payload     |
| ASCII magic    | unsigned big-endian    | UTF-8 bytes       | binary bytes     |
+----------------+------------------------+-------------------+------------------+
```

注意：

- Header 长度是大端 32 位无符号整数。
- 一条普通消息应携带一个完整 H264 Access Unit。
- codec-config 消息通常只包含 SPS/PPS，不会返回检测结果。
- WebSocket 必须发送 binary message，不能发送 Base64 文本。

## 8. H264 Header 定义

普通帧：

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

SPS/PPS codec-config：

```json
{
  "format": "h264",
  "mime": "video/avc",
  "frame_id": 0,
  "pts_us": 0,
  "rotation": 90,
  "key_frame": false,
  "codec_config": true,
  "nal_format": "annexb"
}
```

字段说明：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `format` | 是 | 推荐固定为 `h264`；服务端也接受 `avc`、`video/avc`。 |
| `mime` | 建议 | 固定为 `video/avc`。 |
| `frame_id` | 是 | 普通帧递增编号；codec-config 建议为 `0`。 |
| `pts_us` | 是 | `MediaCodec.BufferInfo.presentationTimeUs`。 |
| `rotation` | 是 | 顺时针 `0/90/180/270`。 |
| `key_frame` | 是 | `BUFFER_FLAG_KEY_FRAME` 时为 `true`。 |
| `codec_config` | 是 | `BUFFER_FLAG_CODEC_CONFIG` 时为 `true`。 |
| `nal_format` | 是 | 推荐 `annexb`，也支持 `avcc` / `length_prefixed`。 |
| `nal_length_size` | AVCC 时 | NAL 长度字段字节数，通常为 `4`。 |

## 9. Kotlin 协议封包

```kotlin
import java.nio.ByteBuffer
import java.nio.ByteOrder
import okhttp3.WebSocket
import okio.ByteString.Companion.toByteString
import org.json.JSONObject

object H264WireProtocol {
    private val magic = byteArrayOf(
        'Y'.code.toByte(),
        'G'.code.toByte(),
        'S'.code.toByte(),
        '1'.code.toByte(),
    )

    fun buildMessage(
        frameId: Long,
        ptsUs: Long,
        rotation: Int,
        keyFrame: Boolean,
        codecConfig: Boolean,
        nalFormat: String,
        payload: ByteArray,
        nalLengthSize: Int = 4,
    ): ByteArray {
        val header = JSONObject().apply {
            put("format", "h264")
            put("mime", "video/avc")
            put("frame_id", frameId)
            put("pts_us", ptsUs)
            put("rotation", rotation)
            put("key_frame", keyFrame)
            put("codec_config", codecConfig)
            put("nal_format", nalFormat)
            if (nalFormat == "avcc" || nalFormat == "length_prefixed") {
                put("nal_length_size", nalLengthSize)
            }
        }

        val headerBytes = header.toString().toByteArray(Charsets.UTF_8)
        return ByteBuffer.allocate(8 + headerBytes.size + payload.size)
            .order(ByteOrder.BIG_ENDIAN)
            .put(magic)
            .putInt(headerBytes.size)
            .put(headerBytes)
            .put(payload)
            .array()
    }

    fun send(webSocket: WebSocket, message: ByteArray): Boolean {
        return webSocket.send(message.toByteString())
    }
}
```

## 10. 正确读取 MediaCodec 输出

必须严格使用 `BufferInfo.offset` 和 `BufferInfo.size`：

```kotlin
fun copyCodecOutput(
    outputBuffer: ByteBuffer,
    info: MediaCodec.BufferInfo,
): ByteArray {
    val duplicate = outputBuffer.duplicate()
    duplicate.position(info.offset)
    duplicate.limit(info.offset + info.size)
    return ByteArray(info.size).also { duplicate.get(it) }
}
```

标志位：

```kotlin
val isCodecConfig =
    info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0

val isKeyFrame =
    info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0

val isEndOfStream =
    info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
```

不要直接读取整个 `outputBuffer.capacity()`，也不要忽略 `offset`。

## 11. SPS/PPS codec-config

### 11.1 为什么必须缓存

MediaCodec 通常只在编码器启动或格式变化时输出一次 SPS/PPS。WebSocket 可能晚于编码器建立，
也可能在编码器仍运行时断线重连，因此 Android 必须在内存中缓存最近一次 codec-config。

每次发生以下事件时都需要重发 codec-config：

- WebSocket 首次连接成功。
- WebSocket 断线重连成功。
- MediaCodec 输出新的 codec-config。
- 编码分辨率、profile 或 level 发生变化。

### 11.2 从 output format 读取 CSD

MediaCodec 通知 `INFO_OUTPUT_FORMAT_CHANGED` 时，可以读取 `csd-0` / `csd-1`：

```kotlin
fun copyByteBuffer(buffer: ByteBuffer?): ByteArray? {
    if (buffer == null) return null
    val duplicate = buffer.duplicate()
    return ByteArray(duplicate.remaining()).also { duplicate.get(it) }
}

fun ensureAnnexBStartCode(data: ByteArray): ByteArray {
    val hasFourByteStartCode =
        data.size >= 4 &&
            data[0] == 0.toByte() &&
            data[1] == 0.toByte() &&
            data[2] == 0.toByte() &&
            data[3] == 1.toByte()
    val hasThreeByteStartCode =
        data.size >= 3 &&
            data[0] == 0.toByte() &&
            data[1] == 0.toByte() &&
            data[2] == 1.toByte()

    if (hasFourByteStartCode || hasThreeByteStartCode) return data
    return byteArrayOf(0, 0, 0, 1) + data
}

fun buildAnnexBCodecConfig(format: MediaFormat): ByteArray? {
    val sps = copyByteBuffer(format.getByteBuffer("csd-0"))
    val pps = copyByteBuffer(format.getByteBuffer("csd-1"))
    if (sps == null && pps == null) return null

    return buildList {
        sps?.let { add(ensureAnnexBStartCode(it)) }
        pps?.let { add(ensureAnnexBStartCode(it)) }
    }.fold(ByteArray(0)) { result, bytes -> result + bytes }
}
```

部分设备会将 SPS/PPS 放在一个 `csd-0` 中，或者通过
`BUFFER_FLAG_CODEC_CONFIG` 的 output buffer 输出。客户端应同时支持这两种来源，以实际
设备输出为准。

不要直接把 AVCDecoderConfigurationRecord（通常第一个字节为 `0x01` 的 avcC record）
作为 Annex-B SPS/PPS 发送。应提取 SPS/PPS NAL 并添加 start code，或直接使用编码器输出的
Annex-B codec-config buffer。

## 12. Annex-B 与 AVCC

### 12.1 Annex-B

NAL 前带 start code：

```text
00 00 00 01 67 ...   SPS
00 00 00 01 68 ...   PPS
00 00 00 01 65 ...   IDR
```

Header：

```json
{"nal_format":"annexb"}
```

### 12.2 AVCC / length-prefixed

每个 NAL 前是长度字段：

```text
00 00 00 19 <25 bytes NAL>
```

Header：

```json
{
  "nal_format": "avcc",
  "nal_length_size": 4
}
```

服务端可以把 AVCC Access Unit 转为 Annex-B，但 Android 端必须准确声明格式。不要把
length-prefixed payload 标成 `annexb`。

简单识别 Annex-B：

```kotlin
fun isAnnexB(data: ByteArray): Boolean {
    return data.size >= 4 &&
        data[0] == 0.toByte() &&
        data[1] == 0.toByte() &&
        (
            data[2] == 1.toByte() ||
                (data[2] == 0.toByte() && data[3] == 1.toByte())
        )
}
```

正式接入前应在至少一台目标 Android 设备上打印首个 codec-config、首个关键帧前 16 字节，
确认实际输出格式。

## 13. frame_id、PTS 与旋转元数据

`frame_id` 应在输入编码器时生成，并通过 PTS 与编码输出对应。示例：

```kotlin
data class InputFrameMetadata(
    val frameId: Long,
    val rotation: Int,
)

private val metadataByPtsUs = java.util.concurrent.ConcurrentHashMap<Long, InputFrameMetadata>()

fun registerInputFrame(frameId: Long, ptsUs: Long, rotation: Int) {
    metadataByPtsUs[ptsUs] = InputFrameMetadata(frameId, rotation)
}

fun metadataForOutput(info: MediaCodec.BufferInfo): InputFrameMetadata? {
    return metadataByPtsUs.remove(info.presentationTimeUs)
}
```

使用 Surface 输入时，应用可能无法精确控制每一帧 PTS。可以使用编码输出的
`presentationTimeUs` 作为唯一键，在编码输出时分配递增 `frame_id`；此时 `frame_id` 表示
编码输出顺序，而不是 CameraX `ImageProxy` 编号，同样可以满足服务端结果关联。

旋转角度使用顺时针：

```text
0 / 90 / 180 / 270
```

CameraX 场景通常可使用：

```kotlin
val rotation = imageProxy.imageInfo.rotationDegrees
```

Camera2 场景需要根据 sensor orientation、display rotation 和前后摄像头方向计算，并确保
发送值代表“服务端还需要顺时针旋转多少度才能得到正立画面”。

## 14. OkHttp WebSocket 客户端

```kotlin
import java.util.concurrent.TimeUnit
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString

class YoloH264WebSocketClient(
    private val url: String,
    private val listener: Listener,
) {
    interface Listener {
        fun onConnected()
        fun onDetectionJson(text: String)
        fun onDisconnected(code: Int, reason: String)
        fun onFailure(error: Throwable)
    }

    private val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var webSocket: WebSocket? = null

    @Volatile
    private var connected = false

    @Volatile
    private var latestCodecConfig: ByteArray? = null

    @Volatile
    private var rotation: Int = 0

    fun connect(rotation: Int) {
        this.rotation = rotation
        webSocket?.cancel()
        webSocket = client.newWebSocket(
            Request.Builder().url(url).build(),
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    connected = true
                    latestCodecConfig?.let {
                        sendCodecConfigInternal(webSocket, it, this@YoloH264WebSocketClient.rotation)
                    }
                    listener.onConnected()
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    listener.onDetectionJson(text)
                }

                override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                    // 当前服务端检测结果使用 JSON text message。
                }

                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    webSocket.close(code, reason)
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    connected = false
                    listener.onDisconnected(code, reason)
                }

                override fun onFailure(
                    webSocket: WebSocket,
                    error: Throwable,
                    response: Response?,
                ) {
                    connected = false
                    listener.onFailure(error)
                }
            },
        )
    }

    @Synchronized
    fun updateCodecConfig(payload: ByteArray, rotation: Int) {
        latestCodecConfig = payload.copyOf()
        this.rotation = rotation
        val socket = webSocket
        if (connected && socket != null) {
            sendCodecConfigInternal(socket, payload, rotation)
        }
    }

    @Synchronized
    fun sendAccessUnit(
        payload: ByteArray,
        frameId: Long,
        ptsUs: Long,
        rotation: Int,
        keyFrame: Boolean,
        nalFormat: String,
    ): Boolean {
        val socket = webSocket ?: return false
        if (!connected) return false

        val message = H264WireProtocol.buildMessage(
            frameId = frameId,
            ptsUs = ptsUs,
            rotation = rotation,
            keyFrame = keyFrame,
            codecConfig = false,
            nalFormat = nalFormat,
            payload = payload,
        )
        return H264WireProtocol.send(socket, message)
    }

    private fun sendCodecConfigInternal(
        socket: WebSocket,
        payload: ByteArray,
        rotation: Int,
    ): Boolean {
        val message = H264WireProtocol.buildMessage(
            frameId = 0,
            ptsUs = 0,
            rotation = rotation,
            keyFrame = false,
            codecConfig = true,
            nalFormat = "annexb",
            payload = payload,
        )
        return H264WireProtocol.send(socket, message)
    }

    fun queueSize(): Long = webSocket?.queueSize() ?: 0L

    fun close() {
        connected = false
        webSocket?.close(1000, "client closed")
        webSocket = null
    }
}
```

## 15. MediaCodec 输出发送示例

下面示例展示输出 drain 的核心逻辑。实际项目应放在专用线程中，不能阻塞主线程。

```kotlin
fun drainEncoder(
    codec: MediaCodec,
    socketClient: YoloH264WebSocketClient,
    currentRotation: () -> Int,
) {
    val info = MediaCodec.BufferInfo()
    var nextFrameId = 1L

    while (!Thread.currentThread().isInterrupted) {
        when (val outputIndex = codec.dequeueOutputBuffer(info, 10_000)) {
            MediaCodec.INFO_TRY_AGAIN_LATER -> Unit

            MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                val config = buildAnnexBCodecConfig(codec.outputFormat)
                if (config != null) {
                    socketClient.updateCodecConfig(config, currentRotation())
                }
            }

            else -> if (outputIndex >= 0) {
                val outputBuffer = codec.getOutputBuffer(outputIndex)
                if (outputBuffer != null && info.size > 0) {
                    val payload = copyCodecOutput(outputBuffer, info)
                    val isCodecConfig =
                        info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                    val isKeyFrame =
                        info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0

                    if (isCodecConfig) {
                        // 如果该 buffer 已确认是 Annex-B SPS/PPS，可直接缓存。
                        socketClient.updateCodecConfig(payload, currentRotation())
                    } else {
                        val nalFormat = if (isAnnexB(payload)) "annexb" else "avcc"
                        socketClient.sendAccessUnit(
                            payload = payload,
                            frameId = nextFrameId++,
                            ptsUs = info.presentationTimeUs,
                            rotation = currentRotation(),
                            keyFrame = isKeyFrame,
                            nalFormat = nalFormat,
                        )
                    }
                }

                codec.releaseOutputBuffer(outputIndex, false)

                if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) {
                    return
                }
            }
        }
    }
}
```

如果设备输出的非 Annex-B 数据不是 4 字节长度前缀 AVCC，必须根据设备输出调整
`nal_length_size`，不能仅凭“不带 start code”就永久假定为 4 字节 AVCC。联调阶段应记录
前几个 output buffer 的十六进制头部并用真实设备验证。

## 16. 发送顺序与状态机

正常启动：

```text
创建编码器
    ↓
取得并缓存 SPS/PPS
    ↓
建立 WebSocket
    ↓
onOpen 中发送 SPS/PPS codec-config
    ↓
等待/请求关键帧
    ↓
发送关键帧
    ↓
按编码顺序发送后续 Access Unit
```

WebSocket 早于 codec-config 建立时：

```text
WebSocket onOpen
    ↓
等待 MediaCodec 输出 codec-config
    ↓
立即发送 codec-config
    ↓
发送关键帧和后续帧
```

断线重连：

```text
停止向旧 WebSocket 发送
    ↓
建立新 WebSocket
    ↓
重发缓存的 SPS/PPS
    ↓
调用 requestKeyFrame(codec)
    ↓
丢弃关键帧之前的输出
    ↓
从关键帧恢复发送
```

关键要求：**重连后不能直接从普通 P 帧继续发送。**

## 17. H264 流控与丢帧规则

JPEG/YUV 每帧独立，可以任意丢帧；H264 P 帧依赖之前的参考帧，不能随意删除某一个已经
编码的 P 帧后继续发送后续 P 帧。

### 17.1 推荐策略

1. 从编码输入端把帧率控制在服务端可处理范围，例如 `5~10 FPS`。
2. MediaCodec 输出的 Access Unit 按顺序发送，不随意跳过中间 P 帧。
3. 服务端仍会连续解码 H264，但 YOLO 忙碌期间产生的已解码图像会直接丢弃，不进入等待队列，
   因此检测响应可能跳过部分 `frame_id`。
4. Android UI 应以最新收到的检测结果为准，不要求每个发送帧都有响应。

### 17.2 发生网络拥塞时

可以监控：

```kotlin
val queuedBytes = socketClient.queueSize()
```

当发送队列持续超过业务设定阈值时，不建议从 GOP 中间随机丢弃 P 帧。建议：

```text
暂停发送当前 GOP
    ↓
清理业务侧待发送队列
    ↓
requestKeyFrame(codec)
    ↓
等待新关键帧
    ↓
必要时重发 SPS/PPS
    ↓
从新关键帧恢复
```

测试脚本采用“发送一帧、等待同 frame_id 结果、再发送下一帧”的 lock-step 模式，适合
协议验收。Android 实时 Surface 编码不应阻塞 MediaCodec drain 线程等待每一帧推理结果，
而应降低源帧率并异步接收可能稀疏的检测结果。

## 18. 服务端返回格式

成功响应为 WebSocket text message：

```json
{
  "frame_id": 12,
  "model": "sdu-household-circuit-switch-base-yolo26s_v0_0_1fd22c6d",
  "model_name": "sdu-household-circuit-switch-base-yolo26s",
  "version": "0.0",
  "detections": [
    {
      "class_id": 0,
      "class_name": "switch",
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

错误响应：

```json
{
  "type": "error",
  "frame_id": 12,
  "message": "H.264 decode failed: ..."
}
```

连接级错误可能没有 `frame_id`：

```json
{
  "type": "error",
  "message": "Model xxx not found"
}
```

## 19. Kotlin 响应解析

```kotlin
import org.json.JSONObject

data class DetectionBox(
    val x1: Float,
    val y1: Float,
    val x2: Float,
    val y2: Float,
)

data class Detection(
    val classId: Int,
    val className: String,
    val confidence: Float,
    val box: DetectionBox,
)

data class DetectionResult(
    val frameId: Long,
    val model: String,
    val modelName: String,
    val version: String,
    val detections: List<Detection>,
)

fun parseDetectionResult(text: String): DetectionResult {
    val root = JSONObject(text)
    if (root.optString("type") == "error") {
        error(root.optString("message", "Unknown server error"))
    }

    val array = root.optJSONArray("detections")
    val detections = buildList {
        if (array != null) {
            for (index in 0 until array.length()) {
                val item = array.getJSONObject(index)
                val box = item.getJSONObject("box")
                add(
                    Detection(
                        classId = item.getInt("class_id"),
                        className = item.getString("class_name"),
                        confidence = item.getDouble("confidence").toFloat(),
                        box = DetectionBox(
                            x1 = box.getDouble("x1").toFloat(),
                            y1 = box.getDouble("y1").toFloat(),
                            x2 = box.getDouble("x2").toFloat(),
                            y2 = box.getDouble("y2").toFloat(),
                        ),
                    )
                )
            }
        }
    }

    return DetectionResult(
        frameId = root.getLong("frame_id"),
        model = root.getString("model"),
        modelName = root.getString("model_name"),
        version = root.getString("version"),
        detections = detections,
    )
}
```

## 20. 检测框坐标与旋转

服务端执行顺序：

```text
H264 解码为 BGR
    ↓
按照 header.rotation 旋转
    ↓
YOLO 推理
    ↓
返回旋转后图像坐标系中的检测框
```

因此：

- `rotation=0/180` 时，推理图像宽高与编码尺寸一致。
- `rotation=90/270` 时，推理图像宽高互换。
- UI 叠加时要根据 PreviewView 的缩放模式处理 letterbox/crop。
- 前置摄像头如果预览做了镜像，检测框也需要在 UI 层做水平镜像映射；服务端不会自动处理
  前置摄像头预览镜像。

简单的 FIT_CENTER 映射：

```kotlin
fun mapX(x: Float, imageWidth: Float, viewWidth: Float, scale: Float, offsetX: Float): Float {
    return x * scale + offsetX
}

fun mapY(y: Float, imageHeight: Float, viewHeight: Float, scale: Float, offsetY: Float): Float {
    return y * scale + offsetY
}
```

实际项目应根据 `PreviewView.ScaleType` 统一计算 `scale`、`offsetX`、`offsetY`。

## 21. 生命周期与线程建议

- MediaCodec drain 使用独立 `HandlerThread`、Executor 或 Coroutine dispatcher。
- 不在主线程执行 ByteBuffer 拷贝和 WebSocket 大包发送。
- Activity/Fragment 停止时按顺序关闭 Camera、编码器和 WebSocket。
- 每个 `MediaCodec` output buffer 必须调用 `releaseOutputBuffer()`。
- 使用 CameraX `ImageAnalysis` 时，每个 `ImageProxy` 必须调用 `close()`。
- WebSocket 回调不要直接更新非主线程安全的 View，应切换到主线程。
- 重连任务要可取消，避免页面退出后仍不断重连。

建议关闭顺序：

```text
停止 Camera capture
    ↓
通知 MediaCodec EOS（如需要）
    ↓
停止 drain 线程
    ↓
codec.stop() / codec.release()
    ↓
关闭 WebSocket
```

## 22. 重连策略

建议指数退避：

```text
1s → 2s → 4s → 8s → 15s → 30s
```

成功连接并稳定运行一段时间后重置退避计数。

重连成功后的必要动作：

1. 发送缓存的 SPS/PPS。
2. 请求编码器产生关键帧。
3. 丢弃关键帧之前的普通输出帧。
4. 从关键帧开始恢复发送。

如果服务端返回模型不存在或 URL 参数无效，不应无限重连，应提示配置错误。

## 23. 日志要求

联调阶段 Android 建议记录：

```text
WebSocket URL（敏感 Token 需要脱敏）
连接/断开/失败原因
编码器名称、profile、level、分辨率、帧率、码率
output format 与 csd-0/csd-1 大小
codec-config 大小和前 16 字节
每个 Access Unit 的 frame_id、PTS、size、keyFrame、nalFormat
WebSocket queueSize
服务端返回 frame_id、检测数和错误消息
```

不要在生产日志中打印完整 H264 payload。

## 24. 本地协议模拟器

在服务端接入 Android 前，可以先用项目自带 Python 脚本验证服务器：

```bash
python scripts/websocket_h264_client.py \
  --host <SERVER_IP> \
  --port 9999 \
  --model-name <MODEL_NAME> \
  --source synthetic \
  --width 640 \
  --height 360 \
  --frames 10 \
  --fps 5 \
  --result-timeout 60
```

成功时：

```text
[send] codec_config 1/1 ...
[recv] frame=1 ...
...
[done] all H.264 frames were acknowledged by the server
```

如果 Python 模拟器成功而 Android 失败，优先比较：

- YGS1 header 长度和大小端。
- SPS/PPS 内容。
- `nal_format` 是否与 payload 一致。
- 是否从关键帧开始。
- `BufferInfo.offset/size` 是否正确使用。
- WebSocket 是否发送 binary message。

## 25. 服务端预期日志

服务端成功收到 Android H264 后应出现：

```text
Realtime client connected
Realtime H.264 decoder initialized
Realtime H.264 decoded
Realtime detect response
```

常见错误：

### `H.264 input requires PyAV`

服务端没有在实际启动使用的 Python 环境中安装 PyAV。

### `H.264 decode failed: Invalid data found when processing input`

检查：

- 是否先发送 SPS/PPS。
- SPS/PPS 是否为有效 NAL，而不是未经解析的 avcC record。
- `nal_format` 是否写错。
- 是否漏掉关键帧。
- 是否从 GOP 中间随机丢弃了 P 帧。

### 第一帧等待时间很长

首次请求可能包含模型加载和预热。联调阶段 `result-timeout` 建议设为 `60 秒`，性能统计应
忽略第一帧，观察后续稳定帧。

### 服务端只返回部分 frame_id

这是允许的。服务端会解码连续码流，但 YOLO 忙碌期间产生的已解码图像会直接丢弃；当发送
速度高于推理速度时，中间帧不会执行 YOLO。Android 应显示最新返回结果，不要假设每个输入
帧都有响应。

## 26. 联调验收清单

### 基础连接

- [ ] WebSocket 可以成功握手。
- [ ] `model_name`、端口和路径正确。
- [ ] `ws/wss` 与网络安全配置一致。
- [ ] 云安全组、防火墙、VPN 或反向代理已放行。

### 编码与协议

- [ ] 编码器 MIME 是 `video/avc`。
- [ ] SPS/PPS 已缓存并在连接后发送。
- [ ] 第一帧是关键帧。
- [ ] 普通消息是一条完整 Access Unit。
- [ ] `nal_format` 与真实 payload 一致。
- [ ] 正确使用 `BufferInfo.offset/size/presentationTimeUs/flags`。
- [ ] WebSocket 发送 binary message。

### 结果与坐标

- [ ] 收到带 `frame_id` 的检测结果。
- [ ] `rotation=0/90/180/270` 均验证通过。
- [ ] Preview 缩放、裁切和镜像后的框位置正确。
- [ ] 错误 JSON 可以正常解析并展示。

### 重连与稳定性

- [ ] 断线后按退避策略重连。
- [ ] 重连后重发 SPS/PPS。
- [ ] 重连后请求并等待关键帧。
- [ ] 不从 GOP 中间随机丢弃 P 帧。
- [ ] 连续运行 30 分钟无明显内存增长。
- [ ] MediaCodec buffer、ImageProxy 和线程均正确释放。

### 性能

- [ ] 从 `640x360 @ 5 FPS` 开始验证。
- [ ] 再逐步提升至 `1280x720 @ 8~10 FPS`。
- [ ] WebSocket queueSize 不持续增长。
- [ ] 服务端稳定帧 `decode_ms`、`yolo_ms` 满足目标帧率。

## 27. 推荐联调顺序

```text
1. Python 模拟器连接服务端成功
2. Android 只建立 WebSocket，不启动编码
3. Android 发送缓存 SPS/PPS
4. Android 发送单个关键帧
5. Android 低帧率连续发送 10 帧
6. 验证 rotation 和检测框
7. 验证断线重连
8. 提升到目标分辨率和帧率
9. 进行 30 分钟稳定性测试
```

完成以上步骤后，再接入业务 UI、自动重连、前后台生命周期和正式 WSS/鉴权。
