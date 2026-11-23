"""Fixtures for ``make e2e``: one real stack (Postgres db, API subprocess,
vite) and one headless browser for the whole module."""

from __future__ import annotations

import shutil

import pytest

from .stack import Api, chromium_path, run_stack

# The steps build on each other: after the first failure, skip the rest
# instead of piling up follow-on errors.
_failed: dict[str, str] = {}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" and rep.failed:
        _failed.setdefault(str(item.fspath), item.name)


def pytest_runtest_setup(item):
    prev = _failed.get(str(item.fspath))
    if prev:
        pytest.skip(f"an earlier step failed: {prev}")


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("e2e needs ffmpeg + ffprobe on PATH")
    tmp = tmp_path_factory.mktemp("e2e")
    with run_stack(tmp) as s:
        yield s


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    exe = chromium_path()
    if exe is None:
        pytest.skip("no preinstalled Chromium found (PLAYWRIGHT_BROWSERS_PATH or /opt/pw-browsers)")
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe)
        yield b
        b.close()


@pytest.fixture(scope="module")
def page(browser, stack):
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    ctx.set_default_timeout(15_000)
    pg = ctx.new_page()
    yield pg
    ctx.close()


@pytest.fixture(scope="module")
def api(page, stack):
    return Api(page, stack.web)
