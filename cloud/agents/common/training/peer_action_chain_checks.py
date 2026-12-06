"""Real Card contracts through proposal, confirmation, load and shared facts.

Only the API transport is replaced: the existing service/store and event
adapters run unchanged, with every persisted file confined to tmp_path.
"""
from copy import deepcopy
import time

import pytest

from cloud.agents.common.training import catalog as catalogs, service, store, tools
from cloud.agents.common.training.events import event_sources_for
from cloud.agents.common.training.responses.runtime import prepare_response
from cloud.agents.common.training.responses.service import list_policies
from cloud.agents.common.training.shared_event_checks import lamp
from cloud.go2.card import _build_go2_card
from cloud.space.events import extract_snapshot_events


@pytest.fixture
def peer_chain(monkeypatch, tmp_path):
    for variable, suffix in (("SSM_TRAINING_DIR", "training"),
                             ("SSM_CHECKPOINT_DIR", "checkpoints"),
                             ("SSM_EFFECT_LEDGER_DIR", "effects")):
        monkeypatch.setenv(variable, str(tmp_path / suffix))
    target, source = lamp("esp32_desk_led"), _build_go2_card()
    monkeypatch.setattr(catalogs, "event_sources_for",
                        lambda card, cards=None: event_sources_for(card, cards=[source]))
    monkeypatch.setattr(service, "_targets", lambda space: {
        target["unit_id"]: target, source["unit_id"]: source} if space == "main" else {})
    monkeypatch.setattr(service, "_emit", lambda *_a, **_k: None)
    catalog = catalogs.catalog_for(target)
    session = {"session_id": "peer-chain-session", "actor": "admin",
               "space_id": "main", "expires_at": time.time() + 300}
    session["training_source"] = service.UserText(
        session["session_id"], "以后狗做指定动作时，灯持续闪紫光")

    async def api(path, payload, context, *, method):
        if method == "GET":
            assert path == "/api/training?unit_id=" + target["unit_id"]
            assert payload is None
            return {"unit_id": target["unit_id"], "space_id": "main",
                    "catalog": deepcopy(catalog),
                    "records": store.list_records(target["unit_id"], space_id="main"),
                    "proposals": []}
        assert method == "POST" and path == "/api/training/proposals"
        return service.propose(payload, session)

    return target, source, catalog, session, api


def native_board(catalog, source_id, action, defaults):
    edges = [row for row in catalog['transitions'] if row['action'] == 'BLINK']
    values = list(dict.fromkeys([row['src'] for row in edges] + [row['completion_state'] for row in edges]))
    nodes = [{'id': 'state_' + value, 'field': 'ism', 'value': value} for value in values]
    trigger = {'event_id': 'device.action_started', 'where': {'source_unit_id': source_id, 'action': action}}
    return {'name': '伴奏', 'expected_revision': 0,
        'behavior': {'name': '伴奏', 'expected_revision': 0, 'definition': {
            'origins': ['agent_autonomous'], 'graph': {
                'entry': nodes[0]['id'], 'entries': [node['id'] for node in nodes[1:]], 'terminals': [],
                'nodes': nodes, 'transitions': [
                    {'id': 'blink_' + row['src'], 'source': 'state_' + row['src'],
                     'target': 'state_' + row['completion_state'], 'completion': 'finish',
                     'steps': [{'transition_ids': [row['id']], 'defaults': defaults}]} for row in edges]}}},
        'entries': [{'name': '狗动作时伴奏', 'expected_revision': 0,
                     'entry_node': node['id'], 'trigger': deepcopy(trigger)} for node in nodes]}


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["Hello", "Dance1", "Dance2"])
async def test_observed_go2_action_reaches_only_confirmed_loaded_lamp_rule(peer_chain, action):
    target, source, catalog, session, api = peer_chain
    source_contract, = catalog["event_sources"]
    declared = next(row for row in source_contract["actions"] if row["action"] == action)
    assert "device.action_started" in declared["events"]
    blink_edges = [row for row in catalog["transitions"] if row["action"] == "BLINK"]
    defaults = {"r": 200, "g": 60, "b": 255, "count": 0}
    proposal = await tools.propose_training({
        'unit_id': target['unit_id'], 'boards': [native_board(catalog, source['unit_id'], action, defaults)]},
        {'source_text': session['training_source'].text}, api)
    assert proposal["status"] == "pending"

    now = time.time()
    before = {"epoch": "peer-chain-connection", "revision": 1, "ts": now,
              "pending_action": None}
    pending = {"command": action, "request_id": "peer-chain-" + action,
               "params": {}, "phase": "accepted", "started_at": now}
    change = {"unit_id": source["unit_id"], "card": source, "previous": before,
              "current": {**before, "revision": 2, "pending_action": pending},
              "received_at": now, "baseline": False}
    # Transport acceptance alone cannot start the lamp.
    assert extract_snapshot_events(change, now=now) == []
    change["current"]["pending_action"] = {
        **pending, "phase": "executing", "motion_observed": True}
    occurrence, = extract_snapshot_events(change, now=now)
    assert occurrence["values"] == {"action": action, "params": {}}
    assert occurrence["source_request_id"] == pending["request_id"]
    assert extract_snapshot_events({**change, "baseline": True}, now=now) == []

    def candidates(state="OFF", event=None):
        return prepare_response(occurrence if event is None else event,
            list_policies(target['unit_id']), store.list_records(target["unit_id"], space_id="main"),
            catalog, {"state": {"ism": state}, "state_fresh": True}, now=now)['candidates']

    assert candidates() == []  # A pending proposal is not a saved rule.
    with pytest.raises(service.TrainingError, match="administrator_required"):
        service.confirm(proposal["proposal_id"], 0, {**session, "actor": "visitor"})
    receipt = service.confirm(proposal["proposal_id"], 0, session)
    saved, = receipt['behaviors']
    assert saved["loaded_revision"] is None
    assert candidates() == []  # Saving and executor loading are separate.
    service.acknowledge(target["unit_id"], {saved["teaching_id"]: {
        "revision": saved["revision"], "capability_hash": saved["capability_hash"]}},
        service.ExecutorContext("lamp", "main"))

    for state in ("OFF", "ON", "BLINKING"):
        selected, = candidates(state)
        assert (selected["teaching_id"], selected["revision"]) == (
            saved["teaching_id"], saved["revision"])
        graph = selected['graph']
        transition = next(row for row in graph['transitions'] if row['source'] == selected['entry_node'])
        assert transition['steps'][0]['defaults'] == defaults
        edge = next(row for row in blink_edges if row['id'] in transition['steps'][0]['transition_ids'])
        assert edge['src'] == state
    assert candidates(event={**occurrence, "source_unit_id": "other_robot"}) == []
    assert candidates(event={**occurrence, "ts": now - 6, "deadline": now - 1}) == []
    assert candidates(event={**occurrence, "values": {"action": "Sit", "params": {}}}) == []


@pytest.mark.asyncio
async def test_multi_action_trigger_returns_contract_error_without_saving_a_partial_rule(peer_chain):
    target, source, catalog, session, api = peer_chain
    definition = {"origins": ["agent_autonomous"], "steps": [{
        "transition_ids": [row["id"] for row in catalog["transitions"] if row["action"] == "BLINK"],
        "defaults": {"r": 200, "g": 60, "b": 255, "count": 0}}]}
    original = deepcopy(definition)
    with pytest.raises(ValueError) as failure:
        await tools.propose_training({'unit_id': target['unit_id'],
            'boards': [native_board(catalog, source['unit_id'], ['Dance1', 'Dance2'],
                                   definition['steps'][0]['defaults'])]},
            {'source_text': session['training_source'].text}, api)
    assert "source_action_must_be_single_string" in str(getattr(failure.value, 'details', failure.value))
    assert definition == original
    with store.partition_lock(target["unit_id"], space_id="main") as data:
        assert data["records"] == {} and data["teaching_proposals"] == {} and data['response_policies'] == {}
