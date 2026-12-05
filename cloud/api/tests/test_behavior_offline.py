"""MQTT whole-device offline revokes its behavior pointers without replay."""
import importlib
from types import SimpleNamespace


def test_device_offline_revokes_only_its_lamp_graph_and_online_cannot_restore(monkeypatch, tmp_path):
    for name in ('SSM_RUN_INDEX_DIR', 'SSM_CHECKPOINT_DIR', 'SSM_EFFECT_LEDGER_DIR',
                 'SSM_TRAINING_DIR', 'SSM_USER_GOALS_DIR'):
        monkeypatch.setenv(name, str(tmp_path / name))
    # Import the API callback without loading deployment configuration or
    # starting FastAPI lifespan, MQTT, model loading, or device adapters.
    import dotenv
    from cloud.agents.common.training import service as training
    monkeypatch.setattr(dotenv, 'load_dotenv', lambda *_args, **_kwargs: False)
    monkeypatch.setattr(training, '_event_sink', training._event_sink)
    main = importlib.import_module('cloud.api.main')
    from cloud.agents.common.run_index import FileRunIndex

    cards = {
        'room_lamp': {'unit_id': 'room_lamp', 'device_id': 'board_primary'},
        'room_lamp_extra': {'unit_id': 'room_lamp_extra', 'device_id': 'board_other'},
        'go2': {'unit_id': 'go2', 'device_id': 'go2'},
    }
    registry = SimpleNamespace(handle_message=lambda *_args, **_kwargs: None,
                               get_all_cards=lambda: cards)
    ignored = SimpleNamespace(handle_message=lambda *_args, **_kwargs: None,
                              current=lambda: None)
    monkeypatch.setattr(main, 'get_registry', lambda: registry)
    monkeypatch.setattr(main, 'get_constraint_store', lambda: ignored)
    monkeypatch.setattr(main, 'get_activity_store', lambda: ignored)
    monkeypatch.setattr(main, '_agent_messenger', None)
    monkeypatch.setattr(main, '_esp32_state', object())
    monkeypatch.setattr(main.peer_gateway, 'handle_peer_result', lambda *_args: False)
    monkeypatch.setattr(main.peer_gateway, 'cancel_pending', lambda **_kwargs: None)
    monkeypatch.setattr(main.intents_module, 'handle_mqtt_message', lambda *_args: None)
    index = FileRunIndex()
    for unit_id in ('board_primary', 'room_lamp', 'room_lamp_extra', 'go2'):
        index.set_active_behavior(unit_id, 'main', unit_id + '-waiting-run', unit_id + '-thread')
    unrelated = {unit_id: index.active_behavior(unit_id)
                 for unit_id in ('room_lamp_extra', 'go2')}

    def status(value):
        main._on_esp32_message(None, None, SimpleNamespace(
            topic='ssm/agents/board_primary/status', payload=value.encode(), retain=False))

    status('offline')
    assert index.active_behavior('board_primary') is None
    assert index.active_behavior('room_lamp') is None
    assert {unit_id: index.active_behavior(unit_id) for unit_id in unrelated} == unrelated
    # A fast reconnect and duplicate status delivery cannot recreate either
    # old waiting pointer or alter a different device's ongoing behavior.
    status('online')
    status('offline')
    status('online')
    assert index.active_behavior('board_primary') is None
    assert index.active_behavior('room_lamp') is None
    assert {unit_id: index.active_behavior(unit_id) for unit_id in unrelated} == unrelated
