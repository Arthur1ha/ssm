"""Authenticated edits to shared game outcomes."""

from fastapi import APIRouter, Depends, HTTPException

from cloud.api.auth import require_csrf, require_session
from cloud.api.game_preview import preview_rps
from cloud.peers.game_settings import GameSettingsError, SaveRps, get_rps_settings, save_rps_settings

router = APIRouter(tags=["games"])


@router.get("/api/games/rps_siege")
def rps_settings(session: dict = Depends(require_session)):
    try:
        return get_rps_settings(session)
    except GameSettingsError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code}) from exc


@router.put("/api/games/rps_siege")
def update_rps_settings(request: SaveRps, session: dict = Depends(require_csrf)):
    try:
        return save_rps_settings(request, session)
    except GameSettingsError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code}) from exc


router.post("/api/games/rps_siege/preview")(preview_rps)
