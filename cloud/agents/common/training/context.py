"""Task statecharts and reusable execution units for the original role Graph."""
import logging

from cloud.agents.common.training import service, store
from cloud.agents.common.training.catalog import catalog_for

logger = logging.getLogger(__name__)

TRAINING_OVERVIEW = (
    "创建或修改教导、自动响应或任务编排先用 list_training 查询目标设备，"
    "查询成功后可按本次工具权限获取完整草案格式。草案只供确认，不能代替保存或执行。"
    "按情境选用已有行为时核对确切版本及执行资格，必要时查询完整定义；"
    "用 apply_training 执行，临时覆盖不改长期记录。配置与历史都不能证明当前状态。"
)

TEACHING_GUIDANCE = (
    "教导是创建或修改任务编排与多动作行为的入口。training 和默认 list_training 只提供分页索引。"
    "面向用户将原生动作和技能统称为动作，将待确认组合草案称为编排建议，事件启动绑定称为自动响应设置；技术字段及能力许可保持原义。"
    "按独立的执行生命周期组织任务编排：能独立触发、独立完成且没有流程依赖的响应分别保存为任务；同一次流程中的等待、分支和循环保留在同一任务状态图。"
    "创建前查询确切能力；查看或修改时用 list_training(details=true) 和确切对象/转换/事件 ID 读取完整定义。"
    "未指定ID时即使details=true也只返回索引；指定ID只返回所选类别和对象，不受分页影响，缺失ID见context_page.missing_ids。"
    "事件ID从当前catalog.events索引选择，再按确切ID读取字段；索引不含所需事件时先浏览目录，不猜测事件名。"
    "其他设备的已建行为或任务启动、结束、失败、取消使用统一device.execution事件，"
    "先按该事件ID读取event_sources.executions，从来源目录绑定execution_kind和execution_id，phase选择started/ended/failed/cancelled。"
    "例如迎宾开始时闪三次，引用迎宾对象的started阶段，不替换为迎宾内某个原生动作或见人事件。"
    "execution_kind=behavior引用行为ID，task引用任务编排board_id；阶段是事件参数，不拆成四个事件。"
    "context_page.has_more 表示还有内容，不能把当前页当作全部；未列出不表示不存在。"
    "已保存配置的存在性与当前执行资格分别判断；可从当前索引查询的信息先读取，不要求用户重复提供。"
    "索引中的 executable=false 和 execution_reasons 表示对象存在但当前受限，不表示没有学过。"
    "capability_changed 或 invalid_definition 的行为不能直接执行或作为有效引用；先按确切 ID 查询，"
    "结合当前能力说明限制，需修订时通过原教导确认流程保存，不自动恢复或替换动作。"
    "原生动作、行为库与任务编排各有职责：单个动作直接放在任务编排graph转换的steps中，不创建独立行为；"
    "一条step的多个合法源状态候选仍只算一个动作，动作前后姿态也不算额外动作。"
    "行为是可复用的多动作执行单元，可以是动作链，也可以有内部状态、等待和分支；可独立手动执行，也可由多个任务编排引用。临时执行原生动作直接用设备工具，不创建配置。"
    "事件响应统一以boards提交任务状态图，behavior是任务编排内部主图，不是新增行为库资源；启动事件只写在图入口转换的trigger中，后端从完整图生成监听，不再提交entries或另一份启动trigger。"
    "任务编排转换可用behavior={behavior_key,completion}引用同一草案新建的多动作行为，后端在预览和确认时解析teaching_id。"
    "新任务编排的boards[].behavior仍须包含expected_revision=0、name和definition={graph}，origins由后端统一设置，引用只放graph.transitions[].behavior，不直接放在任务编排behavior字段。"
    "行为和主图的origins由后端统一设置为user_delegated和agent_autonomous，作者可省略；启用的图入口事件在确认保存后由后端登记监听，保存和编辑本身不执行动作。图的动作目标节点用目录completion_state，不能把dst的临时执行状态当作完成状态。"
    "修改先读取board_id、主图及自动响应启停元信息的确切版本；保留原启停状态，启动事件直接修改图入口trigger，不另外修改监听定义；不改写设备基础状态机。"
    "先读取可能复用行为的完整定义，核对动作顺序、参数、条件、来源、内部等待及结束方式，"
    "语义一致时沿对象所属unit_id查询，再以teaching_id引用，不按相同名称或单个动作认定可以复用；候选 revision 由后端解析为最新行为版本，无需单独升级引用。"
    "只将需要独立保存或复用的多动作过程提为行为；不把任务编排的每个分支、事件或原生动作另存成行为。"
    "例如迎宾时闪烁后亮紫灯、跳舞时独立熄灭，是两个独立任务；迎宾后亮紫灯并等待跳舞才熄灭，是同一任务中的连续流程。"
    "入口由graph.entry和graph.entries中的节点确定，入口出边trigger同时定义监听与首步事件；后续节点的非空trigger只在本次执行到达后等待，不因设备物理状态相同或节点入度而成为启动入口。"
    "同一次流程中的不同事件、内部等待和决策仍保留在同一graph；事件后的选择写在相应graph.decisions中，后续修改仍修改原任务编排。"
    "先按用户完整任务组织状态图，再区分事件、决策、动作、内部等待和结束方式；不按事件数量、内部策略数量或工具数量划分任务编排。"
    "行为名称使用简短的描述性用途名称，优先沿用用户称呼；不罗列动作、参数、顺序或触发条件，"
    "effect_text与definition分别说明和定义具体流程、内部等待及结束方式。任务编排名称概括编排目的，启动绑定不是用户单独管理的策略。"
    "事件后的决策属于同一状态图，可为固定选择mode=fixed、条件选择mode=conditions或智能选择mode=agent；用户只指定确定响应时用fixed，不另加智能判断。"
    "用户要求根据人的忙闲、互动意愿或自身情况自主选择时，用同图graph.decisions的mode=agent，"
    "把判断偏好写入instructions，响应方式写成合法动作分支及situation；只有一个动作分支也须调用智能判断，并允许skip。"
    "忙闲等语义偏好不要求虚构新的事件或硬条件字段；已声明的见人、手势等事件负责触发，"
    "智能判断只使用当次真实观察与设备状态，缺少忙闲证据时不猜测，允许insufficient_information或不打扰。"
    "graph.decisions的instructions和分支situation只表达agent模式的额外选择偏好，不复述trigger，其他模式留空；允许不行动或信息不足，文字偏好不是已经发生的观察。"
    "同一组合提案的新行为有局部key，任务图的behavior调用用behavior_key引用它，确认时由后端原子保存并解析真实ID；启动监听由确认后的图入口事件派生。"
    "行为 definition 只用 steps 或 graph（二选一）；origins和可复用属性由后端统一确定，无需填写。"
    "画布中的图是触发与流程定义的唯一来源：修改入口事件并保存时，后端原子替换旧监听；修改后续等待事件只改变当前流程，引用的子行为内部事件不额外登记为调用任务的全局入口。"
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
    "提案前逐项核对每个新增行为和任务对应用户哪部分要求，未遗漏顺序、参数、内部等待或结束条件；"
    "缺少的信息会改变实际响应时才追问，不为命名或系统可确定的配置反复确认。"
    "training_selection 只是当前查看对象，可只含确切 teaching_id 表示整个行为；"
    "transition_id 若存在是该行为中的 Card 原生转换 ID，不是图内连线 ID，也不借用子行为转换。"
    "独立要求创建新对象，只有明确修改才引用原 ID/expected_revision。"
    "修订待确认组合草案须显式 supersedes_proposal_id，并保留本轮未要求修改的其他对象。"
    "草案需用户确认，编辑和提案均不执行。保存、加载和物理完成分别报告；只有保存回执才能说已记住。"
    "graph 等待不代表整次完成；behavior_graph_finished=true 才表示终结，结果仍以真实回执为准。"
    "只读查询不产生草案或动作。未限定ID且已遍历全部分页的空列表才表示当前作用域内无对象，不推测旧数据仍待清理。"
    "旧教导与旧草案已作废，不迁移、不恢复，不为它们建立另一条响应路径。"
)

DECISION_GUIDANCE = (TEACHING_GUIDANCE +
    "training 中的 behaviors 与 policies 是本轮重新读取的配置，配置条件和目标状态不是当前事实。"
    "用户明确请求执行已有行为时用 apply_training 引用 unit_id/teaching_id/revision，沿用保存参数。"
    "overrides 仅包含本次明确修改的单链参数，长期变更应提出新版本组合草案。"
    "事件触发只沿已确认图入口派生的有效监听启动完整流程，后续事件恢复已到达的等待位置；不把旧教导定义或回复emotion当作自动动作映射。"
    "普通回复 emotion 仅表示本轮表达，不证明他人情绪、身份或已经执行物理动作。"
    "定时使用图入口转换trigger中的system.timer，不用于后续内部等待；daily的time为HH:mm、once的at为YYYY-MM-DDTHH:mm、"
    "delay 的 minutes 从本版本确认生效计算，timezone 默认 Asia/Shanghai，错过不补做。"
    "跨设备事件使用event_sources的确切来源；where.action为单个确切动作，不支持动作数组或OR。"
    "执行过程device.execution使用source_unit_id/execution_kind/execution_id/phase四个确切条件；"
    "名称用于查找，引用保存ID；等待或结果未知不是结束，子行为结束不表示外层任务结束。"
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
        if record['desired_status'] == 'removed':
            continue
        reasons = service.configuration_reasons(record, catalog, origin_kind=origin_kind)
        if reasons:
            record = {**record, 'executable': False,
                      'execution_reasons': reasons}
        result['behaviors'].append(record)
    from cloud.agents.common.training.responses.service import policy_projection
    result['policies'] = [policy_projection(row, records, catalog)
                          for row in policies if row['desired_status'] != 'removed']
    result['boards'] = boards
    # Only explicit list_training queries need the Card catalog. Keep it server-side
    # here for validation, and disclose the saved behavior and policy indexes.
    from cloud.agents.common.training.model_context import training_view
    return {**training_view(result), 'transitions': []}
