"""/api/dev — development helpers (404 outside APP_ENV dev/test)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from .. import auth, worker
from ..config import settings

router = APIRouter(prefix="/dev", tags=["dev"])


def _allowed(request: Request) -> bool:
    if not settings.is_dev:
        return False
    if auth.is_this_machine(request):
        return True
    token = auth.token_from_request(request)
    return bool(token and auth.resolve_token(token))


@router.post("/tick")
def tick(request: Request, max_runs: int = 10) -> dict:
    """Run one worker tick synchronously (processes queued work of every tenant:
    tasks, then steps of skills being learned). dev/test only, and only from
    this machine or a signed-in session."""
    if not _allowed(request):
        raise HTTPException(status_code=404, detail="not found")
    n = max(1, min(max_runs, 50))
    return {"ran": worker.tick(max_runs=n) + worker.learn_tick(max_steps=n)}
