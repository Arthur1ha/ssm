"""Unified visual event demand uses the existing identity and teaching paths."""

import asyncio
from copy import deepcopy
import time
import pytest

from cloud.go2 import service, training_events as events
from cloud.go2.identity_threshold_checks import recognition
from cloud.go2.training_event_checks import listener, flush
from cloud.space.people.provider import FaceCandidate, FaceSearchResult, FaceProviderUnavailable
from cloud.space.user_goals import get_goal_registry


def test_retired_face_event_is_not_advertised_or_accepted_as_a_current_teaching():
    from cloud.agents.common.training.catalog import catalog_for, capability_matches
    from cloud.agents.common.training.policy import validate_definition
    from cloud.agents.common.training.check_fixtures import person_greeting_fixture
    from cloud.go2.card import _build_go2_card

    card = _build_go2_card()
    current = catalog_for(card)
    retired = 'vision.face_presence'
    assert retired not in {event['id'] for event in current['events']}
    assert all(retired not in edge['events'] for edge in current['transitions'])

    old_card = deepcopy(card)
    old_card['observations'].insert(1, {'id': retired, 'name': '看到人脸',
        'description': '只判断画面中是否有人脸，不识别身份', 'fields': {'detected': 'boolean'}})
    for region in old_card['state_machine']['regions']:
        for edge in region['transitions']:
            if 'vision.person_presence' in edge.get('training_events', []):
                edge['training_events'].append(retired)
    old_catalog = catalog_for(old_card)
    record = person_greeting_fixture()['records'][0]
    record['capability_hash'] = old_catalog['hash']
    assert not capability_matches(record, current)
    record['definition'].update(reusable=False, trigger={'event_id': retired, 'where': {'detected': True}})
    with pytest.raises(ValueError, match='unknown trigger event'):
        validate_definition(record['definition'], current)


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    for key in ('SSM_USER_GOALS_DIR', 'SSM_TRAINING_DIR', 'SSM_EFFECT_LEDGER_DIR',
                'SSM_CHECKPOINT_DIR', 'SSM_RUN_INDEX_DIR'):
        monkeypatch.setenv(key, str(tmp_path / key))


def identity_rule(adapter, event_id='vision.owner_recognized'):
    record = events.list_records('go2')[0]
    adapter._test_policies[0]['definition']['trigger'] = {'event_id': event_id, 'where': {'recognized': True}}
    return record


def wire_identity(recognition, listener, monkeypatch):
    skill, provider, _, frame = recognition
    adapter, _, _, _, _ = listener
    frame['persons'] = {'detected': True, 'count': 1}
    frame['faces']['detected'] = True
    monkeypatch.setattr(service, 'identity_skill', skill)
    monkeypatch.setattr(service, 'person_teachings', adapter)
    provider.search_persons.return_value = FaceSearchResult((FaceCandidate('owner', '主人', 99),))
    return skill, provider, frame


@pytest.mark.parametrize('target,event_id,identity_needed', [
    ('人', 'vision.person_presence', False),
    ('主人', 'vision.owner_recognized', True),
    ('陌生人', 'vision.stranger_recognized', True),
    ('杯子', 'vision.target_presence', False),
])
async def test_target_selection_controls_identity_and_reuses_original_event_execution(
        recognition, listener, monkeypatch, target, event_id, identity_needed):
    adapter, _, _, _, calls = listener
    record = events.list_records('go2')[0]
    adapter._test_policies[0]['definition']['trigger'] = {'event_id': event_id, 'where': (
        {'recognized': True} if identity_needed else
        {'target': target, 'detected': True} if event_id == 'vision.target_presence' else {'detected': True})}
    skill, provider, frame = wire_identity(recognition, listener, monkeypatch)
    if target == '陌生人':
        provider.search_persons.return_value = FaceSearchResult(())
    skill.add_callback(adapter.on_identity_event)

    adapter.on_vision_frame(frame)
    await service._on_identity_vision_frame(frame)
    if identity_needed:
        await skill._auto_task
        provider.search_persons.assert_awaited_once()
        assert skill.current.role == ('owner' if target == '主人' else 'stranger')
    else:
        assert skill._auto_task is None
        provider.search_persons.assert_not_awaited()
    for worker in adapter._workers():
        await flush(worker)
    assert len(calls) == (0 if target == '杯子' else 1)
    if calls:
        assert calls[0][2].trigger_observation_id == event_id


@pytest.mark.parametrize('change', ['disabled', 'removed', 'capability', 'invalid', 'user_only'])
def test_only_current_enabled_valid_visual_teachings_request_identity(listener, change):
    adapter, _, _, _, _ = listener
    record = identity_rule(adapter)
    assert adapter.identity_demand()
    if change in {'disabled', 'removed'}:
        record['desired_status'] = change
    elif change == 'capability':
        record['capability_hash'] = 'old-capability'
    elif change == 'invalid':
        adapter._test_policies[0]['definition']['trigger']['where'] = {'invented': True}
    else:
        record['definition']['origins'] = ['user_delegated']
    assert not adapter.identity_demand()


@pytest.mark.parametrize('change', ['disabled', 'removed', 'revision', 'goal', 'connection', 'read_error'])
@pytest.mark.parametrize('provider_error', [False, True])
async def test_late_identity_cannot_publish_after_its_original_demand_changes(
        recognition, listener, monkeypatch, change, provider_error):
    adapter, _, snapshot, _, _ = listener
    record = identity_rule(adapter)
    skill, provider, frame = wire_identity(recognition, listener, monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    observed = []
    skill.add_callback(lambda event: observed.append(event.current))

    async def search(_jpeg):
        entered.set()
        await release.wait()
        if provider_error:
            raise FaceProviderUnavailable('timeout', 'simulated error')
        return FaceSearchResult((FaceCandidate('owner', '主人', 99),))

    provider.search_persons.side_effect = search
    await service._on_identity_vision_frame(frame)
    task = skill._auto_task
    await entered.wait()
    if change in {'disabled', 'removed'}:
        record['desired_status'] = change
    elif change == 'revision':
        record['revision'] += 1
    elif change == 'goal':
        get_goal_registry().advance('user', 'new-goal')
    elif change == 'connection':
        snapshot['epoch'] = 'new-connection'
    else:
        def unavailable():
            raise OSError('simulated unavailable teaching store')
        monkeypatch.setattr(adapter, 'identity_demand', unavailable)
    release.set()
    await task
    assert not any(item.status in {'recognized', 'unknown'} for item in observed)
    assert skill.current.status == 'idle'
    assert skill.available  # An obsolete error cannot mark the provider unhealthy.


async def test_disabling_demand_cancels_search_and_reenable_can_search_again(
        recognition, listener, monkeypatch):
    adapter, _, _, _, _ = listener
    record = identity_rule(adapter)
    skill, provider, frame = wire_identity(recognition, listener, monkeypatch)
    entered = asyncio.Event()

    async def search(_jpeg):
        entered.set()
        await asyncio.Event().wait()

    provider.search_persons.side_effect = search
    await service._on_identity_vision_frame(frame)
    task = skill._auto_task
    await entered.wait()
    record['desired_status'] = 'disabled'
    _, jpeg = skill._frame_getter()
    frame = {**frame, 'frame_id': 2, 'ts': time.time()}
    skill._frame_getter = lambda: (frame, jpeg)
    await service._on_identity_vision_frame(frame)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert skill.current.status == 'idle'

    record['desired_status'] = 'enabled'
    provider.search_persons.side_effect = None
    frame = {**frame, 'frame_id': 3, 'ts': time.time()}
    await service._on_identity_vision_frame(frame)
    await skill._auto_task
    assert skill.current.role == 'owner'
    assert provider.search_persons.await_count == 2


async def test_explicit_identity_request_works_without_a_saved_identity_teaching(
        recognition, listener, monkeypatch):
    skill, provider, frame = wire_identity(recognition, listener, monkeypatch)
    await service._on_identity_vision_frame(frame)
    provider.search_persons.assert_not_awaited()
    assert skill._auto_task is None
    assert (await skill.recognize_now()).role == 'owner'
    provider.search_persons.assert_awaited_once()
