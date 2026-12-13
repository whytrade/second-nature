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
import ipaddress
import logging
import pkgutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.app_env == "dev":
        log.warning(
            "APP_ENV=dev: dev-login, instant signup and /api/dev/tick are ON and local "
            "LLM endpoints are allowed. Never expose this process; set APP_ENV=prod to deploy."
        )
    if settings.app_env == "prod" and not _behind_tls(settings.public_url):
        log.error(
            "PUBLIC_URL is %r: a server is opened over https only (sign-in cookies are "
            "Secure). Put TLS in front and set PUBLIC_URL=https://<its address>.",
            settings.public_url,
        )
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


def _host_name(header: str) -> str:
    """The name in a ``Host`` header, lower case, without port or brackets."""
    raw = header.strip().lower()
    if raw.startswith("["):
        return raw[1:].split("]", 1)[0]
    if raw.count(":") == 1:
        raw = raw.split(":", 1)[0]
    return raw.rstrip(".")


# The in-process test client's name, only in a process started for tests (a test
# may switch APP_ENV afterwards to act as a server).
_TEST_HOSTS = ("testserver",) if settings.app_env == "test" else ()


def host_allowed(header: str) -> bool:
    """Is this ``Host`` one the app answers to? A web page elsewhere can point
    its own name at this machine (DNS rebinding) and then read and act on the
    app as its own origin, with this machine's trust; refusing names the app
    does not own stops that. Allowed: an address typed as a number,
    ``localhost``, a ``.local`` network name (never looked up on the
    internet), and the names in ``PUBLIC_URL`` / ``PUBLIC_URL_ADDRESS``."""
    name = _host_name(header)
    if not name:
        return False
    try:
        ipaddress.ip_address(name.split("%")[0])
        return True
    except ValueError:
        pass
    if name == "localhost" or name.endswith((".localhost", ".local")):
        return True
    if name in _TEST_HOSTS:
        return True
    for url in (settings.public_url, settings.public_url_address):
        own = (urlsplit(url or "").hostname or "").lower().rstrip(".")
        if own and name == own:
            return True
    return False


class _HostCheck:
    """A request naming a host the app does not answer to gets one plain 400."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = ""
            for k, v in scope.get("headers") or ():
                if k == b"host":
                    host = v.decode("latin-1")
                    break
            if not host_allowed(host):
                if scope["type"] == "http":
                    refuse = PlainTextResponse("Unknown host", status_code=400,
                                               headers={"Cache-Control": "no-store"})  # fmt: skip
                    await refuse(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


# Every answer, unless the route set its own: never framed by another site
# (clickjacking), no content sniffing, no full address sent to other sites.
_SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"content-security-policy", b"frame-ancestors 'self'"),
    (b"referrer-policy", b"same-origin"),
)


class _SecurityHeaders:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                have = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in _SECURITY_HEADERS if k not in have]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def create_app() -> FastAPI:
    app = FastAPI(title="second-self", lifespan=lifespan)
    reach.apply()
    # added last = outermost: reach, then the host, then the headers on every answer
    app.add_middleware(_SecurityHeaders)
    app.add_middleware(_HostCheck)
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
