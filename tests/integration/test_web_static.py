"""The API serves the built web app when ``web/dist`` exists: files as
themselves, client routes as index.html, ``/api`` untouched."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend import main
from backend.config import settings


def test_serves_dist_with_spa_fallback_and_leaves_api_alone(tmp_path, monkeypatch, db_ready):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    (tmp_path / "assets" / "app-1a2b.js").write_text("console.log(1)")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    (tmp_path.parent / "secret.txt").write_text("nope")
    monkeypatch.setattr(settings, "web_dist", str(tmp_path))
    c = TestClient(main.create_app())
    assert c.get("/").text.startswith("<!doctype html>")
    assert c.get("/projects/123").text.startswith("<!doctype html>")  # client route
    js = c.get("/assets/app-1a2b.js")
    assert js.text == "console.log(1)" and "immutable" in js.headers["cache-control"]
    assert c.get("/favicon.svg").text == "<svg/>"
    assert "nope" not in c.get("/../secret.txt").text
    assert c.get("/api/health").json()["status"] in ("ok", "degraded")
    r = c.get("/api/no-such-thing")
    assert r.status_code == 404 and r.headers["content-type"] == "application/json"
    assert c.get("/api/home").status_code == 401  # API routes are not shadowed


def test_no_dist_no_static(tmp_path, monkeypatch, db_ready):
    monkeypatch.setattr(settings, "web_dist", str(tmp_path / "missing"))
    c = TestClient(main.create_app())
    assert c.get("/").status_code == 404
