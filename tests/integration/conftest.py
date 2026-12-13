"""Integration tier: real Postgres, committed data.

RLS only matters when one transaction can see what another committed, so
these tests can't use savepoint rollback. ``clean_db`` runs autouse BEFORE
every test (truncating every tenant CASCADE + platform tables), so a crashed
previous run never leaks state in. It is autouse deliberately: forgetting to
opt into cleanup is silent (state leaks, false greens); an unwanted autouse
fixture is loud.

``_read_inline``: what an onboarding answer asks for (the read, the compile)
runs inside the request here, so a test reads its result off the answer. The
app runs it behind the request; ``test_onboarding`` turns this off to prove
that (``behind``).
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _clean(clean_db):
    yield


@pytest.fixture(autouse=True)
def _read_inline(monkeypatch):
    from backend.routers import onboarding

    monkeypatch.setattr(onboarding, "READ_INLINE", True)


@pytest.fixture(autouse=True)
def _home_is_a_temp_folder(monkeypatch, tmp_path_factory):
    """Where agent sessions on "this machine" are looked for: an empty temp
    folder, never the home folder of whoever runs the tests (a test that
    needs sessions points it at its fixtures)."""
    from backend import onboarding

    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(onboarding, "history_home", lambda: home)


@pytest.fixture(autouse=True)
def _mail_inline(monkeypatch):
    """Sign-in links are delivered inside the request here (the app hands them
    to a sender thread), and every test starts with no links asked for."""
    from backend import auth_delivery
    from backend.routers import auth as auth_router

    monkeypatch.setattr(auth_delivery, "INLINE", True)
    auth_router.link_limits.clear()
    yield
    auth_router.link_limits.clear()
