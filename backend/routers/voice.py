"""/api/voice — speech-to-text for talking to the queue.

``GET /api/voice/config`` → ``{server_stt, test_hooks}``: whether this server
transcribes (else the web app uses the browser's own recognition), and whether
the client may expose its test hook (``APP_ENV=test`` only).

``POST /api/voice/transcribe`` (multipart ``audio``) → ``{text}``, proxied to
the operator's OpenAI-compatible transcription endpoint
(``{STT_BASE_URL}/audio/transcriptions``, ``STT_MODEL``, optional
``STT_API_KEY``). The URL passes the same guard as model endpoints (a local
speech server needs ``ALLOW_LOCAL_LLM``). The audio is held in memory for the
one request and never written anywhere.
"""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .. import netguard
from ..auth import current_session
from ..config import settings
from ..session import Session

router = APIRouter(prefix="/voice", tags=["voice"])

_AUDIO_TYPES = ("audio/", "video/webm", "application/octet-stream")
# Tests swap this for an ``httpx.MockTransport``; None = the real network.
transport: httpx.BaseTransport | None = None


class _InMemory(MultiPartParser):
    """Multipart that never spools a part to a temporary file: the clip stays in
    memory (bounded by STT_MAX_MB) for the one request."""

    spool_max_size = (settings.stt_max_mb + 1) * 1024 * 1024


async def _bounded(request: Request, limit: int):
    n = 0
    async for chunk in request.stream():
        n += len(chunk)
        if n > limit:
            raise HTTPException(status_code=413, detail=f"audio over {settings.stt_max_mb} MB")
        yield chunk


def _endpoint() -> str:
    base = settings.stt_base_url.strip().rstrip("/")
    try:
        netguard.check_url(base, allow_private=settings.local_llm_allowed)
    except netguard.BlockedURL as e:
        hint = "" if settings.local_llm_allowed else " (local endpoints need ALLOW_LOCAL_LLM=1)"
        raise HTTPException(status_code=503, detail=f"speech endpoint not allowed: {e}{hint}") from e
    return f"{base}/audio/transcriptions"


def _post(data: bytes, filename: str, ctype: str) -> httpx.Response:
    url = _endpoint()
    headers = {"Authorization": f"Bearer {settings.stt_api_key}"} if settings.stt_api_key else {}
    fields = {"response_format": "json"}
    if settings.stt_model:
        fields["model"] = settings.stt_model
    try:
        with httpx.Client(transport=transport, timeout=settings.stt_timeout_s,
                          follow_redirects=False) as client:  # fmt: skip
            return client.post(url, headers=headers, data=fields,
                               files={"file": (filename, data, ctype)})  # fmt: skip
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"speech endpoint unreachable: {type(e).__name__}") from e


@router.get("/config")
def config(session: Session = Depends(current_session)) -> dict:
    return {"server_stt": bool(settings.stt_base_url.strip()), "test_hooks": settings.app_env == "test"}


@router.post("/transcribe")
async def transcribe(request: Request, session: Session = Depends(current_session)) -> dict:
    if not settings.stt_base_url.strip():
        raise HTTPException(status_code=404, detail="no speech-to-text endpoint configured")
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise HTTPException(status_code=415, detail="send the clip as multipart field 'audio'")
    limit = settings.stt_max_mb * 1024 * 1024
    try:
        form = await _InMemory(request.headers, _bounded(request, limit + 64 * 1024),
                               max_files=1, max_fields=4).parse()  # fmt: skip
    except MultiPartException as e:
        raise HTTPException(status_code=422, detail=e.message) from e
    audio = form.get("audio")
    if not isinstance(audio, UploadFile):
        raise HTTPException(status_code=422, detail="audio file required")
    ctype = (audio.content_type or "application/octet-stream").lower()
    if not ctype.startswith(_AUDIO_TYPES):
        raise HTTPException(status_code=415, detail=f"not audio: {ctype}")
    data = await audio.read(limit + 1)
    await audio.close()
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"audio over {settings.stt_max_mb} MB")
    if not data:
        return {"text": ""}
    try:
        # a name lookup and a call that may take STT_TIMEOUT_S: off the event loop
        r = await run_in_threadpool(_post, data, audio.filename or "speech.webm", ctype)
    finally:
        del data  # never kept past the request
    if r.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"speech endpoint answered {r.status_code}")
    try:
        body = r.json()
        text = body.get("text", "") if isinstance(body, dict) else ""
    except ValueError:
        text = r.text
    return {"text": " ".join(str(text or "").split())[:4000]}
