"""A server (APP_ENV=prod) refuses to start without a usable PUBLIC_URL,
instead of starting with sign-in links nobody can use."""

from __future__ import annotations

import asyncio

import pytest

from backend import main
from backend.config import settings


def _start() -> None:
    async def go():
        async with main.lifespan(main.app):
            pass

    asyncio.run(go())


@pytest.mark.parametrize("url", ["", "http://work.example.org", "work.example.org",
                                 "http://192.168.1.20:8000", "https://"])  # fmt: skip
def test_a_server_without_an_https_address_does_not_start(db_ready, monkeypatch, url):
    monkeypatch.setattr(settings, "app_env", "prod")
    monkeypatch.setattr(settings, "public_url", url)
    monkeypatch.setattr(main, "_start_worker", lambda: pytest.fail("started anyway"))
    with pytest.raises(RuntimeError, match="PUBLIC_URL"):
        _start()


@pytest.mark.parametrize("url", ["https://work.example.org", "http://localhost:8000",
                                 "http://127.0.0.1:8000"])  # fmt: skip
def test_good_addresses_and_own_computers_start(monkeypatch, url):
    monkeypatch.setattr(settings, "app_env", "prod")
    monkeypatch.setattr(settings, "public_url", url)
    main.check_public_url()
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "public_url", "http://ada-mac.local:8000")
    main.check_public_url()
