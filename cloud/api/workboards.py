"""Authenticated whiteboards and atomic edits of their internal response rules."""
from fastapi import APIRouter, Depends, HTTPException

from cloud.api.auth import require_admin_csrf, require_session
from cloud.agents.common.training import service as training, store, workboards
from cloud.agents.common.training.workboards import DeleteWorkboard, SaveWorkboard
from cloud.agents.common.training.responses.validation import ResponsePolicyError

router = APIRouter(tags=['workboards'])


def _invoke(function, *args):
    try:
        return function(*args)
    except training.TrainingError as exc:
        raise HTTPException(exc.status_code, {'code': exc.code, 'details': exc.details}) from exc
    except ResponsePolicyError as exc:
        raise HTTPException(exc.status_code, {'code': exc.code, 'details': exc.details}) from exc
    except (store.StorageError, OSError) as exc:
        raise HTTPException(500, {'code': 'workboard_storage_unavailable'}) from exc
    except ValueError as exc:
        raise HTTPException(422, {'code': 'invalid_workboard', 'details': str(exc)}) from exc


@router.get('/api/devices/{unit_id}/workboards')
def list_workboards(unit_id: str, session: dict = Depends(require_session)):
    return _invoke(workboards.snapshot, unit_id, session)


@router.post('/api/training/workboards/save')
def save_workboard(request: SaveWorkboard, session: dict = Depends(require_admin_csrf)):
    return _invoke(workboards.save, request.model_dump(), session)


@router.delete('/api/training/workboards/{board_id}')
def remove_workboard(board_id: str, request: DeleteWorkboard,
                     session: dict = Depends(require_admin_csrf)):
    return _invoke(workboards.remove, board_id, request.model_dump(), session)
