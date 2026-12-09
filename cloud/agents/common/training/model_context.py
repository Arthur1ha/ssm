"""Model-facing indexes; execution and validation still read complete records."""
from copy import deepcopy


def behavior_index(record):
    result = {key: deepcopy(record[key]) for key in (
        'unit_id', 'space_id', 'teaching_id', 'revision', 'name', 'effect_text', 'desired_status',
        'saved', 'load_status', 'loaded_revision', 'executable', 'execution_reasons') if key in record}
    if 'origins' in (record.get('definition') or {}):
        result['origins'] = deepcopy(record['definition']['origins'])
    return result


def policy_index(record):
    result = {key: deepcopy(record[key]) for key in (
        'unit_id', 'space_id', 'policy_id', 'revision', 'name', 'desired_status', 'valid',
        'validation_reasons') if key in record}
    definition = record.get('definition') or {}
    result.update({key: deepcopy(definition[key]) for key in ('trigger', 'mode') if key in definition})
    return result


def training_view(snapshot, *, details=False, teaching_id=None, policy_id=None, board_id=None,
                  proposal_id=None, transition_ids=(), event_ids=(), offset=0, limit=20):
    """Page current objects and scope detail reads by exact identifiers."""
    result = {key: deepcopy(snapshot[key]) for key in ('unit_id', 'space_id', 'cursor', 'status') if key in snapshot}
    scoped = bool(teaching_id or policy_id or board_id or proposal_id or transition_ids or event_ids)
    details = bool(details and scoped)
    counts, has_more, missing = {}, {}, {}

    def page_rows(field, rows, identity, selected):
        if selected:
            selected = list(dict.fromkeys(selected))
            rows = [row for row in rows if row.get(identity) in selected]
            found = {row[identity] for row in rows}
            missing[field] = [key for key in selected if key not in found]
        elif scoped:
            rows = []
        counts[field] = len(rows)
        has_more[field] = not scoped and len(rows) > offset + limit
        # Exact identifiers already bound the result; browsing offsets must not
        # hide a requested object or a selected transition's complete schema.
        return rows if scoped else rows[offset:offset + limit]

    for field, identity, selected, indexer in (
        ('behaviors', 'teaching_id', teaching_id, behavior_index),
        ('policies', 'policy_id', policy_id, policy_index),
        ('boards', 'board_id', board_id, lambda row: {key: deepcopy(row[key]) for key in (
            'unit_id', 'space_id', 'board_id', 'name', 'revision', 'behavior_id', 'policy_ids', 'source_transition_id', 'desired_status') if key in row}),
        ('proposals', 'proposal_id', proposal_id, None),
    ):
        rows = snapshot.get(field, [])
        if field == 'behaviors' and not selected:
            owned = {row.get('behavior_id') for row in snapshot.get('boards', [])}
            rows = [row for row in rows if row['teaching_id'] not in owned]
        page = page_rows(field, rows, identity, [selected] if selected else [])
        if details:
            result[field] = deepcopy(page)
        elif indexer:
            result[field] = [indexer(row) for row in page]
        else:
            result[field] = [{key: deepcopy(row[key]) for key in (
                'unit_id', 'proposal_id', 'status', 'confirmation_allowed', 'confirmed', 'reasons', 'summaryText') if key in row}
                for row in page]
    catalog = snapshot.get('catalog')
    if catalog is not None:
        result['catalog'] = {key: deepcopy(catalog[key]) for key in (
            'unit_id', 'hash', 'state_fields', 'bindings', 'color_matching') if key in catalog}
        for field, selected in (('transitions', transition_ids), ('events', event_ids)):
            rows = catalog.get(field, [])
            if field == 'transitions' and not selected:
                rows = [row for row in rows if row.get('trainable') is not False]
            page = page_rows(field, rows, 'id', selected)
            if details:
                result['catalog'][field] = deepcopy(page)
            else:
                keys = ('id', 'name', 'action', 'src', 'dst', 'completion_state', 'state_field',
                        'selector_params', 'trainable', 'available')
                result['catalog'][field] = [{key: deepcopy(row[key]) for key in keys if key in row}
                                          for row in page]
        if details and (transition_ids or event_ids):
            for key in ('event_sources', 'presentation', 'limits'):
                if key in catalog:
                    result['catalog'][key] = deepcopy(catalog[key])
    result['context_page'] = {'detail': 'full' if details else 'index', 'offset': offset,
        'limit': limit, 'counts': counts, 'scoped': scoped, 'missing_ids': missing,
        'has_more': has_more,
        'instruction': '详情必须指定确切 ID；ID 查询不受分页影响，仅返回所选类别和对象，其他空列表不表示不存在。浏览索引按 offset/limit 分页；未列出不表示不存在。'}
    return result
