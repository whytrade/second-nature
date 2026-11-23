"""The seed's optional local module: absent → nothing happens; present → its run() is called."""

from __future__ import annotations

import sys
import types

from backend import db, seed


def _main(monkeypatch, capsys) -> str:
    # the test session owns the pool; main must not open or close it
    monkeypatch.setattr(db, "init_pool", lambda: None)
    monkeypatch.setattr(db, "close_pool", lambda: None)
    monkeypatch.setattr(seed, "SEEDERS", [])
    monkeypatch.setattr(seed, "PLUMBING_SEEDERS", [])
    seed.main()
    return capsys.readouterr().out


def test_main_works_without_the_local_module(monkeypatch, capsys):
    monkeypatch.setattr(seed, "LOCAL_DEMO", "backend._no_such_local_demo")
    out = _main(monkeypatch, capsys)
    assert seed.run_local() is False
    assert len(out.strip().splitlines()) == 2  # the two demo tenants, nothing more
    with db.admin_conn() as conn:
        assert db.query_one(conn, "SELECT count(*) AS n FROM tenants")["n"] == 2


def test_main_calls_the_local_module_when_present(monkeypatch, capsys):
    calls = []
    stub = types.ModuleType("backend._stub_local_demo")
    stub.run = lambda: calls.append("run")
    monkeypatch.setitem(sys.modules, stub.__name__, stub)
    monkeypatch.setattr(seed, "LOCAL_DEMO", stub.__name__)
    _main(monkeypatch, capsys)
    assert calls == ["run"]


def test_a_broken_local_module_is_not_mistaken_for_absent(monkeypatch):
    def boom(name):
        raise ModuleNotFoundError("No module named 'missing_dep'", name="missing_dep")

    monkeypatch.setattr(seed.importlib, "import_module", boom)
    try:
        seed.run_local()
    except ModuleNotFoundError as e:
        assert e.name == "missing_dep"
    else:
        raise AssertionError("a missing dependency of the local module was swallowed")
