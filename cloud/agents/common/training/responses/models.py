"""Versioned response policy contracts; choices never carry execution authority."""
from typing import Literal

from pydantic import Field, StrictStr, model_validator

from cloud.agents.common.training.models import (
    CapabilityHash, Condition, Identifier, StrictModel, Timestamp, Trigger,
)


class ResponseCandidate(StrictModel):
    teaching_id: Identifier
    revision: int = Field(strict=True, ge=1, description='后端解析的当前行为版本；引用随行为更新，不固定旧版本')
    conditions: list[Condition] = Field(default_factory=list, max_length=24)
    situation: StrictStr = Field(default='', max_length=2000)


class ResponseDefinition(StrictModel):
    trigger: Trigger
    mode: Literal['fixed', 'conditions', 'agent']
    candidates: list[ResponseCandidate] = Field(min_length=1, max_length=12)
    instructions: StrictStr = Field(default='', max_length=4000)

    @model_validator(mode='after')
    def distinct_candidates(self):
        if len({item.teaching_id for item in self.candidates}) != len(self.candidates):
            raise ValueError('duplicate_response_candidate')
        if self.mode == 'fixed' and len(self.candidates) != 1:
            raise ValueError('fixed_response_requires_one_candidate')
        if self.mode != 'agent' and (self.instructions.strip() or any(
                item.situation.strip() for item in self.candidates)):
            raise ValueError('semantic_preferences_require_agent_mode')
        return self


class PolicyRevision(StrictModel):
    schema_version: Literal[1] = 1
    policy_id: Identifier
    unit_id: Identifier
    space_id: Identifier
    revision: int = Field(strict=True, ge=1)
    name: StrictStr = Field(min_length=1, max_length=120)
    definition: ResponseDefinition
    desired_status: Literal['enabled', 'disabled', 'removed']
    capability_hash: CapabilityHash
    created_at: Timestamp
    updated_at: Timestamp


class ResponsePolicy(PolicyRevision):
    history: list[PolicyRevision] = Field(default_factory=list)

    @model_validator(mode='after')
    def consistent_history(self):
        if len(self.history) != self.revision - 1:
            raise ValueError('response_policy_history_mismatch')
        if self.updated_at < self.created_at:
            raise ValueError('response_policy_time_mismatch')
        for revision, old in enumerate(self.history, 1):
            if old.revision != revision or any(getattr(old, key) != getattr(self, key)
                    for key in ('policy_id', 'unit_id', 'space_id', 'created_at')):
                raise ValueError('response_policy_history_identity_mismatch')
        return self


class SavePolicy(StrictModel):
    unit_id: Identifier
    policy_id: Identifier | None = None
    expected_revision: int = Field(strict=True, ge=0)
    capability_hash: CapabilityHash
    name: StrictStr = Field(min_length=1, max_length=120)
    definition: ResponseDefinition
    desired_status: Literal['enabled', 'disabled'] = 'enabled'


class DeletePolicy(StrictModel):
    unit_id: Identifier
    expected_revision: int = Field(strict=True, ge=1)
    capability_hash: CapabilityHash
