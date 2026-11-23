"""Plan CLIs (backend/llm_cli/): argv from the flags verified against each CLI's
--help, stdin delivery, env scrubbing, an empty temp cwd, timeout, output cap,
JSON extraction + one retry, exit-code mapping, detection. Every call goes to
the fake CLI in tests/plan_cli_fake.py — never a real client or model."""

from __future__ import annotations

import json
import os

import pytest

from backend import llm, llm_cli
from backend.config import settings
from backend.llm_cli import claude, codex, gemini, grok
from tests.plan_cli_fake import LEAK, install

SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "allow_plan_cli", True)
    return install(tmp_path, monkeypatch)


# --- argv: exactly the verified flags ------------------------------------------


def test_claude_argv():
    assert claude.ADAPTER.argv("/x/claude", model="opus", work="/w", ctl="/c") == [
        "/x/claude", "-p", "--output-format", "json", "--tools", "",
        "--permission-mode", "dontAsk", "--permission-prompts", "none",
        "--restricted", "--strict-mcp-config", "--no-session-persistence",
        "--disable-slash-commands", "--system-prompt", claude.SYSTEM, "--model", "opus",
    ]  # fmt: skip
    assert "--bare" not in claude.ADAPTER.argv("c", model="", work="/w", ctl="/c")


def test_codex_argv():
    argv = codex.ADAPTER.argv("/x/codex", model="", work="/w", ctl="/c")
    assert argv[:2] == ["/x/codex", "exec"] and argv[-1] == "-"  # "-" = read stdin
    for flag in ("--json", "--strict-config", "--ignore-user-config", "--ignore-rules",
                 "--ephemeral", "--skip-git-repo-check"):  # fmt: skip
        assert flag in argv
    assert argv[argv.index("-s") + 1] == "read-only"
    assert ["-c", 'approval_policy="never"'] == argv[argv.index("-c") : argv.index("-c") + 2]
    assert 'web_search="disabled"' in argv
    disabled = {argv[i + 1] for i, a in enumerate(argv) if a == "--disable"}
    assert {"shell_tool", "unified_exec", "browser_use", "computer_use", "apps"} <= disabled
    assert argv[argv.index("-C") + 1] == "/w" and argv[argv.index("-o") + 1].startswith("/c/")
    assert "-m" not in argv
    assert codex.ADAPTER.argv("c", model="m1", work="/w", ctl="/c")[-3:] == ["-m", "m1", "-"]


def test_gemini_argv(tmp_path):
    argv = gemini.ADAPTER.argv("/x/gemini", model="gemini-2.5-pro", work="/w", ctl=str(tmp_path))
    assert argv == [
        "/x/gemini", "-p", gemini.PROMPT_FLAG, "-o", "json", "--skip-trust",
        "--approval-mode", "default", "--admin-policy", str(tmp_path / gemini.POLICY),
        "-e", "none", "-m", "gemini-2.5-pro",
    ]  # fmt: skip
    gemini.ADAPTER.prepare(str(tmp_path))
    policy = (tmp_path / gemini.POLICY).read_text()
    assert 'toolName = "*"' in policy and 'decision = "deny"' in policy


def test_grok_argv():
    argv = grok.ADAPTER.argv("/x/grok", model="m1", work="/w", ctl="/c")
    assert argv == [
        "/x/grok", "-p", grok.PROMPT_FLAG, "--output-format", "plain",
        "--tools", "", "--permission-mode", "dontAsk", "--sandbox", "strict",
        "--no-subagents", "--no-memory", "--disable-web-search", "--no-plan",
        "--max-turns", "1", "--system-prompt-override", grok.SYSTEM,
        "--cwd", "/w", "--no-auto-update", "--no-alt-screen", "-m", "m1",
    ]  # fmt: skip
    assert "--always-approve" not in argv and "--yolo" not in argv
    assert "-m" not in grok.ADAPTER.argv("g", model="", work="/w", ctl="/c")
    a = grok.ADAPTER
    assert a.version_argv("g") == ["g", "version"] and a.login_argv("g") == ["g", "login"]
    assert a.status_argv("g") is None and a.stdin_unverified  # no local check; stdin unproven
    assert (a.package, a.provider, a.models) == ("@xai-official/grok", "xai", ())


# --- one call ------------------------------------------------------------------


@pytest.mark.parametrize("cli", ["claude", "codex", "gemini", "grok"])
def test_call_stdin_env_cwd(fake, monkeypatch, cli):
    monkeypatch.setenv("LLM_API_KEY", "sk-harness-secret-should-not-leak")
    monkeypatch.setenv("SMTP_URL", "smtp://u:p@h")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "would-switch-billing")
    fake.state(text="hello from the plan")
    prompt = "Untrusted goal text " + "y" * 200_000  # far past any argv limit
    out = llm_cli.call(cli, prompt)
    assert out.text == "hello from the plan"
    (rec,) = fake.calls()
    assert rec["stdin"] == prompt  # the prompt travels on stdin…
    assert not any("Untrusted goal" in a for a in rec["argv"])  # …never argv
    env = rec["env"]
    assert "DATABASE_URL" in os.environ  # the harness has it (conftest sets it)
    for leaked in ("DATABASE_URL", "LLM_API_KEY", "SMTP_URL", "ANTHROPIC_API_KEY"):
        assert leaked not in env
    assert env["HOME"] == os.environ["HOME"] and env["PATH"] == os.environ["PATH"]
    assert env["NO_COLOR"] == "1"
    assert os.path.basename(rec["cwd"]) == "work" and rec["cwd_files"] == []
    assert not os.path.exists(rec["cwd"])  # the temp dir is gone afterwards


def test_usage_reported_or_estimated(fake):
    assert (llm_cli.call("claude", "hi").tokens_in, llm_cli.call("claude", "hi").tokens_out) == (
        13,
        3,
    )
    assert llm_cli.call("codex", "hi").tokens_in == 13
    g = llm_cli.call("gemini", "hi")
    assert (g.tokens_in, g.tokens_out, g.model) == (9, 2, "gemini-2.5-flash")


def test_timeout(fake):
    fake.state(mode="sleep")
    with pytest.raises(llm_cli.CliError, match="did not answer within 1 s"):
        llm_cli.call("claude", "hi", timeout=1)


def test_output_cap(fake):
    fake.state(mode="huge")
    with pytest.raises(llm_cli.CliError, match="more than 2 MB"):
        llm_cli.call("gemini", "hi")


@pytest.mark.parametrize("cli", ["claude", "codex", "gemini", "grok"])
def test_signed_out_says_where_to_log_in(fake, cli):
    fake.state(mode="signed_out")
    with pytest.raises(llm_cli.SignedOut) as e:
        llm_cli.call(cli, "hi")
    assert "not signed in" in str(e.value) and llm_cli.SIGN_IN_HINT in str(e.value)
    assert "`" not in str(e.value)  # no command to type


@pytest.mark.parametrize("cli", ["claude", "codex", "gemini", "grok"])
def test_errors_are_redacted(fake, cli):
    fake.state(mode="error")
    with pytest.raises(llm_cli.CliError) as e:
        llm_cli.call(cli, "hi")
    msg = str(e.value)
    assert "failed (exit 1)" in msg and LEAK not in msg and "LEAKEDTOKEN" not in msg


def test_not_installed(fake):
    fake.state(missing=["codex"])
    with pytest.raises(llm_cli.CliError, match="not set up on this server: Log in"):
        llm_cli.call("codex", "hi")


def test_never_finds_a_real_cli_under_test(monkeypatch):
    monkeypatch.setattr(llm_cli, "search_path", None)
    assert settings.app_env == "test"
    assert all(llm_cli.which(a) is None for a in llm_cli.ADAPTERS.values())


# --- the provider -----------------------------------------------------------------


def test_provider_text_billing_plan(fake):
    fake.state(text="ok")
    r = llm.CliProvider("planner_ai", adapter="claude", model="sonnet").complete("Be brief.", "hi")
    assert (r.text, r.billing, r.cost_micros, r.app) == ("ok", "plan", 0, "planner_ai")
    assert r.model == "claude-sonnet-4-5" and r.tokens_in == 13
    (rec,) = fake.calls()
    assert rec["stdin"] == "Be brief.\n\nhi" and rec["argv"][-2:] == ["--model", "sonnet"]


def test_provider_json_from_prose(fake):
    fake.state(mode="prose_json")
    r = llm.CliProvider("planner_ai", adapter="codex").complete("s", "plan", json_schema=SCHEMA)
    assert r.data == {"title": "Plan", "steps": [1, 2]}
    (rec,) = fake.calls()
    assert rec["stdin"].endswith(
        llm._JSON_ASK.format(
            schema='{"type": "object", "properties": {"title": {"type": "string"}}}'
        )
    )


def test_provider_json_one_retry(fake):
    fake.state(mode="bad_json_once", text='{"title": "ok"}')
    r = llm.CliProvider("planner_ai", adapter="gemini").complete("s", "u", json_schema=SCHEMA)
    assert r.data == {"title": "ok"}
    calls = fake.calls()
    assert len(calls) == 2 and "ONLY the JSON object" in calls[1]["stdin"]
    assert r.tokens_in == 18  # both attempts are counted


def test_provider_json_gives_up_after_one_retry(fake):
    fake.state(mode="bad_json")
    r = llm.CliProvider("planner_ai", adapter="claude").complete("s", "u", json_schema=SCHEMA)
    assert r.data is None and len(fake.calls()) == 2


def test_provider_refuses_tools_and_flag_off(fake, monkeypatch):
    p = llm.CliProvider("planner_ai", adapter="claude")
    with pytest.raises(llm.LLMNotSupported, match="route 'planner_ai' to an API model"):
        p.complete_with_tools("s", "u", [llm.LLMTool("t", "d", {"type": "object"})])
    monkeypatch.setattr(settings, "allow_plan_cli", False)
    with pytest.raises(llm.LLMError, match="off on this server"):
        p.complete("s", "u")
    assert fake.calls() == []
    with pytest.raises(llm.LLMError, match="unknown CLI"):
        llm.CliProvider("x", adapter="nope")


def test_render_prompt_turns():
    msgs = llm.normalize_messages(
        [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
            {"role": "user", "content": "c"},
        ]  # fmt: skip
    )
    p = llm.render_prompt("SYS", msgs, None)
    assert p.startswith("SYS\n\nThe conversation so far:") and "### assistant\nb" in p


def test_extract_json():
    assert llm.extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.extract_json('x {"a": {"b": "}"}} y {"c": 2}') == {"a": {"b": "}"}}
    assert llm.extract_json("no json { here") is None


# --- detection ----------------------------------------------------------------------


def test_detect_states(fake):
    fake.state(signed_in=False, missing=["gemini"])
    d = llm_cli.detect()
    assert d["claude"] | {"path": None} == {
        "key": "claude", "binary": "claude", "installed": True, "version": "2.1.330",
        "signed_in": False, "plan": None, "path": None, "models": ["opus", "sonnet"],
    }  # fmt: skip
    assert d["claude"]["path"].endswith("/bin/claude")
    assert (d["codex"]["installed"], d["codex"]["version"], d["codex"]["signed_in"]) == (
        True, "0.171.0", False,
    )  # fmt: skip
    assert (d["gemini"]["installed"], d["gemini"]["version"]) == (False, None)
    assert fake.calls() == []  # detection never runs a completion
    # cached: a change on disk is not seen until refresh
    fake.state(signed_in=True, missing=[])
    llm_cli.detect()  # state() forgot the cache; prime it again
    fake.state_file.write_text('{"signed_in": false}')
    assert llm_cli.detect()["claude"]["signed_in"] is True
    assert llm_cli.detect(refresh=True)["claude"]["signed_in"] is False
    assert llm_cli.detect(refresh=True)["gemini"]["signed_in"] is None  # no local check


def test_grok_detect_has_no_local_check(fake):
    fake.state(signed_in=False)
    d = llm_cli.detect(refresh=True)["grok"]
    assert (d["installed"], d["version"], d["signed_in"]) == (True, "1.0.92", None)
    assert fake.calls() == []  # detection never runs a completion


def test_redact():
    assert llm_cli.redact("auth Bearer abc.def ok") == "auth Bearer •••• ok"
    assert "ghp_" not in llm_cli.redact("token ghp_abcdefghijklmnop1234")
    assert llm_cli.redact("\x1b[31mred\x1b[0m") == "red"


def test_a_plan_is_only_what_the_status_reports():
    from backend.llm_cli.runner import Completed

    def said(obj) -> str | None:
        return claude.ADAPTER.plan(Completed(0, json.dumps(obj), "", 1))

    sub = {"loggedIn": True, "authMethod": "claude.ai", "email": "owner@example.test",
           "orgName": "Example Org", "subscriptionType": "max"}  # fmt: skip
    assert said(sub) == "Max"
    assert said(sub | {"subscriptionType": "team_premium"}) == "Team premium"
    assert said(sub | {"subscriptionType": None}) is None  # none reported: none shown
    assert said(sub | {"subscriptionType": "owner@example.test"}) is None  # never an account detail
    assert said(sub | {"authMethod": "console"}) is None  # a key sign-in has no plan
    assert said(sub | {"loggedIn": False}) is None
    for a in (codex.ADAPTER, gemini.ADAPTER, grok.ADAPTER):  # they report none: never guessed
        assert a.plan(Completed(0, "Logged in using a plan", "", 1)) is None
