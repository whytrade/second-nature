"""/api/settings/providers and /api/settings/system — what plugs in, and where
this harness runs.

* ``GET /settings/providers[?refresh=1]`` → ``{providers:[{key, name, kind,
  base_url, placeholder, needs_key, models, key_url?, local, cli?}],
  local_allowed, plan_allowed, plan_here}`` — the preset tiles on Connections.
  This list (with ``backend/llm_cli/``, which runs their CLIs) is the ONE place
  in the code that names the hosted AI services (presets the owner asked for;
  see ``docs/connections.md``). Two ways in: an API key, or — for a lab tile,
  when the operator allows it (``ALLOW_PLAN_CLI``) and only for the owner —
  ``cli``: that plan's row, ``{key, provider, state, link, models}``
  (``llm_cli.login.plans``; polled at ``GET /settings/plans``). A tile with
  ``sign_in: true`` has a row too: its Log in is the provider's own sign-in
  for apps, which issues a key (``key_signin``). A row's ``plan``: the plan
  the signed-in account is on, as the client's own login check reports it
  (absent when it reports none). The rules for a pasted key (``keys``,
  ``list``, ``pick``) stay on the server. A ``plan_only`` tile is only
  there to name a plan row. ``plan_here``: the caller is on the machine the
  server runs on, the only place Log in works. Without the flag there is no
  ``cli`` key at all.
* ``GET /settings/system`` (owner only) → facts about this deployment: database
  host (never credentials), data folder + size, bind host, APP_ENV, worker,
  versions. Never a secret.
"""

from __future__ import annotations

import ipaddress
import os
import platform
import stat
import subprocess
import threading
import tomllib
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import db
from ..auth import current_session, is_this_machine
from ..config import settings
from ..packs.artifacts import tenant_dir
from ..session import Role, Session

router = APIRouter(prefix="/settings", tags=["settings"])

REPO = Path(__file__).resolve().parents[2]

# kind: custom | local | aggregator | lab. The hosted ones come first: a pasted
# key names its own tile; "custom" and "local" are the expert ways (a URL and a
# typed model), so they come last.
# ``sign_in``: the provider's OAuth PKCE sign-in for third-party apps, which
# issues the person a key (``backend/key_signin.py``); its first model is picked from the live list
# by the same rules as a pasted key.
# ``plan_only``: a plan row's name and mark, never an API-key tile.
# ``models``: always empty for a named provider. No model name is ever written
# here: names go stale. What a key can use comes only from the provider's own
# live list; when that cannot be fetched, nothing is offered and the screen says so.
#
# Rules for a pasted key (``backend/model_pick.py`` applies them; nothing here
# leaves the server):
# * ``keys.sure``: a pattern only this provider's keys match (the key's shape
#   settles it). ``keys.maybe``: its keys may look like this, but so may
#   others': the server asks this tile's own model list with the key to settle
#   it. The key only ever goes to a tile's own ``base_url``.
# * ``list``: how its ``GET <base_url>/models`` is asked. ``auth``: bearer
#   (default) or x-api-key; ``headers``/``query``: constant extras; ``strip``:
#   a prefix its ids carry that calls do not; ``public``: it answers without a
#   key, so its answer never proves whose a key is.
# * ``pick.families``: patterns, strongest first; within one, the provider's
#   own "latest" alias, then stable, highest version, undated, newest. The
#   recommended model is the best of the first family the key can use.
#   ``pick.skip``: ids that are not chat models, besides ``MODEL_SKIP``.
PROVIDERS: list[dict] = [
    {"key": "anthropic", "name": "Anthropic", "kind": "lab",
     "base_url": "https://api.anthropic.com/v1/", "placeholder": "", "needs_key": True,
     "models": [],
     "key_url": "https://console.anthropic.com/settings/keys",
     "keys": {"sure": [r"^sk-ant-"]},
     "list": {"auth": "x-api-key", "headers": {"anthropic-version": "2023-06-01"},
              "query": {"limit": "1000"}},
     "pick": {"families": [r"opus", r"sonnet", r"haiku"]}},
    {"key": "openai", "name": "OpenAI", "kind": "lab",
     "base_url": "https://api.openai.com/v1", "placeholder": "", "needs_key": True,
     "models": [], "key_url": "https://platform.openai.com/api-keys",
     "keys": {"sure": [r"^sk-(?:proj|svcacct|admin)-"], "maybe": [r"^sk-[A-Za-z0-9_-]{20,}$"]},
     "pick": {"families": [r"^gpt-\d+(?:\.\d+)?$", r"^gpt-\d+(?:\.\d+)?-mini$", r"^o\d+$",
                           r"^gpt-\d+(?:\.\d+)?o$", r"^gpt-\d+(?:\.\d+)?-nano$"],
              "skip": [r"^ft:", r":ft-", r"dall-e", r"whisper", r"sora", r"davinci", r"babbage",
                       r"instruct", r"search", r"codex", r"computer-use", r"deep-research",
                       r"-pro(?:$|-)"]}},
    {"key": "google", "name": "Google Gemini", "kind": "lab",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "placeholder": "",
     "needs_key": True, "models": [],
     "key_url": "https://aistudio.google.com/apikey",
     "keys": {"sure": [r"^AIza[0-9A-Za-z_-]{35}$"]},
     "list": {"strip": "models/"},
     "pick": {"families": [r"^gemini-[\d.]*-?pro(?:$|-)", r"^gemini-[\d.]*-?flash(?!-lite)(?:$|-)",
                           r"^gemini-[\d.]*-?flash-lite(?:$|-)"],
              "skip": [r"imagen", r"veo", r"aqa", r"learnlm", r"robotics", r"computer-use",
                       r"(?:^|-)live(?:$|-)", r"nano-banana"]}},
    {"key": "openrouter", "name": "OpenRouter", "kind": "aggregator",
     "base_url": "https://openrouter.ai/api/v1", "placeholder": "", "needs_key": True,
     "models": [], "key_url": "https://openrouter.ai/keys",
     "sign_in": {"authorize": "https://openrouter.ai/auth",
                 "exchange": "https://openrouter.ai/api/v1/auth/keys"},
     "keys": {"sure": [r"^sk-or-"]},
     "list": {"public": True},
     "pick": {"families": [r"^~?anthropic/claude-opus[^:]*$",
                           r"^~?google/gemini-[\d.]*-?pro(?:-[^:]*)?$",
                           r"^~?openai/gpt-(?:\d+(?:\.\d+)?|latest)$",
                           r"^~?anthropic/claude-sonnet[^:]*$",
                           r"^~?google/gemini-[\d.]*-?flash(?!-lite)(?:-[^:]*)?$",
                           r"^~?openai/gpt-\d+(?:\.\d+)?-mini$"]}},
    {"key": "custom", "name": "Any endpoint", "note": "OpenAI-compatible", "kind": "custom",
     "base_url": "", "placeholder": "https://host/v1", "needs_key": True, "models": []},
    {"key": "local", "name": "Local server", "note": "on this machine", "kind": "local",
     "base_url": "http://localhost:11434/v1", "placeholder": "http://localhost:11434/v1",
     "needs_key": False, "models": []},
    {"key": "xai", "name": "xAI Grok", "kind": "lab", "base_url": "", "placeholder": "",
     "needs_key": True, "models": [], "plan_only": True},
]  # fmt: skip

# Never a chat model, whoever lists it.
MODEL_SKIP: list[str] = [r"embed", r"rerank", r"moderation", r"tts", r"transcri", r"speech",
                         r"audio", r"realtime", r"image", r"video"]  # fmt: skip

_SERVER_ONLY = ("sign_in", "keys", "list", "pick")


def key_tiles() -> list[dict]:
    """The hosted tiles a pasted key can belong to (each has ``keys``)."""
    return [p for p in PROVIDERS if p.get("keys") and p.get("base_url")]


@router.get("/providers")
def providers(
    request: Request, refresh: bool = False, session: Session = Depends(current_session)
) -> dict:
    plans = settings.plan_cli_allowed and session.role == Role.OWNER
    here = plans and is_this_machine(request)
    found: dict[str, dict] = {}
    if plans:
        from .. import key_signin, llm_cli  # noqa: PLC0415
        from ..llm_cli import login  # noqa: PLC0415

        if refresh:
            llm_cli.forget()
        found = {r["provider"]: r for r in login.plans() + key_signin.rows(session)}
        if not here:
            for r in found.values():
                r["link"] = None
    out = []
    for p in PROVIDERS:
        if p.get("plan_only") and p["key"] not in found:
            continue
        tile = {k: v for k, v in p.items() if k not in _SERVER_ONLY}
        tile["local"] = p["kind"] == "local"
        if p.get("sign_in"):
            tile["sign_in"] = True
        if p["key"] in found:
            tile["cli"] = found[p["key"]]
        out.append(tile)
    return {"providers": out, "local_allowed": settings.local_llm_allowed,
            "plan_allowed": plans, "plan_here": here}  # fmt: skip


# --- system ---------------------------------------------------------------------


def _private_host(host: str) -> bool:
    if host in ("localhost", "") or host.startswith("/"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_unspecified:  # 0.0.0.0 / :: listens on every interface
        return False
    return ip.is_loopback or ip.is_private


def _database() -> dict:
    u = urlsplit(settings.database_url)
    host = u.hostname or ""
    q = parse_qs(u.query)
    if not host and "host" in q:  # unix socket in the query string
        host = q["host"][0]
    return {
        "host": host or "localhost",
        "port": u.port or 5432,
        "name": u.path.lstrip("/"),
        "local": _private_host(host),
        "ssl": (q.get("sslmode") or [""])[0] or None,
    }


def _size(path: Path, cap: int = 200_000) -> tuple[int, int, bool]:
    total = files = 0
    if not path.is_dir():
        return 0, 0, False
    for dirpath, _dirs, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
                files += 1
                if files >= cap:
                    return total, files, True
    return total, files, False


@lru_cache(maxsize=1)
def _app_version() -> dict:
    out = {"app": "", "commit": ""}
    try:
        out["app"] = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        pass
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=2,
        )
        out["commit"] = r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def _worker(conn) -> dict:
    alive = any(t.name == "sn-worker" and t.is_alive() for t in threading.enumerate())
    row = db.query_one(
        conn, "SELECT max(started_at) AS started, max(finished_at) AS finished FROM runs"
    )
    last = max((v for v in (row or {}).values() if v is not None), default=None)
    try:
        from .. import worker  # noqa: PLC0415

        tick = getattr(worker, "last_tick_at", None)
    except Exception:  # noqa: BLE001 — a broken worker module must not break this page
        tick = None
    return {
        "inline": settings.worker_inline,
        "alive": alive,
        "last_run_at": last.isoformat() if last else None,
        "last_tick_at": tick.isoformat() if hasattr(tick, "isoformat") else None,
    }


@router.get("/system")
def system(session: Session = Depends(current_session)) -> dict:
    if session.role != Role.OWNER:
        raise HTTPException(status_code=403, detail="only the workspace owner can see this")
    data = tenant_dir(session.tenant_id, create=False)
    nbytes, nfiles, capped = _size(data)
    with db.tenant_conn(session) as conn:
        pg = db.query_one(conn, "SELECT current_setting('server_version') AS v")["v"]
        worker = _worker(conn)
    bind = settings.bind_host
    return {
        "database": _database(),
        "data": {
            "root": str(Path(settings.data_dir).resolve()),
            "path": str(data),
            "bytes": nbytes,
            "files": nfiles,
            "capped": capped,
        },
        "bind_host": bind,
        "private": _private_host(bind),
        "app_env": settings.app_env,
        "public_url": settings.public_url,
        "worker": worker,
        "workspace_roots": len(settings.workspace_root_list),
        "versions": {
            **_app_version(),
            "python": platform.python_version(),
            "postgres": pg.split(" ")[0],
        },
    }
