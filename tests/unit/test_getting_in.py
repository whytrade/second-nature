"""Device codes, failed-try limits, the data folder's default, and which runs a
stopped worker left behind — the parts that need no database."""

from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

from starlette.requests import Request

from backend import auth, config, worker
from backend.config import Settings


def test_codes_are_short_unambiguous_and_forgiving_to_type():
    code = auth.new_device_code()
    assert len(code) == 8 and set(code) <= set(auth.CODE_ALPHABET)
    assert not set("01OIL") & set(auth.CODE_ALPHABET)
    shown = auth.format_code(code)
    assert shown == f"{code[:4]}-{code[4:]}"
    for typed in (shown, shown.lower(), f" {code[:4]} {code[4:]} ", code):
        assert auth.normalize_code(typed) == code
    for bad in ("", "ABCD-EFG", "ABCD-EFGHJ", "ABCD-EFG0", "x" * 43, "ABCD_EFGH"):
        assert auth.normalize_code(bad) is None


def test_failed_tries_age_out_of_the_window(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    tries = auth.CodeTries(window_s=60, per_address=2, in_all=3)
    tries.failed("a")
    assert not tries.blocked("a")
    tries.failed("a")
    assert tries.blocked("a") and not tries.blocked("b")
    tries.failed("b")
    assert tries.blocked("c")  # three in all: everyone waits
    now[0] += 61
    assert not tries.blocked("a") and not tries.blocked("c")


def _req(peer: str, xff: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request({"type": "http", "client": (peer, 1), "headers": headers})


def test_the_address_counted_is_the_one_the_proxy_saw():
    assert auth.request_address(_req("192.168.1.20")) == "192.168.1.20"
    assert auth.request_address(_req("127.0.0.1", "192.168.1.20")) == "192.168.1.20"
    # a caller's own first hop is not believed; the proxy's (last) one is
    assert auth.request_address(_req("127.0.0.1", "10.9.9.9, 192.168.1.20")) == "192.168.1.20"
    # from the network the header is the caller's own words
    assert auth.request_address(_req("192.168.1.20", "10.9.9.9")) == "192.168.1.20"


def test_files_stay_where_an_install_keeps_them_and_new_ones_go_outside(tmp_path, monkeypatch):
    monkeypatch.delenv("DATA_DIR", raising=False)
    monkeypatch.setattr(config, "REPO", tmp_path / "repo")
    (tmp_path / "repo" / "data").mkdir(parents=True)
    fresh = Path(config.default_data_dir())
    assert not fresh.is_relative_to(tmp_path / "repo")  # a new install: outside the code
    assert fresh.name == "second-self"
    (tmp_path / "repo" / "data" / "x").write_text("kept")
    assert config.default_data_dir() == tmp_path / "repo" / "data"  # nothing moves
    assert Settings(_env_file=None).data_dir == str((tmp_path / "repo" / "data").resolve())
    # one line moves it
    assert Settings(_env_file=None, data_dir=str(tmp_path / "there")).data_dir == str(
        (tmp_path / "there").resolve())  # fmt: skip
    assert Settings(_env_file=None, data_dir="~/somewhere").data_dir == str(
        Path.home() / "somewhere")  # fmt: skip


def test_which_runs_a_stopped_worker_left_behind():
    host = socket.gethostname()
    p = subprocess.Popen(["true"])
    p.wait()
    assert worker._claimer_gone(f"{host}:{p.pid}:abc123") is True  # that process ended
    assert worker._claimer_gone(f"{host}:{p.pid}") is True  # the format before boot ids
    assert worker._claimer_gone(f"{host}:{os.getpid()}:000000") is True  # this pid, earlier life
    assert worker._claimer_gone(worker.WORKER_ID) is False  # this very worker
    assert worker._claimer_gone(f"{host}:{os.getppid()}:abc123") is False  # alive
    assert worker._claimer_gone(f"another-computer:{p.pid}:abc123") is False
    assert worker._claimer_gone(None) is False and worker._claimer_gone("demo") is False
