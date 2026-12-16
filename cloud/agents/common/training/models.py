"""Strict serializable teaching definition and proposal contracts."""
from typing import Annotated, Any, Generic, Literal, TypeVar
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from cloud.agents.common.emotions import EMOTIONS


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


Identifier = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]
CALLABLE_BEHAVIOR_ORIGINS = ('user_delegated', 'agent_autonomous')


class Condition(StrictModel):
    field: StrictStr
    op: Literal['eq', 'in']
    value: StrictBool | StrictStr | StrictInt | StrictFloat | list[StrictBool | StrictStr | StrictInt | StrictFloat]


class Trigger(StrictModel):
    event_id: StrictStr
    where: dict[str, Any] = Field(description='只使用目录声明的事件字段。同伴事件必须指定 source_unit_id；状态变化指定 state_field/value，动作事件指定 action 和可选 params。device.execution使用execution_kind=behavior或task、event_sources.executions中确切execution_id及phase=started/ended/failed/cancelled，分别表示执行过程的开始/结束/失败/取消。颜色条件用color_matching声明的color类别，例如red；参数变化同时指定parameter=color，动作事件的次数与亮度等仍放params，color不可与精确r/g/b混用。action 必须是 event_sources 声明的单个精确字符串，例如 Hello；不支持动作数组或 OR，不得把多动作要求静默缩减为其中一个。peer.message 按来源匹配，精确正文使用可选 content（1–1000 字符，去除首尾空白）；语义偏好仅在智能选择中使用 situation。system.timer 使用 kind=daily+time(HH:mm)、once+at(YYYY-MM-DDTHH:mm) 或 delay+minutes，timezone 默认持久化 Asia/Shanghai；延时以本版本确认生效时为起点，不自行补定时器。身份事件例如 recognized=true；vision.target_presence 使用 target 和 detected=true')


class Step(StrictModel):
    transition_ids: list[StrictStr] = Field(min_length=1, description='本步骤各合法源状态的候选转换；普通步骤必须同动作，明确goal_state可包含到该目标的不同姿态动作；数组顺序不是执行顺序')
    conditions: list[Condition] = Field(default_factory=list, description='仅保存用户明确提出的本步骤准入条件，不自行增加持续在场等限制；主人身份必须来自可信请求者事实')
    defaults: dict[str, Any] = Field(default_factory=dict)
    goal_state: StrictStr | None = Field(default=None, description='仅明确姿态或生命周期目标使用；当前真实状态已满足时可跳过，不能用于打招呼等命令动作')


class BehaviorNode(StrictModel):
    id: Identifier
    field: StrictStr
    value: StrictStr


class BehaviorCall(StrictModel):
    teaching_id: Identifier | None = Field(default=None, exclude_if=lambda value: value is None)
    behavior_key: Identifier | None = Field(default=None, exclude_if=lambda value: value is None,
        description='仅白板草案引用同一组合草案内的新建多动作行为；保存前后端解析为teaching_id')
    completion: Literal['return', 'finish'] = 'return'

    @model_validator(mode='after')
    def exact_reference(self):
        if (self.teaching_id is None) == (self.behavior_key is None):
            raise ValueError('behavior_call_requires_one_reference')
        return self


class BehaviorTransition(StrictModel):
    id: Identifier
    source: Identifier = Field(description='执行动作前的设备状态节点，须匹配本转换首步的目录src；不是人物事件状态，也不是动作目标状态')
    target: Identifier = Field(description='最后一步动作完成后的设备状态节点，须匹配目录completion_state；挥手等动作的执行进度不作为身体状态节点')
    trigger: Trigger | None = Field(default=None,
        description='本源状态下触发此转换的新鲜事件；位于graph.entry/entries时同时派生启动监听，其他位置仅在流程到达后等待。null表示到达后继续；user.request只接受认证用户请求，timer仅根图起始位置可用')
    conditions: list[Condition] = Field(default_factory=list, max_length=24)
    situation: StrictStr = Field(default='', max_length=2000)
    steps: list[Step] = Field(default_factory=list, max_length=12)
    behavior: BehaviorCall | None = None
    completion: Literal['continue', 'finish'] = Field(default='continue',
        exclude_if=lambda value: value == 'continue',
        description='仅供steps原生动作真实完成后继续或结束本图；引用behavior时省略此字段，只用behavior.completion。finish允许单节点一次性自循环，不重复派发')

    @model_validator(mode='after')
    def one_transition_execution(self):
        if bool(self.steps) == (self.behavior is not None):
            raise ValueError('transition_requires_steps_or_behavior')
        if self.behavior is not None and self.completion != 'continue':
            raise ValueError('behavior_call_owns_completion')
        return self


class BehaviorDecision(StrictModel):
    source: Identifier = Field(description='事件发生时的源状态节点；本决策属于所在图，不另建白板或行为')
    trigger: Trigger | None = Field(default=None,
        description='与源状态联合定位本图的事件转换组；事件触发后再按mode作固定、条件或智能选择')
    mode: Literal['fixed', 'conditions', 'agent']
    instructions: StrictStr = Field(default='', max_length=4000)


class BehaviorGraph(StrictModel):
    entry: Identifier
    entries: list[Identifier] = Field(default_factory=list, max_length=64,
        description='额外起始位置，其出边事件与entry统一派生启动监听；entry仍是手动启动默认起点')
    terminals: list[Identifier] = Field(default_factory=list, max_length=64)
    nodes: list[BehaviorNode] = Field(min_length=1, max_length=64)
    transitions: list[BehaviorTransition] = Field(min_length=1, max_length=64,
        description='同一任务各源状态下的事件、决策后动作及目标状态转换，保留在一张完整图中')
    decisions: list[BehaviorDecision] = Field(default_factory=list, max_length=64,
        description='本图事件触发后的固定、条件或智能决策；后续编辑决策仍修改同一图')


class Definition(StrictModel):
    reusable: StrictBool = Field(default=False,
        description='单链为true时仅在显式应用或响应策略选中时执行，不作为全局动作条件或默认参数；完整graph由系统确定为true，无需填写。为true时顶层trigger/situation/emotion必须为空')
    steps: list[Step] = Field(default_factory=list, max_length=12, description='有序的已有转换步骤；与graph二选一')
    graph: BehaviorGraph | None = Field(default=None,
        description='完整行为图，与steps二选一；系统自动确定reusable=true。origins放在definition顶层，不放在graph内')
    origins: list[Literal['user_delegated', 'agent_autonomous']] = Field(min_length=1,
        description='教导适用的请求来源，位于definition顶层，与graph/steps同级')
    cooldown_s: StrictInt | StrictFloat | None = Field(default=None,
        description='仅用户明确要求重复执行间隔时填写秒数；未要求的新规则为null，修改其他内容保留原值。不得为避免重复自行补入冷却时间')
    trigger: Trigger | None = Field(default=None,
        description='新鲜观察事件仅启动一次完整steps链；启动后不要求原观察持续成立，不自行添加持续在场条件')
    # Interpreted by the role Graph, never used as a global device guard.
    situation: StrictStr | None = Field(default=None, min_length=1, max_length=2000,
        description="自然语言适用情境，由智能体语义理解；不要求传感器事件或固定口令")
    emotion: Literal[*EMOTIONS] | None = Field(default=None,
        description="智能体自己本轮表达的情绪，复用回复 emotion；不是用户情绪或传感器观察。neutral 仅显示，不自动执行。无额外情境的唯一映射由 Graph 应用，动作仍受执行权限和真实回执约束")

    @model_validator(mode='after')
    def one_execution_definition(self):
        if bool(self.steps) == (self.graph is not None):
            raise ValueError('definition_requires_steps_or_graph')
        if self.graph is not None:
            if any(edge.behavior and edge.behavior.behavior_key is not None for edge in self.graph.transitions):
                raise ValueError('unresolved_behavior_reference')
            if self.trigger or self.situation or self.emotion is not None:
                raise ValueError('graph_requires_pure_behavior')
            self.reusable = True
        return self


CapabilityHash = Annotated[StrictStr, Field(pattern=r'^[a-f0-9]{64}$')]
Timestamp = Annotated[StrictInt | StrictFloat, Field(ge=0, allow_inf_nan=False)]
BoardCoordinate = Annotated[StrictInt | StrictFloat, Field(ge=-100000, le=100000, allow_inf_nan=False)]
BoardAnchorCoordinate = Annotated[StrictInt | StrictFloat, Field(ge=0, le=1, allow_inf_nan=False)]


class BoardPosition(StrictModel):
    x: BoardCoordinate
    y: BoardCoordinate


class BoardNode(BoardPosition):
    id: Identifier
    field: Annotated[StrictStr, Field(min_length=1, max_length=128)]
    value: Annotated[StrictStr, Field(min_length=1, max_length=128)]


class BoardAnchor(StrictModel):
    """Normalized point on a state rectangle's perimeter, independent of size."""
    x: BoardAnchorCoordinate
    y: BoardAnchorCoordinate

    @model_validator(mode='after')
    def on_perimeter(self):
        if self.x not in (0, 1) and self.y not in (0, 1):
            raise ValueError('state anchor must lie on its perimeter')
        return self


class BoardEdge(StrictModel):
    id: Identifier
    executionTarget: Identifier | None = Field(default=None,
        description='仅显示最后一步执行中的Card状态，引用layout.nodes；运行终点仍由graph.transitions.target及真实完成回执确定')
    sourcePort: Literal['top', 'right', 'bottom', 'left'] | None = None
    targetPort: Literal['top', 'right', 'bottom', 'left'] | None = None
    sourceAnchor: BoardAnchor | None = None
    targetAnchor: BoardAnchor | None = None
    inputSide: Literal['top', 'right', 'bottom', 'left'] | None = None
    outputSide: Literal['top', 'right', 'bottom', 'left'] | None = None
    position: BoardPosition | None = None

    @model_validator(mode='after')
    def distinct_event_sides(self):
        if self.inputSide is not None and self.inputSide == self.outputSide:
            raise ValueError('event input and output must use different sides')
        return self


class BoardLayout(StrictModel):
    """Presentation only; the confirmed Definition owns every executable step."""
    nodes: list[BoardNode] = Field(default_factory=list, max_length=64)
    edges: list[BoardEdge] = Field(default_factory=list, max_length=64)

    @model_validator(mode='after')
    def unique_instances(self):
        for rows in (self.nodes, self.edges):
            if len({row.id for row in rows}) != len(rows):
                raise ValueError('duplicate board instance')
        return self


class ApplyTraining(StrictModel):
    """按上下文 training 或 list_training 返回的教导 ID 和当前版本应用保存的动作参数。

    用户表达当前情境时按语义选择适用教导；overrides 仅放本次明确修改的参数，
    不猜测或重填保存的整组配置。临时修改不改变原教导；长期修改用 propose_training。
    """
    unit_id: Identifier
    teaching_id: Identifier
    revision: StrictInt = Field(ge=1)
    overrides: dict[str, Any] = Field(default_factory=dict)


class Revision(StrictModel):
    response_enabled: StrictBool = Field(default=True,
        description='图自动响应整体启停；即使当前没有入口事件也保留该设置')
    entry_policy_ids: list[Identifier] = Field(default_factory=list, max_length=500,
        description='服务端从图入口事件编译的监听身份，只读执行投影')
    schema_version: Literal[2]
    teaching_id: Identifier
    unit_id: Identifier
    space_id: Identifier
    name: StrictStr = Field(min_length=1, max_length=120)
    effect_text: StrictStr | None = Field(default=None, min_length=1, max_length=1200)
    source_text: StrictStr = Field(min_length=1, max_length=4000)
    revision: StrictInt = Field(ge=1)
    definition: Definition
    layout: BoardLayout | None = None
    desired_status: Literal['enabled', 'disabled', 'removed']
    capability_hash: CapabilityHash
    loaded_revision: StrictInt | None = Field(ge=1)
    created_at: Timestamp
    updated_at: Timestamp

    @model_validator(mode='after')
    def valid_loaded_revision(self):
        if self.loaded_revision is not None and self.loaded_revision != self.revision:
            raise ValueError('loaded_revision must equal revision')
        if self.updated_at < self.created_at:
            raise ValueError('updated_at precedes created_at')
        return self


class Record(Revision):
    history: list[Revision] = Field(max_length=100)

    @model_validator(mode='after')
    def valid_history(self):
        if len(self.history) != self.revision - 1:
            raise ValueError('history must contain every previous revision')
        for index, old in enumerate(self.history, 1):
            if old.revision != index or any(getattr(old, key) != getattr(self, key)
                                           for key in ('teaching_id', 'unit_id', 'space_id', 'created_at')):
                raise ValueError('history identity or revision mismatch')
        return self


class BehaviorDraft(StrictModel):
    """Unconfirmed visual definition; never an authority or observation."""
    definition: Definition
    capability_hash: CapabilityHash
    name: StrictStr = Field(default='行为编排', min_length=1, max_length=120)
    layout: BoardLayout | None = None
    user_transition_id: Identifier | None = Field(default=None,
        description='仅显式执行时选择图内用户请求转换，后端根据其源状态定位；不授予权限。')
    resume_graph_run_id: Annotated[StrictStr, Field(min_length=1, max_length=200)] | None = Field(default=None,
        description='仅显式续接原等待图；须匹配原会话、目标代次、确切定义及所选用户请求转换。')


class SavedBehaviorRun(StrictModel):
    """Execute one exact saved object; authored definitions never authorize play."""
    teaching_id: Identifier
    revision: StrictInt = Field(ge=1)
    user_transition_id: Identifier | None = None
    resume_graph_run_id: Annotated[StrictStr, Field(min_length=1, max_length=200)] | None = None


class ConfirmRequest(StrictModel):
    expected_revision: StrictInt = Field(ge=0)
    capability_hash: CapabilityHash


class StepParameterEdit(StrictModel):
    step_index: StrictInt = Field(ge=0)
    params: dict[str, Any]


class ParameterEdit(StrictModel):
    expected_revision: StrictInt = Field(ge=1)
    capability_hash: CapabilityHash
    steps: list[StepParameterEdit] = Field(default_factory=list, max_length=12)


class LoadedVersion(StrictModel):
    revision: StrictInt = Field(ge=1)
    capability_hash: CapabilityHash


class LoadedRequest(StrictModel):
    executor_id: Literal['go2', 'lamp']
    revisions: dict[Identifier, LoadedVersion] = Field(max_length=500)


class TrustedSource(StrictModel):
    """Internal adapter metadata, never part of the model's arguments schema."""
    session_id: Identifier
    run_id: Identifier
    text: StrictStr = Field(min_length=1, max_length=4000)


class AuthorBehaviorDefinition(StrictModel):
    """A callable behavior. Start events and response preferences belong to policies."""
    steps: list[Step] = Field(default_factory=list, max_length=12)
    graph: BehaviorGraph | None = None
    origins: list[Literal['user_delegated', 'agent_autonomous']] = Field(
        default_factory=lambda: list(CALLABLE_BEHAVIOR_ORIGINS), min_length=1,
        description='可省略；后端统一设为user_delegated和agent_autonomous。可被自动响应引用不表示自动启动；启动仍须已确认的事件响应和执行权限。')

    @model_validator(mode='after')
    def one_definition(self):
        if bool(self.steps) == (self.graph is not None):
            raise ValueError('definition_requires_steps_or_graph')
        return self


class EntrySettings(StrictModel):
    policy_id: Identifier
    expected_revision: StrictInt = Field(ge=1)
    desired_status: Literal['enabled', 'disabled']


class TeachingBehaviorEdit(StrictModel):
    key: Identifier
    operation: Literal['create', 'update', 'remove']
    teaching_id: Identifier | None = None
    expected_revision: StrictInt = Field(default=0, ge=0)
    name: StrictStr | None = Field(default=None, min_length=1, max_length=120,
        description='简短的描述性用途名称；优先沿用用户称呼，不罗列动作、参数、顺序或触发条件')
    effect_text: StrictStr | None = Field(default=None, min_length=1, max_length=1200)
    definition: AuthorBehaviorDefinition | None = None
    layout: BoardLayout | None = None
    entry_settings: list[EntrySettings] = Field(default_factory=list, max_length=500)
    response_enabled: StrictBool | None = None

    @model_validator(mode='after')
    def valid_change(self):
        if self.operation == 'create':
            if self.teaching_id is not None or self.expected_revision != 0:
                raise ValueError('create_behavior_requires_new_identity')
        elif self.teaching_id is None or self.expected_revision < 1:
            raise ValueError('behavior_change_requires_exact_version')
        if self.operation != 'remove' and (self.name is None or self.definition is None):
            raise ValueError('behavior_change_requires_name_and_definition')
        if self.operation == 'remove' and any(value is not None for value in (
                self.name, self.definition, self.effect_text, self.layout)):
            raise ValueError('remove_behavior_cannot_edit')
        return self


class DraftResponseCandidate(StrictModel):
    behavior_key: Identifier | None = None
    teaching_id: Identifier | None = None
    revision: StrictInt | None = Field(default=None, ge=1)
    entry_node: Identifier | None = Field(default=None, exclude_if=lambda value: value is None,
        description='仅完整状态图可选；必须是graph.entry或graph.entries中的确切节点，不指定则用默认入口')
    conditions: list[Condition] = Field(default_factory=list, max_length=24)
    situation: StrictStr = Field(default='', max_length=2000,
        description='仅agent模式的候选适用偏好，不复述trigger；固定响应留空')

    @model_validator(mode='after')
    def exact_reference(self):
        if self.behavior_key is not None:
            if self.teaching_id is not None or self.revision is not None:
                raise ValueError('candidate_reference_must_be_exclusive')
        elif self.teaching_id is None or self.revision is None:
            raise ValueError('candidate_requires_exact_behavior_reference')
        return self


ResponseCandidateT = TypeVar('ResponseCandidateT')


class ResponseSelectionDefinition(StrictModel, Generic[ResponseCandidateT]):
    """One selection contract for authored and resolved behavior references."""
    trigger: Trigger
    mode: Literal['fixed', 'conditions', 'agent'] = Field(description=(
        'fixed：事件触发后选择唯一完整行为；conditions：按结构化条件唯一选择；'
        'agent：结合文字偏好判断，允许不行动。只要求遇到事件执行指定行为时用fixed，'
        '不要额外添加智能判断。instructions或候选situation非空时必须用agent。'))
    candidates: list[ResponseCandidateT] = Field(min_length=1, max_length=12)
    instructions: StrictStr = Field(default='', max_length=4000,
        description='仅agent模式的额外选择偏好；不要复述trigger或行为动作，未要求时留空')

    @model_validator(mode='after')
    def compatible_selection(self):
        # Locate a conflicting selector at mode, rather than invalidating the
        # whole policy. Retry repair may then change this representation while
        # preserving the trigger, every candidate and all authored preferences.
        errors = []
        if self.mode == 'fixed' and len(self.candidates) != 1:
            errors.append({'type': PydanticCustomError('fixed_response_requires_one_candidate',
                '固定响应只能选择一个完整行为；保留全部候选，按选择需求修正mode。'),
                'loc': ('mode',), 'input': self.mode})
        if self.mode != 'agent' and (self.instructions.strip() or any(
                item.situation.strip() for item in self.candidates)):
            errors.append({'type': PydanticCustomError('semantic_preferences_require_agent_mode',
                '文字选择偏好需要agent模式；保留instructions和候选situation，将mode修正为agent。'),
                'loc': ('mode',), 'input': self.mode})
        if errors:
            raise ValidationError.from_exception_data(type(self).__name__, errors)
        return self


class DraftResponseDefinition(ResponseSelectionDefinition[DraftResponseCandidate]):
    pass


class TeachingPolicyEdit(StrictModel):
    operation: Literal['create', 'update', 'remove']
    policy_id: Identifier | None = None
    expected_revision: StrictInt = Field(default=0, ge=0)
    name: StrictStr | None = Field(default=None, min_length=1, max_length=120)
    definition: DraftResponseDefinition | None = None
    desired_status: Literal['enabled', 'disabled'] = 'enabled'

    @model_validator(mode='after')
    def valid_change(self):
        if self.operation == 'create':
            if self.policy_id is not None or self.expected_revision != 0:
                raise ValueError('create_policy_requires_new_identity')
        elif self.policy_id is None or self.expected_revision < 1:
            raise ValueError('policy_change_requires_exact_version')
        if self.operation != 'remove' and (self.name is None or self.definition is None):
            raise ValueError('policy_change_requires_name_and_definition')
        if self.operation == 'remove' and (self.name is not None or self.definition is not None):
            raise ValueError('remove_policy_cannot_edit')
        return self


InstanceKey = Annotated[StrictStr, Field(min_length=1, max_length=512)]


class WorkboardLayout(StrictModel):
    positions: dict[InstanceKey, BoardPosition] = Field(default_factory=dict, max_length=2048)


class WorkboardPolicyRemoval(StrictModel):
    policy_id: Identifier
    expected_revision: StrictInt = Field(ge=1)


class WorkboardBehavior(StrictModel):
    teaching_id: Identifier | None = None
    expected_revision: StrictInt = Field(ge=0)
    name: StrictStr = Field(min_length=1, max_length=120)
    effect_text: StrictStr | None = Field(default=None, min_length=1, max_length=1200)
    definition: AuthorBehaviorDefinition
    layout: BoardLayout | None = None

    @model_validator(mode='after')
    def statechart_definition(self):
        if self.definition.graph is None:
            raise ValueError('workboard_requires_statechart')
        return self


class TeachingBoardEdit(StrictModel):
    board_id: Identifier | None = None
    expected_revision: StrictInt = Field(ge=0)
    name: StrictStr = Field(min_length=1, max_length=120)
    source_transition_id: Identifier | None = Field(default=None,
        exclude_if=lambda value: value is None,
        description='基础画布内用户编排所关联的原生Card转换；仅作编辑投影身份，不改写设备能力。普通任务白板留空')
    policy_ids: list[Identifier] = Field(default_factory=list, max_length=500)
    layout: WorkboardLayout = Field(default_factory=WorkboardLayout)
    policy_removals: list[WorkboardPolicyRemoval] = Field(default_factory=list, max_length=500)
    behavior: WorkboardBehavior | None = Field(default=None, description=(
        '一项用户任务的完整状态机，由当前白板独立持有，包含同一次执行的状态、事件分支及决策；独立触发独立完成且无流程依赖的响应默认属于不同任务。新建时提供expected_revision=0、name、definition={graph}；'
        'graph包含entry/nodes/transitions，origins由后端统一设置。'
        '引用共享行为须放graph.transitions[].behavior={teaching_id或behavior_key,completion}，不能用引用代替本字段。'))
    entry_settings: list[EntrySettings] = Field(default_factory=list, max_length=500,
        description='已有自动响应的确切版本与启停状态；事件及入口仅由graph派生')
    response_enabled: StrictBool | None = Field(default=None,
        description='显式启用或暂停本图全部自动响应；省略保留已有启停状态')

    @model_validator(mode='after')
    def distinct_policies(self):
        if not self.name.strip():
            raise ValueError('workboard_name_required')
        if len(set(self.policy_ids)) != len(self.policy_ids):
            raise ValueError('duplicate_workboard_policy')
        removed = [row.policy_id for row in self.policy_removals]
        if len(set(removed)) != len(removed):
            raise ValueError('duplicate_workboard_policy_removal')
        if set(removed) & set(self.policy_ids):
            raise ValueError('workboard_removed_policy_still_referenced')
        if len({row.policy_id for row in self.entry_settings}) != len(self.entry_settings):
            raise ValueError('duplicate_entry_settings')
        return self


class TeachingProposalRequest(StrictModel):
    unit_id: Identifier
    capability_hash: CapabilityHash
    behaviors: list[TeachingBehaviorEdit] = Field(default_factory=list, max_length=12)
    policies: list[TeachingPolicyEdit] = Field(default_factory=list, max_length=12)
    boards: list[TeachingBoardEdit] = Field(default_factory=list, max_length=12)
    supersedes_proposal_id: Identifier | None = None

    @model_validator(mode='after')
    def complete_bundle(self):
        if not self.behaviors and not self.policies and not self.boards:
            raise ValueError('teaching_requires_behavior_or_board')
        keys = [row.key for row in self.behaviors]
        ids = [row.teaching_id for row in self.behaviors if row.teaching_id]
        policy_ids = [row.policy_id for row in self.policies if row.policy_id]
        board_ids = [row.board_id for row in self.boards if row.board_id]
        if (len(set(keys)) != len(keys) or len(set(ids)) != len(ids)
                or len(set(policy_ids)) != len(policy_ids) or len(set(board_ids)) != len(board_ids)):
            raise ValueError('duplicate_teaching_change')
        return self


class BrowserTeachingProposal(TeachingProposalRequest):
    user_text: StrictStr = Field(min_length=1, max_length=4000)


class VisualBehaviorSaveRequest(StrictModel):
    unit_id: Identifier
    operation: Literal['create', 'update']
    teaching_id: Identifier | None = None
    expected_revision: StrictInt = Field(ge=0)
    capability_hash: CapabilityHash
    name: StrictStr = Field(min_length=1, max_length=120)
    effect_text: StrictStr | None = Field(default=None, min_length=1, max_length=1200)
    definition: AuthorBehaviorDefinition
    layout: BoardLayout | None = None
    save_id: Identifier
    entry_settings: list[EntrySettings] = Field(default_factory=list, max_length=500)
    response_enabled: StrictBool | None = None


class Partition(StrictModel):
    schema_version: Literal[3] = 3
    space_id: Identifier
    unit_id: Identifier
    records: dict[Identifier, Record] = Field(default_factory=dict, max_length=500)
    response_policies: dict[Identifier, dict[str, Any]] = Field(default_factory=dict, max_length=500)
    workboards: dict[Identifier, dict[str, Any]] = Field(default_factory=dict, max_length=500)
    confirmed_proposals: dict[Identifier, Record] = Field(default_factory=dict)
    teaching_proposals: dict[Identifier, dict[str, Any]] = Field(default_factory=dict)
    teaching_receipts: dict[Identifier, dict[str, Any]] = Field(default_factory=dict)
    loaded_epoch: dict[Identifier, Identifier] = Field(default_factory=dict)
    cursor: StrictInt = Field(default=0, ge=0)

    @model_validator(mode='after')
    def valid_partition(self):
        from cloud.agents.common.training.responses.models import ResponsePolicy
        from cloud.agents.common.training.workboards import Workboard
        for key, value in self.workboards.items():
            board = Workboard.model_validate(value)
            if key != board.board_id or (board.unit_id, board.space_id) != (self.unit_id, self.space_id):
                raise ValueError('workboard partition identity mismatch')
            self.workboards[key] = board.model_dump()
        for key, value in self.response_policies.items():
            policy = ResponsePolicy.model_validate(value)
            if key != policy.policy_id or (policy.unit_id, policy.space_id) != (self.unit_id, self.space_id):
                raise ValueError('response policy partition identity mismatch')
            self.response_policies[key] = policy.model_dump()
        for key, record in self.records.items():
            if key != record.teaching_id:
                raise ValueError('record key mismatch')
        records = list(self.records.values()) + list(self.confirmed_proposals.values())
        if any(r.unit_id != self.unit_id or r.space_id != self.space_id for r in records):
            raise ValueError('partition identity mismatch')
        if any(not r.definition.reusable or any(getattr(r.definition, key) is not None
                for key in ('trigger', 'situation', 'emotion', 'cooldown_s')) for r in records):
            raise ValueError('behavior_start_requires_response_policy')
        if set(self.loaded_epoch) - set(self.records):
            raise ValueError('unknown loaded teaching')
        return self
