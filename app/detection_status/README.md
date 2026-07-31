# YOLO 检测状态规则

该目录用于根据业务模型及其目标检测结果，向 WebSocket 实时检测响应中追加可选的
`status` 字段。

## 返回原则

- 模型没有注册状态规则：响应保持原样，不返回 `status`。
- 模型注册了规则但没有任何规则命中：响应保持原样，不返回 `status`。
- 有规则命中：只返回第一个命中的状态。
- 状态包含 `status_id`、`status_name`、`status_description`。

命中后的响应会增加：

```json
{
  "status": {
    "status_id": "ready",
    "status_name": "准备完成",
    "status_description": "目标组合满足准备条件"
  }
}
```

## 添加模型规则

每个模型必须在 `app/detection_status/models/` 下使用独立的 `.py` 文件注册规则。复制
`_template.py` 并改成不以下划线开头的文件名，例如：

```text
app/detection_status/models/sdu_household_circuit_switch_base_yolo26s.py
```

示例：

```python
from collections.abc import Sequence

from app.detection_status.conditions import count_detections
from app.detection_status.registry import register_model_statuses
from app.detection_status.types import Detection, DetectionStatusRule

MODEL_NAME = "sdu-household-circuit-switch-base-yolo26s"


def matches_ready(detections: Sequence[Detection]) -> bool:
    return (
        count_detections(detections, class_name="switch", min_confidence=0.6) >= 1
        and count_detections(detections, class_name="base") >= 1
    )


register_model_statuses(
    MODEL_NAME,
    [
        DetectionStatusRule(
            status_id="ready",
            status_name="准备完成",
            status_description="同时检测到开关和底座",
            matcher=matches_ready,
        ),
    ],
)
```

应用启动时会自动加载 `models/` 下所有不以下划线开头的 Python 模块，不需要修改集中注册表。
同一模型的规则按照列表顺序判断，因此更具体、优先级更高的组合条件应放在前面。

规则函数可以检查类别名称、类别 ID、置信度、目标数量或任意目标组合。辅助函数
`count_detections()` 可用于常见的数量和置信度判断；复杂业务可以直接遍历 `detections`。

## 当前已注册模型

- `sdu-household-circuit-switch-base-yolo26s.py`：水平/竖直安装判断，2 秒窗口内累计 3 次正确才返回正确，否则窗口结束返回错误。
- `sdu-household-circuit-electroprobe-yolo26s.py`：`electrified` 和 `safe` 即时返回。
- `sdu-household-circuit-cb-yolo26s.py`：空气开关即时返回；上下方线序在 2 秒窗口内累计 3 次正确才返回正确，窗口结束未达到条件返回错误。
- `sdu-edu-cut-yolo26s.py`：工件和控制器即时返回；显示器归零即时返回，显示器未归零在 2 秒内未出现归零结果后返回。
- `jcet-ar-yolo26s.py`：机械臂、面板已加锁、面板未加锁状态即时返回。

2 秒状态是连接级状态：每条 WebSocket 连接有自己的计时器和计数器，不同客户端之间不会共享状态。计时需要在窗口内继续收到帧；如果客户端停止发送帧，服务端不会凭空产生延迟状态消息。
