"""Adapter: the coding CLI of the provider tile ``xai`` (binary ``grok``).

Read from the vendor's own docs only (docs.x.ai/build/cli/reference,
…/cli/headless-scripting, …/enterprise, …/features/sandbox; 25 Nov 2026); no
client was run here and no ``--help`` was read. ``-p/--single <PROMPT>``
(headless), ``--output-format plain``, ``--tools <LIST>`` (built-in tools
allowed; empty = none, assumed), ``--permission-mode dontAsk`` (anything
without an allow rule is denied), ``--sandbox strict`` (reads: the working
folder and system paths; writes: the working folder, its own folder and temp;
child network blocked on Linux only), ``--no-subagents``, ``--no-memory``,
``--disable-web-search``, ``--no-plan``, ``--max-turns``,
``--system-prompt-override``, ``--cwd``, ``--no-auto-update``,
``--no-alt-screen``, ``-m/--model``; ``grok version``; ``grok login`` (the
browser sign-in). There is no login-status command: ``signed_in`` is known
only from an answer.

The docs give the prompt only as the ``-p`` argument and say nothing about
stdin. Untrusted text never goes on argv here: ``-p`` carries a constant line
and the request travels on stdin. That the client reads it is NOT verified, so
Log in's check asks for a code that is only on stdin (``stdin_unverified``)
and passes only when the answer carries it.
"""

from __future__ import annotations

from .base import Adapter, Parsed
from .runner import Completed

# Constant, harness-authored: the request itself (untrusted) only ever travels on stdin.
PROMPT_FLAG = "Answer the request given on standard input."
SYSTEM = "You answer the request given on standard input. Reply with text only; use no tools."


class GrokAdapter(Adapter):
    def argv(self, exe: str, *, model: str, work: str, ctl: str) -> list[str]:
        out = [
            exe, "-p", PROMPT_FLAG, "--output-format", "plain",
            "--tools", "", "--permission-mode", "dontAsk", "--sandbox", "strict",
            "--no-subagents", "--no-memory", "--disable-web-search", "--no-plan",
            "--max-turns", "1", "--system-prompt-override", SYSTEM,
            "--cwd", work, "--no-auto-update", "--no-alt-screen",
        ]  # fmt: skip
        if model:
            out += ["-m", model]
        return out

    def version_argv(self, exe: str) -> list[str]:
        return [exe, "version"]

    def login_argv(self, exe: str) -> list[str] | None:
        return [exe, "login"]

    def parse(self, done: Completed, ctl: str) -> Parsed:
        text, err = done.stdout.strip(), done.stderr.strip()
        if done.code != 0:
            msg = (err or text)[-600:] or f"exit {done.code}"
            return Parsed(error=msg, signed_out=_signed_out(msg))
        if not text and _signed_out(err):
            return Parsed(error=err[-600:], signed_out=True)
        return Parsed(text=text)


def _signed_out(msg: str) -> bool:
    # Assumed wording: the docs show no signed-out error.
    m = msg.lower()
    return any(
        s in m
        for s in ("not logged in", "not signed in", "grok login", "log in again",
                  "login required", "unauthorized", "401")
    )  # fmt: skip


ADAPTER = GrokAdapter(
    key="grok",
    binary="grok",
    provider="xai",
    package="@xai-official/grok",
    login_hosts=("auth.x.ai", "accounts.x.ai"),
    stdin_unverified=True,
)
