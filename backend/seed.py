"""Idempotent demo seed: ``python -m backend.seed``.

Ensures the demo tenant "Demo Studio" (owner ``demo@example.com``) exists via
the same provisioning door as signup, then runs every callable in ``SEEDERS``
in order, each inside its own tenant-scoped transaction as
``fn(conn: TenantConn, session: Session)``. Seeders must be idempotent.
ENGINE/PACKS append theirs to ``SEEDERS``.

``main`` then seeds a second, separate demo tenant the same way: "Demo
Plumbing Co." (owner ``plumbing@example.com``) with ``PLUMBING_SEEDERS``, so
the product can be seen organising a trade business. ``run`` alone seeds only
the studio.

Last, ``main`` runs ``run()`` of the optional module named by ``LOCAL_DEMO``
(``backend/local_demo.py``, gitignored) when that file exists: a place for a
private workspace of your own that never enters the repository.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable

from . import auth, db
from .config import settings
from .session import Role, Session

DEMO_EMAIL = "demo@example.com"
DEMO_NAME = "Demo Owner"
DEMO_ORG = "Demo Studio"

PLUMBING_EMAIL = "plumbing@example.com"
# Defaults; PLUMBING_OWNER / PLUMBING_ORG in the environment or ``.env`` replace
# them when the tenant is first created (names for your own machine only).
PLUMBING_NAME = "Demo Owner"
PLUMBING_ORG = "Demo Plumbing Co."

LOCAL_DEMO = "backend.local_demo"

Seeder = Callable[[db.TenantConn, Session], None]

SEEDERS: list[Seeder] = []

# ENGINE: demo projects/tasks/proposals (appended here, not by the module
# itself, so it also lands in SEEDERS when this file runs as __main__).
from .engine.demo import seed_demo as _engine_demo  # noqa: E402

SEEDERS.append(_engine_demo)

# REVIEWER: 14 days of decisions, predictions and spend (Home charts, reviewer ring).
from .delegate_ai.demo import seed_history as _reviewer_history  # noqa: E402

SEEDERS.append(_reviewer_history)

# PILE: two months of unsorted dropped material, part of it filed into projects.
from .engine.demo_pile import plumbing_pile as _plumbing_pile  # noqa: E402
from .engine.demo_pile import studio_pile as _studio_pile  # noqa: E402

SEEDERS.append(_studio_pile)


# PLUMBING: the second demo tenant's projects/tasks/proposals/priors, then its
# 14 days of reviewed quotes and reminders.
from .engine.demo_plumbing import seed_plumbing as _plumbing_demo  # noqa: E402
from .engine.demo_plumbing import seed_plumbing_history as _plumbing_history  # noqa: E402

PLUMBING_SEEDERS: list[Seeder] = [_plumbing_demo, _plumbing_history, _plumbing_pile]


def ensure_demo() -> Session:
    return ensure_workspace(name=DEMO_NAME, email=DEMO_EMAIL, org=DEMO_ORG)


def ensure_workspace(*, name: str, email: str, org: str) -> Session:
    with db.admin_conn() as conn:
        user, created = auth.provision(conn, name=name, email=email, org_name=org)
        # The demo skips onboarding so the app opens on Home.
        db.execute(
            conn,
            "UPDATE tenants SET onboarded_at = coalesce(onboarded_at, now()) WHERE id = %s",
            (user["tenant_id"],),
        )
    print(f"{'created' if created else 'found'} demo tenant {org!r} ({email})")
    return Session(
        tenant_id=user["tenant_id"],
        user_id=user["id"],
        role=Role(user["role"]),
        name=user["name"],
        email=user["email"],
    )


def _seed(session: Session, seeders: list[Seeder]) -> Session:
    for fn in seeders:
        with db.tenant_conn(session) as conn:
            fn(conn, session)
        print(f"seeded {fn.__module__}.{fn.__name__}")
    return session


def run() -> Session:
    return _seed(ensure_demo(), SEEDERS)


def run_plumbing() -> Session:
    session = ensure_workspace(
        name=settings.plumbing_owner.strip() or PLUMBING_NAME,
        email=PLUMBING_EMAIL,
        org=settings.plumbing_org.strip() or PLUMBING_ORG,
    )
    return _seed(session, PLUMBING_SEEDERS)


def run_local() -> bool:
    """Run the optional local module's ``run()``. False when it is absent."""
    try:
        module = importlib.import_module(LOCAL_DEMO)
    except ModuleNotFoundError as e:
        if e.name != LOCAL_DEMO:
            raise  # the module exists; something it imports does not
        return False
    module.run()
    return True


def main() -> None:
    db.init_pool()
    try:
        run()
        run_plumbing()
        run_local()
    finally:
        db.close_pool()


if __name__ == "__main__":
    main()
