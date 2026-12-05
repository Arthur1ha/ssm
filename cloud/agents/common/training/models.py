"""Strict serializable teaching definition and proposal contracts."""
from typing import Annotated, Any, Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, model_validator

from cloud.agents.common.emotions import EMOTIONS


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


Identifier = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]


class Condition(StrictModel):
    field: StrictStr
    op: Literal['eq', 'in']
    value: StrictBool | StrictStr | StrictInt | StrictFloat | list[StrictBool | StrictStr | StrictInt | StrictFloat]


class Trigger(StrictModel):
    event_id: StrictStr
    where: dict[str, Any] = Field(description='只使用目录声明的事件字段。同伴事件必须指定 source_unit_id；状态变化指定 state_field/value，动作事件指定 action 和可选 params。颜色条件用color_matching声明的color类别，例如red；参数变化同时指定parameter=color，动作事件的次数与亮度等仍放params，color不可与精确r/g/b混用。action 必须是 event_sources 声明的单个精确字符串，例如 Hello；不支持动作数组或 OR，不得把多动作要求静默缩减为其中一个。消息情境使用 situation。system.timer 使用 kind=daily+time(HH:mm)、once+at(YYYY-MM-DDTHH:mm) 或 delay+minutes，timezone 默认持久化 Asia/Shanghai；延时以本版本确认生效时为起点，不自行补定时器。身份事件例如 recognized=true；vision.target_presence 使用 target 和 detected=true')


class Step(StrictModel):
    transition_ids: list[StrictStr] = Field(min_length=1, description='本步骤各合法源状态的候选转换；普通步骤必须同动作，明确goal_state可包含到该目标的不同姿态动作；数组顺序不是执行顺序')
    conditions: list[Condition] = Field(default_factory=list, description='仅保存用户明确提出的本步骤准入条件，不自行增加持续在场等限制；主人身份必须来自可信请求者事实')
    defaults: dict[str, Any] = Field(default_factory=dict)
    goal_state: StrictStr | None = Field(default=None, description='仅明确姿态或生命周期目标使用；当前真实状态已满足时可跳过，不能用于打招呼等命令动作')


class BehaviorNode(StrictModel):
    id: Identifier
    field: StrictStr
    value: StrictStr


class BehaviorTransition(StrictModel):
    id: Identifier
    source: Identifier
    target: Identifier
    trigger: Trigger | None = None
    conditions: list[Condition] = Field(default_factory=list, max_length=24)
    steps: list[Step] = Field(min_length=1, max_length=12)


class BehaviorGraph(StrictModel):
    entry: Identifier
    terminals: list[Identifier] = Field(default_factory=list, max_length=64)
    nodes: list[BehaviorNode] = Field(min_length=1, max_length=64)
    transitions: list[BehaviorTransition] = Field(min_length=1, max_length=64)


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
            if self.trigger or self.situation or self.emotion is not None:
                raise ValueError('graph_requires_pure_behavior')
            self.reusable = True
        return self


class Draft(StrictModel):
    operation: Literal['create', 'update', 'remove']
    definition: Definition | None


class Confirmation(StrictModel):
    proposal_id: StrictStr
    expected_revision: StrictInt = Field(ge=0)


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


class ProposalRequest(StrictModel):
    unit_id: Identifier
    operation: Literal['create', 'update', 'remove']
    teaching_id: Identifier | None = None
    name: StrictStr | None = Field(default=None, min_length=1, max_length=120)
    effect_text: StrictStr | None = Field(default=None, min_length=1, max_length=1200)
    supersedes_proposal_id: Identifier | None = None
    definition: Definition | None = None
    layout: BoardLayout | None = None
    expected_revision: StrictInt = Field(ge=0)
    capability_hash: CapabilityHash

    @model_validator(mode='after')
    def valid_operation(self):
        if self.operation == 'create':
            if self.teaching_id is not None or self.expected_revision != 0 or self.name is None or self.definition is None:
                raise ValueError('create requires name, definition, revision=0 and no teaching_id')
        elif self.teaching_id is None or self.expected_revision < 1:
            raise ValueError('update/remove requires teaching_id and positive expected_revision')
        if self.operation == 'update' and self.definition is None:
            raise ValueError('update requires definition')
        if self.operation == 'remove' and (self.definition is not None or self.name is not None or self.effect_text is not None or self.layout is not None):
            raise ValueError('remove cannot change name or definition')
        return self


class BrowserProposal(ProposalRequest):
    # Actual text of this authenticated browser request, never model provenance.
    user_text: StrictStr = Field(min_length=1, max_length=4000)


class BehaviorDraft(StrictModel):
    """Unconfirmed visual definition; never an authority or observation."""
    definition: Definition
    capability_hash: CapabilityHash
    name: StrictStr = Field(default='行为编排', min_length=1, max_length=120)
    layout: BoardLayout | None = None


class BoardConnection(StrictModel):
    id: Identifier
    source: Identifier
    target: Identifier
    via: list[Identifier] = Field(default_factory=list, max_length=64)
    completionTarget: Identifier | None = None
    teaching_id: Identifier | None = None
    expected_revision: StrictInt = Field(default=0, ge=0)
    definition: Definition

    @model_validator(mode='after')
    def legacy_sequence_member(self):
        if self.definition.graph is not None:
            raise ValueError('board_connection_requires_sequence')
        return self


class VisualSaveRequest(ProposalRequest):
    save_id: Identifier
    connections: list[BoardConnection] | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode='after')
    def saves_definition(self):
        if self.operation == 'remove' or self.definition is None:
            raise ValueError('visual save requires a definition')
        return self


class BoardMember(StrictModel):
    id: Identifier
    source: Identifier
    target: Identifier
    via: list[Identifier] = Field(default_factory=list, max_length=64)
    completionTarget: Identifier | None = None
    teaching_id: Identifier


class BoardSavedMember(BoardMember):
    revision: StrictInt = Field(ge=1)
    definition: Definition


class BoardSaveReceipt(StrictModel):
    fingerprint: StrictStr
    record: Record
    members: list[BoardSavedMember] = Field(min_length=1, max_length=64)


class Proposal(StrictModel):
    proposal_id: Identifier
    session_id: Identifier
    source_run_id: Identifier | None = None
    source_kind: Literal['conversation', 'parameter_edit', 'visual_edit', 'visual_save'] = 'conversation'
    request: ProposalRequest
    record: Record
    created_at: Timestamp
    expires_at: Timestamp
    cancelled_at: Timestamp | None = None
    superseded_by: Identifier | None = None

    @model_validator(mode='after')
    def valid_binding(self):
        req, record = self.request, self.record
        if req.unit_id != record.unit_id or req.capability_hash != record.capability_hash:
            raise ValueError('proposal target/hash mismatch')
        if req.teaching_id is not None and req.teaching_id != record.teaching_id:
            raise ValueError('proposal teaching_id mismatch')
        if self.expires_at != self.created_at + 1800:
            raise ValueError('proposal must expire in 30 minutes')
        return self


class ConfirmRequest(StrictModel):
    expected_revision: StrictInt = Field(ge=0)
    capability_hash: CapabilityHash


class StepParameterEdit(StrictModel):
    step_index: StrictInt = Field(ge=0)
    params: dict[str, Any]


class ParameterEdit(StrictModel):
    expected_revision: StrictInt = Field(ge=1)
    capability_hash: CapabilityHash
    event_params: dict[str, Any] = Field(default_factory=dict)
    event_target: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    steps: list[StepParameterEdit] = Field(default_factory=list, max_length=12)
    emotion: StrictStr | None = None
    cooldown_s: StrictInt | StrictFloat | None = None

    @model_validator(mode='after')
    def valid_event_target(self):
        if 'event_target' in self.model_fields_set:
            if self.event_target is None or self.event_target != self.event_target.strip():
                raise ValueError('event_target_requires_trimmed_text')
            if self.event_params:
                raise ValueError('event_target_conflicts_with_event_params')
        return self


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


class Partition(StrictModel):
    schema_version: Literal[2] = 2
    space_id: Identifier
    unit_id: Identifier
    records: dict[Identifier, Record] = Field(default_factory=dict, max_length=500)
    response_policies: dict[Identifier, dict[str, Any]] = Field(default_factory=dict, max_length=500)
    proposals: dict[Identifier, Proposal] = Field(default_factory=dict)
    confirmed_proposals: dict[Identifier, Record] = Field(default_factory=dict)
    loaded_epoch: dict[Identifier, Identifier] = Field(default_factory=dict)
    board_groups: dict[Identifier, list[BoardMember]] = Field(default_factory=dict, max_length=500)
    board_saves: dict[Identifier, BoardSaveReceipt] = Field(default_factory=dict, max_length=51000)
    cursor: StrictInt = Field(default=0, ge=0)

    @model_validator(mode='after')
    def valid_partition(self):
        from cloud.agents.common.training.responses.models import ResponsePolicy
        for key, value in self.response_policies.items():
            policy = ResponsePolicy.model_validate(value)
            if key != policy.policy_id or (policy.unit_id, policy.space_id) != (self.unit_id, self.space_id):
                raise ValueError('response policy partition identity mismatch')
            self.response_policies[key] = policy.model_dump()
        for key, record in self.records.items():
            if key != record.teaching_id:
                raise ValueError('record key mismatch')
        for key, proposal in self.proposals.items():
            if key != proposal.proposal_id:
                raise ValueError('proposal key mismatch')
        records = list(self.records.values()) + list(self.confirmed_proposals.values())
        records += [p.record for p in self.proposals.values()]
        if any(r.unit_id != self.unit_id or r.space_id != self.space_id for r in records):
            raise ValueError('partition identity mismatch')
        if set(self.loaded_epoch) - set(self.records):
            raise ValueError('unknown loaded teaching')
        assigned = set()
        for parent, members in self.board_groups.items():
            keys = [member.teaching_id for member in members]
            if (parent not in self.records or parent not in keys or not 1 <= len(members) <= 64
                    or len({member.id for member in members}) != len(members)
                    or len(set(keys)) != len(keys) or set(keys) - set(self.records)
                    or assigned.intersection(keys)):
                raise ValueError('invalid board group')
            assigned.update(keys)
        return self
