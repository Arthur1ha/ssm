# SSM 设备标识

本文件约定设备寻址；任务、运行和会话 ID 使用各自接口的字段。

| 字段 | 含义 | 示例 | 使用位置 |
| --- | --- | --- | --- |
| `device_id` | 整机或连接 | `esp32_desk`、`go2` | 整机 status/location topic、Card 设备归属 |
| `unit_id` | 可寻址的智能体或传感输入，通常为 `{device_id}_{unit}` | `esp32_desk_led`、`esp32_desk_light`、`go2` | 单元 topic、payload 自标识、设备 URL、能力索引 |
| `parent_id` | manifest/card 中指向父 `device_id` 的引用 | `esp32_desk` | 子单元继承整机在线状态和位置 |

- 单单元设备的 `device_id` 与 `unit_id` 可以相同。
- 整机 topic 使用 `device_id`；单元 topic 与 payload 自标识使用 `unit_id`。格式见 [topics.md](topics.md)。
- 传感输入只发布 state/event；只有智能体进入 CardRegistry。
- `name` 只用于显示，`tags` / `agent_type` 用于分类，均不参与寻址；不得从名称推断类型。
- 不使用 `slug`，不以 `agent` / `agent_id` 代替 payload 的 `unit_id`。过程事件中的 `agent_id` 表示执行或发言角色，不是设备寻址字段。
