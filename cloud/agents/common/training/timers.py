"""Pure confirmed-version timer rules; scheduling and dispatch live elsewhere."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import math
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = 'Asia/Shanghai'
TIMER_EVENT = {'id': 'system.timer', 'name': '定时触发', 'fields': {
    'kind': 'string', 'time': 'string', 'at': 'string', 'minutes': 'number', 'timezone': 'string'},
    'params_schema': {'type': 'object', 'properties': {
        'kind': {'type': 'string', 'enum': ['daily', 'once', 'delay'],
                 'x-enum-labels': {'daily': '每天', 'once': '指定时间', 'delay': '延时'}},
        'time': {'type': 'string', 'description': 'daily 的 HH:mm'},
        'at': {'type': 'string', 'description': 'once 的 YYYY-MM-DDTHH:mm'},
        'minutes': {'type': 'number', 'exclusiveMinimum': 0, 'description': '确认此版本后延迟的分钟数'},
        'timezone': {'type': 'string', 'default': DEFAULT_TIMEZONE}},
        'required': ['kind', 'timezone'], 'additionalProperties': False},
    'parameter_labels': {'kind': '方式', 'time': '时间', 'at': '日期时间', 'minutes': '分钟', 'timezone': '时区'}}


def normalize_timer(where):
    if not isinstance(where, dict):
        raise ValueError('invalid_timer_rule')
    result = dict(where)
    result.setdefault('timezone', DEFAULT_TIMEZONE)
    try:
        zone = ZoneInfo(result['timezone'])
    except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError('invalid_timer_timezone') from exc
    kind = result.get('kind')
    field = {'daily': 'time', 'once': 'at', 'delay': 'minutes'}.get(kind)
    if field is None or set(result) != {'kind', field, 'timezone'}:
        raise ValueError('invalid_timer_rule')
    if kind == 'daily':
        if not isinstance(result['time'], str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', result['time']):
            raise ValueError('invalid_timer_time')
    elif kind == 'once':
        value = result['at']
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d', value):
            raise ValueError('invalid_timer_datetime')
        try:
            _local_timestamp(datetime.fromisoformat(value), zone)
        except ValueError as exc:
            raise ValueError('invalid_timer_datetime') from exc
    elif type(result['minutes']) not in (int, float) or not math.isfinite(result['minutes']) or result['minutes'] <= 0:
        raise ValueError('invalid_timer_delay')
    return result


def _local_timestamp(local, zone):
    aware = local.replace(tzinfo=zone)
    if datetime.fromtimestamp(aware.timestamp(), zone).replace(tzinfo=None) != local:
        raise ValueError('nonexistent_timer_time')
    if aware.utcoffset() != local.replace(tzinfo=zone, fold=1).utcoffset():
        raise ValueError('ambiguous_timer_time')
    return aware.timestamp()


def timer_due(record, after=None):
    """Return the next due strictly after its confirmed-version anchor/baseline."""
    trigger = record.get('definition', {}).get('trigger') or {}
    if trigger.get('event_id') != 'system.timer':
        return None
    rule = normalize_timer(trigger['where'])
    anchor = record.get('updated_at')
    if type(anchor) not in (int, float) or not math.isfinite(anchor):
        raise ValueError('timer_confirmation_anchor_missing')
    baseline = max(anchor, anchor if after is None else after)
    if rule['kind'] == 'delay':
        due = anchor + rule['minutes'] * 60
    elif rule['kind'] == 'once':
        due = _local_timestamp(datetime.fromisoformat(rule['at']), ZoneInfo(rule['timezone']))
    else:
        zone = ZoneInfo(rule['timezone'])
        local = datetime.fromtimestamp(baseline, zone)
        hour, minute = map(int, rule['time'].split(':'))
        candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0, tzinfo=None)
        while True:
            try:
                due = _local_timestamp(candidate, zone)
                if due > baseline:
                    return due
            except ValueError:
                # A local time without a unique instant has no occurrence.
                pass
            candidate += timedelta(days=1)
    return due if due > baseline else None


def next_due(trigger, record, now):
    return timer_due({**record, 'definition': {**record['definition'], 'trigger': trigger}}, after=now)


def timer_event(record, due, *, goal_revision=0, now=None):
    if type(due) not in (int, float) or not math.isfinite(due):
        raise ValueError('invalid_timer_due')
    due = float(due)
    rule = normalize_timer(record['definition']['trigger']['where'])
    if 'policy_id' in record:
        reference = {'response_policy_id': record['policy_id'], 'response_policy_revision': record['revision']}
        fields = ['response_policy', record['unit_id'], record['policy_id'], record['revision'], due]
    else:
        reference = {'teaching_id': record['teaching_id'], 'teaching_revision': record['revision']}
        fields = [record['unit_id'], record['teaching_id'], record['revision'], due]
    identity = json.dumps(fields, ensure_ascii=False, separators=(',', ':'))
    return {'id': 'system.timer', 'event_id': 'timer_' + sha256(identity.encode()).hexdigest()[:32],
            'source_unit_id': 'system', 'target_unit_id': record['unit_id'],
            **reference,
            'due_at': due, 'ts': due, 'deadline': due + 5, 'values': rule,
            'goal_revision': goal_revision, 'causal_chain': []}


def validate_timer_occurrence(trigger, event, *, record=None, now=None, require_fresh=True):
    rule = normalize_timer(trigger['where'])
    if not isinstance(event, dict) or event.get('source_unit_id') != 'system' or event.get('values') != rule:
        raise ValueError('timer_event_mismatch')
    due = event.get('due_at')
    if type(due) not in (int, float) or not math.isfinite(due) or event.get('ts') != due or event.get('deadline') != due + 5:
        raise ValueError('invalid_timer_occurrence')
    if record is not None:
        if 'policy_id' in record:
            same_reference = (event.get('response_policy_id') == record['policy_id']
                              and event.get('response_policy_revision') == record['revision']
                              and 'teaching_id' not in event and 'teaching_revision' not in event)
        else:
            same_reference = (event.get('teaching_id') == record['teaching_id']
                              and event.get('teaching_revision') == record['revision']
                              and 'response_policy_id' not in event and 'response_policy_revision' not in event)
        if not same_reference or event.get('target_unit_id') != record['unit_id']:
            raise ValueError('timer_revision_mismatch')
        expected = timer_due(record, after=due - .001)
        if expected is None or abs(expected - due) > .00001 or event.get('event_id') != timer_event(record, due)['event_id']:
            raise ValueError('timer_due_mismatch')
    if require_fresh:
        instant = time.time() if now is None else now
        if not due <= instant < due + 5:
            raise ValueError('timer_event_expired')
