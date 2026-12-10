"""Keep role/game code from bypassing the authenticated motion adapter.

These architectural checks complement transport behavior tests: a new tool or
game must not gain its own Sport publisher or call the private velocity writer.
"""
import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
TRANSPORT = Path('cloud/go2/connection/webrtc.py')
PRIVATE_WRITERS = {'_publish_velocity', '_write_velocity', '_publish_sport_request'}


@pytest.fixture(scope='module')
def production_sources():
    sources = []
    for path in (ROOT / 'cloud').rglob('*.py'):
        if ('tests' in path.parts or path.name.startswith('test_')
                or path.stem.endswith(('_checks', '_test'))):
            continue
        sources.append((path.relative_to(ROOT), ast.parse(path.read_text(encoding='utf-8'))))
    return sources


def test_business_code_cannot_write_private_motion_channels(production_sources):
    violations = []
    for path, tree in production_sources:
        if path.parent == Path('cloud/go2/connection'):
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in PRIVATE_WRITERS):
                violations.append(f'{path}:{node.lineno} {node.func.attr}')
    assert not violations, 'Use the guarded motion adapter: ' + ', '.join(violations)


@pytest.mark.parametrize('topic', ['SPORT_MOD', 'WIRELESS_CONTROLLER', 'LOW_CMD'])
def test_sport_wireless_and_joint_channels_stay_in_transport(topic, production_sources):
    violations = []
    wire_topic = {'SPORT_MOD': 'rt/api/sport/request',
                  'WIRELESS_CONTROLLER': 'rt/wirelesscontroller',
                  'LOW_CMD': 'rt/lowcmd'}[topic]
    for path, tree in production_sources:
        if path == TRANSPORT:
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                    and node.value.id == 'RTC_TOPIC'
                    and isinstance(node.slice, ast.Constant) and node.slice.value == topic):
                violations.append(f'{path}:{node.lineno}')
            if isinstance(node, ast.Constant) and node.value == wire_topic:
                violations.append(f'{path}:{node.lineno}')
    assert not violations, 'Physical motion topics belong to the transport: ' + ', '.join(violations)


def test_raw_velocity_publisher_is_only_called_by_guarded_writer():
    tree = ast.parse((ROOT / TRANSPORT).read_text(encoding='utf-8'))
    callers = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == '_publish_velocity'):
                callers.append(function.name)
    assert callers, 'The real transport writer must remain covered by this boundary check'
    assert set(callers) == {'_write_velocity'}, 'Raw motion writes must use the guarded writer'
