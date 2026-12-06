"""Public destination contract for the single complete navigation skill."""

import math


NAVIGATION_TIMEOUT_S = 250.0
_VARIANT_FIELDS = {
    'visual': ('target_type', 'target', 'max_advance_m', 'decision_reason'),
    'location': ('target_type', 'target'),
    'coordinate': ('target_type', 'x', 'y', 'localization_session_id'),
}


def navigation_schema(*, require_localization_session=False):
    """Describe destinations, without exposing navigation implementation modes."""
    paired = ['y'] + (['localization_session_id'] if require_localization_session else [])
    return {
        'type': 'object', 'additionalProperties': False,
        'required': ['target_type'],
        'properties': {
            'target_type': {'type': 'string', 'enum': ['visual', 'location', 'coordinate'],
                'title': '目标类型', 'x-enum-labels': {
                    'visual': '人或物体', 'location': '已保存地点', 'coordinate': '当前地图坐标'},
                'description': '目标的表达方式；导航内部自行完成寻找、定位、路线、视觉降级和停稳复核'},
            'target': {'type': 'string', 'minLength': 1, 'maxLength': 150,
                'title': '目标', 'description': 'visual填写要接近的人或物体及其位置外观；location填写已保存地点名称'},
            'x': {'type': 'number', 'title': '地图 X'},
            'y': {'type': 'number', 'title': '地图 Y'},
            'localization_session_id': {'type': 'string', 'minLength': 1, 'maxLength': 128,
                'readOnly': True, 'description': 'coordinate目标绑定的原定位会话，由可信服务端上下文或当前能力目录提供'},
            'max_advance_m': {'type': 'number', 'exclusiveMinimum': 0,
                'title': '本次最大推进距离', 'description': '仅visual目标且用户明确限制推进距离时填写，达到距离不等于抵达目标'},
            'decision_reason': {'type': 'string', 'minLength': 1, 'maxLength': 300,
                'description': '基于当次可信观察的可选公开说明，放入过程详情，不代替导航结果'},
        },
        'dependentRequired': {'x': paired, 'y': ['x'] + paired[1:]},
        'oneOf': [{
            'properties': {key: ({'const': kind} if key == 'target_type' else {}) for key in allowed},
            'required': (['target_type', 'x', 'y'] + (['localization_session_id'] if require_localization_session else [])
                         if kind == 'coordinate' else ['target_type', 'target']),
            'additionalProperties': False,
        } for kind, allowed in _VARIANT_FIELDS.items()],
    }


def validate_navigation_goal(params, *, require_localization_session=False):
    """Validate destination semantics at both authoring and execution boundaries."""
    if not isinstance(params, dict):
        raise ValueError('navigation_goal_must_be_object')
    fields = navigation_schema()['properties']
    if params.keys() - fields.keys():
        raise ValueError('unknown_navigation_parameters')
    kind = params.get('target_type')
    if kind not in {'visual', 'location', 'coordinate'}:
        raise ValueError('navigation_requires_target_type')
    for key, value in params.items():
        spec = fields[key]
        if spec['type'] == 'number':
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('invalid_navigation_' + key)
            if key == 'max_advance_m' and value <= 0:
                raise ValueError('invalid_navigation_max_advance_m')
        elif not isinstance(value, str) or not value.strip() or len(value) > spec.get('maxLength', 150):
            raise ValueError('invalid_navigation_' + key)
    if kind == 'coordinate':
        if not {'x', 'y'} <= params.keys():
            raise ValueError('coordinate_navigation_requires_x_y')
        if 'target' in params or 'max_advance_m' in params:
            raise ValueError('coordinate_navigation_has_noncoordinate_parameters')
        if require_localization_session and not params.get('localization_session_id'):
            raise ValueError('coordinate_navigation_requires_localization_session')
    else:
        if not params.get('target', '').strip():
            raise ValueError('navigation_requires_target')
        if {'x', 'y', 'localization_session_id'} & params.keys():
            raise ValueError('navigation_has_coordinate_parameters')
        if kind == 'location' and 'max_advance_m' in params:
            raise ValueError('location_navigation_has_visual_distance_limit')
    if params.keys() - set(_VARIANT_FIELDS[kind]):
        raise ValueError('navigation_has_parameters_for_another_target_type')
    return dict(params)
