"""FastAPI app.

* Every module in ``backend/routers/`` exposing ``router`` is mounted under
  ``/api`` (pkgutil discovery — add a module, get its routes).
* Every tool module (``backend/tools/*`` + installed packs) is imported so the
  registry is complete before the first request.
* With ``WORKER_INLINE=1`` the worker loop runs as a thread inside this
  process (``backend.worker.start_inline``), if the worker module provides it.
* Before any route or file, ``backend.reach`` decides whether the caller is
  served at all (This computer / This network, chosen in the app).

Run: ``uvicorn backend.main:app --host $BIND_HOST --port 8000`` (127.0.0.1 by
default: the gateway stays off the public internet unless deliberately bound).
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import db, reach, routers, tools
from .config import settings

log = logging.getLogger(__name__)


def _start_worker() -> object | None:
    if not settings.worker_inline:
        return None
    try:
        worker = importlib.import_module("backend.worker")
    except ModuleNotFoundError as e:
        if e.name != "backend.worker":
            log.exception("backend.worker failed to import")
        return None
    if not hasattr(worker, "start_inline"):
        return None
    try:
        return worker.start_inline()
    except Exception:  # noqa: BLE001 — a broken worker must not take the API down
        log.exception("inline worker failed to start")
        return None


def _stop_worker(handle: object | None) -> None:
    if handle is None:
        return
    worker = importlib.import_module("backend.worker")
    if hasattr(worker, "stop_inline"):
        try:
            worker.stop_inline(handle)
        except Exception:  # noqa: BLE001
            log.exception("inline worker failed to stop cleanly")


def _behind_tls(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" or (parts.hostname or "") in ("localhost", "127.0.0.1", "::1")


def check_public_url() -> None:
    """A server (APP_ENV=prod) does not start without a usable PUBLIC_URL: an
    absolute https address (or this machine's own name). Sign-in cookies are
    Secure there, and every sign-in and join link is made from it, so with
    anything else nobody could sign in."""
    if settings.app_env != "prod":
        return
    url = settings.public_url.strip()
    if not urlsplit(url).hostname or not _behind_tls(url):
        raise RuntimeError(
            f"PUBLIC_URL is {settings.public_url!r}: a server is opened over https only (sign-in "
            "cookies are Secure). Put TLS in front and set PUBLIC_URL=https://<its address>."
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.app_env == "dev":
        log.warning(
            "APP_ENV=dev: dev-login, instant signup and /api/dev/tick are ON and local "
            "LLM endpoints are allowed. Never expose this process; set APP_ENV=prod to deploy."
        )
    check_public_url()
    db.init_pool()
    handle = _start_worker()
    try:
        yield
    finally:
        _stop_worker(handle)
        db.close_pool()


_REFUSED_PAGE = (
    '<!doctype html><html lang="en"><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    f"<title>{reach.REFUSED}</title><style>:root{{color-scheme:light dark}}"
    "body{margin:0;min-height:100vh;display:grid;place-items:center;"
    "font:17px/1.4 system-ui,-apple-system,sans-serif}</style>"
    f"<p>{reach.REFUSED}</p></html>"
)


class _Reach:
    """Outermost: a caller ``reach.admits`` refuses gets one plain refusal and
    nothing else (no route, no file, no sign-in page). The address is the
    socket's own, never a header."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            if not reach.admits(client[0] if client else ""):
                if scope["type"] == "http":
                    refuse = HTMLResponse(_REFUSED_PAGE, status_code=403,
                                          headers={"Cache-Control": "no-store"})  # fmt: skip
                    await refuse(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


def create_app() -> FastAPI:
    app = FastAPI(title="second-self", lifespan=lifespan)
    reach.apply()
    app.add_middleware(_Reach)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Contract: errors are {detail: string}.
        parts = []
        for e in exc.errors():
            loc = ".".join(str(p) for p in e.get("loc", ()) if p != "body")
            parts.append(f"{loc}: {e.get('msg')}" if loc else str(e.get("msg")))
        return JSONResponse(
            status_code=422, content={"detail": "; ".join(parts) or "invalid request"}
        )

    @app.get("/api/health")
    def health() -> dict:
        try:
            with db.admin_conn() as conn:
                db.query(conn, "SELECT 1 AS ok")
            ok = True
        except Exception:  # noqa: BLE001
            ok = False
        return {"status": "ok" if ok else "degraded", "db": ok}

    for mod in sorted(pkgutil.iter_modules(routers.__path__), key=lambda m: m.name):
        module = importlib.import_module(f"{routers.__name__}.{mod.name}")
        router = getattr(module, "router", None)
        if router is not None:
            app.include_router(router, prefix="/api")

    tools.load_all()
    _mount_web(app)
    return app


REPO = Path(__file__).resolve().parent.parent


def _mount_web(app: FastAPI) -> None:
    """Serve the built web app (``WEB_DIST``, default ``web/dist``) when it
    exists: real files as themselves, every other non-API path as
    ``index.html`` (client-side routes). Registered after the routers, so
    ``/api/*`` is never shadowed; an unknown ``/api`` path stays a JSON 404."""
    dist = Path(settings.web_dist)
    dist = (dist if dist.is_absolute() else REPO / dist).resolve()
    index = dist / "index.html"
    if not index.is_file():
        return

    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str) -> FileResponse:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="not found")
        target = (dist / path).resolve()
        if path and target.is_file() and target.is_relative_to(dist):
            # hashed assets are immutable; everything else revalidates
            cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
            return FileResponse(target, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


app = create_app()
