"""Training tools: preview through the authenticated API, never confirm."""
import asyncio
import base64
import json
import os
import time
import urllib.parse
import urllib.error
import urllib.request
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field
from cloud.agents.common.training.models import (
    ApplyTraining, TeachingBehaviorEdit, TeachingPolicyEdit, TeachingProposalRequest, TeachingBoardEdit,
)
from cloud.agents.common.training.policy import definition_transition_ids, validate_definition, step_parameters
from cloud.space.execution import ExecutionContext

class ListTraining(BaseModel):
    """只读分页查询 Card 能力、行为库、任务编排、内部启动绑定和组合草案；默认只返回索引。

    教导前先查询；复用前读取完整定义，核对顺序、参数、条件、来源、等待和结束方式，
    一致时引用确切 teaching_id/revision，不按相同名称或单个动作判断可复用。
    disabled 不生效，查询不保存也不执行；空结果不表示存在待清理旧教导。
    查看/修改定义或动作参数时用 details=true，并提供确切 teaching_id、policy_id、
    proposal_id、board_id、transition_ids 或 event_ids。任务编排主图用返回的behavior_id确切读取。
    未指定ID时始终返回索引（即使details=true），只列可教导转换；索引按offset/limit分页。
    指定ID时只返回所选类别和对象，不受offset/limit影响；缺失ID见context_page.missing_ids。
    查询对象时unit_id必须使用该对象所属设备；event_sources.executions对象带有自己的unit_id。
    context_page.has_more=true 时继续翻页，不把未列出的项目当作不存在。
    跨设备行为/任务联动先用event_ids=['device.execution']、details=true读取来源及executions，
    按名称查到确切execution_kind/execution_id；一个执行过程事件以phase区分started/ended/failed/cancelled。
    """
    model_config = ConfigDict(extra='forbid', strict=True)
    unit_id: str
    details: bool = False
    teaching_id: str | None = None
    policy_id: str | None = None
    proposal_id: str | None = None
    board_id: str | None = None
    transition_ids: list[str] = Field(default_factory=list, max_length=20)
    event_ids: list[str] = Field(default_factory=list, max_length=20)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=40)


class ProposeTraining(BaseModel):
    """提出一次教导组合草案，用户确认后原子保存；本工具不保存或执行。

    先 list_training，区分原生动作、可复用的多动作流程与任务编排。
    按独立的执行生命周期组织任务：能独立触发、独立完成且没有流程依赖的响应分别保存为任务；同一次流程的等待、分支和循环保留在一张任务图。
    单个动作直接放 boards[].behavior.definition.graph 转换的 steps，不创建独立行为。
    行为是可复用的多动作执行单元，可为动作链或含内部状态、等待和分支的图，可单独执行或被多个任务编排引用；多个合法源状态候选、前后状态不算多个动作。
    事件响应使用boards的完整任务状态图；启动事件仅写在graph.entry/graph.entries入口出边的trigger中，后端从图生成监听，不提交entries或另一个启动trigger。
    后续事件只在流程到达该节点后等待，不因相同设备状态或节点入度变为入口。事件后的选择写在graph.decisions，后续修改仍修改原图。
    例如迎宾时闪烁后亮紫灯、跳舞时独立熄灭，是两个任务；迎宾后亮紫灯并等待跳舞才熄灭，是一个连续流程。
    新任务编排的boards[].behavior必须是完整主图定义：expected_revision=0、name和definition.graph；origins由后端统一设置。
    引用已有或同草案新建行为时，把behavior={teaching_id或behavior_key,completion}放在主图graph.transitions[]内。
    boards[].behavior本身不能直接填写behavior_key/completion。
    转换引用behavior时，结束方式只写behavior.completion（return/finish），不同时写转换顶层completion；顶层completion仅供原生steps使用。
    行为和主图的origins由后端统一设置为user_delegated和agent_autonomous；确认保存后由后端登记启用的图入口监听，编辑或保存本身不执行动作。
    图的动作目标节点使用目录completion_state；dst不一定是完成状态，例如导航进入移动而完成后回到站立。挥手等动作的执行进度不作为身体状态节点。
    任务编排转换behavior可用behavior_key引用同一草案behaviors中新建的多动作流程，保存前由后端解析ID。
    用户明确只学多动作行为时使用 behaviors，未要求事件时不添加启动绑定。
    同一次执行中的事件分支、阶段依赖、等待和结束均保留在同一graph；独立响应分别拥有自己的启动与完成。
    智能响应：候选可引用已有行为，允许不行动；不为策略重复创建行为。
    复用先读取完整定义并核对动作顺序、参数、条件、来源、等待及结束方式，
    不以同名或相同基础动作判断等价，不按对象数量决定怎样拆分。
    同一草案新行为用key标识，任务图通过behavior_key引用；已有行为用teaching_id引用，不能复制现有行为的动作重新保存。
    行为 definition 只包含 steps 或 graph（二选一）；origins和可复用属性由后端统一确定，作者可省略。
    行为名称是简短的描述性用途名称，优先沿用用户称呼，不罗列具体动作、参数或顺序；
    effect_text 说明实际流程与结束方式，definition 保存动作细节。
    事件后的选择属于graph.decisions，按source+trigger绑定转换组，模式为fixed/conditions/agent；确定响应使用fixed，只有额外语义判断才用agent。
    图内智能偏好放decision.instructions和转换situation，不复述trigger；fixed/conditions留空。
    按人的忙闲、互动意愿或自身情况自主选择时使用graph.decisions.mode=agent；即使只有一个动作候选也需智能判断，允许skip。
    语义偏好写instructions，不虚构忙闲事件或硬条件字段；缺少当次观察时允许信息不足或不打扰。
    启动监听由后端从图入口事件派生；修改首事件时直接修改该转换trigger，保留response_enabled及entry_settings启停元信息和确切版本，不另写policy.definition.trigger。
    graph 内每条转换可有自己的 trigger 和 conditions：null 表示到达后继续，
    非空表示新鲜事件；入口事件同时负责启动和首步触发，后续事件只推进当前执行。graph只有一个ID/版本。
    定时system.timer只允许写在图入口转换trigger，不作为后续等待；user.request由认证用户请求驱动，不产生自动监听。
    相同完成状态可复用同一状态节点自循环；原生转换 completion=finish 执行成功后结束本图，
    continue 则继续或等待新事件。不要为一次动作复制相同状态节点，也不要制造无限自动循环。
    节点与转换必须来自目录；动作参数放每步 defaults，观察条件放 trigger.where。
    普通步骤仅同动作，明确姿态 goal 才可按实际源姿态选择不同动作；不自行追加准备动作。
    不添加用户没要求的额外触发事件、冷却、重复次数、持续在场条件或动作，不以改事件绕过能力校验。
    不用相近动作或事件静默替代缺失能力；替代改变实际行为时先说明差异并等待用户接受。
    提案前核对所有对象均对应用户要求，保留顺序、参数、等待、结束与智能偏好；
    缺项会改变实际响应时才追问，不为命名或系统可确定的配置反复确认。
    已有行为仍按确切ID读取；缺少自动调用来源时，通过原教导确认流程修订保存，不绕过执行校验。
    update/remove 引用确切 ID 和 expected_revision，独立新要求用 create。
    修订待确认组合草案显式 supersedes_proposal_id，保留未要求修改的行为和策略。
    training_selection 仅是当前查看对象，不授权改写无关内容。
    身份、观察和定时事件只用目录已声明的事件及字段；信息不足应说明缺项。
    对其他设备已创建行为或任务的开始/结束/失败/取消响应，使用device.execution，
    where={source_unit_id,execution_kind,execution_id,phase}，从event_sources.executions读取确切对象，
    execution_kind为behavior或task，phase为started/ended/failed/cancelled；不以原生动作或感知事件替代整个行为/任务。
    """
    model_config = ConfigDict(extra='forbid', strict=True)
    unit_id: str
    behaviors: list[TeachingBehaviorEdit] = Field(default_factory=list, max_length=12)
    policies: list[TeachingPolicyEdit] = Field(default_factory=list, max_length=12)
    boards: list[TeachingBoardEdit] = Field(default_factory=list, max_length=12,
        description='按独立执行生命周期组织任务，独立触发且独立完成的响应分别保存；同一流程的事件、分支及等待保留在同图。启动事件只写图入口trigger，由后端派生监听。原生动作内联steps，多动作过程引用共享行为；修改沿用board_id、主图及启停元信息确切版本')
    supersedes_proposal_id: str | None = None

SCHEMAS = {'list_training': ListTraining, 'propose_training': ProposeTraining,
           'apply_training': ApplyTraining}


class TrainingAPIError(ValueError):
    def __init__(self, code, *, status_code, details=None):
        super().__init__(code)
        self.status_code, self.details = status_code, details


def _retry_baseline(attempt):
    """Keep valid intent fragments while allowing the reported field to be fixed."""
    params = deepcopy(attempt.get('params') or {})
    for error in (attempt.get('result') or {}).get('validation_errors', []):
        path = error.get('loc') or []
        if not path or error.get('type') == 'missing':
            continue
        parent = params
        try:
            for key in path[:-1]:
                parent = parent[key]
            key = path[-1]
            value = parent[key]
            # A model-level validator can reject a whole graph combination;
            # its valid children still carry the user's original constraints.
            if error.get('type') == 'value_error' and isinstance(value, (dict, list)):
                if (str(error.get('msg', '')).removeprefix('Value error, ') == 'behavior_call_owns_completion'
                        and isinstance(value, dict) and value.get('completion') == 'finish'
                        and isinstance(value.get('behavior'), dict)
                        and value['behavior'].get('completion') == 'finish'):
                    # Both fields requested the same ending. Only the nested
                    # behavior call owns it; retain that valid constraint.
                    value.pop('completion')
                continue
            if isinstance(parent, dict):
                parent.pop(key, None)
            elif isinstance(parent, list):
                parent[key] = None
        except (KeyError, IndexError, TypeError):
            continue
    return {**attempt, 'params': params}


def _preserves_fragment(previous, current):
    if isinstance(previous, dict):
        return isinstance(current, dict) and all(
            key in current and _preserves_fragment(value, current[key])
            for key, value in previous.items())
    if isinstance(previous, list):
        return isinstance(current, list) and len(previous) == len(current) and all(
            before is None or _preserves_fragment(before, after)
            for before, after in zip(previous, current))
    return previous == current


def _preserves_conditions(previous, current):
    return all(any(_preserves_fragment(condition, candidate) for candidate in current)
               for condition in previous if isinstance(condition, dict))


def _board_entry_settings(value):
    if not isinstance(value, list):
        return value
    # Failed schema calls retain explicit null IDs; validated repairs omit
    # them. Neither representation names a policy; real IDs stay protected.
    return [{**row, 'policy_id': row.get('policy_id')} if isinstance(row, dict) else row
            for row in value]


def _new_board_drafts(boards):
    """Only unassigned drafts may change their presentation boundaries."""
    if not isinstance(boards, list):
        return False
    for board in boards:
        if not isinstance(board, dict):
            return False
        behavior, settings = board.get('behavior') or {}, board.get('entry_settings') or []
        if (not isinstance(behavior, dict) or not isinstance(settings, list) or 'entries' in board
                or board.get('board_id') or board.get('expected_revision', 0) != 0
                or board.get('policy_ids') or board.get('policy_removals')
                or behavior.get('teaching_id') or behavior.get('expected_revision', 0) != 0
                or any(entry is not None and (not isinstance(entry, dict) or entry.get('policy_id')
                       or entry.get('expected_revision', 0) != 0) for entry in settings)):
            return False
    return True


def _board_retry_requirements(boards, catalog):
    """Compare event/action relationships without treating generated IDs as intent.

    This is a static draft comparison, not an execution planner. Real device
    states come from the Card. Invalid draft endpoints can therefore be fixed
    to the declared action's unique source/completion state without weakening
    a valid state constraint, action sequence or internal event dependency.
    """
    from cloud.agents.common.training.policy import _partial_params
    native = {edge['id']: edge for edge in catalog.get('transitions', [])}
    events, actions, links = [], [], []

    def execution(edge):
        result = {}
        if edge.get('behavior'):
            result['behavior'] = deepcopy(edge['behavior'])
        if edge.get('steps'):
            result['steps'] = []
            for step in edge['steps']:
                if not isinstance(step, dict):
                    continue
                selected = [native[key] for key in step.get('transition_ids', []) if key in native]
                item = {key: deepcopy(step[key]) for key in ('conditions', 'goal_state') if key in step}
                if selected:
                    item['actions'] = sorted({json.dumps({
                        'action': row['action'], 'selector_params': row.get('selector_params', {})},
                        sort_keys=True) for row in selected})
                defaults = {}
                supplied = step.get('defaults') or {}
                for key, value in (supplied.items() if isinstance(supplied, dict) else []):
                    try:
                        for row in selected:
                            _partial_params(row.get('params_schema', {}), {key: value}, fragment=True)
                    except (ValueError, TypeError):
                        continue  # Invalid parameters are repairable, not user constraints.
                    defaults[key] = deepcopy(value)
                if defaults:
                    item['defaults'] = defaults
                result['steps'].append(item)
        return result

    def state(node, selected, *, completed=False):
        value = [node.get('field'), node.get('value')] if node else None
        permitted = {(row['state_field'], row.get('completion_state', row['dst']) if completed else row['src'])
                     for row in selected}
        if value is not None and tuple(value) in permitted:
            return value
        if len(permitted) == 1:
            return list(next(iter(permitted)))
        return value

    for board in boards:
        definition = (board.get('behavior') or {}).get('definition') or {}
        definition = definition if isinstance(definition, dict) else {}
        graph = definition.get('graph') or {}
        graph = graph if isinstance(graph, dict) else {}
        nodes = {node['id']: node for node in graph.get('nodes') or [] if isinstance(node, dict) and 'id' in node}
        edges = [edge for edge in graph.get('transitions') or [] if isinstance(edge, dict)]
        starts = {graph.get('entry'), *(graph.get('entries') or [])}
        for edge in edges:
            if edge.get('trigger') is not None:
                event = {'trigger': deepcopy(edge['trigger']),
                         'response_enabled': board.get('response_enabled', True)}
                if graph.get('entry') in nodes and edge.get('source') in nodes:
                    event['starts'] = edge.get('source') in starts
                events.append(event)
        terminals = set(graph.get('terminals') or []) - {graph.get('entry'), *(graph.get('entries') or [])}
        edge_actions = {}
        for index, edge in enumerate(edges):
            content = execution(edge)
            if not content:
                continue  # A schema-rejected reference may not yet have an execution definition.
            steps = [step for step in edge.get('steps') or [] if isinstance(step, dict)]
            first = [native[key] for key in (steps[0].get('transition_ids', []) if steps else []) if key in native]
            last = [native[key] for key in (steps[-1].get('transition_ids', []) if steps else []) if key in native]
            content['origins'] = [origin for origin in definition.get('origins') or [] if isinstance(origin, str)]
            for key in ('conditions', 'situation'):
                if edge.get(key):
                    content[key] = deepcopy(edge[key])
            source = state(nodes.get(edge.get('source')), first)
            target = state(nodes.get(edge.get('target')), last, completed=True)
            if source is not None:
                content['source_state'] = source
            if target is not None:
                content['target_state'] = target
            # A malformed entry/terminal overlap cannot make an otherwise
            # valid finish self-loop impossible to repair.
            content['finishes'] = edge.get('completion') == 'finish' or edge.get('target') in terminals
            decision = next((row for row in graph.get('decisions') or []
                if isinstance(row, dict) and row.get('source') == edge.get('source')
                and row.get('trigger') == edge.get('trigger')), None)
            if decision:
                content['decision'] = {key: deepcopy(decision[key]) for key in ('mode', 'instructions') if key in decision}
            if graph.get('entry') in nodes and edge.get('source') in nodes:
                content['starts'] = edge.get('source') in starts
            edge_actions[index] = [{**content, 'trigger': deepcopy(edge.get('trigger'))}]
            actions.extend(edge_actions[index])
        for index, edge in enumerate(edges):
            for next_index, following in enumerate(edges):
                if (edge.get('target') != following.get('source')
                        or edge.get('completion') == 'finish' or edge.get('target') in terminals):
                    continue
                for before in edge_actions.get(index, []):
                    for after in edge_actions.get(next_index, []):
                        links.append({'before': before, 'after': after})
    return events, actions, links


def _preserve_new_board_request(previous, current, catalog):
    def preserves(before, after):
        if isinstance(before, dict):
            return isinstance(after, dict) and all(
                (set(value) <= set(after.get(key, [])) if key == 'origins' else
                 key in after and preserves(value, after[key])) for key, value in before.items())
        if isinstance(before, list):
            return isinstance(after, list) and len(before) == len(after) and all(
                a is None or preserves(a, b) for a, b in zip(before, after))
        return before == after

    def complete_board(board):
        definition = (board.get('behavior') or {}).get('definition')
        graph = definition.get('graph') if isinstance(definition, dict) else None
        edges = graph.get('transitions') if isinstance(graph, dict) else None
        return isinstance(edges, list) and bool(edges) and all(isinstance(edge, dict) and (
            edge.get('behavior') or isinstance(edge.get('steps'), list) and edge['steps']
            and all(isinstance(step, dict) for step in edge['steps'])) for edge in edges)
    complete = all(complete_board(board) for board in previous)
    for kind, (before_rows, after_rows) in enumerate(zip(_board_retry_requirements(previous, catalog),
                                                        _board_retry_requirements(current, catalog))):
        if (kind == 0 or complete) and len(before_rows) != len(after_rows):
            raise ValueError('training_board_intent_changed_on_retry: preserve every event, action, condition and sequence')
        remaining = list(after_rows)
        for before in before_rows:
            match = next((index for index, after in enumerate(remaining) if preserves(before, after)), None)
            if match is None:
                raise ValueError('training_board_intent_changed_on_retry: preserve every event, action, condition and sequence')
            remaining.pop(match)


def _preserve_behavior_request(arguments, attempts, catalog):
    """Keep one original behavior baseline; rejected repairs cannot redefine it."""
    definition = arguments.get('definition') or {}
    edges = {edge['id']: edge for edge in catalog.get('transitions', [])}
    def actions(step):
        return {(edges[key]['action'], json.dumps(edges[key].get('selector_params', {}), sort_keys=True))
                for key in step.get('transition_ids', []) if key in edges and edges[key].get('action')}
    def steps(value):
        graph = value.get('graph') or {}
        rows = ([step for edge in graph.get('transitions', []) if isinstance(edge, dict)
                 for step in edge.get('steps', [])] if graph else value.get('steps', []))
        return [row for row in rows if isinstance(row, dict)]
    new_steps = steps(definition)
    for attempt in attempts:
        old = attempt.get('params') or {}
        before = old.get('definition') or {}
        old_steps = steps(before)
        if not old_steps and not isinstance(before.get('graph'), dict):
            continue
        if before.get('graph'):
            previous_graph, current_graph = before['graph'], definition.get('graph')
            if (not current_graph or any(key in previous_graph and not _preserves_fragment(
                    previous_graph[key], current_graph.get(key)) for key in ('entry', 'entries', 'terminals', 'nodes'))):
                raise ValueError('training_graph_changed_on_retry: preserve the requested states, entry and endings')
            previous_edges = previous_graph.get('transitions', [])
            current_edges = current_graph.get('transitions', [])
            if len(previous_edges) != len(current_edges):
                raise ValueError('training_graph_changed_on_retry: preserve every transition')
            for previous, current in zip(previous_edges, current_edges):
                if any(key in previous and not _preserves_fragment(previous[key], current.get(key))
                       for key in ('id', 'source', 'target', 'trigger', 'completion')):
                    raise ValueError('training_graph_changed_on_retry: preserve transition events and connections')
                if previous.get('behavior') and not _preserves_fragment(previous['behavior'], current.get('behavior')):
                    raise ValueError('training_graph_changed_on_retry: preserve behavior reference and ending')
                if not _preserves_conditions(previous.get('conditions', []), current.get('conditions', [])):
                    raise ValueError('training_guard_removed_on_retry')
        if not {origin for origin in before.get('origins', []) if isinstance(origin, str)} <= set(definition.get('origins', [])):
            raise ValueError('training_scope_weakened_on_retry')
        if len(old_steps) != len(new_steps):
            raise ValueError('training_sequence_changed_on_retry: preserve all requested steps and their order')
        for previous, current in zip(old_steps, new_steps):
            previous_actions, current_actions = actions(previous), actions(current)
            if previous_actions and current_actions and not previous_actions & current_actions:
                raise ValueError('training_sequence_changed_on_retry')
            if not _preserves_conditions(previous.get('conditions', []), current.get('conditions', [])):
                raise ValueError('training_guard_removed_on_retry: preserve identity and transition conditions')
            if 'goal_state' in previous and previous['goal_state'] != current.get('goal_state'):
                raise ValueError('training_goal_changed_on_retry')
        # Later attempts may themselves have been rejected for changing this
        # baseline. Treating every attempted repair as another constraint can
        # make returning to the original request impossible (A -> B -> A).
        return


def _preserve_event_request(arguments, attempts, catalog):
    """A validation repair preserves the original behavior and policy intent."""
    # Schema rejection means nothing was dispatched, not that the original
    # requested conditions may be discarded. Anchor to the first proposal so
    # rejected intermediate repairs cannot become additional requirements.
    attempts = [_retry_baseline(attempt) for attempt in attempts
        if attempt.get('tool') == 'propose_training'
        and isinstance(attempt.get('params'), dict)
        and attempt['params'].get('unit_id') == arguments.get('unit_id')
        and any(attempt['params'].get(field) for field in ('behaviors', 'policies', 'boards'))]
    proposal_locked = any((attempt.get('result') or {}).get('result') in {
        'ok', 'accepted', 'executing', 'unknown', 'timeout'} for attempt in attempts)
    attempts = attempts[:1]
    if attempts:
        original = attempts[0]['params']
        if original.get('supersedes_proposal_id') != arguments.get('supersedes_proposal_id'):
            raise ValueError('training_components_changed_on_retry')
        previous_boards, current_boards = original.get('boards', []), arguments.get('boards', [])
        result = attempts[0].get('result') or {}
        rejected = result.get('result') in {'rejected', 'error', 'failed', 'blocked'} or result.get('execution_phase') == 'validation'
        reorganize_boards = (rejected and not proposal_locked
            and previous_boards and _new_board_drafts(previous_boards) and _new_board_drafts(current_boards))
        if reorganize_boards:
            _preserve_new_board_request(previous_boards, current_boards, catalog)
        for field in ('behaviors', 'policies', 'boards'):
            if field == 'boards' and reorganize_boards:
                continue
            previous, current = original.get(field, []), arguments.get(field, [])
            if isinstance(previous, list) and len(previous) != len(current):
                raise ValueError('training_components_changed_on_retry')
            for before, after in zip(previous, current):
                if isinstance(before, dict) and any(key in before and before[key] != after.get(key)
                        for key in ('key', 'operation', 'teaching_id', 'policy_id', 'board_id', 'expected_revision')):
                    raise ValueError('training_components_changed_on_retry')
        for before, after in ([] if reorganize_boards else zip(previous_boards, current_boards)):
            if not isinstance(before, dict):
                continue
            previous = before.get('behavior')
            if previous and after.get('behavior'):
                _preserve_behavior_request({'unit_id': arguments['unit_id'], **after['behavior']},
                    [{'params': {'unit_id': arguments['unit_id'], **previous}}], catalog)
            for key in ('entry_settings', 'response_enabled', 'policy_ids', 'policy_removals'):
                previous_value, current_value = before.get(key), after.get(key)
                if key == 'entry_settings':
                    previous_value = _board_entry_settings(previous_value)
                    current_value = _board_entry_settings(current_value)
                if key in before and not _preserves_fragment(previous_value, current_value):
                    raise ValueError('training_board_bindings_changed_on_retry')
    for index, behavior in enumerate(arguments.get('behaviors', [])):
        previous = []
        for attempt in attempts:
            old_behaviors = (attempt.get('params') or {}).get('behaviors', [])
            if index < len(old_behaviors) and isinstance(old_behaviors[index], dict):
                previous.append({**attempt, 'params': {'unit_id': arguments['unit_id'], **old_behaviors[index]}})
        _preserve_behavior_request({'unit_id': arguments['unit_id'], **behavior}, previous, catalog)
    for attempt in attempts:
        old = attempt.get('params') or {}
        for before, policy in zip(old.get('policies', []), arguments.get('policies', [])):
            if not isinstance(before, dict):
                continue
            prior, current = before.get('definition'), policy.get('definition')
            if not prior or not current:
                continue
            if 'trigger' in prior and not _preserves_fragment(prior['trigger'], current.get('trigger')):
                raise ValueError('event_trigger_changed_on_retry')
            if 'mode' in prior and prior['mode'] != current.get('mode'):
                raise ValueError('response_mode_changed_on_retry')
            if 'desired_status' in before and before['desired_status'] != policy.get('desired_status', 'enabled'):
                raise ValueError('response_status_changed_on_retry')
            if 'instructions' in prior and prior['instructions'] != current.get('instructions', ''):
                raise ValueError('response_preferences_changed_on_retry')
            for candidate in prior.get('candidates', []):
                if not isinstance(candidate, dict):
                    continue
                reference = {key: candidate[key] for key in ('behavior_key', 'teaching_id', 'revision', 'entry_node')
                             if key in candidate}
                reference['entry_node'] = candidate.get('entry_node')
                updated = next((row for row in current.get('candidates', [])
                                if isinstance(row, dict) and _preserves_fragment(reference,
                                    {**row, 'entry_node': row.get('entry_node')})), None)
                if updated is None or not _preserves_conditions(candidate.get('conditions', []), updated.get('conditions', [])):
                    raise ValueError('response_candidate_changed_on_retry')
                if 'situation' in candidate and candidate['situation'] != updated.get('situation', ''):
                    raise ValueError('response_preferences_changed_on_retry')
        return


def _selection(context, unit_id):
    selection = context.get('selection')
    if selection and selection.get('unit_id') != unit_id:
        raise ValueError('selection_unit_mismatch')
    return selection

_MODEL_RECORD_FIELDS = (
    'schema_version', 'unit_id', 'space_id', 'teaching_id', 'revision',
    'capability_hash', 'name', 'effect_text', 'definition', 'desired_status',
    'loaded_revision', 'saved', 'load_status', 'executable', 'execution_reasons',
    'entry_policy_ids', 'response_enabled',
    'transition_ids', 'transitionLabel', 'summaryText', 'changeText', 'scopeText',
    'stepSummaries',
)
def _model_record(record):
    return {key: deepcopy(record[key]) for key in _MODEL_RECORD_FIELDS if key in record}


def _model_policy(policy):
    fields = ('schema_version', 'policy_id', 'unit_id', 'space_id', 'revision', 'name',
              'definition', 'desired_status', 'capability_hash', 'valid', 'validation_reasons')
    return {key: deepcopy(policy[key]) for key in fields if key in policy}


def _model_proposal(proposal):
    fields = ('proposal_id', 'unit_id', 'expected_revision', 'capability_hash', 'expires_at',
              'confirmation_allowed', 'reasons', 'confirmed', 'cancelled', 'superseded',
              'superseded_by', 'expired', 'summaryText', 'changeText')
    result = {key: deepcopy(proposal[key]) for key in fields if key in proposal}
    for field, project in (('behaviors', _model_record), ('policies', _model_policy), ('boards', deepcopy)):
        result[field] = [{**{key: deepcopy(row[key]) for key in ('key', 'operation', 'expected_revision', 'board_id', 'graph_owner_id') if key in row},
                          **{key: project(row[key]) if row.get(key) is not None else None for key in ('before', 'after')}}
                         for row in proposal.get(field, [])]
    result['status'] = ('confirmed' if proposal.get('confirmed') else
        'cancelled' if proposal.get('cancelled') else
        'superseded' if proposal.get('superseded') or proposal.get('superseded_by') else
        'expired' if proposal.get('expired') else
        'blocked' if proposal.get('confirmation_allowed') is False or proposal.get('reasons') else 'pending')
    return result


def _model_snapshot(snapshot):
    """Only current behaviors and policies become model context; never audit history."""
    return {
        **{key: deepcopy(snapshot[key]) for key in ('unit_id', 'space_id', 'catalog', 'cursor') if key in snapshot},
        'behaviors': [_model_record(row) for row in snapshot.get('behaviors', snapshot.get('records', []))
                      if row.get('desired_status') != 'removed'],
        'policies': [_model_policy(row) for row in snapshot.get('policies', [])
                     if row.get('desired_status') != 'removed'],
        'boards': [deepcopy(row) for row in snapshot.get('boards', [])
                   if row.get('desired_status') != 'removed'],
        'proposals': [_model_proposal(row) for row in snapshot.get('proposals', [])],
    }


async def _training_snapshot(unit_id, context, api_call):
    path = '/api/training?' + urllib.parse.urlencode({'unit_id': unit_id})
    return _model_snapshot(await api_call(path, None, context, method='GET'))


async def list_training(arguments, context, api_call):
    from cloud.agents.common.training.model_context import training_view
    from cloud.agents.common.progress_facts import training_query_facts
    args = ListTraining.model_validate(arguments).model_dump()
    snapshot = await _training_snapshot(args.pop('unit_id'), context, api_call)
    view = training_view(snapshot, **args)
    return {**view, 'training_query': training_query_facts(view, snapshot['catalog'])}


async def propose_training(arguments, context, api_call):
    args = ProposeTraining.model_validate(arguments).model_dump(exclude_none=True)
    selection = _selection(context, args['unit_id']) or {}
    snapshot = await _training_snapshot(args['unit_id'], context, api_call)
    _preserve_event_request(args, context.get('proposal_attempts', []), snapshot['catalog'])
    supersedes = args.get('supersedes_proposal_id')
    selected_behavior_key = None
    if supersedes:
        if selection.get('proposal_id') and supersedes != selection['proposal_id']:
            raise ValueError('selection_proposal_mismatch')
        previous = next((row for row in snapshot['proposals'] if row['proposal_id'] == supersedes), None)
        if not previous or previous['status'] != 'pending':
            raise ValueError('proposal_not_editable')
        selected_behavior_key = next((row.get('key') for row in previous['behaviors']
            if selection.get('teaching_id') and (row.get('after') or {}).get('teaching_id') == selection['teaching_id']), None)
    for kind, identity, records in (('behaviors', 'teaching_id', snapshot['behaviors']),
                                    ('policies', 'policy_id', snapshot['policies'])):
        for edit in args[kind]:
            if edit['operation'] != 'create':
                if selection.get(identity) and selection[identity] != edit.get(identity):
                    raise ValueError('selection_teaching_mismatch' if kind == 'behaviors' else 'selection_policy_mismatch')
                current = next((row for row in records if row[identity] == edit.get(identity)), None)
                if current is None or current['revision'] != edit['expected_revision']:
                    raise ValueError('teaching_revision_mismatch' if kind == 'behaviors' else 'response_policy_revision_changed')
            if kind == 'behaviors':
                # Visual geometry belongs to the authenticated editor, not model arguments.
                edit.pop('layout', None)
                draft = context.get('behavior_draft') or {}
                if edit['operation'] != 'remove' and draft.get('layout') is not None and (
                        bool(selection.get('teaching_id') and selection['teaching_id'] == edit.get('teaching_id'))
                        or bool(selected_behavior_key and selected_behavior_key == edit['key'])
                        or len(args['behaviors']) == 1):
                    edit['layout'] = deepcopy(draft['layout'])
    for edit in args.get('boards', []):
        # Layout belongs to the authenticated visual editor, not model output.
        edit.pop('layout', None)
        if edit.get('board_id'):
            current = next((row for row in snapshot.get('boards', []) if row['board_id'] == edit['board_id']), None)
            if current is None or current['revision'] != edit['expected_revision']:
                raise ValueError('workboard_revision_changed')
            edit['layout'] = deepcopy(current['layout'])
        if edit.get('behavior'):
            edit['behavior'].pop('layout', None)
    payload = TeachingProposalRequest.model_validate({**args, 'capability_hash': snapshot['catalog']['hash']}).model_dump()
    return _model_proposal(await api_call('/api/training/proposals', payload, context, method='POST'))


async def internal_api_call(path, payload, context, *, method='POST'):
    """The caller owns context; model arguments cannot supply source or authority."""
    context = asdict(context) if is_dataclass(context) else context
    if (context.get('actor') not in {'admin', 'visitor'} or
        context.get('origin_kind', 'user_delegated') != 'user_delegated' or
        not context.get('expires_at') or context['expires_at'] <= time.time()):
        raise ValueError('authenticated_user_context_required')
    if method != 'GET' and (context['actor'] != 'admin' or not context.get('persist')):
        raise ValueError('administrator_user_context_required')
    headers = {'Content-Type': 'application/json', 'X-SSM-Service-Token': os.environ.get('SSM_INTERNAL_SERVICE_TOKEN', ''),
               'X-SSM-Session-Id': context['session_id'], 'X-SSM-Actor': context['actor'],
               'X-SSM-Persist': 'true' if context.get('persist') else 'false', 'X-SSM-Space-Id': context.get('space_id', 'main'),
               'X-SSM-Origin-Kind': 'user_delegated', 'X-SSM-Expires-At': str(int(context['expires_at']))}
    if method == 'POST':
        source = {'session_id': context['session_id'], 'run_id': context['run_id'], 'text': context['source_text']}
        headers['X-SSM-Training-Source'] = base64.b64encode(json.dumps(source, ensure_ascii=False).encode()).decode()
    def request():
        data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
        base = os.getenv('SSM_INTERNAL_API_BASE_URL', 'http://127.0.0.1:8082').rstrip('/')
        req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read(65536)).get('detail', {})
            except (ValueError, AttributeError):
                detail = {}
            code = detail.get('code') if isinstance(detail, dict) else None
            raise TrainingAPIError(code or 'training_api_rejected', status_code=exc.code,
                                   details=detail) from exc
    return await asyncio.to_thread(request)

async def prepare_training_application(
        arguments: dict, context: ExecutionContext | dict,
        api_call: Callable | None = None) -> dict:
    """Read saved parameters; the caller still owns actual device execution.

    Bind the returned reference and overrides to ExecutionContext before calling
    the original executor, which rechecks the record under its dispatch lock.
    """
    args = ApplyTraining.model_validate(arguments).model_dump()
    trusted = context
    context = asdict(context) if is_dataclass(context) else context
    if context.get('origin_kind') == 'agent_autonomous':
        if (not isinstance(trusted, ExecutionContext) or trusted.actor not in {'agent', 'visitor'}
                or trusted.persist is not False or trusted.space_id != 'main'
                or not trusted.session_id or (trusted.expires_at and trusted.expires_at <= time.time())):
            raise ValueError('trusted_autonomous_context_required')
        if not trusted.response_policy_id or type(trusted.response_policy_revision) is not int:
            raise ValueError('response_policy_required')
        from cloud.agents.common.training import service, store
        from cloud.agents.common.training.catalog import catalog_for
        from cloud.agents.common.runner import invoke_blocking

        def read_current():
            card = service._target(args['unit_id'], trusted.space_id)
            return {'catalog': catalog_for(card),
                    'records': store.list_records(args['unit_id'], space_id=trusted.space_id)}

        snapshot = await invoke_blocking(read_current)
    else:
        _selection(context, args['unit_id'])
        snapshot = await _training_snapshot(args['unit_id'], context, api_call or internal_api_call)
    record = next((row for row in snapshot.get('behaviors', snapshot.get('records', []))
                   if row['teaching_id'] == args['teaching_id']), None)
    if record is None or record.get('desired_status') != 'enabled':
        raise ValueError('training_not_enabled')
    if record['revision'] != args['revision']:
        raise ValueError('training_revision_changed')
    if record.get('unit_id') != args['unit_id']:
        raise ValueError('training_target_mismatch')
    from cloud.agents.common.training.catalog import capability_matches
    if not capability_matches(record, snapshot['catalog']):
        raise ValueError('capability_changed')
    if context.get('origin_kind', 'user_delegated') not in record['definition']['origins']:
        raise ValueError('training_origin_mismatch')
    catalog = snapshot['catalog']
    definition = validate_definition(record['definition'], catalog)
    if definition.get('graph') and args['overrides']:
        raise ValueError('graph_parameters_fixed: revise the complete behavior to change graph parameters')
    if (not definition['reusable'] or definition['trigger'] or definition.get('situation')
            or definition.get('emotion') is not None or definition.get('cooldown_s') is not None):
        raise ValueError('pure_behavior_required')
    if len(definition['steps']) > 1 and args['overrides']:
        raise ValueError('ambiguous_overrides: multi-step parameters must be revised in a complete teaching draft')
    for index in range(len(definition['steps'])):
        step_parameters(record, catalog, index, args['overrides'])
    response_context = {}
    if context.get('response_policy_id') is not None:
        if not isinstance(trusted, ExecutionContext) or trusted.origin_kind != 'agent_autonomous':
            raise ValueError('trusted_response_context_required')
        if args['overrides']:
            raise ValueError('response_behavior_parameters_fixed')
        response_context = {'response_policy_id': trusted.response_policy_id,
                            'response_policy_revision': trusted.response_policy_revision,
                            'response_entry_node': trusted.response_entry_node,
                            'trigger_event': deepcopy(trusted.trigger_event)}
    return {'unit_id': args['unit_id'], 'record': record, 'catalog': catalog,
            'steps': definition['steps'],
            'training_ref': record['teaching_id'], 'training_revision': record['revision'],
            'training_overrides': args['overrides'],
            **response_context}


async def execute_training(name, arguments, context):
    try:
        adapters = {'list_training': list_training, 'propose_training': propose_training}
        if name not in adapters:
            raise ValueError('unknown_training_tool')
        value = await adapters[name](arguments, context, internal_api_call)
        return {'result': 'ok', 'result_kind': ('query' if name == 'list_training'
                                               else 'training_proposal'), **value}
    except TrainingAPIError as exc:
        return {'result': 'rejected', 'error': str(exc),
                'status_code': exc.status_code, 'details': exc.details}
    except Exception as exc:
        return {'result': 'rejected', 'error': str(exc)[:300]}
