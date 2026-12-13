"""Requests that read a body or wait on something slow: the body is counted as
it arrives (a chunked body declares no length), and disk, database and network
work runs off the event loop, so one slow request never stalls the others.
Also: recording a model call's spend never waits on a pool that is full."""

from __future__ import annotations

import asyncio
import io
import time
import zipfile

import httpx
import pytest
import starlette.formparsers

from backend import auth, db, llm
from backend.config import settings
from backend.llm import LLMResult
from backend.main import app
from backend.session import Session

SLOW = 0.6


async def _stalls(request_coro) -> tuple[httpx.Response, float]:
    """Run a request beside a ticker; the answer and the longest the event loop went
    without running the ticker."""
    gaps: list[float] = []
    done = asyncio.Event()

    async def tick() -> None:
        last = time.monotonic()
        while not done.is_set():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    async def run() -> httpx.Response:
        try:
            return await request_coro
        finally:
            done.set()

    ticker = asyncio.create_task(tick())
    r = await run()
    await ticker
    return r, max(gaps or [0.0])


def _async_client(session_cookie: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                             cookies={auth.COOKIE: session_cookie})  # fmt: skip


def _cookie(two_tenants) -> str:
    a, _ = two_tenants
    return auth.create_session(a.user_id, a.tenant_id)


def test_a_slow_drop_does_not_stall_other_requests(two_tenants, monkeypatch):
    from backend.tools import files as intake

    stage = intake.stage

    def slow_stage(*a, **k):
        time.sleep(SLOW)  # a big file on a slow disk
        return stage(*a, **k)

    monkeypatch.setattr(intake, "stage", slow_stage)

    async def go():
        async with _async_client(_cookie(two_tenants)) as c:
            return await _stalls(c.post("/api/files/upload", files=[("files", ("a.txt", b"hello"))],
                                        data={"paths": ["a.txt"]}))  # fmt: skip

    r, stall = asyncio.run(go())
    assert r.status_code == 200, r.text
    assert stall < SLOW / 2


def test_a_slow_speech_endpoint_does_not_stall_other_requests(two_tenants, monkeypatch):
    from backend.routers import voice

    def answer(request: httpx.Request) -> httpx.Response:
        time.sleep(SLOW)
        return httpx.Response(200, json={"text": "hello there"})

    monkeypatch.setattr(settings, "stt_base_url", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(voice, "transport", httpx.MockTransport(answer))

    async def go():
        async with _async_client(_cookie(two_tenants)) as c:
            return await _stalls(c.post("/api/voice/transcribe",
                                        files={"audio": ("a.webm", b"x" * 100, "audio/webm")}))  # fmt: skip

    r, stall = asyncio.run(go())
    assert r.status_code == 200 and r.json() == {"text": "hello there"}, r.text
    assert stall < SLOW / 2


def test_reading_a_chat_export_does_not_stall_other_requests(two_tenants, monkeypatch):
    from backend.routers import onboarding

    def slow_read(session, **k):
        time.sleep(SLOW)
        return {"read": True}

    monkeypatch.setattr(onboarding, "_read_history", slow_read)

    async def go():
        async with _async_client(_cookie(two_tenants)) as c:
            return await _stalls(c.post("/api/onboarding/history/export",
                                        files={"file": ("export.zip", b"PK", "application/zip")}))  # fmt: skip

    r, stall = asyncio.run(go())
    assert r.status_code == 200 and r.json() == {"read": True}, r.text
    assert stall < SLOW / 2


# --- a body with no declared length ------------------------------------------------------------


class _Counted(starlette.formparsers.SpooledTemporaryFile):
    written = 0

    def write(self, data):
        _Counted.written += len(data)
        return super().write(data)


@pytest.fixture
def spooled(monkeypatch):
    _Counted.written = 0
    monkeypatch.setattr(starlette.formparsers, "SpooledTemporaryFile", _Counted)
    return _Counted


def _chunked_multipart(field: str, filename: str, size: int, boundary: str = "b0undary"):
    """A multipart body sent chunked (no Content-Length), as a generator."""

    def gen():
        yield (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
               f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()  # fmt: skip
        sent = 0
        while sent < size:
            n = min(256 * 1024, size - sent)
            yield b"x" * n
            sent += n
        yield f"\r\n--{boundary}--\r\n".encode()

    return gen(), {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def test_a_chunked_drop_over_the_limit_is_cut_off_unread(client, monkeypatch, spooled):
    """Before: the size was checked only against Content-Length, so a chunked
    body of any size was parsed and spooled to a temporary file first."""
    monkeypatch.setattr(settings, "upload_max_total_mb", 1)
    monkeypatch.setattr(settings, "upload_max_file_mb", 1)
    from backend.routers.files import FORM_OVERHEAD, MB

    body, headers = _chunked_multipart("files", "big.bin", 12 * MB)
    r = client.post("/api/files/upload", content=body, headers=headers)
    assert r.status_code == 413 and r.json()["detail"] == "drop is over 1 MB"
    assert spooled.written <= 1 * MB + FORM_OVERHEAD
    # within the limit, chunked works as before
    body, headers = _chunked_multipart("files", "small.bin", 1000)
    assert client.post("/api/files/upload", content=body, headers=headers).status_code == 200


def test_a_chunked_chat_export_over_the_limit_is_cut_off_unread(client, monkeypatch, spooled):
    from backend.routers import onboarding

    monkeypatch.setattr(onboarding, "EXPORT_MAX_BYTES", 1024 * 1024)
    body, headers = _chunked_multipart("file", "export.zip", 3 * 1024 * 1024)
    r = client.post("/api/onboarding/history/export", content=body, headers=headers)
    assert r.status_code == 413
    assert spooled.written <= 1024 * 1024 + 64 * 1024


def test_a_chunked_agent_message_over_the_limit_is_refused(client):
    from backend.routers import agent

    def gen():
        for _ in range(agent.MAX_BODY // 65536 + 2):
            yield b" " * 65536

    r = client.post("/api/mcp", content=gen(), headers={"Authorization": "Bearer x"})
    assert r.status_code == 413


def test_a_zip_drop_still_comes_in(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("notes/a.txt", "hello")
    r = client.post("/api/files/upload", files=[("files", ("notes.zip", buf.getvalue()))],
                    data={"paths": ["notes.zip"]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert [f["relative_path"] for f in r.json()["files"]] == ["notes/a.txt"]


# --- spend is recorded even when every connection is taken -----------------------------------


def test_recording_spend_never_waits_on_a_full_pool(two_tenants, monkeypatch):
    """Every connection held, each by a caller that wants one more to record a
    model call's spend: before, each waited for the pool's own timeout (30 s)
    and then failed. Now it waits a moment and records on its own connection."""
    monkeypatch.setattr(llm, "USAGE_CONN_WAIT", 0.3, raising=False)
    a, _ = two_tenants
    result = LLMResult(text="", model="m", tokens_in=3, tokens_out=4, duration_ms=5)
    held = []
    try:
        with db.tenant_conn(a) as conn:
            while True:  # take every other connection the pool will give
                try:
                    held.append(db.pool.getconn(timeout=0.5))
                except Exception:  # noqa: BLE001 — PoolTimeout: none left
                    break
            t0 = time.monotonic()
            llm.record_usage(conn, "runner_ai", result)
            assert time.monotonic() - t0 < 5
    finally:
        for c in held:
            db.pool.putconn(c)
    with db.tenant_conn(Session.system(a.tenant_id)) as conn:
        rows = db.query(conn, "SELECT tokens_in, tokens_out FROM llm_calls WHERE app = 'runner_ai'")
    assert [(r["tokens_in"], r["tokens_out"]) for r in rows] == [(3, 4)]
