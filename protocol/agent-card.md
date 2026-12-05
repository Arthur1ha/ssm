# SSM Agent Card v1

Card 声明智能体的静态身份、能力与界面绑定，通过 MQTT retained 发布；消息格式见 [topics.md](topics.md)，设备标识见 [identifiers.md](identifiers.md)。完整字段类型见 [schema.py](../cloud/cards/schema.py)，接入校验见 [registry.py](../cloud/cards/registry.py)。SSM 当前不提供 A2A 协议服务。

## 卡片与读取

| 字段 | 约束 |
| --- | --- |
| `card_schema_version` | 必填，整数 `1`；缺失或未知版本拒绝，不覆盖上一张有效卡 |
| `version` | 必填非空字符串，表示智能体或固件版本 |
| `unit_id/device_id/name/description/agent_type` | 必填非空字符串 |
| `transport` | 必填；`kind=mqtt` 需 `task_topic`，`kind=http` 需同源 `/api/` 的 `endpoint` |
| `skills` | 必填数组，可为空；每项含 `id/name/description/tags/params_schema/invoke.action` |
| `tags/services/state_machine/modes/telemetry/widgets/suggestions` | 可选，缺失按空集合处理 |

- Card 不含 `online/state/training_capabilities`。Registry 分别保存卡片、在线状态与物理状态，`/api/devices` 和 SSE 合成读取快照。
- `GET /api/devices/{unit_id}/agent` 返回原始静态 Card；未发现时返回 404。
- PWA 端点必须是同源 `/api/` 路径。`invoke.transport` 可覆盖单技能传输；服务令牌仅允许发送至经校验的本设备内部端点。
- Card 只描述能力，身份、权限及实时执行门禁由服务端校验。

## 状态机

`state_machine.regions` 是唯一拓扑，`primary_region` 指向主区域；实时值来自状态流。区域含 `id/label/state_field/states/transitions/views`；不在根层复制状态、转换或画布布局。

| 声明 | 语义 |
| --- | --- |
| `parent:{region,state}` | 区域激活前提；引用须有效且无环 |
| `retain_when_inactive` | 未激活时保留最近观测，不授予操作资格 |
| 转换 `src/dst/trigger/label` | 必填；两端须属于本区域；供教导引用的转换须有稳定 `id` |
| 转换 `action/params` | 要派发的动作及参数；无 `action` 为自动反馈边，不派发命令 |
| 区域 `available_actions_field/blocked_actions_field` | 绑定实时可用动作列表及阻止原因；转换 `availability_key` 缺省取 `action` |
| `required_actor/available_only/safety` | 权限提示、仅可用时显示、独立安全入口；均不替代服务端权限校验 |
| `execution_field/last_execution_field` | 绑定当前请求与最近终态；接单不表示物理完成 |
| `freshness_field/connection_field` | 绑定反馈有效性及设备连接；无效时限制对应普通操作 |
| 转换 `completion` | 真实完成依据；`unavailable` 不可作为自动串联步骤 |
| `trigger_condition` | 简述事件及必要条件，仅供显示；缺失依次回退 `event_label/guard_label` 和动作标签 |
| `views` | 预览类型限 `light_ring/robot_pose/image/generic`；图片为同源绝对路径 |

- 当前态须有 MQTT 在线、所需设备连接和已同步的有效快照；断流、离线或同步中不以缓存高亮当前态。版本合并规则见 [状态快照](topics.md#状态快照)。
- 选择、拖放和编辑不派发动作；明确执行请求才派发。请求受理不点亮目标姿态。
- 可编排技能须同时声明 `composable=true` 和转换的 `composable_skill/skill_id/action/completion=task_result/completion_state`，接入时交叉校验；执行后按 `completion_state` 检查下一步。
- 灯仅声明 `OFF/ON/BLINKING`；命令及参数见 [灯任务](topics.md#灯任务)。Go2 声明连接、活动、生活、身体区域；姿态未知为 `body_state=null`，不新增未知姿态节点。

## 控件与原生控制

- `widgets` 支持 `connection/video/map`；未知类型或字段无效的项跳过。连接控件需 `status_endpoint/connect_action/disconnect_action`，视频与地图需同源 `endpoint`。
- `states=[]` 表示所有状态；`placement=media|controls`，`order` 控制顺序，`visible=false` 隐藏显示。连接控件隐藏仍保留自动连接逻辑。
- `state_field` 缺省绑定主区域；`enabled_when` 为字段到标量或标量数组的 AND 匹配，不执行表达式。`requires_connection/preview_only` 分别约束连接及当前态预览。
- `modes[]` 含 `id/label/options/get/set_action`，可用 `state_field` 绑定实时值并优先于初始化 GET；切换经 `/api/commands/{unit_id}` 校验管理员及允许值。模式不代表当前物理状态。
- 原生按钮由认证入口标记 `direct_control`，按确切动作及参数执行，不加载教导或合并教导默认值。浏览器、模型及内部 Header 均不能声明该标记；权限、目标代次、账本与设备门禁照常校验。
- 持续移动通过转换 `velocity_control={action,prepare_action,stop_action,params_schema,directions}` 声明方向及速度，标记 `training_disabled=true`。每个手势使用新 `controller_id`、递增 `sequence`；停止先到也须退役该 ID，旧帧不得恢复控制。`superseded_velocity` 仅丢弃旧帧，`velocity_controller_closed` 终止续传。
- 区域 `prepare_action:{via,action}` 要求先确认准备姿态再执行后续动作。Go2 使用原生 `StopMove`；停止、取消任务与停止探索分别处理，清理成功不表示真实停稳。

## 教导与事件

`GET /api/devices/{unit_id}/training` 按 Card 的区域和技能派生目录，不回灌 Card。教导是创建或修改行为与响应策略的统一入口，定义和请求结构见 [models.py](../cloud/agents/common/training/models.py)，目录及许可见 [catalog.py](../cloud/agents/common/training/catalog.py)。

- 行为的执行定义在有序 `steps` 与完整行为 `graph` 中二选一。一个行为只有一个 ID、版本和启用/加载状态；不能将完整图的多条转换分别保存为独立教导。
- 图结构为 `{entry,terminals,nodes,transitions}`；节点 `{id,field,value}` 引用 Card 状态，节点身份与实时设备姿态不同，同一姿态可以用于不同起点或结束点。转换 `{id,source,target,trigger,conditions,steps}` 引用已有动作转换及参数；同一步 `transition_ids` 是合法源状态备选，不是执行顺序。
- 行为的可调用属性由后端确定，作者不填写 `reusable`。行为顶层不绑定启动事件、语义情境或情绪；图定义的 `steps=[]`，`origins` 与 `graph` 同级。外部响应策略只启动整个行为，不指定内部路线。每条内部转换按自己的事件及准入条件决定是否执行；`trigger=null` 表示到达源节点后继续，非空表示等待新鲜事件。已消费事件不能再次推进后继转换；启动事件至多用于入口转换一次。多条同时满足时拒绝歧义，不按数组先后选择。
- `entry` 指定起点，真实状态须满足起点约束；`terminals` 指定完成节点，空数组允许长期事件响应。到达终点才表示整图完成，一条转换完成不等于整图完成。等待不持续占用动作任务；在途或未知动作结果仍按原任务处理，不能借等待释放未知停止的占用。无事件的自动闭环不允许。
- 事件按目录中的来源与参数独立校验，不受动作事件白名单限制；动作仍按合法源状态、参数及执行门禁校验。图内支持已声明感知、设备及同伴事件；定时事件用于外部响应策略启动行为，不作为内部转换触发。
- 保存须管理员 Cookie、CSRF、确切 ID/版本及能力指纹；保存、执行器加载、物理完成分别确认。版本或能力失配需重新确认，不自动改写、启用旧记录。
- 能力校验仅接受当前目录的确切指纹，不生成或接受历史能力兼容目录。名称、健康状态和展示元数据不进入执行指纹。
- 启动事件在首步前校验；准入后不要求人、物或原条件持续存在。每步仍复核行为与策略版本、权限、目标代次、连接、租约和实际状态；失败或未知回执阻止后续派发。
- 活动图只匹配当前节点的有效内部转换；命中后本次事件不再启动全局规则，未匹配才交给原全局事件处理。停止和新目标取消优先。等待恢复仍复核原目标、行为及启动规则的确切版本、授权和连接归属；过期事件、失效运行及历史回执不能恢复旧动作，重启不重放动作。
- 状态/参数变化只来自已接受的实时前后快照；首次同步、retained、心跳和旧连接消息不触发。首次实时快照若归属当前服务启动后新建的确切灯任务，且观测输出与原任务有效参数一致，可与已有快照比较产生变化事件；历史任务不适用。动作阶段必须来自原任务真实回执，接单或传输成功不等于开始或完成。
- 同一自动联动链再次要求同设备执行相同动作和相同有效参数时阻止重复派发；用户明确编排的重复步骤仍保留。

| 事件 | 条件与证据 |
| --- | --- |
| `sensor.sound_detected` | `where:{detected:true}` |
| `sensor.light_changed` | `where:{level}`，使用边缘真实分档 |
| `vision.person_presence` | 新鲜人物观察；不证明身份 |
| `vision.owner_recognized/vision.stranger_recognized` | `where:{recognized:true}`；唯一有效人脸比对，登记匹配分至少 80；有效未匹配才是陌生人，错误不算 |
| `vision.target_presence` | `where:{target,detected:true}`；`target` 为去首尾空白的 1–200 字符可见物体描述，不逐物注册事件 |
| `vision.hand_gesture/vision.body_posture` | `where:{gesture}` / `where:{posture}`，枚举以当前 Card 为准；至少两个不同新鲜帧确认，持续动作去重，未知不当作解除 |
| `device.state_changed` | `where:{source_unit_id,state_field,value}` |
| `device.parameter_changed` | `where:{source_unit_id,parameter,color或brightness}` |
| `device.action_started/device.action_completed` | `where:{source_unit_id,action,color?,params?}`；`action` 为精确单值，不支持数组或 OR |
| `peer.message` | 原始普通消息；回复、游戏协议及传输回执不再触发 |
| `system.timer` | 见下表；源为云端 `system`，不注册虚拟设备 |

视觉事件保留原 `ts/source_frame_id/camera_session_id`，超过 5 秒、重复帧、旧连接或跨目标结果不能启动执行。语义感知帧字段见 `perception/vision.py::CameraFrame`；高清取图使用 `timestamp_source=request_start` 标记请求起点，不能声称相机提供了曝光时间。同一图片内容不产生新的帧身份或续期时间；高清源不可用时不隐式降为视频帧。人物身份不能由外观、自述或历史补全；人类姿态不写入机器狗身体状态。临时识别故障不改能力指纹。

跨设备来源及状态、动作须由同空间 Card 校验。颜色类别由真实 RGB 按目录 `color_matching` 派生；不能相信事件自报颜色，不能在同一条件混用类别与精确 RGB，存量精确值不自动改写。

| 定时 `where` | 格式 |
| --- | --- |
| 每天 | `{kind:"daily",time:"HH:mm",timezone:"Asia/Shanghai"}` |
| 一次 | `{kind:"once",at:"YYYY-MM-DDTHH:mm",timezone:"Asia/Shanghai"}`，保存时须在未来 |
| 延时 | `{kind:"delay",minutes:正数,timezone:"Asia/Shanghai"}`，从当前版本提交生效时计时 |

时区缺省上海，显式持久化；夏令时歧义时间拒绝，每日规则跳过歧义日。发生绑定确切设备、配置 ID/版本及 `due_at`，先持久领取再投递，同次不重发；停机错过或超过到期 5 秒未准入不补做，修改、禁用、删除撤销旧计划。投递状态不表示动作完成。

## 响应策略与可复用行为

行为独立保存，各步业务参数完整；只在用户显式应用或响应策略选中时执行，不充当普通动作的全局约束或默认参数。策略按 `teaching_id` 引用行为，不复制或改写行为参数；多个策略可以引用同一行为，行为保存后所有引用自动跟随最新内容，无需逐个确认更新。候选 `revision` 是后端在读取、保存与选择时解析的当前行为版本，不固定旧版本；禁用、删除或能力不匹配的行为仍不可执行。删除策略保留行为。

策略定义为 `{trigger,mode,instructions,candidates:[{teaching_id,revision,conditions,situation}]}`，完整请求见 [responses/models.py](../cloud/agents/common/training/responses/models.py)。

| `mode` | 选择规则 |
| --- | --- |
| `fixed` | 仅一个候选 |
| `conditions` | 按目录状态字段及 `eq/in` 筛选；须唯一满足，未知或歧义返回信息不足 |
| `agent` | 原设备 Graph 按当次可信事实选择；单候选也允许不行动 |

选择结果为 `select/skip/insufficient_information`。同一事件复用已登记选择，执行中断不重新抽选；命中策略不回退其他自动动作。本次运行保留选中时的确切行为版本，每步复核策略及该行为版本，行为修改不能续发旧运行或自动重做动作；首个物理步骤还须校验事件期限。最新行为尚未加载时等待加载，不回退旧内容；未知结果查询原任务，不换候选重做。文字偏好不是观察或权限。

统一教导草案包含 `behaviors` 与 `policies` 两组变更，至少一组非空。行为变更以草案内唯一 `key` 标识；策略候选用 `behavior_key` 引用本草案的行为，或以互斥的 `teaching_id/revision` 引用已保存行为。后端在预览、确认时解析候选当前 ID/版本并复核对象，原子保存全部变更；行为更新目标仍按 `expected_revision` 防止覆盖并发修改，任何对象或引用失效均不部分提交。只教一个动作可以只创建行为；增加事件响应可以只创建引用已有行为的策略。草案预览分别列出行为与策略的 `before/after`，一次确认回执分别返回两组已保存对象。

当前教导存储版本为 `3`。旧版本教导和草案不读取、不迁移、不接受确认，不从旧参数绑定、展示分组或情绪映射恢复执行。

## 配置与执行接口

模型工具 `list_training` 默认返回分页索引；完整参数以 [ListTraining](../cloud/agents/common/training/tools.py) schema 为准。`details=true` 按确切对象、转换或事件 ID 读取详情；`context_page` 标记内容层级、分页总数和剩余页。当前页未列出不表示对象不存在，索引不替代执行器对完整定义、能力指纹及权限的复核。HTTP 读取接口继续返回其当前完整投影。

读请求使用 Cookie 会话；下表配置写入均要求管理员 Cookie 和 CSRF，版本冲突拒绝。配置写入不派发物理动作；更新沿既有设备作用域 `training.updated` SSE 通知。

| 接口 | 请求及结果约束 |
| --- | --- |
| `POST /api/training/proposals` | `TeachingProposalRequest`；浏览器附本次 `user_text`，内部调用由认证上下文绑定用户原话；创建组合草案，不执行动作 |
| `GET /api/training/proposals`、`GET /api/training/proposals/{proposal_id}` | 返回当前会话组合草案及各行为、策略的精确变更；旧草案不可恢复 |
| `POST /api/training/proposals/{proposal_id}/confirm` | `expected_revision=0/capability_hash`；逐对象复核草案内预期版本后原子保存；返回 `saved/behaviors/policies/proposal_id/cursor`，不表示加载或物理完成 |
| `POST /api/training/board/save` | `VisualBehaviorSaveRequest`；同 `save_id` 同内容复用回执，换内容拒绝；只保存纯行为，保存后分别报告加载状态 |
| 完整行为保存 | `definition.graph` 保存整图，只有一组 `teaching_id/expected_revision`；`layout` 仅存布局，不携带执行权限 |
| `PATCH /api/training/{teaching_id}/parameters` | `expected_revision/capability_hash` 及步骤业务参数；不改动作、步骤顺序或响应策略 |
| `DELETE /api/training/{teaching_id}` | `expected_revision/capability_hash`；递增版本并保留历史，立即撤销后续准入，不伪造在途动作停止 |
| `GET /api/devices/{unit_id}/response-policies` | 返回策略和 Card 派生目录 |
| `POST /api/response-policies/save` | `unit_id/policy_id?/expected_revision/capability_hash/name/desired_status/definition`；拒绝可证明重叠的启用策略 |
| `DELETE /api/response-policies/{policy_id}` | `unit_id/expected_revision/capability_hash`；撤销策略，保留引用行为 |
| `POST /api/response-policies/preview` | `unit_id/capability_hash/definition/context_text`；返回 `simulation=true/executed=false`，模拟上下文不得进入真实执行 |
| `POST /api/commands/{unit_id}`，`action=run_behavior` | `params={definition,capability_hash,name}` 及 `request_id`；启动确切定义，同 ID 读取原运行，不保存配置；图的等待与终结分别报告 |

聊天 `selection` 仅指当前查看对象；修改须确切目标及版本，新建不自动覆盖选中对象。待确认组合草案使用 `proposal_id/teaching_id/transition_id` 联合定位行为，`teaching_id` 可以是本草案预分配且尚未落库的身份；服务端按当前会话、设备、能力指纹和草案状态复核，未指定行为时须唯一匹配，拒绝歧义及跨草案身份。`behavior_draft` 仅提供未保存定义及布局，不授予执行权。已删除/禁用记录的加载回执只确认撤销；历史留存不表示生效。

## Go2 数据面

完整动作参数以当前 Card 和 [Go2 工具声明](../cloud/go2/tools/registry.py)为准；游戏规则见[游戏注册表](../cloud/peers/games/registry.py)。

| 接口或技能 | 契约 |
| --- | --- |
| `go2_move/MOVE` | `direction` 加互斥的 `distance_m`（平移 0.1–5 米）或 `angle_deg`（转向 5–180 度），可选 `speed`；不接受按 duration 推算位移；到量且停稳才返回 ok |
| `go2_navigate_coordinate/NAVIGATE_COORDINATE` | `x/y/localization_session_id`；会话可由 `catalog.bindings` 投影且不进入静态哈希；已有行为不静默重绑，失配返回 `localization_session_changed` |
| 内部 `go2_push_cargo` | `operation=assess\|approach\|push`，缺省 assess；前两者成功返回 `final=false`。绑定原货物、目的地及首次定位来源；`directional_push_attempted=true`、`confirmation=directional_move_and_stop` 且 `stop.result=ok` 仅证明推送尝试，`delivered=false`。首次观察已在目的地附近可返回 `progress=already_near_destination/motion_performed=false`，不得声称本次推动 |
| `POST /api/commands/go2`，`action=LIFE` | `params.action=request_rest\|wake\|start_explore\|stop_explore`，也接受直接 action；权限及真实状态门禁不变 |
| 视频播放 | `GET /api/go2/video/config` 读取 ICE；Cookie＋CSRF `POST /api/go2/video/offer` 提交单个 recvonly 视频 offer，返回 `{sdp,type:"answer",viewer_id}`；同样认证 `DELETE /api/go2/video/viewers/{viewer_id}` 释放。拒绝上传媒体、音频及 data channel；每会话最多 2 个、全局 4 个播放器 |
| 兼容视频 | 同源 `WS /api/go2/video/frames` 校验 Origin、Cookie 及会话有效性；每会话最多 2 个、全局 4 个连接。每帧二进制 JPEG 绘制后回复 `next` 才发送最新帧；不积压历史帧，不接受设备控制。失败降级 MJPEG/快照；隐藏、离开、断流或源连接变化释放资源 |
| 视频源诊断 | 管理员 `GET /api/go2/diagnostics/video-source` 返回源帧尺寸、时钟及协商编码；可选 `sample=true` 仅查询一次官方 `videohub/1001` 取图接口，返回取图状态与图片尺寸，不返回图片、SDP 或凭据。取图不改变视频质量设置；离线或连接变更不可返回旧证据 |
| 感知诊断 | `GET /api/go2/diagnostics/perception` 返回最近语义观察及原帧身份、模型可用性和最近触发阶段；`motion.diagnostics` 按观察 ID 返回检测数量、原始类别/分数、确认状态及关节不可用或几何未分类原因，可包含膝关节角度，不返回原始关键点；诊断与对应的 `motion.observation_frames` 使用同一原帧证据，不代表已确认的语义事件。最近触发阶段包含响应未选中的原因、候选不可用原因及当时的机器狗身体状态。`motion.observation_frames` 按观察 ID 保留各自的原帧身份、采集时间及目标代次，`fresh_by_observation` 分别表示两类观察证据的新鲜性，`fresh` 仅在连接在线且两类证据均新鲜时为 true。分支独立更新，缺少某类观察键不表示该类未知，另一类更新不能刷新其证据时间；`image` 返回识别取图来源、状态、实际像素尺寸与原帧年龄，旧观察不能当作当前事实。连接 `video` 诊断区分源帧尺寸、协商编码、接收帧率、解码前后队列深度、丢帧数量、图片等待耗时与源时钟速率比；`perception_image` 与感知诊断的 `image` 同义。时钟不相容时源 PTS 时间轴偏差为 null，该偏差不表示相机到屏幕的端到端时延 |
