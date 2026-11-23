"""Pytest bootstrap.

Sets the environment BEFORE any ``backend`` import (``backend.config`` reads it
at import time): the test DB, ``LLM_PROVIDER=fake``, ``APP_ENV=test``,
``WORKER_INLINE=0`` and a throwaway ``DATA_DIR``.

Fixtures available to every test directory:

* ``db_ready`` (session) — ensures the test Postgres at ``TEST_DATABASE_URL``
  (default ``postgresql://sn:sn@localhost:5433/second_nature_test``) is up
  (auto-starting ``scripts/pg-local.sh start test`` if unreachable), drops and
  recreates the schema, runs alembic once, opens the pool. Under pytest-xdist
  each worker gets its own database (``<name>_gw0``, ``<name>_gw1``…), created
  on demand, so ``pytest -n 4`` works with per-test truncation.
* ``clean_db`` — truncates every tenant (CASCADE → all business rows) and the
  platform tables. ``tests/integration`` applies it autouse, before each test.
* ``make_tenant(name, email=None)`` — provisions a tenant through the signup
  door (owner user, Inbox project, owner's ``people`` row) and returns a
  ``Session`` for its owner.
* ``two_tenants`` — ``(a, b)`` Sessions for two provisioned tenants.
* ``client`` — FastAPI ``TestClient`` signed in (cookie) as tenant A of
  ``two_tenants``. The app's lifespan is NOT run (pool is managed here, no
  inline worker).

Get a tenant connection in a test with ``with db.tenant_conn(session) as conn:``.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

BASE_TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://sn:sn@localhost:5433/second_nature_test"
)


def _with_db(url: str, name: str) -> str:
    return urlunsplit(urlsplit(url)._replace(path=f"/{name}"))


_BASE_DB = urlsplit(BASE_TEST_DATABASE_URL).path.lstrip("/")
_WORKER = os.environ.get("PYTEST_XDIST_WORKER")
TEST_DB_NAME = f"{_BASE_DB}_{_WORKER}" if _WORKER else _BASE_DB
TEST_DATABASE_URL = _with_db(BASE_TEST_DATABASE_URL, TEST_DB_NAME)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["LLM_PROVIDER"] = "fake"
os.environ["APP_ENV"] = "test"
os.environ["WORKER_INLINE"] = "0"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="sn-test-data-")

import psycopg  # noqa: E402
import pytest  # noqa: E402
from filelock import FileLock  # noqa: E402
from psycopg import sql  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def _reachable() -> bool:
    try:
        with psycopg.connect(BASE_TEST_DATABASE_URL, connect_timeout=2):
            return True
    except psycopg.OperationalError:
        return False


def _ensure_server() -> None:
    if not _reachable():
        subprocess.run([str(REPO / "scripts" / "pg-local.sh"), "start", "test"], check=True)
        for _ in range(50):
            if _reachable():
                break
            time.sleep(0.2)
        else:
            raise RuntimeError(f"test database unreachable at {BASE_TEST_DATABASE_URL}")
    if TEST_DB_NAME != _BASE_DB:
        with psycopg.connect(BASE_TEST_DATABASE_URL, autocommit=True) as conn:
            exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB_NAME,)
            ).fetchone()
            if not exists:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DB_NAME)))


def _rebuild_schema() -> None:
    from alembic import command  # noqa: PLC0415
    from alembic.config import Config  # noqa: PLC0415

    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute("GRANT ALL ON SCHEMA public TO public")

    cfg = Config(str(REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "alembic"))
    cfg.attributes["database_url"] = TEST_DATABASE_URL
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session")
def db_ready(tmp_path_factory):
    # One worker at a time may start the server / create databases.
    lock = tmp_path_factory.getbasetemp().parent / "sn-db-bootstrap.lock"
    with FileLock(str(lock)):
        _ensure_server()
    _rebuild_schema()

    from backend import db  # noqa: PLC0415

    db.init_pool()
    yield
    db.close_pool()


@pytest.fixture
def clean_db(db_ready):
    from backend import db  # noqa: PLC0415

    with db.admin_conn() as conn:
        db.execute(conn, "TRUNCATE tenants, magic_links CASCADE")
    yield


@pytest.fixture
def make_tenant(db_ready):
    from backend import auth, db  # noqa: PLC0415
    from backend.session import Role, Session  # noqa: PLC0415

    def _make(name: str, email: str | None = None):
        email = email or f"owner@{name.lower().replace(' ', '-')}.test"
        with db.admin_conn() as conn:
            user, _ = auth.provision(conn, name=f"{name} Owner", email=email, org_name=name)
        return Session(
            tenant_id=user["tenant_id"],
            user_id=user["id"],
            role=Role(user["role"]),
            name=user["name"],
            email=user["email"],
        )

    return _make


@pytest.fixture
def two_tenants(make_tenant):
    return make_tenant("Acme"), make_tenant("Globex")


@pytest.fixture
def client(two_tenants):
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from backend import auth  # noqa: PLC0415
    from backend.main import app  # noqa: PLC0415

    a, _ = two_tenants
    c = TestClient(app)
    c.cookies.set(auth.COOKIE, auth.create_session(a.user_id, a.tenant_id))
    return c
