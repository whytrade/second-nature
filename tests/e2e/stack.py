"""The real stack for the e2e test: its own Postgres database on the test
cluster (:5433), the API as a subprocess (fake LLM, no inline worker), the web
app served by vite pointing at it, and a headless browser.

Every helper here is plumbing; the story lives in ``test_walk.py``.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import psycopg
from psycopg.rows import dict_row

REPO = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://sn:sn@localhost:5433/second_nature_test"
)
E2E_DB = "second_nature_e2e"
E2E_URL = urlunsplit(urlsplit(BASE_URL)._replace(path=f"/{E2E_DB}"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def chromium_path() -> str | None:
    """A preinstalled Chromium (the Python package's own download is not needed)."""
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), "/opt/pw-browsers",
             str(Path.home() / ".cache" / "ms-playwright"),
             str(Path.home() / "Library" / "Caches" / "ms-playwright")]  # fmt: skip
    mac = "chromium-*/chrome-mac*/*.app/Contents/MacOS/*"
    for root in filter(None, roots):
        for pattern in ("chromium-*/chrome-linux*/chrome", "chromium-*/chrome-linux/chrome", mac):
            hits = sorted(glob.glob(os.path.join(root, pattern)), reverse=True)
            if hits:
                return hits[0]
    return None


# --- database -----------------------------------------------------------------


def _reachable() -> bool:
    try:
        with psycopg.connect(BASE_URL, connect_timeout=2):
            return True
    except psycopg.OperationalError:
        return False


def fresh_database() -> str:
    """Drop + recreate the e2e database and migrate it. Returns its URL."""
    if not _reachable():
        subprocess.run([str(REPO / "scripts" / "pg-local.sh"), "start", "test"], check=True)
    with psycopg.connect(BASE_URL, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {E2E_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {E2E_DB}")
    env = {**os.environ, "DATABASE_URL": E2E_URL}
    subprocess.run(["uv", "run", "alembic", "upgrade", "head"], cwd=REPO, env=env, check=True,
                   capture_output=True)  # fmt: skip
    return E2E_URL


class DB:
    """Superuser reads of the e2e database (bypasses RLS: assertions only)."""

    def __init__(self, url: str):
        self.url = url

    def all(self, sql: str, *params: Any) -> list[dict]:
        with psycopg.connect(self.url, row_factory=dict_row) as conn:
            return conn.execute(sql, params).fetchall()

    def one(self, sql: str, *params: Any) -> dict | None:
        rows = self.all(sql, *params)
        return rows[0] if rows else None

    def value(self, sql: str, *params: Any) -> Any:
        row = self.one(sql, *params)
        return next(iter(row.values())) if row else None


# --- processes ----------------------------------------------------------------


@contextmanager
def process(cmd: list[str], *, cwd: Path, env: dict, ready_url: str, log: Path, timeout=60):
    with open(log, "wb") as out:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True)  # fmt: skip
        try:
            deadline = time.time() + timeout
            while True:
                if p.poll() is not None:
                    raise RuntimeError(
                        f"{cmd[0]} exited early; see {log}:\n{log.read_text()[-2000:]}"
                    )
                try:
                    if httpx.get(ready_url, timeout=1).status_code < 500:
                        break
                except httpx.HTTPError:
                    pass
                if time.time() > deadline:
                    raise RuntimeError(f"{ready_url} not ready after {timeout}s; see {log}")
                time.sleep(0.3)
            yield p
        finally:
            try:
                os.killpg(p.pid, 15)
                p.wait(timeout=10)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                os.killpg(p.pid, 9)


@dataclass
class Stack:
    api: str  # http://127.0.0.1:<port>
    web: str  # http://127.0.0.1:<port>
    db: DB
    data_dir: Path


@contextmanager
def run_stack(tmp: Path):
    if shutil.which("npx") is None or not (REPO / "web" / "node_modules").is_dir():
        raise RuntimeError("web/node_modules missing: run `cd web && npm install`")
    url = fresh_database()
    data_dir = tmp / "data"
    data_dir.mkdir()
    api_port, web_port = free_port(), free_port()
    # The API's home folder is a fresh temp one: it never looks at (or counts) the
    # agent sessions or signed-in clients of whoever runs the tests.
    home = tmp / "home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "DATABASE_URL": url,
        "LLM_PROVIDER": "fake",
        "APP_ENV": "test",
        "WORKER_INLINE": "0",
        "DATA_DIR": str(data_dir),
        "PUBLIC_URL": f"http://127.0.0.1:{web_port}",
    }
    api = f"http://127.0.0.1:{api_port}"
    web = f"http://127.0.0.1:{web_port}"
    with (
        process(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(api_port),
            ],
            cwd=REPO,
            env=env,
            ready_url=f"{api}/api/health",
            log=tmp / "api.log",
        ),  # fmt: skip
        process(
            ["npx", "vite", "--host", "127.0.0.1", "--port", str(web_port), "--strictPort"],
            cwd=REPO / "web",
            env={**env, "SN_API": api},
            ready_url=web,
            log=tmp / "web.log",
        ),  # fmt: skip
    ):
        yield Stack(api=api, web=web, db=DB(url), data_dir=data_dir)


# --- API as the signed-in browser user ------------------------------------------


class Api:
    """JSON calls with the browser context's cookie (same user as the UI)."""

    def __init__(self, page, base: str):
        self.page, self.base = page, base

    def _check(self, r, what: str) -> Any:
        if not r.ok:
            raise AssertionError(f"{what}: {r.status} {r.text()[:500]}")
        text = r.text()
        return json.loads(text) if text else None

    def get(self, path: str) -> Any:
        return self._check(self.page.request.get(f"{self.base}/api{path}"), f"GET {path}")

    def post(self, path: str, body: Any = None) -> Any:
        r = self.page.request.post(f"{self.base}/api{path}", data=body if body is not None else {})
        return self._check(r, f"POST {path}")

    def tick(self) -> int:
        """One synchronous worker tick (the e2e API runs with WORKER_INLINE=0)."""
        return self.post("/dev/tick")["ran"]

    def tick_until_idle(self, limit: int = 20) -> None:
        for _ in range(limit):
            if self.tick() == 0:
                return
        raise AssertionError("worker never went idle")

    def pending(self, **filters: str) -> list[dict]:
        q = "&".join(f"{k}={v}" for k, v in {"status": "pending", **filters}.items())
        return self.get(f"/proposals?{q}")["proposals"]


def eventually(fn, timeout: float = 10.0, interval: float = 0.2):
    """Poll ``fn`` until it returns a truthy value (UI actions are optimistic:
    the screen can change a moment before the server has committed)."""
    deadline = time.time() + timeout
    while True:
        value = fn()
        if value or time.time() > deadline:
            return value
        time.sleep(interval)
