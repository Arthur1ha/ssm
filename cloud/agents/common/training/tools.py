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
    """只读分页查询 Card 能力、行为库、白板、内部启动绑定和组合草案；默认只返回索引。

    教导前先查询；复用前读取完整定义，核对顺序、参数、条件、来源、等待和结束方式，
    一致时引用确切 teaching_id/revision，不按相同名称或单个动作判断可复用。
    disabled 不生效，查询不保存也不执行；空结果不表示存在待清理旧教导。
    查看/修改定义或动作参数时用 details=true，并提供确切 teaching_id、policy_id、
    proposal_id、board_id、transition_ids 或 event_ids。白板主图用返回的behavior_id确切读取。
    所有列表按 offset/limit 分页，
    context_page.has_more=true 时继续翻页，不把未列出的项目当作不存在。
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

    先 list_training，区分原生动作、可复用的多动作流程与白板编排。
    单个动作直接放 boards[].behavior.definition.graph 转换的 steps，不创建独立行为。
    行为库只保存多动作流程；多个合法源状态候选、前后状态不算多个动作。
    事件响应使用 boards 的主图和 entries 启动绑定，单动作内联、多动作可引用已有行为。
    白板转换behavior可用behavior_key引用同一草案behaviors中新建的多动作流程，保存前由后端解析ID。
    用户明确只学多动作行为时使用 behaviors，未要求事件时不添加启动绑定。
    依赖前一阶段或此前事件的连续互动：等待、分支和结束保留在同一 graph。
    智能响应：候选可引用已有行为，允许不行动；不为策略重复创建行为。
    复用先读取完整定义并核对动作顺序、参数、条件、来源、等待及结束方式，
    不以同名或相同基础动作判断等价，不按对象数量决定怎样拆分。
    同一草案新行为用 key 标识，策略候选通过 behavior_key 引用；已有行为引用
    teaching_id 和 revision，不能复制现有行为的动作重新保存。
    行为 definition 只包含 steps 或 graph（二选一）及 origins；系统推导可复用属性。
    行为名称是简短的描述性用途名称，优先沿用用户称呼，不罗列具体动作、参数或顺序；
    effect_text 说明实际流程与结束方式，definition 保存动作细节。
    外部启动事件放 policy.definition.trigger；选择模式为 fixed/conditions/agent，
    用户只要求遇到事件执行指定行为时用 fixed，候选为完整行为而不是其中一个动作。
    只有额外语义判断才用 agent；智能偏好放 policy.definition.instructions，
    候选适用情境放 candidate.situation，不复述 trigger；fixed/conditions 的这两个字段留空。
    graph 内每条转换可有自己的 trigger 和 conditions：null 表示到达后继续，
    非空表示等待新鲜事件。内部事件不能代替启动策略；graph 只有一个 ID/版本。
    相同完成状态可复用同一状态节点自循环；原生转换 completion=finish 执行成功后结束本图，
    continue 则继续或等待新事件。不要为一次动作复制相同状态节点，也不要制造无限自动循环。
    节点与转换必须来自目录；动作参数放每步 defaults，观察条件放 trigger.where。
    普通步骤仅同动作，明确姿态 goal 才可按实际源姿态选择不同动作；不自行追加准备动作。
    不添加用户没要求的额外触发事件、冷却、重复次数、持续在场条件或动作，不以改事件绕过能力校验。
    不用相近动作或事件静默替代缺失能力；替代改变实际行为时先说明差异并等待用户接受。
    提案前核对所有对象均对应用户要求，保留顺序、参数、等待、结束与智能偏好；
    缺项会改变实际响应时才追问，不为命名或系统可确定的配置反复确认。
    origins 在 definition 顶层；同时供用户与策略调用的行为保留两种来源。
    update/remove 引用确切 ID 和 expected_revision，独立新要求用 create。
    修订待确认组合草案显式 supersedes_proposal_id，保留未要求修改的行为和策略。
    training_selection 仅是当前查看对象，不授权改写无关内容。
    身份、观察和定时事件只用目录已声明的事件及字段；信息不足应说明缺项。
    """
    model_config = ConfigDict(extra='forbid', strict=True)
    unit_id: str
    behaviors: list[TeachingBehaviorEdit] = Field(default_factory=list, max_length=12)
    policies: list[TeachingPolicyEdit] = Field(default_factory=list, max_length=12)
    boards: list[TeachingBoardEdit] = Field(default_factory=list, max_length=12,
        description='白板编排：单动作直接写入behavior.definition.graph转换的steps，不创建行为库资源。沿用已有白板时提供board_id及主图/入口确切版本')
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
        and any(attempt['params'].get(field) for field in ('behaviors', 'policies', 'boards'))][:1]
    if attempts:
        original = attempts[0]['params']
        for field in ('behaviors', 'policies', 'boards'):
            previous, current = original.get(field, []), arguments.get(field, [])
            if isinstance(previous, list) and len(previous) != len(current):
                raise ValueError('training_components_changed_on_retry')
            for before, after in zip(previous, current):
                if isinstance(before, dict) and any(key in before and before[key] != after.get(key)
                        for key in ('key', 'operation', 'teaching_id', 'policy_id', 'board_id', 'expected_revision')):
                    raise ValueError('training_components_changed_on_retry')
        for before, after in zip(original.get('boards', []), arguments.get('boards', [])):
            if not isinstance(before, dict):
                continue
            previous = before.get('behavior')
            if previous and after.get('behavior'):
                _preserve_behavior_request({'unit_id': arguments['unit_id'], **after['behavior']},
                    [{'params': {'unit_id': arguments['unit_id'], **previous}}], catalog)
            for key in ('entries', 'policy_ids', 'policy_removals'):
                if key in before and not _preserves_fragment(before[key], after.get(key)):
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
        result[field] = [{**{key: deepcopy(row[key]) for key in ('key', 'operation', 'expected_revision', 'board_id') if key in row},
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
        'proposals': [_model_proposal(row) for row in snapshot.get('proposals', [])],
    }


async def _training_snapshot(unit_id, context, api_call):
    _selection(context, unit_id)
    path = '/api/training?' + urllib.parse.urlencode({'unit_id': unit_id})
    return _model_snapshot(await api_call(path, None, context, method='GET'))


async def list_training(arguments, context, api_call):
    from cloud.agents.common.training.model_context import training_view
    args = ListTraining.model_validate(arguments).model_dump()
    snapshot = await _training_snapshot(args.pop('unit_id'), context, api_call)
    return training_view(snapshot, **args)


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
