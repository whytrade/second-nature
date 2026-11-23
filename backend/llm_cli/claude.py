"""Adapter: the coding CLI of the provider tile ``anthropic`` (binary ``claude``).

Checked against ``claude --help`` / ``claude auth status --help`` (2.1.330):
``-p/--print`` (headless), ``--output-format json`` (one result object),
``--tools ""`` (no built-in tools), ``--permission-mode dontAsk`` +
``--permission-prompts none`` (anything that would prompt is denied),
``--restricted`` (no code-running tools, user/project settings ignored),
``--strict-mcp-config`` (with no ``--mcp-config``: no MCP servers),
``--no-session-persistence``, ``--disable-slash-commands``, ``--system-prompt``,
``--model``. Not ``--bare``: it refuses the plan's sign-in by design.
The prompt goes on stdin; the result envelope (``type/subtype/is_error/result/
usage/modelUsage``) and "tools: none" were observed against a local stand-in
endpoint, never a real model.
"""

from __future__ import annotations

from .base import Adapter, Parsed, as_int, first_json, plan_label
from .runner import Completed

# Constant, harness-authored: the request itself (untrusted) only ever travels on stdin.
SYSTEM = "You answer the request given on standard input. Reply with text only; use no tools."


class ClaudeAdapter(Adapter):
    def argv(self, exe: str, *, model: str, work: str, ctl: str) -> list[str]:
        out = [
            exe, "-p", "--output-format", "json",
            "--tools", "",
            "--permission-mode", "dontAsk", "--permission-prompts", "none",
            "--restricted", "--strict-mcp-config",
            "--no-session-persistence", "--disable-slash-commands",
            "--system-prompt", SYSTEM,
        ]  # fmt: skip
        if model:
            out += ["--model", model]
        return out

    def status_argv(self, exe: str) -> list[str] | None:
        return [exe, "auth", "status", "--json"]

    def login_argv(self, exe: str) -> list[str] | None:
        return [exe, "auth", "login"]

    def status(self, done: Completed) -> bool | None:
        j = first_json(done.stdout)
        if isinstance(j, dict) and isinstance(j.get("loggedIn"), bool):
            return j["loggedIn"]
        return None

    def plan(self, done: Completed) -> str | None:
        # ``auth status --json`` carries ``subscriptionType`` for a plan sign-in
        # (``authMethod: claude.ai``; seen in 2.1.206's own source). Its other
        # account fields (email, organisation) are never read.
        j = first_json(done.stdout)
        if not isinstance(j, dict) or j.get("loggedIn") is not True:
            return None
        if j.get("authMethod") != "claude.ai":
            return None
        return plan_label(j.get("subscriptionType"))

    def parse(self, done: Completed, ctl: str) -> Parsed:
        env = first_json(done.stdout)
        if not isinstance(env, dict) or env.get("type") != "result":
            msg = (done.stderr or done.stdout).strip()
            return Parsed(error=msg or f"exit {done.code}", signed_out=_signed_out(msg))
        text = env.get("result") if isinstance(env.get("result"), str) else ""
        if env.get("is_error") or env.get("subtype") != "success" or done.code != 0:
            errs = env.get("errors") if isinstance(env.get("errors"), list) else []
            msg = text or "; ".join(str(e) for e in errs) or done.stderr.strip() or "error"
            return Parsed(error=msg, signed_out=_signed_out(msg))
        usage = env.get("usage") if isinstance(env.get("usage"), dict) else {}
        tin = sum(
            as_int(usage.get(k))
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        models = env.get("modelUsage") if isinstance(env.get("modelUsage"), dict) else {}
        return Parsed(
            text=text,
            tokens_in=tin if usage else None,
            tokens_out=as_int(usage.get("output_tokens")) if usage else None,
            model=next(iter(models), ""),
        )


def _signed_out(msg: str) -> bool:
    m = msg.lower()
    return "not logged in" in m or "/login" in m or "invalid api key" in m


ADAPTER = ClaudeAdapter(
    key="claude",
    binary="claude",
    provider="anthropic",
    package="@anthropic-ai/claude-code",
    models=("opus", "sonnet"),
    login_hosts=("claude.ai", "claude.com", "console.anthropic.com", "platform.claude.com"),
    passthrough=("CLAUDE_CONFIG_DIR",),
)
