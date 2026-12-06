"""Model-facing indexes; execution and validation still read complete records."""
from copy import deepcopy


def behavior_index(record):
    return {key: deepcopy(record[key]) for key in (
        'unit_id', 'teaching_id', 'revision', 'name', 'effect_text', 'desired_status',
        'saved', 'load_status', 'loaded_revision') if key in record}


def policy_index(record):
    result = {key: deepcopy(record[key]) for key in (
        'unit_id', 'policy_id', 'revision', 'name', 'desired_status', 'valid') if key in record}
    definition = record.get('definition') or {}
    result.update({key: deepcopy(definition[key]) for key in ('trigger', 'mode') if key in definition})
    return result


def training_view(snapshot, *, details=False, teaching_id=None, policy_id=None, board_id=None,
                  proposal_id=None, transition_ids=(), event_ids=(), offset=0, limit=20):
    """Page current objects and scope detail reads by exact identifiers."""
    result = {key: deepcopy(snapshot[key]) for key in ('unit_id', 'space_id', 'cursor', 'status') if key in snapshot}
    counts = {}
    for field, identity, selected, indexer in (
        ('behaviors', 'teaching_id', teaching_id, behavior_index),
        ('policies', 'policy_id', policy_id, policy_index),
        ('boards', 'board_id', board_id, lambda row: {key: deepcopy(row[key]) for key in (
            'board_id', 'name', 'revision', 'behavior_id', 'policy_ids', 'desired_status') if key in row}),
        ('proposals', 'proposal_id', proposal_id, None),
    ):
        rows = snapshot.get(field, [])
        if field == 'behaviors' and not selected:
            owned = {row.get('behavior_id') for row in snapshot.get('boards', [])}
            rows = [row for row in rows if row['teaching_id'] not in owned]
        if selected:
            rows = [row for row in rows if row.get(identity) == selected]
        counts[field] = len(rows)
        page = rows[offset:offset + limit]
        if details:
            result[field] = deepcopy(page)
        elif indexer:
            result[field] = [indexer(row) for row in page]
        else:
            result[field] = [{key: deepcopy(row[key]) for key in (
                'proposal_id', 'status', 'confirmation_allowed', 'confirmed', 'reasons', 'summaryText') if key in row}
                for row in page]
    catalog = snapshot.get('catalog')
    if catalog is not None:
        result['catalog'] = {key: deepcopy(catalog[key]) for key in (
            'unit_id', 'hash', 'state_fields', 'bindings', 'color_matching') if key in catalog}
        for field, selected in (('transitions', transition_ids), ('events', event_ids)):
            rows = catalog.get(field, [])
            if selected:
                rows = [row for row in rows if row['id'] in selected]
            counts[field] = len(rows)
            if details:
                result['catalog'][field] = deepcopy(rows[offset:offset + limit])
            else:
                keys = ('id', 'action', 'src', 'dst', 'state_field', 'selector_params', 'trainable', 'available')
                result['catalog'][field] = [{key: deepcopy(row[key]) for key in keys if key in row}
                                          for row in rows[offset:offset + limit]]
        if details:
            for key in ('event_sources', 'presentation', 'limits'):
                if key in catalog:
                    result['catalog'][key] = deepcopy(catalog[key])
    result['context_page'] = {'detail': 'full' if details else 'index', 'offset': offset,
        'limit': limit, 'counts': counts,
        'has_more': {key: count > offset + limit for key, count in counts.items()},
        'instruction': '索引不含完整定义。查看或修改时用 list_training(details=true) 与确切 ID 读取；未列出不表示不存在。'}
    return result
