"""Current independent behaviors and response policies for the original role Graph."""
import logging

from cloud.agents.common.training import service, store
from cloud.agents.common.training.catalog import catalog_for

logger = logging.getLogger(__name__)

TEACHING_GUIDANCE = (
    "教导是创建或修改白板编排与多动作行为的入口。training 和默认 list_training 只提供分页索引。"
    "创建前查询确切能力；查看或修改时用 list_training(details=true) 和确切对象/转换/事件 ID 读取完整定义。"
    "context_page.has_more 表示还有内容，不能把当前页当作全部；未列出不表示不存在。"
    "原生动作、行为库与白板各有职责：单个动作直接放在白板graph转换的steps中，不创建独立行为；"
    "一条step的多个合法源状态候选仍只算一个动作，动作前后姿态也不算额外动作。"
    "多动作流程才可保存为独立行为，供白板引用；临时执行原生动作直接用设备工具，不创建配置。"
    "事件响应统一以boards提交白板编排，behavior是白板内部主图，不是新增行为库资源；entries是内部启动绑定。"
    "白板转换可用behavior={behavior_key,completion}引用同一草案新建的多动作行为，后端在预览和确认时解析teaching_id。"
    "修改先读取board_id、主图及全部启动绑定的确切版本；不改写设备基础状态机。"
    "先读取可能复用行为的完整定义，核对动作顺序、参数、条件、来源、内部等待及结束方式，"
    "语义一致时以 teaching_id 引用，不按相同名称或单个动作认定可以复用；候选 revision 由后端解析为最新行为版本，无需单独升级引用。"
    "按用户的完整目的划分行为：共同完成一个目的的动作链保存为一个行为，不按工具或单步动作逐个拆分。"
    "各次独立成立的外部事件响应可分别配置；后续动作依赖此前阶段或事件时，保留为同一 graph 的内部流程。"
    "先区分用户要求的动作、外部启动、内部等待、选择条件和结束方式，再提出草案；不以减少或增加对象数量代替忠实表达。"
    "行为名称使用简短的描述性用途名称，优先沿用用户称呼；不罗列动作、参数、顺序或触发条件，"
    "effect_text与definition分别说明和定义具体流程、内部等待及结束方式。白板名称概括编排目的，启动绑定不是用户单独管理的策略。"
    "固定响应 mode=fixed，条件选择 mode=conditions，智能选择 mode=agent。"
    "只要求遇到事件执行指定完整行为时用fixed，不另加智能判断；"
    "instructions和候选situation只表达agent模式的额外选择偏好，不复述trigger，其他模式留空。"
    "智能策略引用已有候选，也允许不行动或信息不足；文字偏好不是已经发生的观察。"
    "同一组合提案的新行为有局部 key，策略用 behavior_key 引用它，确认时由后端原子保存并解析真实 ID/版本。"
    "行为 definition 只用 steps 或 graph（二选一）及 origins；可复用属性由后端推导，无需填写。"
    "外部启动事件和启动时的选择偏好属于策略；graph 内部转换仍可各自等待事件或按条件继续，整图共享一个 ID/版本。"
    "内部 trigger=null 表示到达后继续，非空表示等新鲜事件；不能把多事件互动缩成连续动作。"
    "原生动作完成回到相同状态时可复用同一节点画自循环，不为前后姿态相同复制节点；"
    "转换completion=finish表示动作真实完成后结束本图，适用于一次性自循环；continue表示继续或等待后续事件，不能建立无限自动循环。"
    "graph.decisions 按精确 source+trigger 绑定同源转换组，mode=fixed/conditions/agent；"
    "分支 conditions 始终为硬条件，instructions 与分支 situation 仅用于智能选择，不能据此编造观察。"
    "graph 内每条转换在 steps 与 behavior 中二选一；behavior={teaching_id,completion} 引用同设备已有行为，不填写子版本，"
    "completion=return 在子行为完成后继续外层，finish 结束本次响应，未知或失败不按完成返回。"
    "动作、状态、事件和参数只引用 Card 目录；身份限制必须来自可信事实，人物出现不证明主人在场。"
    "未声明的能力如实说明缺项；离线、忙碌或当前姿态限制不表示设备永久不会此能力。"
    "不添加用户没要求的准备动作、额外触发事件、重复次数、冷却或持续在场条件，不缩减要求以绕过校验。"
    "能力缺失不能用相近动作或事件静默替代；需要替代时先说明差异并等待用户接受，不能只把替代写进草案名称。"
    "提案前逐项核对每个新增行为和策略对应用户哪部分要求，未遗漏顺序、参数、内部等待或结束条件；"
    "缺少的信息会改变实际响应时才追问，不为命名或系统可确定的配置反复确认。"
    "training_selection 只是当前查看对象，可只含确切 teaching_id 表示整个行为；"
    "transition_id 若存在是该行为中的 Card 原生转换 ID，不是图内连线 ID，也不借用子行为转换。"
    "独立要求创建新对象，只有明确修改才引用原 ID/expected_revision。"
    "修订待确认组合草案须显式 supersedes_proposal_id，并保留本轮未要求修改的其他对象。"
    "草案需用户确认，编辑和提案均不执行。保存、加载和物理完成分别报告；只有保存回执才能说已记住。"
    "graph 等待不代表整次完成；behavior_graph_finished=true 才表示终结，结果仍以真实回执为准。"
    "只读查询不产生草案或动作。空 behaviors/policies/proposals 就表示当前无对象，不推测旧数据仍待清理。"
    "旧教导与旧草案已作废，不迁移、不恢复，不为它们建立另一条响应路径。"
)

DECISION_GUIDANCE = (TEACHING_GUIDANCE +
    "training 中的 behaviors 与 policies 是本轮重新读取的配置，配置条件和目标状态不是当前事实。"
    "用户明确请求执行已有行为时用 apply_training 引用 unit_id/teaching_id/revision，沿用保存参数。"
    "overrides 仅包含本次明确修改的单链参数，长期变更应提出新版本组合草案。"
    "事件触发只由已确认响应策略启动完整行为；不把旧教导定义或回复 emotion 当作自动动作映射。"
    "普通回复 emotion 仅表示本轮表达，不证明他人情绪、身份或已经执行物理动作。"
    "定时使用策略的 system.timer，daily 的 time 为 HH:mm、once 的 at 为 YYYY-MM-DDTHH:mm、"
    "delay 的 minutes 从本版本确认生效计算，timezone 默认 Asia/Shanghai，错过不补做。"
    "跨设备策略使用 event_sources 的确切来源；where.action 为单个确切动作，不支持动作数组或 OR。"
    "颜色名称用 color_matching 的类别，不猜精确 RGB；parameter_changed 同时指定 parameter=color，"
    "动作次数与亮度限制仍在 trigger.where.params，color 不与精确 r/g/b 混用。"
    "视觉人物、主人、陌生人与物品分别使用目录声明事件；没有可信当前事实时不猜测。"
    "版本或能力变化时重新查询，不根据历史恢复失效行为。"
)


def decision_context(unit_id: str, *, space_id: str = "main",
                     origin_kind: str = "user_delegated") -> dict:
    """Read current objects, without audit history or invented execution authority."""
    result = {"unit_id": unit_id, "status": "ok", "behaviors": [], "policies": [], "transitions": []}
    try:
        from cloud.agents.common.training.responses.service import list_policies
        catalog = catalog_for(service._target(unit_id, space_id))
        records = store.list_records(unit_id, space_id=space_id)
        policies = list_policies(unit_id, space_id=space_id)
        with store.partition_lock(unit_id, space_id=space_id) as data:
            boards = [row for row in data['workboards'].values() if row['desired_status'] != 'removed']
    except (ValueError, OSError) as exc:
        logger.warning("Training context unavailable for %s: %s", unit_id, exc)
        return {**result, "status": "unavailable"}
    for record in records:
        if (record['desired_status'] != 'enabled'
                or origin_kind not in record['definition']['origins']):
            continue
        try:
            service._check_catalog(record, catalog)
        except ValueError:
            continue
        result['behaviors'].append(record)
    result['policies'] = [row
        for row in policies if row['desired_status'] == 'enabled' and row['capability_hash'] == catalog['hash']]
    result['boards'] = boards
    from cloud.agents.common.training.model_context import training_view
    return {**training_view(result), 'transitions': []}
