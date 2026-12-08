"""Lamp history is role-owned, durable and independent of request write roles."""

import pytest

from cloud.agents.lamp.memory import episode
from cloud.space.execution import ExecutionContext


@pytest.fixture
def episodes(tmp_path, monkeypatch):
    path = tmp_path / 'memory' / 'episodes.jsonl'
    monkeypatch.setattr(episode, 'EPISODES_FILE', path)
    return path


def test_all_users_see_the_same_recorded_history(episodes):
    visitor = ExecutionContext('a', 'visitor', False)
    admin = ExecutionContext('b', 'admin', True)
    episode.add_dialogue('warm-white', '调成暖白', '暖白已经亮起', visitor)
    episode.add_dialogue('other', '保持明亮', '好', admin)
    assert len(episode.recent()) == 2
    assert '调成暖白' in episode.recent()[0]['detail']


@pytest.mark.parametrize('actor,persist', [('visitor', False), ('admin', True)])
def test_completed_user_dialogue_is_durable_and_idempotent(episodes, actor, persist):
    context = ExecutionContext('session', actor, persist)
    assert episode.add_dialogue('dialogue-1', '喜欢暖白', '以后我会参考这个偏好', context)
    assert not episode.add_dialogue('dialogue-1', '喜欢暖白', '以后我会参考这个偏好', context)
    rows = episode.recent()
    assert len(rows) == 1 and rows[0]['run_id'] == 'dialogue-1'
    assert rows[0]['kind'] == 'DIALOGUE'
    assert '喜欢暖白' in rows[0]['detail']


def test_autonomous_messages_do_not_become_user_dialogue(episodes):
    context = ExecutionContext('activity', 'visitor', False, origin_kind='agent_autonomous')
    assert not episode.add_dialogue('auto', '同伴消息', '接受', context)
    assert not episodes.exists()


@pytest.mark.parametrize('content', ['{broken history}\n', '[]\n', '{"ts": "yesterday"}\n'])
def test_optional_read_never_overwrites_damaged_history(episodes, content):
    episodes.parent.mkdir(parents=True)
    episodes.write_text(content, encoding='utf-8')
    original = episodes.read_bytes()
    assert episode.recent() == []
    assert episodes.read_bytes() == original
    with pytest.raises(ValueError):
        episode.add_dialogue('new', '问题', '回答', ExecutionContext('user', 'visitor', False))
    assert episodes.read_bytes() == original
