# SSM 消息协议

本文件定义传输格式与结果语义；设备标识见 [identifiers.md](identifiers.md)，静态能力及教导见 [agent-card.md](agent-card.md)。MQTT 是发现、能力与服务在线状态的唯一来源；PWA 通过同源 API/SSE 读取，不直连 MQTT。

## 设备发现与感知

| Topic | 发布者 | 内容 | Retained |
| --- | --- | --- | --- |
| `ssm/agents/{device_id}/status` | 设备服务 | `"online"` / `"offline"`，LWT 标记掉线 | 是 |
| `ssm/agents/{device_id}/location` | ESP32 | `{unit_id,lng,lat,type:"fixed",ts}` | 是 |
| `ssm/agents/{unit_id}/manifest` | ESP32 智能体 | `{unit_id,parent_id,agent_type,tags,capabilities,ts}`；灯须 `fsm_version=4` | 是 |
| `ssm/agents/{unit_id}/card` | Go2、编排器 | 完整 Agent Card | 是 |
| `ssm/agents/{unit_id}/state` | 设备 | 当前物理快照，见下节 | 是 |
| `ssm/agents/{unit_id}/event` | ESP32 传感器 | 光线 `{unit_id,value,level,ts}`；声音 `{unit_id,detected,ts}` | 否 |

- 空 manifest/card payload 撤销能力声明。传感器只发布 state/event，不生成设备卡；固件重连清除旧传感器 manifest。
- 编排器使用 `unit_id=cloud_orchestrator`，另发布同路径 status；只进入同伴视图。保留的 card 不证明在线。
- `ts` 为 Unix 秒；ESP32 未校时时为 `null`，不作为新鲜观察。retained 回放不刷新原观测时间。

## 空间成员视图

空间上下文、`list_peers` 与 `list_agents` 按 `unit_id` 标识成员。总管家是云端决策角色，可参与协作，不进入物理设备列表或设备计数。普通上下文和 `list_agents` 提供技能索引，指定 `list_agents(unit_id)` 才返回所选成员的公开技能说明、参数和观测声明。

注册表的 `service_online` 表示 MQTT 服务在线，仅供内部使用。设备快照、同伴、工具及 `/api/devices` 与 SSE 共用布尔 `online`。服务离线时为假；服务在线且 Card 未声明 `state_machine.connection_field` 时为真。声明连接字段时，须有有效期内的布尔真值，丢失、断开、过期均为离线。离线后须重新收到有效连接观测，旧快照不可恢复在线。设备离线时不接受新对话或同伴互动，仍可建立连接、停止和追查原任务回执。在线不授予动作权限，也不证明动作完成。

`/api/events` 的 `device` 事件以 `unit_id` 标识设备单元；卡片、连接和整机状态变化按受影响单元发送 `online`，物理状态在 `state`。名称以 `GET /api/agents/names` 的 `unit_id → name` 映射为准，改名后向当前空间广播 `agent_name` 事件 `{unit_id,name,revision}`，重连重新读取；旧版本不得覆盖新名称。

## 状态快照

| 来源 | 字段与语义 |
| --- | --- |
| 灯 | `{unit_id,ism,r,g,b,brightness,last_on,ts}`；`ism=OFF|ON|BLINKING`；OFF 输出全零，BLINKING 另带 `count`，RGB 为闪烁配置；`last_on` 为设备保存的有效常亮配置 |
| Go2 | `{unit_id:"go2",state_schema_version:2,epoch,revision,ts,...}`；与 `/api/go2/connection` 及其 SSE 使用同一快照 |
| Go2 连接 | `connected/connection_state` 表示 WebRTC 控制连接；MQTT status 只表示服务在线 |
| Go2 行为 | `life_state=rest|idle|play|explore|null`，对应休息、待命、互动、探索；连接不可用时为 `null` |
| Go2 身体 | `body_state` 为 Card 声明的真实状态或 `null`；`body_confirmation` 表示确认情况；`body_telemetry_fresh` 表示当前连接的反馈有效性 |
| Go2 控制 | `control_mode=normal|remote`、`autonomy_mode=manual|free_explore`、`moving` 分别表示控制配置、自主配置与真实运动 |
| Go2 执行 | `pending_action/last_action/available_actions/blocked_actions` 及行为区域门禁；可带 `life_owner/life_task_id/exploration_enabled/exploration_owner`；挥手、跳舞等执行过程由动作记录表示，不增加身体状态 |
| 灯云端投影 | API/SSE 另附 `autonomy_mode=manual|reactive`、`control_state=manual|ready|holding`、`control_hold_until` 和严格递增的 `control_ts` |

1. 同 epoch 按 revision 合并；等版本仅内容一致的实时心跳可刷新接收时间。新 epoch 可从小版本开始，已退役 epoch 的迟到事件拒绝。`ts` 不替代版本顺序。
2. 无版本的物理状态优先按 API 记录的 `_received_at` 合并；双方均无接收时间才比较 `ts`。无实时证据的 retained 不覆盖已有实时状态。
3. 灯云端投影按 `control_ts` 独立合并，不刷新物理时间、不覆盖灯输出、不写回 MQTT state。`autonomy_mode` 仅控制灯自己的自主决策，已确认事件响应在两种模式下均监听，仍受真实控制权、让位及执行门禁限制；`holding` 适用于两种模式。切换自主模式不产生新的动作目标、不取消已确认响应或清除让位。确认的持续灯设置在线时可用 `validity=until_changed`，保留原 `as_of`；离线撤销连接确认，重连须有新实际状态。
4. 未观测的姿态为 null；重连、RPC 接受、模式改变及停止请求均不证明动作完成。Go2 身体反馈不按固定时长失效，断连、重置及明确电机故障使其无效。
5. 自由探索实际启动后 `life_state=explore` 覆盖轮次等待；互动接管为 play，仅许可仍有效时恢复。休息、断连或停止撤销许可；休息不自动趴下，唤醒不自动起立或恢复探索。

## 灯任务

下列消息均使用 QoS 1，不 retained；物理参数校验见 [lamp_contract.py](../edge/lamp_contract.py)，输出上限见 [config.py](../edge/config.py)。

| Topic | 发布者 | Payload |
| --- | --- | --- |
| `ssm/task/{unit_id}/{task_id}` | API、编排器 | `{task_id,session_id,action,params,actor,persist,space_id,ts}` |
| `ssm/result/{unit_id}/{task_id}` | ESP32 | `{task_id,session_id,result,ism_state,ts,...}` |
| `ssm/task_query/{unit_id}/{task_id}` | API | `{task_id,unit_id,session_id}`，只查询原任务 |

| `action` | 参数 | 成功语义 |
| --- | --- | --- |
| `SET_STEADY` | RGB 整组可选，禁止全黑；`brightness` 可选且为 1–255；省略由设备 `last_on` 补齐 | 常亮，终止闪烁；同参已满足为幂等 |
| `TURN_OFF` | 空参数 | 关灯，终止闪烁 |
| `BLINK` | `r/g/b/count` 按契约校验；`count` 缺省或 0 为持续，1–20 为有限次 | 持续闪烁启动即返回 ok；有限次等待恢复原常亮或熄灭后返回 ok |

- 结果为 `executing/ok/cancelled/blocked/error/unknown`；接收端须匹配任务账本中的原归属。失败不增加灯 ERROR 状态。
- 可带 `trace_id/run_id/request_id`，ESP32 原样回传；这些字段仅关联观测，不授予权限。
- 超时查询原 ID，不重发物理命令。设备无缓存且不再执行时返回 `unknown/error=receipt_unavailable/execution_active=false`：解除该任务占用但历史仍未知；迟到真实终态可补齐。普通超时不能解除占用。
- 固件回执缓存不跨重启持久化。云端离线不启动新的自主动作，已启动硬件 tick 可继续。
- 语义技能 `adjust_lighting(goal)` 使用 `/api/internal/esp32/{unit_id}/agent/tasks`，查询追加 `/{task_id}`，回答原运行追问追加 `/{task_id}/resume`；语义任务关联原物理任务。其他技能继续使用 MQTT。

## 用户目标与任务结果

浏览器通过 `POST /api/admin/session` 为固定空间 `main` 建立独立管理员会话，分享网址不携带授权信息。API 验证签名 Cookie 及会话内写请求的 CSRF，构造可信 `actor/persist/space_id/requester`。用户会话统一为 `actor=admin`。智能体自主执行使用 `actor=agent`、`origin_kind=agent_autonomous`、`persist=false`。用户委托也可限制为 `persist=false`，执行器须独立校验配置写入权限。新目标由 API 签发 `goal_revision`，经签名 MQTT 或认证内部 HTTP 的 `X-SSM-Goal-Revision` 传播；模型及浏览器不能自报权限或代次。

- 新目标撤销旧等待和排队意图；模型返回、动作派发及发言发布前复核代次。旧任务真实回执仍按原 ID 保存，不能恢复旧目标。明确续接仅接受当前代次、正在等待追问的原运行；没有明确续接标记的输入均为新目标，不因旧运行等待追问而自动归入旧目标。
- `task_id/request_id/run_id/trace_id` 沿原请求传递；超时查询，不换 ID 重发。停止请求、传输成功与物理停稳分别判定。
- `POST /api/intents` 可携带 `request_id`，标识本次提交，未提供时由服务端生成。受理响应的 `event_id` 为该提交 ID，`run_id/trace_id/goal_revision` 标识所属运行。续接使用新的提交 ID，保留原运行、期限和目标代次。同一提交 ID 不重复派发。
- 首页受理、结果查询和设备页执行中查询的 `deadline/server_time` 为任务绝对期限与服务端当前时间（Unix 秒）。传输超时仅切换到原 ID 查询，进度不续期，期限内未收到最终回执不能推断物理结果。
- `GET /api/intents/{request_id}` 仅允许原页面会话读取该次提交，未知或其他页面提交返回 404。结果 `result=pending` 表示等待回复，`finished` 附带与 SSE 同一事件 ID 的管家 `reply`（`agent_reply/reply_error`），仅表示有回复。过期追问返回 `expired`，已替代目标返回 `superseded`，到期未取得回执返回 `unknown`。查询不会恢复执行或重新发送。
- `POST /api/intents/stop` 接收 `request_id` 或服务端先前签发的 `goal_revision`，两者同时提供时必须对应同一目标。停止仅作用于当前会话拥有的指定目标及其子任务；重复请求复用原停止结果，过期目标返回 `result=superseded`，不影响新目标。提前到达的停止撤销指定请求的执行资格。停止成功返回 `result=cancelled`，`physical_stop` 独立表示 `confirmed/unknown/not_required`，设备细项在 `devices`；取消不撤销已完成动作，不丢弃原任务回执，也不能恢复旧追问。
- Graph 按返回顺序串行执行工具；失败使本批余下调用失效，`executing/timeout/unknown` 暂停后续动作。参数校验失败表示该调用尚未派发，字段级错误反馈给原运行修正，不占用动作账本或动作次数；已成功动作不重发。
- 委派子运行的 `needs_clarification` 回执包含 `question/clarification_id`，后者绑定原运行的确切追问轮次。父 Graph 通过原生 interrupt 转交追问，回答沿原子 `run_id/task_id`、父运行、会话及目标代次恢复；灯和 Go2 内部 `/resume` 接收 `message/clarification_id`。同一追问的相同回答复用结果，不同回答拒绝；恢复结果未知时只查询原任务。主聊天恢复还按可信 `event_id` 标识的一次回答提交去重，重签名或重复投递不能将旧回答用于下一轮追问。原步骤记录最新真实结果并保留追问回执，已完成动作不重发，恢复前继续校验归属、代次、期限及当前检查点。

| 工具字段 | 语义 |
| --- | --- |
| 调用 `final` | Graph 布尔控制字段，业务校验和派发前剥离；单个/批末动作默认 true，中间动作及查询默认 false |
| 结果 `result` | Graph 将 `accepted` 投影为 `ok` 并保留 `device_result=accepted`；不补造姿态或实测结果 |
| 结果 `final` | 执行器显式值优先；成功否则沿用调用选择，失败默认可重新规划，取消终结；true 清空队列并进入无工具收尾 |

模型截断导致本轮回复及整批工具调用不执行；已完成回执保留。恢复从原检查点和账本读取，不重发已接受或成功动作。

| 入口 | 查询与续接 |
| --- | --- |
| 灯物理任务 | `GET /api/commands/{unit_id}/tasks/{task_id}`，仅原浏览器会话可查 |
| 灯对话运行 | `GET /api/commands/{unit_id}/runs/{run_id}`；chat 携带原 `run_id/resume=true` |
| Go2 任务 | `/api/commands/go2/tasks/{task_id}`；补充信息走其 `/resume` |
| 主聊天 | question 返回 `run_id`；后续 `/api/intents` 携带 `resume_run_id` |

## 编排与同伴协调

内部 MQTT 使用 `_mqtt_auth={alg:"HMAC-SHA256",timestamp,nonce,signature}`，签名绑定完整 topic 和规范化 payload；验证时间窗、nonce 及来源。Broker ACL 限制发布者，service token 不放入 payload。

| Topic | 发布者 | Payload |
| --- | --- | --- |
| `ssm/intent/{session_id}` | API | `{text,context,event_id,goal_revision,trace_id,deadline,_mqtt_auth}` |
| `ssm/session/{session_id}/ended` | API | `{context,reason:"logout|expired|revoked",_mqtt_auth}` |
| `ssm/feedback/{session_id}` | 编排器 | `{type,session_id,agent_id,run_id,trace_id,step_id,event_id,sequence,ts,...}`，只转发同会话 |
| `ssm/decision/active` | 编排器 | `"true"` / `"false"`，兼容标记，当前固件不订阅 |
| `ssm/peer/request/{request_id}` | API | `{request_id,initiator_unit_id,target_unit_id:"cloud_orchestrator",skill_id:"coordinate_request",params:{message},origin_kind,origin_session_id,actor,persist,space_id,issued_at,expires_at,trace_id,parent_run_id,_mqtt_auth}` |
| `ssm/peer/result/{request_id}` | 编排器 | `{request_id,initiator_unit_id,target_unit_id,result,response,task_results,ts,_mqtt_auth}` |
| `ssm/peer/cancel/{request_id}` | API | `{request_id,reason,ts,_mqtt_auth}` |

同伴协调使用 QoS 1，不 retained；`origin_kind=user_delegated|agent_autonomous`，来源由 API 绑定，仅单跳。结果为 `ok/blocked/error/timeout/cancelled/executing`，请求执行中及设备 accepted 不证明物理完成。同 ID 去重；取消只撤销未派发步骤，已派发动作沿原设备任务处理。对灯/Go2 的单技能委托走原 MQTT/HTTP 数据面。

## 公开过程与回复

`feedback` 和 `/api/events` 沿用 `agent_progress/agent_reply/run_stage/reply_error`。`run_stage` 仅表示忙碌、追问或终结；人格发言在 `agent_reply`，系统失败用 `reply_error`。公开字段和限额见 [progress_facts.py](../cloud/agents/common/progress_facts.py)。

角色决策统一读取自身人格、自主指引、跨会话事实与偏好、当前会话或活动互动、历史经历；历史及偏好不能证明当前身份、环境或物理完成。长期记忆按空间和角色保存；登录认证、目标归属及设备执行权限仍取原可信上下文。记忆写入仅接收本轮用户提供的事实或偏好，来源由原角色 Graph 或认证管理员编辑接口绑定，不从同伴消息授予写入资格。`remember_fact/forget_fact` 走原生工具及动作账本，回执使用 `result_kind=configuration/configuration_type=memory`，保存成功仅证明记忆持久化；公开投影保留保存状态和修订，不转发完整记忆内容及来源原文。档案、自主指引、管理员记忆编辑及成长控制见 [agent-settings.md](agent-settings.md)。已确认教导仍是程序性行为知识的来源。

- 事实保留 `event_id/source_event_id`、`trace_id/run_id/parent_run_id/step_id/tool_call_id/task_id`、`sequence/model_turn`、原 `ts/as_of`。`agent_id` 为执行/发言角色，`target_unit_id` 为目标；`fact_kind` 区分观察、决策、调用、结果和追问，`result_kind` 区分业务类型。
- 开始与回执按同调用身份合并；不同调用独立。迟到真实回执可补未知结果，旧阶段不覆盖终态。因果仅由明确身份及引用建立，不从相邻消息或模型文字推断。
- 可选 `decision_reason/evidence_refs` 解析为 `decision_basis={reason,evidence}`，保留原来源及观测时间；无效则省略，不阻断业务或另调说明模型。既有强制执行证据仍须校验。公开投影不泄露凭据、私有推理、人脸或任意内部上下文。
- 教导查询的 `public_result.training_query` 投影本次真实返回的配置与能力摘要，结构及上限见 [progress_facts.py](../cloud/agents/common/progress_facts.py) 的 `public_training_query`：区分索引与详情，保留项目类别、名称、版本、配置状态、说明、能力可用性及缺失/分页信息。配置说明不表示当前观察或动作完成；未保留的历史查询内容不能从相邻消息或当前配置补写。
- 教导事实保留确切 ID/版本、`device_epoch/run_id/step_id/step_index`；图行为增加 `training_graph_run_id/training_transition_id/training_graph_visit`，保留父子执行归属。`behavior_graph_waiting` 表示等待新事件，`behavior_graph_finished` 表示整图终结；转换完成不替代整图完成。整次终结以 `public_result.training_run_finished=true` 及 `step_count/total_steps/result` 表示。策略选择使用 `result_kind=response_selection`，保留策略 ID/版本，不表示物理完成。
- 可选 `emotion` 为 `neutral/happy/curious/confused/surprised/angry/sad/relaxed`，错误或缺失降为 neutral；只是本轮表达，不是用户情绪或动作证据。物理表达须经过显式行为调用或响应策略及原执行门禁；回复情绪不自动追加动作。
- 未恢复的失败、未知结果及教导草案状态以真实回执生成最终回复，模型发言不能将其升级为完成、保存或生效。草案确认保存、执行器加载与物理完成分别判定；参数纠错保留原草案的行为、响应策略及其事件和身份条件。最终回复携带原用户目标代次，发布前复核仍属当前目标。
- 检查点和动作账本完整保留工具参数、调用身份及真实回执。模型完整接收新执行批次的原生调用和回执；此前业务步骤保留完整身份、结果状态和详情引用索引，按需读取原记录。`read_run_context` 仅查询当前运行的原步骤，参数以 [ReadRunContext](../cloud/agents/common/context_disclosure.py) schema 为准；默认完整读取所选索引或字段，也可显式按 offset/limit 分页，详情保留来源哈希、确切字段路径及剩余页。主动读取的详情不按固定页数或字节数淘汰，当前原始目标和本运行澄清回答完整保留，历史对话不因输入字节数回收。系统不设置本地模型输入字节硬上限，不因内容长度截断必要信息或终止请求。未展开或未读完不表示不存在或已掌握完整定义；模型投影与读取不授予执行权，结果未知仍查询原任务，不换 ID 重发。

## 空间活动与定向消息

| Topic | 发布者 | 内容 | Retained |
| --- | --- | --- | --- |
| `ssm/space/main/constraints/current` | 编排器 | 签名 `{space_id,revision,issued_at,constraints:[{constraint_id,text,source_session_id,targets,issued_at,expires_at}]}`；空列表清除 | 是，QoS 1 |
| `ssm/space/{space_id}/activity/current` | API | `{space_id,revision,activity,ts,_mqtt_auth}`；activity 含 ID、用户原话 context、started_at、status、各设备模式与归属；结束为 null | 是，QoS 1 |
| `ssm/agents/{target_unit_id}/message` | 灯、Go2、编排器 | 签名定向消息及关联回执，见下表 | 否，QoS 1 |

活动仅由用户请求启动，无默认 TTL；`status=starting|active|partial|ending`，按 revision 更新。启动核验原用户 `event_id/user_revision`；新用户介入使旧活动失效，只撤销其持有模式，保留真实停止结果。retained 与重启不重放动作；同伴消息不能授予空间要求或运动权限。

| 定向消息字段 | 约束 |
| --- | --- |
| `kind/message_id/conversation_id/reply_to/reply_kind/sender/target/content/deadline/round` | 正文 `kind=message`；`received/progress/result` 引用原 message_id；受理任务的 progress 与最终结果使用同一 task_id |
| `interaction_kind/game_id` | 缺省普通 message；游戏使用 `game_invite` 及已注册 game_id |
| `activity_id` | 活动消息绑定原活动，不能改绑发送时的新活动 |
| `decision_basis` | 邀请必填且纳入签名，接收及执行前重新校验可信引用；普通消息可省略 |

接收端验证签名、同空间成员、目标在线、期限、长度及重放。普通消息默认 60 秒、上限 300 秒；注册游戏使用 `invitation_ttl_s`，默认 300 秒，猜拳 900 秒，上限 900 秒。投递、接收、接受、开始和最终结果分别记录；丢结果查原任务，不重发动作。

普通消息未命中用户配置时由接收方自主处理；命中时按[行为与响应策略](agent-card.md)决定行为，语言回应仍由接收方原角色 Graph 处理。处理本轮消息时向原发送者显式发信（含编排步骤）即为回复，继承可信 `conversation_id/reply_to` 及原期限，不再自动补发。仅执行设备动作不视为已回复。回复的最终文本不自动发回。

活动 SSE 固定 `event: activity`，JSON 包含 `event_id/activity_id/ts/event_type/stage` 及关联设备、消息、任务；`stage` 不覆盖事件名。图片经 HTTP `media_ref` 获取。历史读取 `GET /api/activity/{activity_id}/events` 同时返回活动元数据；快照及依据保留当时的时间，不冒充当前状态。

游戏规则及阶段由[注册表](../cloud/peers/games/registry.py)提供；各角色决定和动作仍进入自身 Graph。共用生命周期约定：

- 邀请 `message_id` 即 `game_instance_id`；开始前检查双方已加入活动、真实任务占用和未确认回执，交叉邀请不得开第二局。
- `game_started` 表示接受执行；先记 `game_closing` 撤销新动作/发言资格，再清理。双方 `game_final` 仅展示，执行归属方发布一次 `game_ended`；单次传输或子任务成功不代表整局结束。
- 结束分别保留 `reason/stage/physical_stop=confirmed|unknown/stop_reason?`。旧局晚到回执留原任务，不重开游戏；再次玩须新邀请，停止未知不恢复移动。
- 内部错误及尝试为 `context_scope=process`；协作子任务只共享一次最终 `task_result`。必要问题及约定才另发消息，过程回执不触发自动往返。
- 猜拳双方锁定后以 `rps_dispatched/game_throw={round,choices,mapping}` 公开出拳；真实回执确认后 `rps_result/game_round` 加 `winner`。choices 以 unit_id 为键，值为 `rock|scissors|paper`，winner 为 unit_id 或 draw；未锁定不泄露选择，未确认不判胜。赢家与物理履约结果分别记录。

### 互动编排中的猜拳胜负反馈

管理员通过 `GET /api/games/rps_siege` 读取当前空间的 `{game_id:"rps_siege",revision,branches,gestures,behaviors,can_edit}`。双方须在空间中且有对应 Card。初始版本为 0，`gestures` 将可选机器狗命令映射为显示名。`behaviors` 列出可引用行为的 `unit_id,teaching_id,name,revision,steps`，步骤附带准入信息 `admission`。通过 `PUT /api/games/rps_siege` 提交 `{expected_revision,branches}` 原子保存两条分支，返回递增版本的同结构配置。版本冲突返回 409，无效步骤或不可用引用返回 422。保存不启动互动或派发动作。

`branches` 同时包含 `go2` 和 `lamp`，键表示获胜方。每个分支接受以下形式，均不改变出拳和判胜规则。

- `null` 沿用默认反馈。步骤数组表示按顺序执行的固定反馈。
- `{mode:"conditions",condition,candidates}` 包含两个步骤数组。条件成立选第一个，否则选第二个。`first_round` 判断是否首轮，`rock|paper|scissors` 匹配获胜方本轮出拳。
- `{mode:"agent",instructions?,candidates}` 包含一至两个步骤数组。获胜方在自身 Graph 中按提示选择候选或跳过，不能自行添加动作或改写参数。

每个步骤数组含 1 至 6 项。直接动作使用 `{unit_id,action,params}`，结构和限制见 [RpsBranches](../cloud/peers/game_settings.py)。机器狗仅可选 `gestures` 中符合当前姿态的命令。灯使用 [灯动作参数](../edge/lamp_contract.py)，须给全参数，颜色可见且闪烁次数有限。

行为引用只保存 `{unit_id,teaching_id}`。可引用同空间、对应设备已启用且符合反馈动作限制的动作链或单路径自动状态图，不触发外部策略，不执行等待、内部选择或循环。开局解析最新可用行为并绑定确切版本。判胜后只执行对应分支，每步派发前复核配置和引用。版本失效、动作失败或结果未确认时停止后续派发，保留已判定的赢家。

管理员通过 `POST /api/games/rps_siege/preview` 提交 `{unit_id,expected_revision,winner?,branches,message}`。设备为本局参与方，`winner` 是当前选中的获胜分支（`go2|lamp|null`），`branches` 是未保存草稿。设备角色仅返回 `{branches,speech}` 编排建议，不保存、不派发设备动作。已有版本变更时返回 409，客户端仅在原草稿与选择仍一致时应用建议。
