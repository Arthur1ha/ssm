"""Trusted correlation for one invocation of an existing role Graph.

This carries no permissions and owns no agent loop or durable state. Tool
adapters inherit the turn through the shared runner's copied context.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import math
import time


def peer_message_event(message: dict) -> dict | None:
    """Project only the verified original message owned by this peer turn."""
    if (message.get('kind') != 'message' or message.get('reply_to')
            or message.get('interaction_kind', 'message') != 'message'
            or message.get('game_instance_id')):
        return None
    deadline = message.get('deadline')
    if (not isinstance(message.get('message_id'), str)
            or not isinstance(message.get('sender'), str)
            or type(deadline) not in (int, float) or not math.isfinite(deadline)
            or deadline <= time.time()):
        return None
    return {'id': 'peer.message', 'event_id': message['message_id'],
            'source_unit_id': message['sender'],
            'ts': message.get('_received_at', time.time()), 'deadline': deadline,
            **({'goal_revision': message['_goal_revision']} if '_goal_revision' in message else {}),
            'values': {'content': str(message.get('content') or '')[:1000]}}


@dataclass
class PeerTurn:
    messenger: object
    message: dict
    sent: bool = False
    deferred_game: str | None = None
    availability: Callable[[], bool] | None = None


_current_turn: ContextVar[PeerTurn | None] = ContextVar("peer_turn", default=None)


def current_peer_turn(messenger, sender: str, target: str) -> PeerTurn | None:
    turn = _current_turn.get()
    if (turn is not None and turn.messenger is messenger
            and (sender, target) == (turn.message["target"], turn.message["sender"])):
        return turn
    return None


def peer_reply_sent(event: dict | None) -> bool:
    """Only a correlated reply to this ordinary message replaces closing speech."""
    turn = _current_turn.get()
    return bool(turn and turn.sent and event and event.get('id') == 'peer.message'
                and event.get('event_id') == turn.message['message_id'])


def peer_turn_available() -> bool:
    """Recheck the trusted owner's lifetime before producing a new effect.

    Read-only operations and original task reconciliation remain available;
    a callback never grants permissions or revives an expired activity.
    """
    turn = _current_turn.get()
    from cloud.peers.games.scope import game_scope_available
    return game_scope_available() and (turn is None or turn.availability is None or turn.availability())


@contextmanager
def peer_turn(messenger, message: dict, *, availability: Callable[[], bool] | None = None):
    turn = PeerTurn(messenger, dict(message), availability=availability)
    token = _current_turn.set(turn)
    try:
        yield turn
    finally:
        _current_turn.reset(token)
