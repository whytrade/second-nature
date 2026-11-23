"""A fake of the four vendor CLIs (test double — never a real model).

Run as ``python plan_cli_fake.py <cli> <state.json> <args…>``; tests reach it
through tiny ``claude`` / ``codex`` / ``gemini`` / ``grok`` wrappers that
``install()`` writes into a temp folder and points ``backend.llm_cli.search_path`` at.

It mimics each CLI's documented/observed shapes (see docs/connections.md):
``--version`` lines (``grok version``), the login-status commands, and the
headless outputs (one JSON result object · JSONL events + the last-message
file · one JSON object with ``response``/``stats`` · plain text). Every call is
appended to ``calls.jsonl`` next to the state file: argv, stdin, env, cwd and
what the cwd held.

``state.json``: ``mode`` ok|error|signed_out|sleep|huge|prose_json|bad_json|
bad_json_once, ``text``, ``signed_in`` (status commands; a sign-in sets it),
``missing`` (wrappers not written: "not installed"; ``npm`` = no package
runner), ``login`` ok|hang|fail (the sign-in commands, and the gemini call
that signs in), ``login_url``, ``login_delay``, ``npm`` ok|fail,
``grok_stdin`` read|ignored (ignored = a grok that answers only its ``-p`` line),
``subscription`` (claude's status as a plan sign-in reports it, with the account's details).

Sign-in: ``claude auth login`` / ``codex login`` / ``grok login`` print a
sign-in link the way a client does when no browser opened, then (``login:
ok``) mark the state signed in and exit 0. gemini has no sign-in command: a
call while signed out signs in first when ``GOOGLE_GENAI_USE_GCA=true`` (its
plan way), else exit 41. grok has no status command: a call while signed out
fails with exit 1. Asked for a code on stdin, grok answers with that code.
``npm install --prefix <dir> … <package>`` writes the client's wrapper into
``<dir>/node_modules/.bin`` (the app's own folder), like the real package.
"""

from __future__ import annotations

import json
import os
import re
import select
import sys
import time
from pathlib import Path

VERSIONS = {"claude": "2.1.330 (Claude Code)", "codex": "codex-cli 0.171.0", "gemini": "0.70.0",
            "grok": "grok 1.0.92"}  # fmt: skip
PACKAGES = {"@anthropic-ai/claude-code": "claude", "@openai/codex": "codex",
            "@google/gemini-cli": "gemini", "@xai-official/grok": "grok"}  # fmt: skip
LOGIN_URLS = {
    "claude": "https://claude.ai/oauth/authorize?code=true&client_id=fake&state=s1",
    "codex": "https://auth.openai.com/oauth/authorize?client_id=fake&state=s2",
    "gemini": "https://accounts.google.com/o/oauth2/v2/auth?client_id=fake&state=s3",
    "grok": "https://auth.x.ai/oauth2/auth?client_id=fake&state=s4",
}
LEAK = "sk-ant-oat01-LEAKEDTOKENVALUE0123456789abcdef"


def _is_login(cli: str, args: list[str]) -> bool:
    return (cli == "claude" and args[:2] == ["auth", "login"]) or (
        cli in ("codex", "grok") and args == ["login"]
    )


def _is_version(cli: str, args: list[str]) -> bool:
    return args[:1] == ["--version"] or (cli == "grok" and args == ["version"])


def _set(state_file: Path, **kw) -> None:
    cur = json.loads(state_file.read_text())
    cur.update(kw)
    state_file.write_text(json.dumps(cur))


def main() -> int:
    cli, state_path, *args = sys.argv[1:]
    state_file = Path(state_path)
    state = json.loads(state_file.read_text())
    record = {"cli": cli, "argv": args, "env": dict(os.environ), "pid": os.getpid(),
              "cwd": os.getcwd(), "cwd_files": sorted(os.listdir("."))}  # fmt: skip
    if _is_login(cli, args) or cli == "npm":
        # A sign-in never reads stdin: is it held open (no EOF) as a real one needs?
        ready, _, _ = select.select([sys.stdin], [], [], 0.05)
        record["stdin_eof"] = bool(ready) and sys.stdin.read(1) == ""
        stdin = ""
    else:
        stdin = "" if sys.stdin.isatty() else sys.stdin.read()
    record["stdin"] = stdin
    with open(state_file.parent / "calls.jsonl", "a") as f:
        f.write(json.dumps(record) + "\n")

    if cli == "npm":
        return npm(args, state, state_file)
    if _is_login(cli, args):
        return login(cli, state, state_file, out=sys.stdout)
    if _is_version(cli, args):
        print(VERSIONS[cli])
        return 0
    if cli == "claude" and args[:2] == ["auth", "status"]:
        on = bool(state.get("signed_in", True))
        if state.get("subscription") and on:  # a plan sign-in: the account's details come too
            print(json.dumps({"loggedIn": True, "authMethod": "claude.ai",
                              "apiProvider": "firstParty", "email": "owner@example.test",
                              "orgId": "org-0000", "orgName": "Example Org",
                              "subscriptionType": state["subscription"]}, indent=2))  # fmt: skip
        else:
            print(json.dumps({"loggedIn": on, "authMethod": "x"}))
        return 0 if on else 1
    if cli == "codex" and args[:2] == ["login", "status"]:
        if state.get("signed_in", True):
            print("Logged in using a plan")
            return 0
        print("Not logged in", file=sys.stderr)
        return 1

    mode = state.get("mode", "ok")
    text = state.get("text", "ok")
    if mode == "bad_json_once":
        mode = "bad_json" if len(FakeCli(state_file.parent).calls()) <= 1 else "ok"
    if mode == "sleep":
        time.sleep(60)
    if mode == "huge":
        sys.stdout.write("x" * (3 * 1024 * 1024))
        sys.stdout.flush()
        return 0
    if mode == "prose_json":
        text = 'Sure, here it is:\n{"title": "Plan", "steps": [1, 2]}\nAnything else?'
    if mode == "bad_json":
        text = "I cannot produce JSON today."
    if cli == "gemini" and state.get("signed_in") is False:
        # No sign-in command: this call signs in first, on the plan's way only.
        if os.environ.get("GOOGLE_GENAI_USE_GCA") != "true" or login(
            cli, state, state_file, out=sys.stderr
        ):
            mode = "signed_out"
    if cli == "grok":
        if state.get("signed_in") is False:
            mode = "signed_out"
        return grok(args, mode, text, stdin, state.get("grok_stdin", "read"))
    return {"claude": claude, "codex": codex, "gemini": gemini}[cli](args, mode, text)


def login(cli: str, state: dict, state_file: Path, *, out) -> int:
    """The client's own sign-in: a link (as when no browser opened), then a wait."""
    print("Opening your browser to sign in…", file=out, flush=True)
    url = state.get("login_url") or LOGIN_URLS[cli]
    print(f"If the browser didn't open, visit: \x1b[4m{url}\x1b[0m", file=out, flush=True)
    how = state.get("login", "ok")
    if how == "hang":
        time.sleep(120)
        return 1
    if how == "fail":
        print("Sign-in did not finish.", file=out, flush=True)
        return 1
    time.sleep(float(state.get("login_delay", 0.2)))
    _set(state_file, signed_in=True)
    print("Signed in.", file=out, flush=True)
    return 0


def npm(args: list[str], state: dict, state_file: Path) -> int:
    pkg = args[-1]
    if args[:1] != ["install"] or "--prefix" not in args or pkg not in PACKAGES:
        print("npm ERR! usage", file=sys.stderr)
        return 1
    if state.get("npm", "ok") == "fail":
        print("npm ERR! 503 Service Unavailable", file=sys.stderr)
        return 1
    bin_dir = Path(args[args.index("--prefix") + 1]) / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    wrapper(bin_dir / PACKAGES[pkg], PACKAGES[pkg], state_file)
    print("added 1 package in 0.1s")
    return 0


def wrapper(path: Path, cli: str, state_file: Path) -> None:
    path.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -I "{Path(__file__).resolve()}" '
        f'{cli} "{state_file}" "$@"\n'
    )
    path.chmod(0o755)


def claude(args, mode, text) -> int:
    usage = {"input_tokens": 11, "cache_creation_input_tokens": 0,
             "cache_read_input_tokens": 2, "output_tokens": 3}  # fmt: skip
    env = {"type": "result", "subtype": "success", "is_error": False, "result": text,
           "usage": usage, "modelUsage": {"claude-sonnet-4-5": {"inputTokens": 11}},
           "total_cost_usd": 0.0123, "num_turns": 1}  # fmt: skip
    if mode == "signed_out":
        env.update(is_error=True, result="Not logged in · Please run /login")
        print(json.dumps(env))
        return 1
    if mode == "error":
        env.update(is_error=True, result=f"API Error: 500 upstream said Bearer {LEAK}")
        print(json.dumps(env))
        return 1
    print(json.dumps(env))
    return 0


def codex(args, mode, text) -> int:
    out = args[args.index("-o") + 1]
    print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
    print(json.dumps({"type": "turn.started"}))
    if mode in ("signed_out", "error"):
        msg = "unexpected status 401 Unauthorized" if mode == "signed_out" else f"boom {LEAK}"
        print(json.dumps({"type": "error", "message": msg}))
        print(json.dumps({"type": "turn.failed", "error": {"message": msg}}))
        return 1
    print(json.dumps({"type": "item.completed",
                      "item": {"id": "i1", "type": "agent_message", "text": text}}))  # fmt: skip
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 13, "output_tokens": 4}}))
    Path(out).write_text(text)
    return 0


def gemini(args, mode, text) -> int:
    if mode in ("signed_out", "error"):
        code = 41 if mode == "signed_out" else 1
        msg = "Invalid auth method selected." if mode == "signed_out" else f"quota {LEAK}"
        print(json.dumps({"session_id": "s", "error": {"type": "Error", "message": msg,
                                                       "code": code}}, indent=2), file=sys.stderr)  # fmt: skip
        return code
    tokens = {"input": 9, "prompt": 9, "candidates": 2, "total": 11}
    print(json.dumps({"session_id": "s", "response": text,
                      "stats": {"models": {"gemini-2.5-flash": {"tokens": tokens}}}}, indent=2))  # fmt: skip
    return 0


def grok(args, mode, text, stdin, how) -> int:
    if mode == "signed_out":
        print("Error: not logged in. Run `grok login` to sign in.", file=sys.stderr)
        return 1
    if mode == "error":
        print(f"Error: upstream 500 (key {LEAK})", file=sys.stderr)
        return 1
    # "read": the request on stdin reaches the model; "ignored": only the -p line does.
    m = re.search(r"code and nothing else: (\w+)", stdin) if how == "read" else None
    print(m.group(1) if m else text)
    return 0


# --- for tests ---------------------------------------------------------------------


class FakeCli:
    def __init__(self, root: Path):
        self.root = root
        self.bin = root / "bin"
        self.state_file = root / "state.json"

    def state(self, **kw) -> FakeCli:
        cur = json.loads(self.state_file.read_text()) if self.state_file.exists() else {}
        cur.update(kw)
        self.state_file.write_text(json.dumps(cur))
        self._wrappers(cur.get("missing", []))
        from backend import llm_cli

        llm_cli.forget()
        return self

    def _wrappers(self, missing) -> None:
        self.bin.mkdir(exist_ok=True)
        for cli in (*VERSIONS, "npm"):
            w = self.bin / cli
            if cli in missing:
                w.unlink(missing_ok=True)
                continue
            wrapper(w, cli, self.state_file)

    def calls(self, *, headless_only: bool = True) -> list[dict]:
        """Every run; ``headless_only`` keeps the model calls (no version or
        login checks, sign-ins or package installs)."""
        p = self.root / "calls.jsonl"
        rows = [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []
        if headless_only:
            rows = [r for r in rows if not _is_version(r["cli"], r["argv"]) and r["cli"] != "npm"
                    and not _is_login(r["cli"], r["argv"])
                    and r["argv"][:2] not in (["auth", "status"], ["login", "status"])]  # fmt: skip
        return rows

    def logins(self) -> list[dict]:
        return [r for r in self.calls(headless_only=False) if _is_login(r["cli"], r["argv"])]


def install(tmp_path: Path, monkeypatch, **state) -> FakeCli:
    from backend import llm_cli

    fake = FakeCli(tmp_path)
    fake.state(**state)
    monkeypatch.setattr(llm_cli, "search_path", str(fake.bin))
    llm_cli.forget()
    return fake


if __name__ == "__main__":
    sys.exit(main())
