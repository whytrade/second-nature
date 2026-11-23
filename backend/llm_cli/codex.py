"""Adapter: the coding CLI of the provider tile ``openai`` (binary ``codex``).

Checked against ``codex exec --help`` / ``codex login --help`` (codex-cli
0.171.0): ``exec`` (non-interactive), ``-`` = instructions from stdin,
``--json`` (JSONL events), ``-o/--output-last-message <file>``, ``-m``,
``-s read-only``, ``-C <dir>``, ``--skip-git-repo-check``, ``--ephemeral``,
``--ignore-user-config`` (auth still read from CODEX_HOME), ``--ignore-rules``,
``--strict-config`` (unknown keys/features are an error, so nothing below can
silently stop applying), ``--color never``, ``--disable <feature>``,
``-c key=value``. ``approval_policy`` / ``web_search`` were accepted by
``--strict-config``; every ``--disable`` name is listed by ``codex features
list``. The resulting request to a local stand-in endpoint carried no shell,
browser, image or app tools. ``codex login status``: exit 0 signed in, exit 1
"Not logged in" (observed). Usage from ``turn.completed`` (observed).
"""

from __future__ import annotations

import json
import os

from .base import Adapter, Parsed, as_int
from .runner import Completed

# Every tool family that could act on the machine or the network is switched off.
DISABLED = (
    "shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use",
    "browser_use_external", "in_app_browser", "computer_use", "image_generation",
    "view_image", "tool_suggest", "skill_mcp_dependency_install", "multi_agent",
    "goals", "sleep_tool",
)  # fmt: skip
LAST = "last-message.txt"


class CodexAdapter(Adapter):
    def argv(self, exe: str, *, model: str, work: str, ctl: str) -> list[str]:
        out = [
            exe, "exec", "--json", "--color", "never",
            "--strict-config", "--ignore-user-config", "--ignore-rules",
            "--ephemeral", "--skip-git-repo-check",
            "-s", "read-only",
            "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
        ]  # fmt: skip
        for f in DISABLED:
            out += ["--disable", f]
        out += ["-C", work, "-o", os.path.join(ctl, LAST)]
        if model:
            out += ["-m", model]
        return [*out, "-"]

    def status_argv(self, exe: str) -> list[str] | None:
        return [exe, "login", "status"]

    def login_argv(self, exe: str) -> list[str] | None:
        return [exe, "login"]

    def status(self, done: Completed) -> bool | None:
        if done.code == 0:
            return True
        if "not logged in" in (done.stdout + done.stderr).lower():
            return False
        return None

    def parse(self, done: Completed, ctl: str) -> Parsed:
        events = []
        for line in done.stdout.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        text, usage, errors, failed = "", None, [], None
        for e in events:
            t = e.get("type")
            item = e.get("item") if isinstance(e.get("item"), dict) else {}
            if t == "item.completed" and item.get("type") == "agent_message":
                text = str(item.get("text") or "")
            elif t == "turn.completed" and isinstance(e.get("usage"), dict):
                usage = e["usage"]
            elif t == "turn.failed":
                err = e.get("error")
                failed = (err.get("message") if isinstance(err, dict) else err) or "turn failed"
            elif t == "error" and e.get("message"):
                errors.append(str(e["message"]))
        try:
            with open(os.path.join(ctl, LAST), encoding="utf-8") as f:
                text = f.read() or text
        except OSError:
            pass
        if done.code != 0 or failed:
            msg = failed or (errors[-1] if errors else "") or done.stderr.strip()[-600:]
            return Parsed(error=msg or f"exit {done.code}", signed_out=_signed_out(msg))
        return Parsed(
            text=text.strip(),
            tokens_in=as_int(usage.get("input_tokens")) if usage else None,
            tokens_out=as_int(usage.get("output_tokens")) if usage else None,
        )


def _signed_out(msg: str) -> bool:
    m = msg.lower()
    return "not logged in" in m or "401" in m or "unauthorized" in m


ADAPTER = CodexAdapter(
    key="codex",
    binary="codex",
    provider="openai",
    package="@openai/codex",
    login_hosts=("auth.openai.com",),
    passthrough=("CODEX_HOME",),
)
