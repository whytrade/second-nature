"""Database bootstrap for the CLI (``python -m tests.sim.run``): its own
database ``<test db>_sim`` on the test cluster, rebuilt and migrated, and the
environment every backend import reads (fake LLM, APP_ENV=test, no inline
worker, a throwaway DATA_DIR). Under pytest the root ``tests/conftest.py``
does the same for the test database instead."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

REPO = Path(__file__).resolve().parents[2]
BASE = os.environ.get("TEST_DATABASE_URL", "postgresql://sn:sn@localhost:5433/second_nature_test")


def configure_env() -> str:
    name = urlsplit(BASE).path.lstrip("/") + "_sim"
    url = urlunsplit(urlsplit(BASE)._replace(path=f"/{name}"))
    os.environ["DATABASE_URL"] = url
    os.environ.setdefault("LLM_PROVIDER", "fake")
    os.environ["APP_ENV"] = "test"
    os.environ["WORKER_INLINE"] = "0"
    os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="sn-sim-data-")
    return url


def rebuild(url: str) -> None:
    import psycopg  # noqa: PLC0415
    from alembic import command  # noqa: PLC0415
    from alembic.config import Config  # noqa: PLC0415
    from psycopg import sql  # noqa: PLC0415

    name = urlsplit(url).path.lstrip("/")
    with psycopg.connect(BASE, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    cfg = Config(str(REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "alembic"))
    cfg.attributes["database_url"] = url
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
