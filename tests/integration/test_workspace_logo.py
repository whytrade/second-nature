"""The workspace's logo: one PNG checked by its bytes, stored per workspace, written only
by the owner through the audited ``identity.set_logo`` / ``identity.remove_logo``, served
only to that workspace's signed-in people and to the signed-out page of one of its own
live links."""

from __future__ import annotations

import base64
import hashlib
import struct
import zlib

import pytest
from fastapi.testclient import TestClient

from backend import auth, db, tools, workspace_logo
from backend.main import app
from backend.session import Role, Session

from .engine_support import client_for


@pytest.fixture(autouse=True)
def _tools():
    tools.load_all()


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(w: int = 8, h: int = 8, *, extra: bytes = b"", rgba=(31, 143, 90, 255)) -> bytes:
    """A real PNG (one flat colour), as a canvas would write it."""
    row = b"\x00" + bytes(rgba) * w
    return (workspace_logo.SIGNATURE + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + extra + _chunk(b"IDAT", zlib.compress(row * h)) + _chunk(b"IEND", b""))  # fmt: skip


def b64(raw: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def _log(session, tool: str) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(conn, "SELECT status FROM tool_call_log WHERE tool = %s ORDER BY created_at",
                        (tool,))  # fmt: skip


def test_the_owner_gives_the_workspace_a_logo_and_takes_it_away(two_tenants):
    a, b = two_tenants
    c = client_for(a)
    assert c.get("/api/auth/me").json()["tenant"]["logo"] is None
    assert c.get("/api/settings/workspace/logo").status_code == 404
    raw = png(24, 16)
    r = c.put("/api/settings/workspace/logo", json={"png": b64(raw)})
    assert r.status_code == 200, r.text
    version = r.json()["tenant"]["logo"]
    assert version == hashlib.sha256(raw).hexdigest()[:16]
    got = c.get(f"/api/settings/workspace/logo?v={version}")
    assert got.status_code == 200 and got.content == raw
    assert got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in got.headers["content-security-policy"]
    with db.tenant_conn(a) as conn:
        row = db.query_one(conn, "SELECT width, height, set_by_user_id FROM workspace_logos")
    assert (row["width"], row["height"], row["set_by_user_id"]) == (24, 16, a.user_id)
    # a new one replaces it; Remove takes it away
    c.put("/api/settings/workspace/logo", json={"png": b64(png(9, 9))})
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM workspace_logos")["n"] == 1
    assert c.delete("/api/settings/workspace/logo").json()["tenant"]["logo"] is None
    assert c.get("/api/settings/workspace/logo").status_code == 404
    assert [x["status"] for x in _log(a, "identity.set_logo")] == ["ok", "ok"]
    assert [x["status"] for x in _log(a, "identity.remove_logo")] == ["ok"]
    assert _log(b, "identity.set_logo") == []


@pytest.mark.parametrize(
    "raw",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b"\xff\xd8\xff\xe0" + b"\x00" * 64,  # a JPEG: the screen sends only PNGs
        png()[:-4] + b"\x00\x00\x00\x00",  # a damaged checksum
        png() + b"<script>",  # anything after the end
        png(extra=_chunk(b"tEXt", b"Comment\x00hello")),  # a chunk that carries text
        png(600, 4),  # wider than a mark needs
        workspace_logo.SIGNATURE + b"\x00" * (workspace_logo.MAX_BYTES + 1),  # too big
    ],
    ids=["svg", "jpeg", "crc", "trailing", "text-chunk", "too-wide", "too-big"],
)
def test_only_a_plain_png_within_the_limits_is_kept(two_tenants, raw):
    a, _ = two_tenants
    r = client_for(a).put("/api/settings/workspace/logo", json={"png": b64(raw)})
    assert r.status_code == 422, r.text
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM workspace_logos")["n"] == 0
    assert all(x["status"] in ("tool_error", "validation_error") for x in _log(a, "identity.set_logo"))


def test_the_column_refuses_what_the_checks_refuse(two_tenants):
    a, _ = two_tenants
    with pytest.raises(Exception, match="check"), db.tenant_conn(a) as conn:
        db.execute(conn, "INSERT INTO workspace_logos (tenant_id, png, sha256, width, height) "
                         "VALUES (%s, %s, %s, 2000, 2)", (a.tenant_id, png(), "0" * 64))  # fmt: skip


def test_a_member_sees_it_but_never_changes_it(two_tenants):
    a, _ = two_tenants
    client_for(a).put("/api/settings/workspace/logo", json={"png": b64(png())})
    with db.admin_conn() as conn:
        u = auth.add_member(conn, a.tenant_id, name="Mo", email="mo@acme.test")
    mo = Session(tenant_id=a.tenant_id, user_id=u["id"], role=Role.MEMBER, name="Mo")
    c = client_for(mo)
    assert c.get("/api/settings/workspace/logo").content == png()
    assert c.put("/api/settings/workspace/logo", json={"png": b64(png(4, 4))}).status_code == 403
    assert c.delete("/api/settings/workspace/logo").status_code == 403
    with pytest.raises(tools.GateDenied), db.tenant_conn(mo) as conn:
        tools.call("identity.remove_logo", {}, conn=conn, session=mo)
    assert client_for(a).get("/api/settings/workspace/logo").content == png()


def test_one_workspace_never_reads_or_changes_anothers(two_tenants):
    a, b = two_tenants
    client_for(a).put("/api/settings/workspace/logo", json={"png": b64(png())})
    assert client_for(b).get("/api/settings/workspace/logo").status_code == 404
    assert client_for(b).get("/api/auth/me").json()["tenant"]["logo"] is None
    with db.tenant_conn(b) as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM workspace_logos")["n"] == 0
        db.execute(conn, "DELETE FROM workspace_logos")  # sees none, so removes none
    assert client_for(b).delete("/api/settings/workspace/logo").status_code == 200
    assert client_for(a).get("/api/settings/workspace/logo").content == png()
    assert TestClient(app).get("/api/settings/workspace/logo").status_code == 401


def test_the_signed_out_page_of_its_own_link_draws_its_mark(two_tenants):
    a, b = two_tenants
    client_for(a).put("/api/settings/workspace/logo", json={"png": b64(png())})
    client_for(b).put("/api/settings/workspace", json={"color": "amber"})
    anon = TestClient(app)
    token = client_for(a).post("/api/people/invites").json()["path"].removeprefix("/join/")
    m = anon.get(f"/api/mark/join/{token}").json()
    assert m["name"] == "Acme" and m["id"] == str(a.tenant_id)
    assert base64.b64decode(m["logo"].split(",", 1)[1]) == png()
    other = client_for(b).post("/api/people/invites").json()["path"].removeprefix("/join/")
    assert anon.get(f"/api/mark/join/{other}").json() == {
        "id": str(b.tenant_id), "name": "Globex", "color": "amber", "logo": None}  # fmt: skip
    # reading it never uses the link; a made-up, used or expired one shows nothing
    assert anon.get(f"/api/auth/join/{token}").status_code == 200
    assert anon.get("/api/mark/join/" + "x" * 43).status_code == 400
    assert anon.get("/api/mark/join/short").status_code == 400
    with db.admin_conn() as conn:
        db.execute(conn, "UPDATE join_links SET expires_at = now() - interval '1 second' "
                         "WHERE token_hash = %s", (hashlib.sha256(token.encode()).hexdigest(),))  # fmt: skip
    assert anon.get(f"/api/mark/join/{token}").status_code == 400
    assert anon.post("/api/mark/get", json={"code": "ABCD-EFGH"}).status_code == 400
