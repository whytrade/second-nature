"""Log in to a plan (backend/llm_cli/login.py): set up when missing, the
client's own sign-in, one check call, the sign-in link rule, time limits and
abandonment. Every process is the fake in tests/plan_cli_fake.py — never a
real client, package runner or model."""

from __future__ import annotations

import os
import threading
import time

import pytest

from backend import llm_cli
from backend.config import settings
from backend.llm_cli import claude, codex, gemini, grok, login
from tests.plan_cli_fake import install


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "allow_plan_cli", True)
    monkeypatch.setattr(settings, "data_dir", str(tmp_path / "data"))
    monkeypatch.setattr(login, "CHECK_EVERY", 0.2)
    monkeypatch.setattr(login, "GRACE", 1.0)
    monkeypatch.setattr(llm_cli, "_answered", {})
    login.stop_all()
    f = install(tmp_path, monkeypatch)
    yield f
    login.stop_all()


def done(key: str, timeout: float = 20.0) -> login.Job:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = login._jobs.get(key)
        if job is not None and job.done:
            return job
        time.sleep(0.05)
    raise AssertionError(f"{key}: still {login._jobs[key].state}")


def row(key: str) -> dict:
    llm_cli.forget()
    return next(r for r in login.plans() if r["key"] == key)


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_log_in_signs_in_then_checks_once(fake):
    fake.state(signed_in=False)
    assert row("claude")["state"] == "log_in"
    answers = []
    login.start("claude", on_answer=lambda *a: answers.append(a))
    assert done("claude").state == "signed_in"
    (key, model, result) = answers[0]
    assert (key, model, result.billing, result.cost_micros) == ("claude", "opus", "plan", 0)
    assert row("claude") == {"key": "claude", "provider": "anthropic", "state": "signed_in",
                             "link": None, "models": ["opus", "sonnet"]}  # fmt: skip
    (sign_in,) = fake.logins()
    assert sign_in["argv"] == ["auth", "login"]  # constant argv
    assert sign_in["stdin_eof"] is False  # stdin held open: no pasted code read as EOF
    env = sign_in["env"]
    assert "DATABASE_URL" in os.environ
    for leaked in ("DATABASE_URL", "LLM_API_KEY", "SMTP_URL"):
        assert leaked not in env
    assert env["NO_COLOR"] == "1" and env["HOME"] == os.environ["HOME"]
    (check,) = fake.calls()  # one real call, the strongest listed model
    assert check["argv"][-2:] == ["--model", "opus"] and "Reply with the word ok." in check["stdin"]


def test_already_signed_in_skips_the_sign_in(fake):
    fake.state(signed_in=True)
    login.start("codex")
    assert done("codex").state == "signed_in"
    assert fake.logins() == []
    (check,) = fake.calls()
    assert "-m" not in check["argv"]  # nothing listed: the client's own default


def test_sign_in_link_is_offered_only_on_the_known_host(fake):
    fake.state(signed_in=False, login="hang")
    login.start("claude")
    end = time.monotonic() + 10
    while time.monotonic() < end and not row("claude")["link"]:
        time.sleep(0.05)
    r = row("claude")
    assert r["state"] == "signing_in"
    assert r["link"] == "https://claude.ai/oauth/authorize?code=true&client_id=fake&state=s1"
    login.stop_all()
    assert row("claude")["link"] is None

    fake.state(login_url="https://claude.ai.evil.example/oauth/authorize?x=1")
    login.start("claude")
    while not fake.logins()[1:]:
        time.sleep(0.05)
    time.sleep(0.4)
    assert row("claude")["state"] == "signing_in" and row("claude")["link"] is None


@pytest.mark.parametrize(
    ("adapter", "text", "link"),
    [
        (claude.ADAPTER, "visit: https://claude.ai/oauth/authorize?a=1.", "https://claude.ai/oauth/authorize?a=1"),
        (codex.ADAPTER, "go to \x1b[4mhttps://auth.openai.com/oauth/authorize?s=2\x1b[0m now", "https://auth.openai.com/oauth/authorize?s=2"),
        (claude.ADAPTER, "https://auth.openai.com/oauth/authorize", None),  # another vendor's host
        (claude.ADAPTER, "http://claude.ai/oauth/authorize", None),  # not https
        (claude.ADAPTER, "https://claude.ai:8443/oauth", None),  # a port
        (claude.ADAPTER, "https://me@claude.ai/oauth", None),  # a user part
        (claude.ADAPTER, "https://claude.ai.evil.example/oauth", None),
        (claude.ADAPTER, "https://evil.example/?next=https://claude.ai/x", None),  # one link: evil.example
        (gemini.ADAPTER, "https://accounts.google.com/o/oauth2/v2/auth", None),  # no link offered
        (grok.ADAPTER, "open https://auth.x.ai/oauth2/auth?s=4", "https://auth.x.ai/oauth2/auth?s=4"),
        (grok.ADAPTER, "https://auth.x.ai.evil.example/oauth2/auth", None),
        (claude.ADAPTER, "no link here", None),
    ],
)  # fmt: skip
def test_sign_in_link_rule(adapter, text, link):
    assert login.sign_in_link(adapter, text) == link


def test_abandoned_sign_in_is_killed(fake, monkeypatch):
    monkeypatch.setattr(login, "ABANDON_S", 1.0)
    fake.state(signed_in=False, login="hang")
    login.start("claude")
    while not fake.logins():
        time.sleep(0.05)
    assert done("claude", 10).state == "stopped"  # nobody asked for its state
    assert gone(fake.logins()[0]["pid"])
    assert row("claude")["state"] == "log_in" and fake.calls() == []


def test_polling_keeps_it_alive(fake, monkeypatch):
    monkeypatch.setattr(login, "ABANDON_S", 1.0)
    fake.state(signed_in=False, login="hang")
    job = login.start("claude")
    for _ in range(12):
        login.touch()
        time.sleep(0.2)
    assert not job.done and job.state == "signing_in"


def test_time_limit(fake, monkeypatch):
    monkeypatch.setattr(login, "LOGIN_TIMEOUT", 1.0)
    fake.state(signed_in=False, login="hang")
    login.start("codex")
    assert done("codex", 10).state == "not_signed_in"
    assert gone(fake.logins()[0]["pid"])
    assert row("codex")["state"] == "log_in"


def test_sign_in_that_fails(fake):
    fake.state(signed_in=False, login="fail")
    login.start("claude")
    assert done("claude").state == "not_signed_in"
    assert row("claude")["state"] == "log_in" and fake.calls() == []


def test_one_job_per_client(fake):
    fake.state(signed_in=False, login="hang")
    first = login.start("claude")
    assert login.start("claude") is first
    while not fake.logins():
        time.sleep(0.05)
    assert login.start("claude") is first
    time.sleep(0.5)
    assert len(fake.logins()) == 1


def test_set_up_when_missing(fake):
    fake.state(signed_in=False, missing=["codex"])
    assert row("codex")["state"] == "log_in"
    job = login.start("codex")
    assert job.state == "setting_up"
    assert done("codex").state == "signed_in"
    (setup,) = [c for c in fake.calls(headless_only=False) if c["cli"] == "npm"]
    own = llm_cli.own_dir(codex.ADAPTER)
    assert setup["argv"] == ["install", "--prefix", str(own), "@openai/codex"]  # constant
    env = setup["env"]
    assert env["npm_config_registry"] == login.REGISTRY
    assert env["npm_config_userconfig"] == str(own.parent / "npmrc")  # not the person's own
    assert (own.parent / "npmrc").read_text() == ""
    assert "DATABASE_URL" not in env
    assert llm_cli.which(codex.ADAPTER) == str(own / "node_modules" / ".bin" / "codex")
    assert own.is_relative_to(os.path.realpath(settings.data_dir))
    assert len(fake.logins()) == 1 and len(fake.calls()) == 1


def test_cannot_set_up_without_a_package_runner(fake):
    fake.state(missing=["claude", "npm"])
    login.start("claude")
    assert done("claude").state == "cannot_set_up"
    assert fake.calls(headless_only=False) == []  # nothing ran
    assert row("claude")["state"] == "cannot_set_up"


def test_set_up_that_fails(fake):
    fake.state(missing=["gemini"], npm="fail")
    login.start("gemini")
    assert done("gemini").state == "set_up_failed"
    assert row("gemini")["state"] == "set_up_failed"
    assert fake.calls() == []


def test_signed_in_but_not_answering(fake):
    fake.state(signed_in=True, mode="error")
    answers = []
    login.start("claude", on_answer=lambda *a: answers.append(a))
    assert done("claude").state == "not_answering"
    assert row("claude")["state"] == "not_answering" and answers == []
    assert fake.logins() == []
    fake.state(mode="ok")  # Try again: one more check, no sign-in
    login.start("claude", on_answer=lambda *a: answers.append(a))
    assert done("claude").state == "signed_in" and len(answers) == 1
    assert len(fake.calls()) == 2


def test_no_sign_in_command_the_first_call_signs_in(fake):
    fake.state(signed_in=False)
    assert row("gemini")["state"] == "log_in"  # no local check, no answer yet
    login.start("gemini")
    assert done("gemini").state == "signed_in"
    (check,) = fake.calls()
    assert check["env"]["GOOGLE_GENAI_USE_GCA"] == "true"
    assert "-m" not in check["argv"]  # no model name is written in: the client uses its own
    assert row("gemini")["state"] == "signed_in"  # it answered


def test_no_sign_in_command_signed_out(fake):
    fake.state(signed_in=False, login="fail")
    login.start("gemini")
    assert done("gemini").state == "not_signed_in"
    assert row("gemini")["state"] == "log_in"


def test_sign_in_command_without_a_local_check(fake):
    """grok: its own sign-in, then a check whose request is a code sent on stdin only."""
    fake.state(signed_in=False)
    assert row("grok")["state"] == "log_in"  # no local check, no answer yet
    answers = []
    login.start("grok", on_answer=lambda *a: answers.append(a))
    assert done("grok").state == "signed_in"
    (sign_in,) = fake.logins()
    assert sign_in["argv"] == ["login"] and sign_in["stdin_eof"] is False
    (check,) = fake.calls()
    code = check["stdin"].rsplit(" ", 1)[-1]
    assert check["stdin"] == login.CODE_PROMPT.format(code=code) and len(code) == 8
    assert not any(code in a for a in check["argv"])  # the request is on stdin only
    assert "-m" not in check["argv"]  # nothing listed: the client's own default
    (key, model, result) = answers[0]
    assert (key, model, result.billing, result.cost_micros) == ("grok", "", "plan", 0)
    assert row("grok")["state"] == "signed_in"  # it answered


def test_an_answer_without_the_stdin_code_is_not_an_answer(fake):
    fake.state(grok_stdin="ignored")  # a client that answers only its -p line
    answers = []
    login.start("grok", on_answer=lambda *a: answers.append(a))
    assert done("grok").state == "not_answering" and answers == []
    assert row("grok")["state"] == "not_answering"
    assert not llm_cli.answered("grok")


def test_once_answered_it_skips_its_sign_in(fake):
    assert llm_cli.call("grok", "hi").text == "ok"  # answered in this process
    login.start("grok")
    assert done("grok").state == "signed_in"
    assert fake.logins() == [] and len(fake.calls()) == 2


def test_sign_in_without_a_local_check_that_fails(fake):
    fake.state(signed_in=False, login="fail")
    login.start("grok")
    assert done("grok").state == "not_signed_in"
    assert row("grok")["state"] == "log_in" and fake.calls() == []


def test_grok_set_up_from_its_own_package(fake):
    fake.state(signed_in=False, missing=["grok"])
    login.start("grok")
    assert done("grok").state == "signed_in"
    (setup,) = [c for c in fake.calls(headless_only=False) if c["cli"] == "npm"]
    own = llm_cli.own_dir(grok.ADAPTER)
    assert setup["argv"] == ["install", "--prefix", str(own), "@xai-official/grok"]  # constant
    assert llm_cli.which(grok.ADAPTER) == str(own / "node_modules" / ".bin" / "grok")


def test_runner_stop_kills_the_child(fake):
    fake.state(mode="sleep")
    stop = threading.Event()
    threading.Timer(0.4, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(llm_cli.Stopped):
        llm_cli.call("claude", "hi", stop=stop)
    assert time.monotonic() - t0 < 5
    (rec,) = fake.calls()
    assert gone(rec["pid"])


def test_never_sets_up_for_real_under_test(monkeypatch):
    monkeypatch.setattr(llm_cli, "search_path", None)
    assert llm_cli.package_runner() is None
    assert all(llm_cli.which(a) is None for a in llm_cli.ADAPTERS.values())
