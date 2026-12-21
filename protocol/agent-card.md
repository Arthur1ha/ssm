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

- Card 不含 `online/service_online/state/training_capabilities`。Registry 分别保存卡片、服务状态与物理状态，运行快照和显示名遵循[空间成员视图](topics.md#空间成员视图)。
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
- 灯仅声明 `OFF/ON/BLINKING`；命令及参数见 [灯任务](topics.md#灯任务)。Go2 基础状态机声明同级的行为、身体两个正交区域，行为值见[状态快照](topics.md#状态快照)，身体仅含 `standing/lying/sitting/moving`。连接为区域外的运行条件；身体观测不因休息而停用。姿态未知为 `body_state=null`，不新增未知姿态节点。

## 控件与原生控制

- `widgets` 支持 `connection/video/map`；未知类型或字段无效的项跳过。连接控件需 `status_endpoint/connect_action/disconnect_action`，视频与地图需同源 `endpoint`。
- `states=[]` 表示所有状态；`placement=media|controls`，`order` 控制顺序，`visible=false` 隐藏显示。连接控件隐藏仍保留自动连接逻辑。
- `state_field` 缺省绑定主区域；`enabled_when` 为字段到标量或标量数组的 AND 匹配，不执行表达式。`requires_connection/preview_only` 分别约束连接及当前态预览。
- `modes[]` 含 `id/label/options/get/set_action`，可用 `state_field` 绑定实时值并优先于初始化 GET；切换经 `/api/commands/{unit_id}` 校验管理员及允许值。模式不代表当前物理状态。
- 原生按钮由认证入口标记 `direct_control`，按确切动作及参数执行，不加载教导或合并教导默认值。浏览器、模型及内部 Header 均不能声明该标记；权限、目标代次、账本与设备门禁照常校验。
- 持续移动通过转换 `velocity_control={action,prepare_action,stop_action,params_schema,directions}` 声明方向及速度，标记 `training_disabled=true`。准备只建立移动通道及必要步态，不隐含位移或原生停止。每次连续控制使用新 `controller_id`、递增 `sequence`；停止先到也须退役该 ID，旧帧不得恢复控制。`superseded_velocity` 仅丢弃旧帧，`velocity_controller_closed` 终止续传。输入有效期与速度输出有效期分别判断，设备侧重采样不得刷新原输入期限；运动入口共享输出和停止生命周期。
- 区域 `prepare_action:{via,action}` 要求先确认准备姿态再执行后续动作。Go2 使用原生 `StopMove`；停止、取消任务与停止探索分别处理，停止请求或清理成功不表示真实停稳，也不能完成待确认的原生身体动作。同一目标、连接、定位会话、租约及运动代次内可复用仍新鲜的真实停稳证据；新动作、权属变化、取消或证据失效后须重新确认。

## 教导与事件

`GET /api/devices/{unit_id}/training` 按 Card 的区域和技能派生目录，不回灌 Card。教导是创建或修改任务编排与多动作行为的统一入口，定义和请求结构见 [models.py](../cloud/agents/common/training/models.py)，目录及许可见 [catalog.py](../cloud/agents/common/training/catalog.py)。

面向用户，独立任务的编排白板称为“任务编排”，编辑区域称为“状态机画布”，待确认组合草案称为“编排建议”，事件启动绑定称为“自动响应设置”；Card 技能与原生动作统一显示为“动作”。这些名称不改变接口字段、能力声明、可编排许可或执行语义。

- 行为的执行定义在有序 `steps` 与完整行为 `graph` 中二选一。一个行为只有一个 ID、版本和启用/加载状态；不能将完整图的多条转换分别保存为独立教导。
- 图的节点、转换和可选 `decisions` 以 [models.py](../cloud/agents/common/training/models.py) 的 `BehaviorGraph` 为准。节点引用 Card 状态，节点身份与实时设备姿态不同，同一姿态可以用于不同起点或结束点。转换引用已有动作转换及参数；同一步 `transition_ids` 是合法源状态备选，不是执行顺序。
- 教导目录的 `cloud_action=true`、`action=send_message` 为原状态上的云端通信步骤，不写入 Card，不作为基础转换或物理动作回执。其 `defaults={target,content}` 必须完整保存，目标取同空间 `event_sources` 中的同伴，正文为去首尾空白的 1–1000 字符固定文本，执行时不可覆盖。目标和消息条件独立复核，不改变设备能力指纹。成功仅表示已发信，无需等待同伴执行。会话归属见[定向消息](topics.md)。
- 行为的可调用属性由后端确定，作者不填写 `reusable`；创建或修订保存时，后端统一将 `origins` 设为 `user_delegated` 和 `agent_autonomous`，作者可省略。图的启动事件仅来自已保存图的起始位置出边，纯动作链仍由用户调用或已确认响应策略启动；执行均须运行时授权。行为顶层不绑定启动事件、语义情境或情绪；图定义的 `steps=[]`，`origins` 与 `graph` 同级。服务端从图的 `entry/entries` 出边 `trigger` 编译启动监听，`user.request` 不生成自动监听；非起始位置的事件只推进已经到达该位置的执行。图内事件是唯一触发定义，作者不能为图另写独立响应策略。每条内部转换按自己的事件及准入条件决定是否执行；`trigger=null` 表示到达源节点后自动继续；`trigger={event_id:"user.request",where:{}}` 表示等待用户明确请求当前转换，入口与内部转换均可使用；其他非空值表示等待相应新鲜事件。用户请求由认证执行入口绑定会话、目标代次和确切转换，不作为感知事件或自动响应订阅；同伴、模型与设备消息不能生成该授权。已消费事件不能再次推进后继转换；同一层内启动事件至多用于入口首次转换一次，跨层传递遵循下述行为调用语义。未声明决策的转换组多条同时满足时拒绝歧义，不按数组先后选择。
- 图内决策按精确 `source/trigger` 绑定同源转换组，选择模式沿用下文的固定、条件、智能三种语义。转换的 `conditions` 始终为硬准入条件；`instructions` 与分支 `situation` 只允许智能模式使用，不构成观察或权限。视觉类智能选择可由原角色 Graph 调用 Card 已声明的画面观察能力，以原生 Tool 回执补充当次情境；观察不能授予权限、确认身份或证明物理完成。智能选择仍从本组可用转换中选择，不能新增动作或改写参数；观察与选择绑定原运行、目标代次、配置版本及设备连接，同次选择恢复时复用原结果，不重新抽选。不行动或信息不足结束本次响应，不表示设备物理状态变化。决策完成后、发布和执行前仍复核原目标、版本及连接归属。
- 转换的执行内容在动作 `steps` 与行为引用 `behavior` 中二选一。引用按 `teaching_id` 指向同设备、同空间的已保存行为，不复制定义；进入子行为时解析当前可用版本，本次调用保留该确切版本。当次仍有效的调用事件可传入子行为默认入口，仅供首次转换匹配；保留原事件时间，不作为新外部启动，未匹配及后续等待仍须新的相应事件。子行为入口与调用源、完成状态与调用目标须相容，循环引用拒绝。`completion=return` 在子行为真实完成后返回调用目标并继续外层，`finish` 结束本次响应；执行中、失败或结果未知不能按完成返回或派发后续动作。父子共用原运行及其检查点，父链只能由服务端生成，浏览器、模型与内部 HTTP Header 不能声明；每步复核全部活动父层的版本、调用关系、授权及根响应策略，失效运行不能借进入或退出子行为恢复执行。
- 图运行结果的 `root_teaching_id/root_revision` 标识根行为，`behavior_path` 按外到内列出 `{teaching_id,revision,node_id,transition_id}`。路径只定位流程位置，不替代真实设备状态或动作完成回执。
- `entry` 为手动启动默认起点，`entries` 声明额外起始位置，其出边事件与默认起点统一编译；起点必须存在、不是终点，真实状态须满足所选起点约束。`terminals` 指定完成节点，空数组允许长期事件响应。到达终点或完成声明 `completion=finish` 的原生动作转换表示本图终结，失败与未知仍按真实回执报告；普通转换完成不等于整图完成。原生转换缺省 `completion=continue`，`finish` 在动作真实完成并确认目标状态后结束本图，子图仍按原调用的返回方式处理。相同前后状态可使用同一节点自循环。等待不持续占用动作任务；在途或未知动作结果仍按原任务处理，不能借等待释放未知停止的占用。未被等待事件或完成出口截断的自动闭环不允许。
- 有限闪烁须有真实完成回执及新鲜的 Card 合法恢复状态，才能完成本步骤或继续后续动作；接受、执行中、结果未知、仅请求成功或未观测到恢复状态均保留原任务结果，不续发动作。图中连接有限闪烁与后续动作的 `BLINKING` 位置可表示该动作完成后的流程位置，物理状态仍以恢复观察为准；后续从真实状态解析同动作、同参数及相同 Card 契约的合法转换，回执记录实际转换 ID。持续闪烁沿用启动后持续运行的语义。
- 事件按目录中的来源与参数独立校验，不受动作事件白名单限制；动作仍按合法源状态、参数及执行门禁校验。图内支持已声明感知、设备及同伴事件；`system.timer` 仅允许出现在图的起始位置，由编译的确切策略身份与版本驱动首转换；同一起始位置可有其他不同事件分支。定时首转换的行为仅允许作为根图启动，不能被调用为内部定时等待。
- 保存须管理员 Cookie、CSRF、确切 ID/版本及能力指纹；保存、执行器加载、物理完成分别确认。版本或能力失配需重新确认，不自动改写、启用旧记录。
- 能力校验仅接受当前目录的确切指纹，不生成或接受历史能力兼容目录。名称、健康状态和展示元数据不进入执行指纹；云端 `device.execution` 事件扩展及其来源对象目录不改变设备执行指纹，其来源、对象和阶段在配置及准入时独立复核。
- 启动事件在首步前校验；首个物理动作准入后不要求人、物或原条件持续存在。每步仍复核行为与策略版本、权限、目标代次、连接、租约和实际状态；失败或未知回执阻止后续派发。
- 活动图先匹配最深活动子层当前节点的有效内部转换；未处理时，只沿活动父链逐级查找已配置的父层转换，全部未匹配才交给原全局事件处理。子层命中后的不行动、信息不足或歧义也属于本层处理，不同时触发父层或全局规则；同一事件至多消费一次。只有等待中的子层可以由父层已配置响应退出，在途或结果未知不能借上冒释放占用。停止和新目标取消优先。等待恢复仍复核原目标、全部活动行为及启动规则的确切版本、授权和连接归属；过期事件、失效运行及历史回执不能恢复旧动作，重启不重放动作。
- 状态/参数变化只来自已接受的实时前后快照；首次同步、retained、心跳和旧连接消息不触发。首次实时快照若归属当前服务启动后新建的确切灯任务，且观测输出与原任务有效参数一致，可与已有快照比较产生变化事件；历史任务不适用。动作阶段必须来自原任务真实回执，接单或传输成功不等于开始或完成。
- 同一自动联动链再次要求同设备执行相同动作和相同有效参数时阻止重复派发；执行过程联动也按同设备、同对象保留因果身份，不能借开始或终结阶段在物理动作前无限相互启动。用户明确编排的重复步骤及依次调用仍保留。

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
| `device.execution` | `where:{source_unit_id,execution_kind,execution_id,phase}`；对象来自当前 `event_sources[].executions`，类型及阶段枚举见 [events.py](../cloud/agents/common/training/events.py) |
| `peer.message` | `where:{source_unit_id,content?}` 匹配原始普通消息。省略正文匹配该来源任意普通消息，提供时按发送正文精确匹配。回复、游戏协议及传输回执不再触发。 |
| `system.timer` | 见下表；源为云端 `system`，不注册虚拟设备 |

视觉事件保留原 `ts/source_frame_id/camera_session_id`；超过 5 秒、重复帧、旧连接或跨目标结果不能准入新的响应。已及时准入的视觉智能响应可在原事件期限内完成一次观察与选择，不更新原事件或图像时间；首个物理动作派发前，服务端仍须确认原目标、运行、配置和连接有效，且同一观察来源具有 5 秒内的新鲜连续感知。观察丢失、连接替换、目标更新或原期限到期使未派发选择失效，后续新帧不能恢复它；观察或选择失败、超时、结果未知均不派发依赖动作。语义感知帧字段见 `perception/vision.py::CameraFrame`；高清取图使用 `timestamp_source=request_start` 标记请求起点，不能声称相机提供了曝光时间。同一图片内容不产生新的帧身份或续期时间；高清源不可用时不隐式降为视频帧。人物身份不能由外观、自述或历史补全；人类姿态不写入机器狗身体状态。临时识别故障不改能力指纹。

跨设备来源及状态、动作须由同空间 Card 校验。执行过程来源对象仅包含同空间设备已启用的行为库对象及具有有效主图的任务白板；任务使用 `board_id`，行为使用 `teaching_id`，基础转换编排及白板内部主图不重复作为独立行为列出。来源目录的每个行为/任务对象携带 `unit_id/space_id`，名称只作展示，查询及引用须保留设备归属，改名或更新沿对象 ID 引用；删除、禁用或能力失效后不能继续准入。来源对象投影不授予执行权限。

`device.execution` 是统一执行过程事件，阶段是参数：`started` 表示已通过执行校验并进入流程，`ended` 表示本对象正常终结，`failed` 表示明确失败，`cancelled` 表示已确认取消。接收请求、排队、保存、加载、模型发言及单步工具回执不能单独证明整个对象开始或结束；等待、超时或结果未知不产生终结阶段。若存在在途物理动作，停止尚未确认时不能发布已取消。子行为与外层任务分别绑定自身的对象及运行，子行为结束不替代外层任务结束。

事件由原执行器发布；`values` 除对象类型、ID 和阶段外，包含 `revision`（本次对象版本）、`teaching_id/teaching_revision`（实际执行定义）、`run_id/root_run_id`，嵌套调用可附 `parent_run_id`，信封 `source_request_id` 等于本次 `run_id`。任务的对象版本是白板版本，行为的对象版本是教导版本；事件保留实际执行版本，不因对象更新改写历史结果。同一运行的开始及终结阶段各至多发布一次，重复回执、恢复检查点和重启不补发旧阶段。沿用事件新鲜度、原目标代次、因果链与重复效果检查，不能用新的事件或运行 ID 重做未知动作。事件只负责启动接收设备已确认的响应，仍受接收设备的权限、让位及真实执行门禁限制。

颜色类别由真实 RGB 按目录 `color_matching` 派生；不能相信事件自报颜色，不能在同一条件混用类别与精确 RGB，存量精确值不自动改写。

| 定时 `where` | 格式 |
| --- | --- |
| 每天 | `{kind:"daily",time:"HH:mm",timezone:"Asia/Shanghai"}` |
| 一次 | `{kind:"once",at:"YYYY-MM-DDTHH:mm",timezone:"Asia/Shanghai"}`，保存时须在未来 |
| 延时 | `{kind:"delay",minutes:正数,timezone:"Asia/Shanghai"}`，从当前版本提交生效时计时 |

时区缺省上海，显式持久化；夏令时歧义时间拒绝，每日规则跳过歧义日。发生绑定确切设备、配置 ID/版本及 `due_at`，先持久领取再投递，同次不重发；停机错过或超过到期 5 秒未准入不补做，修改、禁用、删除撤销旧计划。投递状态不表示动作完成。

## 响应策略与可复用行为

行为是可复用的多动作执行单元，定义可为动作链或含内部状态、等待与分支的图，各步业务参数完整；单个原生动作直接保存在白板图转换的 `steps` 中，不创建独立行为。一个步骤的多个合法源状态候选以及动作前后状态不计为多个动作。行为名称使用简短的描述性用途名称，优先沿用用户称呼；动作清单、顺序、参数和结束方式属于说明及执行定义。行为独立保存，可由用户显式应用，也可被一个或多个白板转换引用，不充当普通动作的全局约束或默认参数。图的响应策略是后端从根图起始事件编译的执行投影，图内选择仍由对应 `graph.decisions` 定义；纯动作链沿用独立响应策略。策略按 `teaching_id` 引用行为，不复制或改写行为参数；多个策略可以引用同一行为，行为保存后所有引用自动跟随最新内容，无需逐个确认更新。候选 `revision` 是后端在读取、保存与选择时解析的当前行为版本，不固定旧版本；禁用、删除或能力不匹配的行为仍不可执行。删除策略保留行为。

策略定义与候选完整结构见 [responses/models.py](../cloud/agents/common/training/responses/models.py)，草案与保存后的策略共用选择规则。图候选的可选 `entry_node` 仅能引用该图的 `entry/entries`，普通动作链不允许指定；未指定时使用默认入口。同一行为的不同入口只允许在条件选择中作为不同候选，并按行为 ID 与入口联合去重；智能选择仍要求候选行为 ID 唯一，模型不能自行声明入口。`instructions` 与候选 `situation` 是仅供智能选择使用的额外文字偏好，其他模式留空；不构成观察或权限。

| `mode` | 选择规则 |
| --- | --- |
| `fixed` | 仅一个候选 |
| `conditions` | 按目录状态字段及 `eq/in` 筛选；须唯一满足，未知或歧义返回信息不足 |
| `agent` | 原设备 Graph 按当次可信事实选择；单候选也允许不行动 |

选择结果为 `select/skip/insufficient_information`。同一事件复用已登记选择，执行中断不重新抽选；命中策略不回退其他自动动作。本次运行保留选中时的确切行为版本与入口，入口仅由服务端从确切策略候选绑定，浏览器、模型及内部 Header 不能声明执行入口；每步复核策略、行为版本及原入口，不能根据后来的状态换到另一候选。外部入口只在没有活动图时启动，不能抢占或并行启动另一个阶段；活动图仍按当前阶段和父子事件语义继续。行为修改不能续发旧运行或自动重做动作，首个物理步骤还须校验事件期限。最新行为尚未加载时等待加载，不回退旧内容；未知结果查询原任务，不换候选重做。公开选择与图结果中的 `entry_node` 只标识选定流程起点，不表示设备物理状态。文字偏好不是观察或权限。

统一教导草案包含 `behaviors`、`policies` 与 `boards`，至少一组非空；`boards` 直接提交白板主图及内部启动绑定，结构见 [models.py](../cloud/agents/common/training/models.py) 的 `TeachingBoardEdit`，与白板保存共用校验与事务。行为变更以草案内唯一 `key` 标识；策略候选用 `behavior_key` 引用本草案的行为，或以互斥的 `teaching_id/revision` 引用已保存行为。后端在预览、确认时解析候选当前 ID/版本并复核对象，原子保存全部变更；行为更新目标仍按 `expected_revision` 防止覆盖并发修改，任何对象或引用失效均不部分提交。单动作不进入 `behaviors`；事件响应通过白板编排提交。白板主图的转换可在 `behavior` 中以互斥的 `behavior_key` 或 `teaching_id` 引用本草案新建行为或已保存行为；局部 key 在预览和确认时由后端解析，保存及执行定义只含 `teaching_id`。草案预览分别列出三组对象的 `before/after`，白板内部主图与启动绑定的变更附服务端 `board_id`，不作为独立行为或策略展示；一次确认返回三组确切保存对象。修订保留已分配的对象身份与原版本，白板、主图及启动绑定任一冲突均不部分保存。

白板按用户任务组织：一个任务对应一块白板，以完整状态机统一保存状态、事件分支、事件后的决策、动作及完成状态。独立触发、独立完成且没有流程依赖的响应默认属于不同任务；同一次执行中的等待、分支与循环保留在同一图中，相同设备状态可共用源节点。修改决策、增加分支或调整动作仍修改原白板，不以事件、后端策略或动作数量划分白板。编排白板按 `board_id` 保存同一设备的 `behavior_id` 主图、`policy_ids` 内部启动绑定与布局。主图由白板独立持有，普通状态转换直接保存在该图中，复合转换按原行为 ID 引用共享行为，不复制其定义。已有白板更新主图须匹配原 `behavior_id`；新白板或没有主图的白板保存时由后端新建，不能借此覆写其他共享行为。完整结构及坐标限制见 [models.py](../cloud/agents/common/training/models.py) 与 [workboards.py](../cloud/agents/common/training/workboards.py)。`owned_behavior_ids` 投影包含保留及已删除白板的主图 ID，标识白板内部资源，不作为独立行为库对象。布局不授予权限，也不能改变准入、目标代次或物理状态。

基础画布内编辑原生转换时，用户编排沿用白板保存事务，并以可选 `source_transition_id` 关联当前 Card 中可编排的原生转换，包含 Card 明确声明的可编排技能型转换。此关联只定位用户编排的显示位置，不改写 Card 的状态、动作或能力；每个原生转换独立持有主图和启动绑定，不把基础图全部默认动作合并为一个自动流程。同设备同原生转换最多一个有效关联，已有记录不能改换来源；无效或不可编排的来源，以及主图默认入口状态与原生转换的状态字段或源状态不一致时拒绝保存。关联记录在基础画布投影，不另列为用户任务白板或行为库资源；删除关联编排沿用白板撤销语义，显示恢复原生定义。

白板保存的 `behavior` 是完整主图；服务端按上述图起始事件规则编译全部监听，不接收独立 `entries` 触发定义。`entry_settings` 仅包含已有策略的 `policy_id/expected_revision/desired_status`，用于确切版本检查与保留启停状态；`response_enabled` 显式覆盖全部监听启停，省略则保留已有状态。根行为持久保留 `response_enabled`，即使当前没有起始事件也不丢失暂停。起始事件变更、移除或删除图时，旧监听由服务端求差集并原子替换、撤销；纯动作行为或仅含 `user.request` 起始事件不产生感知监听。`record.entry_policy_ids` 与 `board.policy_ids` 是服务端生成的归属投影，作者不能借其收编其他对象的策略；将无归属的纯动作链策略或旧组织引用显式保存为主图时，须提供待收编策略的确切版本；不能收编其他图或白板持有的策略。共享策略的触发、启停或目标变更仍拒绝为冲突，不能改写其他任务。图、监听与白板元数据在同一事务提交，任一失败均不部分保存；打开记录不修改存储。

白板保存校验同空间设备、当前能力指纹及策略引用。已有主图的保存不接收 `policy_removals`，监听删除仅由图定义变化派生；无主图的组织记录沿用带确切版本的 `policy_removals`，其删除与元数据更新原子提交。保存回执返回确切 `policies` 与实际撤销的 `removed_policies`。

白板的 `desired_status=enabled/removed` 标记组织资源是否保留。删除白板时，未被其他保留白板引用的独有策略按原策略版本递增为 `removed` 并保留历史；共享策略只解除本白板引用，共享子行为保留。删除白板的专属主图若没有其他保留白板、策略或行为调用引用，同一事务按原教导提交规则置为 `removed` 并保留历史；仍被引用时保留资源，不能破坏其他调用。单独移除策略不清空白板，其失效引用不可执行。删除撤销后续准入，不证明在途动作已经停止。

当前教导存储版本为 `3`。旧版本教导和草案不读取、不迁移、不接受确认，不从旧参数绑定、展示分组或情绪映射恢复执行。

## 配置与执行接口

普通决策只携带教导概览和已保存配置索引，`list_training` 成功后才向模型提供 `propose_training` 和完整编写说明。模型工具 `list_training` 默认返回分页索引，转换索引仅列可教导项；完整参数以 [ListTraining](../cloud/agents/common/training/tools.py) schema 为准。未指定 ID 时，即使 `details=true` 也只返回索引。指定确切对象、转换或事件 ID 时，仅返回所选类别及对象，忽略浏览用的 `offset/limit`；`details=true` 返回其完整详情，确切转换 ID 可读取不可教导项的属性。`context_page` 标记内容层级、查询是否限定 ID、分页总数和剩余页，`missing_ids` 按类别报告未找到的请求 ID。ID 查询中其他类别的空列表不表示该类没有对象。当前页未列出不表示对象不存在，索引不替代执行器对完整定义、能力指纹及权限的复核。HTTP 读取接口继续返回其当前完整投影。

配置存在性与执行资格分别投影：角色决策上下文与只读查询保留当前存储中未删除的行为和响应策略，不因禁用、能力指纹不符、定义失效或调用来源不符而隐去对象。行为索引包含已声明的 `origins`；已知执行限制以 `executable=false/execution_reasons` 表示，响应策略的定义有效性以 `valid/validation_reasons` 表示，启用状态仍由 `desired_status` 表示。缺少执行限制字段不表示获准执行；索引可用于读取确切定义和解释限制，不能恢复失效配置、绕过确认或替代派发时复核。当前查看对象及未保存草案仅提供指代上下文，本轮用户原话决定是否修改它们或创建独立对象。运行步骤索引保留配置查询当时的设备、空间、目录修订、已找到对象及版本、执行限制、缺失 ID 与分页范围；后续轮次沿用这些查询结论，完整定义按原步骤读取，历史查询不替代执行时复核。

读请求使用 Cookie 会话；下表配置写入均要求管理员 Cookie 和 CSRF，版本冲突拒绝。配置写入不派发物理动作；更新沿既有设备作用域 `training.updated` SSE 通知。

| 接口 | 请求及结果约束 |
| --- | --- |
| `POST /api/training/proposals` | `TeachingProposalRequest`；浏览器附本次 `user_text`，内部调用由认证上下文绑定用户原话；创建组合草案，不执行动作 |
| `GET /api/training/proposals`、`GET /api/training/proposals/{proposal_id}` | 返回当前会话组合草案及各行为、策略的精确变更；旧草案不可恢复 |
| `POST /api/training/proposals/{proposal_id}/confirm` | `expected_revision=0/capability_hash`；逐对象复核草案内预期版本后原子保存；返回 `saved/behaviors/policies/proposal_id/cursor`，不表示加载或物理完成 |
| `POST /api/training/board/save` | `VisualBehaviorSaveRequest`；同 `save_id` 同内容复用回执，换内容拒绝；只保存纯行为，保存后分别报告加载状态 |
| 完整行为保存 | `definition.graph` 保存整图，只有一组 `teaching_id/expected_revision`；`layout` 仅存布局，不携带执行权限。`layout.edges[].executionTarget` 可引用布局中的真实执行状态节点，须与最后原生步骤的 Card `dst` 相符且不同于 `completion_state`；运行图 `target`、入口及后续准入仍使用完成状态，显示节点及返回关系不产生执行步骤或物理状态 |
| `PATCH /api/training/{teaching_id}/parameters` | `expected_revision/capability_hash` 及步骤业务参数；不改动作、步骤顺序或响应策略 |
| `DELETE /api/training/{teaching_id}` | `expected_revision/capability_hash`；递增版本并保留历史，立即撤销后续准入，不伪造在途动作停止 |
| `GET /api/devices/{unit_id}/response-policies` | 返回策略和 Card 派生目录 |
| `POST /api/response-policies/save` | `unit_id/policy_id?/expected_revision/capability_hash/name/desired_status/definition`；独立写入仅用于纯动作链候选，图候选或图派生监听须编辑根图，拒绝为 `graph_policy_requires_graph_edit`；拒绝可证明重叠的启用策略 |
| `DELETE /api/response-policies/{policy_id}` | `unit_id/expected_revision/capability_hash`；独立纯动作链策略可直接撤销，图派生监听须编辑根图；保留引用行为 |
| `POST /api/response-policies/preview` | `unit_id/capability_hash/definition/context_text`；返回 `simulation=true/executed=false`，模拟上下文不得进入真实执行 |
| `GET /api/devices/{unit_id}/workboards` | 返回 `{unit_id,space_id,boards,owned_behavior_ids,cursor}`；`boards` 不含已删除白板 |
| `POST /api/training/workboards/save` | `SaveWorkboard`；主图事件统一派生监听，`entry_settings/response_enabled` 仅管理版本及启停；原子返回 `{saved:true,executed:false,board,behavior?,policies?,removed_policies?,cursor}`，无定义变更时只保存组织与布局 |
| `DELETE /api/training/workboards/{board_id}` | `DeleteWorkboard`；校验设备、版本及能力指纹，原子删除白板、独有策略及无其他引用的专属主图，保留历史和共享资源；返回 `{saved:true,executed:false,board,removed_policies?,removed_behavior?,cursor}` |
| `POST /api/commands/{unit_id}`，`action=run_behavior` | `params={teaching_id,revision}` 及 `request_id`；后端读取同设备、同空间的确切已保存版本，复核启用状态、能力与权限后正式执行，发布该行为或所属任务的执行过程事件。同 ID 读取原运行，不重发动作；不接受未保存定义，白板变更须先保存。可附 `user_transition_id` 明确请求已保存图内用户触发转换，由后端从其源状态定位执行位置；其他事件仍按原编排等待，不由手动执行伪造。续接另附 `resume_graph_run_id`，须匹配原会话、目标、确切保存版本及当前等待转换，恢复原图检查点且不重做前步；图的等待与终结分别报告 |

聊天 `selection` 仅指当前查看对象；修改须确切目标及版本，新建不自动覆盖选中对象。`{unit_id,teaching_id}` 定位整个行为，可省略 `transition_id`，包括只有行为引用、没有原生动作步骤的图。若提供 `transition_id`，其必须为当前 Card 可教导转换，且属于所选行为自身的步骤；不能用图内连线 ID 或被引用子行为的转换冒充。没有确切行为 ID 时须提供有效转换 ID，不接受只有设备或草案 ID 的空选择。待确认组合草案同时提供 `proposal_id`，`teaching_id` 可以是本草案预分配且尚未落库的身份；服务端按当前会话、设备、能力指纹、预期版本和草案状态复核，未指定行为时须按转换唯一匹配，拒绝歧义及跨草案身份。选择不授予执行权。`behavior_draft` 仅提供未保存定义及布局，不授予执行权。已删除/禁用记录的加载回执只确认撤销；历史留存不表示生效。

## Go2 数据面

完整动作参数以当前 Card 和 [Go2 工具声明](../cloud/go2/tools/registry.py)为准；游戏规则见[游戏注册表](../cloud/peers/games/registry.py)。

| 接口或技能 | 契约 |
| --- | --- |
| `go2_move/MOVE` | `direction` 加互斥的 `distance_m`（平移）或 `angle_deg`（沿指定方向的累计转角），可选 `speed`；参数范围以 Card schema 为准，不接受按 duration 推算位移；转向可在原任务内确认停稳后按有向累计残差纠偏；按里程计确认位移/转角且停稳才返回 ok，最终朝向相符不能代替指定方向的转角完成证据 |
| `go2_navigate/NAVIGATE` | 导航唯一公开技能与工具为 `go2_navigate`，`target_type` 必填，取值 `visual/location/coordinate`；完整参数与目标类型间互斥约束以 Card schema 为准。坐标会话由服务端当前快照或 `catalog.bindings` 绑定且不进入静态哈希，浏览器不能声明可信绑定；已有行为不静默重绑，失配返回 `localization_session_changed`。到达判定沿用相应执行器的既有容差与目标复核；视觉降级保留连续画面的附近判定和真实停稳，统一入口不改变各策略的精度要求。`max_advance_m` 仅表示用户限定的推进距离，到量不替代到达。回执保留 `target_type/target/task_id/arrived/stop`；地点及坐标的运动状态在 `navigation.status`，视觉保留相应完成证据。原请求通过 `request_id` 关联，内部物理任务身份保留在相应回执中；查询原任务，不换 ID 重发。策略切换沿用原目标、货物证据要求及期限 |
| `POST /api/commands/go2`，`action=NAVIGATE` | 目标参数遵循上述导航契约，全部经同一 `go2_navigate` 任务执行；归位使用 `target_type=location,target=home`。坐标请求另带输入时的 `expected_localization_session_id`，仅用于与当前服务端定位会话比较；不匹配返回冲突，匹配后由服务端绑定，不能把旧地图坐标重新解释为新地图坐标。读取导航状态、停止及地点管理保留各自接口 |
| 内部 `go2_push_cargo` | `operation=assess\|approach\|push`，缺省 assess；不论是否指定目的地，assess 只观察，approach 只接近，push 才执行接触推送；前两者成功返回 `final=false`，明确距离不能被估算静默替换。绑定原货物、目的地及首次定位来源；`directional_push_attempted=true`、`confirmation=directional_move_and_stop` 且 `stop.result=ok` 仅证明推送尝试，`delivered=false`。首次观察已在目的地附近可返回 `progress=already_near_destination/motion_performed=false`，不得声称本次推动；运动、停稳或避障恢复未知须暂停后续动作并保留原请求 |
| `go2_observe` / `go2_recognize_person` | 工具 `result` 使用共享执行结果枚举，业务状态与失败原因独立保留；观察失败不能用普通成功文本代替，成功观察保留原画面身份、采集时间及连接归属，模型推理耗时不刷新观察时间 |
| `POST /api/commands/go2`，`action=LIFE` | `params.action=request_rest\|wake\|start_explore\|stop_explore`，也接受直接 action；权限及真实状态门禁不变 |
| 视频播放 | `GET /api/go2/video/config` 读取 ICE；Cookie＋CSRF `POST /api/go2/video/offer` 提交单个 recvonly 视频 offer，返回 `{sdp,type:"answer",viewer_id}`；同样认证 `DELETE /api/go2/video/viewers/{viewer_id}` 释放。拒绝上传媒体、音频及 data channel；每会话最多 2 个、全局 4 个播放器 |
| 兼容视频 | 同源 `WS /api/go2/video/frames` 校验 Origin、Cookie 及会话有效性；每会话最多 2 个、全局 4 个连接。每帧二进制 JPEG 绘制后回复 `next` 才发送最新帧；不积压历史帧，不接受设备控制。失败降级 MJPEG/快照；隐藏、离开、断流或源连接变化释放资源 |
| 视频源诊断 | 管理员 `GET /api/go2/diagnostics/video-source` 返回源帧尺寸、时钟及协商编码；可选 `sample=true` 仅查询一次官方 `videohub/1001` 取图接口，返回取图状态与图片尺寸，不返回图片、SDP 或凭据。取图不改变视频质量设置；离线或连接变更不可返回旧证据 |
| 感知识别原帧 | 认证 `GET /api/go2/diagnostics/perception/frame` 返回已有语义观察实际使用的原图片，查询参数 `observation_id` 为 `vision.hand_gesture`（默认）或 `vision.body_posture`；不额外取图。`X-Perception-Evidence` 为 JSON，包含 `observation_id/frame/diagnostics/observation`，与返回图片使用同一帧证据；`X-Frame-Id/Source/Timestamp` 标识原帧、来源及采集时间。响应禁止缓存；原帧已淘汰、过期、离线、连接或目标代次失效时返回 503，不以其他图片替代 |
| 感知诊断 | `GET /api/go2/diagnostics/perception` 返回最近语义观察及原帧身份、模型可用性和最近触发阶段；`motion.diagnostics` 按观察 ID 返回检测数量、原始类别/分数、确认状态及关节不可用或几何未分类原因，可包含膝关节角度，不返回原始关键点；诊断与对应的 `motion.observation_frames` 使用同一原帧证据，不代表已确认的语义事件。最近触发阶段包含响应未选中的原因、候选不可用原因及当时的机器狗身体状态。`motion.observation_frames` 按观察 ID 保留各自的原帧身份、采集时间及目标代次，`fresh_by_observation` 分别表示两类观察证据的新鲜性，`fresh` 仅在连接在线且两类证据均新鲜时为 true。分支独立更新，缺少某类观察键不表示该类未知，另一类更新不能刷新其证据时间；`image` 返回识别取图来源、状态、实际像素尺寸与原帧年龄，旧观察不能当作当前事实。连接 `video` 诊断区分源帧尺寸、协商编码、接收帧率、解码前后队列深度、丢帧数量、图片等待耗时与源时钟速率比；`perception_image` 与感知诊断的 `image` 同义。时钟不相容时源 PTS 时间轴偏差为 null，该偏差不表示相机到屏幕的端到端时延 |
