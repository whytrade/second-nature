"""Expired sign-ins and links are deleted by the worker, not kept forever."""

from __future__ import annotations

from backend import auth, db, worker


def _rows(table: str) -> int:
    with db.admin_conn() as conn:
        return db.query_one(conn, f"SELECT count(*) AS n FROM {table}")["n"]


def _age(table: str, token_hash: str, interval: str) -> None:
    with db.admin_conn() as conn:
        db.execute(conn, f"UPDATE {table} SET expires_at = now() - interval '{interval}' "
                         "WHERE token_hash = %s", (token_hash,))  # fmt: skip


def test_expired_sign_ins_and_links_are_swept(two_tenants):
    a, _ = two_tenants
    live = auth.create_session(a.user_id, a.tenant_id)
    gone = auth.create_session(a.user_id, a.tenant_id)
    _age("auth_sessions", auth.token_hash(gone), "1 second")

    fresh_link = auth.create_magic_link(a.email).rsplit("/", 1)[-1]
    just_expired = auth.create_magic_link(a.email).rsplit("/", 1)[-1]
    old_link = auth.create_magic_link(a.email).rsplit("/", 1)[-1]
    _age("magic_links", auth.token_hash(just_expired), "1 hour")
    _age("magic_links", auth.token_hash(old_link), "2 days")

    codes = [auth.create_join_link(a, device=False) for _ in range(3)]
    with db.admin_conn() as conn:
        hashes = [r["token_hash"] for r in db.query(
            conn, "SELECT token_hash FROM join_links ORDER BY created_at, token_hash")]  # fmt: skip
    assert len(codes) == len(hashes) == 3
    _age("join_links", hashes[1], "1 day")
    _age("join_links", hashes[2], "8 days")

    before = (_rows("auth_sessions"), _rows("magic_links"), _rows("join_links"))
    assert worker.sweep_expired_sign_ins() == 3
    after = (_rows("auth_sessions"), _rows("magic_links"), _rows("join_links"))
    assert [b - a_ for b, a_ in zip(before, after, strict=True)] == [1, 1, 1]
    assert auth.resolve_token(live) is not None and auth.resolve_token(gone) is None
    assert fresh_link and worker.sweep_expired_sign_ins() == 0
