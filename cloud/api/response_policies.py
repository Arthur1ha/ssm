"""Authenticated configuration for event response policies; editing never acts."""
from fastapi import APIRouter, Depends, HTTPException

from cloud.api.auth import require_admin_csrf, require_session
from cloud.agents.common.training import service as training, store
from cloud.agents.common.training.responses import service
from cloud.agents.common.training.responses.models import DeletePolicy, SavePolicy
from cloud.agents.common.training.responses.validation import ResponsePolicyError

router = APIRouter(tags=['response-policies'])


def _invoke(function, *args):
    try:
        return function(*args)
    except ResponsePolicyError as exc:
        raise HTTPException(exc.status_code, {'code': exc.code, 'details': exc.details}) from exc
    except training.TrainingError as exc:
        raise HTTPException(exc.status_code, {'code': exc.code, 'details': exc.details}) from exc
    except (store.StorageError, OSError) as exc:
        raise HTTPException(500, {'code': 'response_policy_storage_unavailable'}) from exc
    except ValueError as exc:
        raise HTTPException(422, {'code': 'invalid_response_policy', 'details': str(exc)}) from exc


@router.get('/api/devices/{unit_id}/response-policies')
def response_policies(unit_id: str, session: dict = Depends(require_session)):
    return _invoke(service.snapshot, unit_id, session)


@router.post('/api/response-policies/save')
def save_response_policy(request: SavePolicy, session: dict = Depends(require_admin_csrf)):
    return _invoke(service.save, request.model_dump(), session)


@router.delete('/api/response-policies/{policy_id}')
def remove_response_policy(policy_id: str, request: DeletePolicy,
                           session: dict = Depends(require_admin_csrf)):
    return _invoke(service.remove, policy_id, request.model_dump(), session)
