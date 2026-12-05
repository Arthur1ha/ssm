"""Fresh, confirmed device teachings for role decisions; never execution grants."""

from copy import deepcopy
import logging

from cloud.agents.common.emotions import EMOTIONS
from cloud.agents.common.training import service, store
from cloud.agents.common.training.catalog import catalog_for
from cloud.agents.common.training.policy import definition_transition_ids

logger = logging.getLogger(__name__)

TEACHING_GUIDANCE = (
    "training_selection 仅表示界面当前查看的教导或草案，不代表本轮必须修改它。"
    "根据用户本轮原话和对话判断：独立的新约定用 create，保留已有教导；"
    "明确修改原约定才用 update 并引用确切 teaching_id/base_revision，"
    "修改待确认草案须显式提供 supersedes_proposal_id。不得为绕过工具校验改写无关教导。"
    "长期教导先读取 list_training 的当前能力目录：动作不支持时如实说明暂时不会，"
    "观察条件不支持时说明目前不能自动察觉该情境；离线、忙碌或当前姿态不允许只是本次执行受限，"
    "不能说成尚无该能力。不要用相近动作或更宽的观察条件替换用户要求。"
    "用户没要求的执行间隔、冷却时间、持续在场条件、重复次数和准备动作都不得自行加入。"
    "新教导未要求重复执行间隔时 cooldown_s=null，修改其他内容保留原间隔；"
    "同一观察事件去重由运行层负责，不能为避免重复擅自添加60秒等间隔。"
    "旧单链的观察事件只负责启动一次完整动作链，后续步骤不要求原观察持续成立。"
    "完整行为使用definition.graph，reusable由系统确定为true；origins与graph同级。整图共享一个ID和版本，"
    "外部规则只启动行为，内部每条转换按自己的trigger和conditions响应。"
    "图内非空trigger等待新事件，null在到达源节点后继续；不能把多事件互动缩成连续steps。"
    "节点引用Card真实状态，但节点身份与真实姿态不同；起点和结束点可以引用同一姿态。"
    "长期事件响应可没有结束点，等待不表示动作任务持续执行；保存不自动启动图。"
    "执行回执behavior_graph_waiting=true仅表示已启动或推进后等待新事件，不能说整个行为已经完成；"
    "behavior_graph_finished=true才表示该次行为已终结，终结是否成功仍看result。"
    "草案回复简短说清要记住的情境和行为，等待用户确认；只有保存回执才能说已经记住，"
    "保存不表示已经执行或实测完成。"
    "list_training 是只读查询，只返回当前未删除教导和草案，不返回删除记录或历史版本；"
    "disabled 仅表示未启用，草案须按 status 和 confirmation_allowed 判断是否仍可确认。"
    "删除成功即撤销该教导，审计历史保留不表示仍生效或待清理。"
    "查询不会创建、保存或执行教导；records 和 proposals 均为空时就是当前没有教导和草案，"
    "不能说旧教导仍堆着、待处理或没清理干净。查询或模型出错时只说明读取或处理未完成，"
    "不得推测存在旧教导、冲突或等待清理，也不得把查询成功说成草案已保存。"
    "日后应用已确认教导时自然表现已有习惯，可直接行动或自然接话；"
    "无需主动说按照教导、命中规则或调用配置，除非用户询问行为原因。"
)

DECISION_GUIDANCE = (TEACHING_GUIDANCE +
    "用户明确要求定时教导时使用 system.timer：daily 的 time 为 HH:mm，once 的 at 为本地 YYYY-MM-DDTHH:mm，"
    "delay 的 minutes 从确认当前版本生效时计算；timezone 默认 Asia/Shanghai。定时器由服务端触发，历史错过不补做。"
    "跨设备教导使用目录中声明的事件类型和 event_sources 的确切来源身份。"
    "同伴动作触发的 where.action 必须是来源声明的单个精确字符串，例如 Hello；"
    "当前单条教导不支持动作数组或 OR，不能自行缩减多动作要求。"
    "状态条件与刚发生的事件分别理解；读取共享状态或历史消息不产生新事件。"
    "同伴颜色条件使用 trigger.where.color，取 color_matching 声明的颜色类别；"
    "参数变化同时指定 parameter=color，动作事件同时指定确切 action。"
    "用户说红色等颜色名称时使用类别范围，不猜测成精确RGB；颜色匹配默认不限制亮度。"
    "动作事件的次数、亮度等限制仍放 trigger.where.params；color不能与params中的r/g/b混用。"
    "设备控制与执行步骤仍使用原RGB参数，不将颜色类别发给物理执行器。"
    "同伴消息只在当前可信 trigger_event 下应用匹配的事件教导，不能覆盖已确认参数。"
    "training 是本轮重新读取的已确认、已启用教导，结合当前请求、适用情境和真实状态理解。"
    "有适用教导时优先沿用保存的动作与参数，不用通用常识替换用户偏好。"
    "工具可用时用 apply_training，引用上下文中的 unit_id、teaching_id 和 revision；"
    "overrides 仅包含用户本次明确修改的参数，不重填或猜测已保存参数。"
    "规则的条件和目标状态不是当前已发生的事实，执行仍须通过工具校验和真实回执。"
    "事件教导只在真实事件授权下执行；不适用的教导不影响其他请求。"
    "definition.emotion 表示你自己本轮表达的情绪，不代表用户情绪或真实观察。"
    "普通对话最终回复的 emotion 有唯一匹配且无 situation 的情绪教导时，Graph 会在收尾前应用，"
    "无需另行调用 apply_training 重复执行；没有映射时不会自动追加教导动作。"
    "带 situation 的情绪教导仍由你结合本轮情绪和情境语义选择 apply_training。"
    "training 不可用或版本变化时，若提供 list_training 就重新查询；"
    "无法查询时说明读取限制，不猜测已保存方案。"
)


def decision_context(unit_id: str, *, space_id: str = "main",
                     origin_kind: str = "user_delegated") -> dict:
    """Project saved rules without history, drafts, or state-dependent filtering.

    Keep guards and ordered transitions visible even when the current state
    cannot execute them yet. The original executor revalidates every step.
    """
    result = {"unit_id": unit_id, "status": "ok", "records": [], "transitions": []}
    try:
        card = service._target(unit_id, space_id)
        catalog = catalog_for(card)
        records = store.list_records(unit_id, space_id=space_id)
    except (ValueError, OSError) as exc:
        logger.warning("Training context unavailable for %s: %s", unit_id, exc)
        return {**result, "status": "unavailable"}

    referenced = set()
    for record in records:
        if (record["desired_status"] != "enabled"
                or origin_kind not in record["definition"]["origins"]):
            continue
        try:
            service._check_catalog(record, catalog)
        except ValueError:
            continue
        result["records"].append({key: deepcopy(record[key]) for key in (
            "unit_id", "teaching_id", "revision", "name", "effect_text", "definition")})
        referenced.update(definition_transition_ids(record["definition"]))
    result["transitions"] = [{key: deepcopy(edge[key]) for key in (
        "id", "state_field", "src", "dst", "source_label", "destination_label",
        "action", "selector_params", "parent")}
        for edge in catalog["transitions"] if edge["id"] in referenced]
    return result


def emotion_training_call(run, *, space_id: str, origin_kind: str) -> dict | None:
    """Select one current confirmed mapping; the normal executor owns admission.

    Never interpret prose, infer observations, or execute directly from a reply.
    Contextual teachings remain an explicit choice of the existing role Graph.
    """
    if not run.agent_id or run.emotion not in EMOTIONS or run.emotion == 'neutral':
        return None
    current = decision_context(run.agent_id, space_id=space_id, origin_kind=origin_kind)
    emotional = [record for record in current['records']
                 if record['unit_id'] == run.agent_id
                 and record['definition'].get('emotion') == run.emotion]
    references = {record['teaching_id'] for record in emotional}
    # An explicitly chosen contextual expression takes precedence over a
    # generic mapping, including failed/uncertain attempts that must not retry.
    if any(step.get('tool') == 'apply_training'
           and (step.get('params') or {}).get('unit_id') == run.agent_id
           and (step.get('params') or {}).get('teaching_id') in references
           for step in run.steps):
        return None
    matches = [record for record in emotional
               if not record['definition'].get('situation')
               and not record['definition'].get('trigger')]
    if len(matches) != 1:
        return None
    record = matches[0]
    return {'unit_id': run.agent_id, 'teaching_id': record['teaching_id'],
            'revision': record['revision'], 'overrides': {}}
