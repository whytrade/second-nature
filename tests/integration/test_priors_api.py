"""/api/priors over HTTP (client = tenant A's owner)."""

from __future__ import annotations

from backend import db, engine, priors
from backend.priors_ai import agent


def _learn_gate(session, n=3):
    with db.tenant_conn(session) as conn:
        project = db.query_one(
            conn,
            "INSERT INTO projects (tenant_id, key, name, goal) VALUES (%s, 'VID', 'Video launch', 'x') RETURNING *",
            (conn.tenant_id,),
        )
    titles = []
    for i in range(n):
        with db.tenant_conn(session) as conn:
            p = engine.create_proposal(
                conn,
                kind="change",
                title=f"Review VID-{i}",
                payload={"summary": "ok"},
                project_id=project["id"],
                signature="gate:review:ops",
            )
            priors.record_resolution(
                conn, proposal=p, decision="accept", final_payload=None, session=session
            )
            titles.append(p["title"])
    with db.tenant_conn(session) as conn:
        agent.compile(conn, session, reason="manual")
    return project, titles


def test_list_confirm_forget_compile_feed(client, two_tenants):
    a, b = two_tenants
    project, titles = _learn_gate(a)

    r = client.get("/api/priors")
    assert r.status_code == 200
    body = r.json()
    keys = [f["key"] for f in body["facets"]]
    assert keys[:4] == ["gates", "capabilities", "media", "style"]
    gates = next(f for f in body["facets"] if f["key"] == "gates")
    assert gates["label"] == "Gates" and gates["description"]
    (field,) = body["fields"]
    assert field["facet"] == "gates" and field["facet_label"] == "Gates"
    assert field["field"] == "auto_pass.review.ops"
    assert field["label"] == "Skip the review gate for ops tasks"
    assert (field["scope_kind"], field["scope_label"]) == ("party", "Video launch")
    assert field["scope_ref"] == f"project:{project['id']}"
    assert (field["value"], field["derived_value"], field["confirmed_value"]) == (True, True, None)
    assert (field["trust"], field["support"], field["total"], field["mode"]) == (
        "derived",
        3,
        3,
        "hard",
    )
    assert [e["title"] for e in field["evidence"]] == titles
    assert field["reason"] and field["compiled_at"] and field["confirmed_at"] is None

    # tenant B sees nothing of A's, and cannot confirm A's field
    with db.tenant_conn(b) as conn:
        assert db.query(conn, "SELECT * FROM facet_fields") == []

    r = client.post(f"/api/priors/{field['id']}/confirm", json={})
    assert r.status_code == 200, r.text
    confirmed = r.json()
    assert (confirmed["trust"], confirmed["confirmed_value"], confirmed["value"]) == (
        "confirmed",
        True,
        True,
    )
    with db.tenant_conn(a) as conn:
        assert priors.resolve_confirmed(
            conn, "gates", "auto_pass.review.ops", [("party", f"project:{project['id']}")]
        ).value is True
        assert db.query_one(
            conn, "SELECT count(*) AS n FROM tool_call_log WHERE tool = 'priors.confirm'"
        )["n"] == 1

    # edit-then-confirm
    r = client.post(f"/api/priors/{field['id']}/confirm", json={"value": False})
    assert r.status_code == 200 and r.json()["value"] is False

    r = client.post("/api/priors/compile")
    assert r.status_code == 200 and r.json() == {"changed": 0}

    feed = client.get("/api/priors/feed").json()["corrections"]
    assert [c["signature"] for c in feed] == ["gate:review:ops:accept_unchanged"]
    assert feed[0]["support"] == 3 and feed[0]["decayed_support"] == 3.0
    # what a person reads: a sentence and where it was seen, never the signature
    assert feed[0]["label"] == "Results of ops tasks accepted as handed in (Video launch)"

    r = client.post(f"/api/priors/{field['id']}/forget")
    assert r.status_code == 200, r.text
    assert r.json()["forgotten"] is True and r.json()["value"] is None
    assert client.get("/api/priors").json()["fields"] == []


def test_errors(client, two_tenants):
    a, b = two_tenants
    # B's field is a 404 for A
    _learn_gate(b)
    with db.tenant_conn(b) as conn:
        fid = db.query_one(conn, "SELECT id FROM facet_fields")["id"]
    assert client.post(f"/api/priors/{fid}/confirm", json={}).status_code == 404
    assert client.post(f"/api/priors/{fid}/forget").status_code == 404
    assert client.post("/api/priors/not-a-uuid/confirm", json={}).status_code == 422
    client.cookies.clear()
    assert client.get("/api/priors").status_code == 401
