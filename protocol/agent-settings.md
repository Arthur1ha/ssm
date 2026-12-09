# 智能体编辑

智能体配置沿用设备寻址，HTTP 路径中的 `agent_id` 使用对应智能体标识。配置不修改 Card 的能力、状态机或执行权限，也不启动活动、续接目标或派发动作。Card 及设备能力仍以 [Agent Card](agent-card.md) 为准。

## 档案与自主指引

`GET/PUT /api/agents/{agent_id}/personality` 读取和修改当前角色档案。读取要求管理员会话；写入同时校验 CSRF。字段及长度以 [PersonalityUpdate](../cloud/api/personality.py) 为准。

- `name/prompt/traits` 为名称、人格表达与角色特质；`trait_specs` 提供角色当前特质及其分类、说明、范围和两端含义。
- `autonomy_prompt` 为独立的自然语言自主指引，允许为空。角色统一上下文的 `identity.autonomy_prompt` 在当前允许的自主选择或可选判断中提供偏好，不覆盖明确用户目标、固定响应或系统职责，也不证明任何当前观察。
- `revision` 为档案修订；写入必须携带读取时的确切修订。保存时已变化则返回 `409`，不覆盖更新的内容。部分更新不清除未提交的其他字段。
- `growth_supported` 表示角色是否支持特质演化。支持时，`growth.enabled` 决定是否允许自动调整，`growth.locked_traits` 指定保持不变的特质。字段只接受本角色声明的特质；不支持成长的角色不能启用成长或锁定特质。

配置保存只证明持久化。角色判断读取相应配置后使用；保存不能恢复已失效运行或重做动作。

## 长期记忆

`GET /api/agents/{agent_id}/memory` 返回当前会话空间内、当前角色的长期事实与偏好，含 `revision/namespace/entries`。管理员可展开条目的来源原文；模型的长期记忆投影不包含来源原文或完整审计历史。记忆的事实边界及原生工具回执见 [topics.md](topics.md)。

`POST /memory` 新增条目，`PUT /memory/{key}` 保存指定条目，`DELETE /memory/{key}` 撤回条目；以上路径均接在 `/api/agents/{agent_id}` 之后。写请求要求管理员会话与 CSRF，携带记忆集合当前 `revision`；新增或保存另携带 `content/kind`，允许值与限额以 [MemoryUpdate](../cloud/api/personality.py) 为准。

空间、角色和来源由服务端绑定；浏览器不能声明来源、权限或用户身份。写入前在原子存储边界复核会话有效性及集合修订，过期或冲突不覆盖条目。回应包含真实保存结果和新的 `memory` 投影。管理操作与原生记忆工具共用相同记录，保留更正、撤回历史及已撤回标记。

## 成长

`GET /api/agents/{agent_id}/growth` 要求管理员会话，返回 `supported/last_evolved/records`。支持成长的角色返回最近 30 次实际评估记录，按新到旧排列；每条含来源日期、记录时间、提交修订、实际输入摘要及变化前后的特质值。没有实际变化时 `changes` 为空；旧记录没有保存的原因和变化不得补造。

Go2 的每日演化仍由原角色 LangGraph 执行。暂停或全部特质锁定时不评估；提交时再次检查当前成长设置与判断所依据的档案修订，管理员在判断期间暂停、锁定或修改档案后，旧判断不能覆盖新配置。暂停成长不删除记忆、已有成长记录或停止设备任务。
