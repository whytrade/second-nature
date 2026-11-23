"""Adapter: the coding CLI of the provider tile ``google`` (binary ``gemini``).

Checked against ``gemini --help`` (0.70.0): ``-p/--prompt`` = headless, and
the ``-p`` text is *appended to stdin*, so the request goes on stdin and ``-p``
carries only a constant line; ``-o json``; ``-m``; ``--skip-trust`` (headless
in an untrusted folder is a fatal error otherwise — read in the bundled
source); ``--approval-mode default``; ``--admin-policy <file>`` (the highest
policy tier) with a deny-everything rule in the policy-file format the CLI
ships (``bundle/policies/*.toml``); ``-e none``. Against a local stand-in
endpoint the request carried zero tool declarations, the stdin text arrived
with the ``-p`` line after it, and the JSON envelope was ``{session_id,
response, stats.models.<m>.tokens.{prompt,candidates}}``; errors are a JSON
``{error:{type,message,code}}`` on stderr with exit 41 for auth (observed).
There is no login-status command and no sign-in command: the first call signs
in (the client opens the browser itself when it needs a sign-in), so Log in
runs that call (``login.py``) and ``signed_in`` is known only from an answer.
"""

from __future__ import annotations

import os

from .base import Adapter, Parsed, as_int, first_json
from .runner import Completed

PROMPT_FLAG = "Answer the request above."
POLICY = "deny-all.toml"
DENY_ALL = """\
[[rule]]
toolName = "*"
decision = "deny"
priority = 999
denyMessage = "Tools are off: answer in text only."

[[rule]]
toolName = "*"
mcpName = "*"
decision = "deny"
priority = 999
"""
AUTH_EXIT = 41


class GeminiAdapter(Adapter):
    def prepare(self, ctl: str) -> None:
        with open(os.path.join(ctl, POLICY), "w", encoding="utf-8") as f:
            f.write(DENY_ALL)

    def argv(self, exe: str, *, model: str, work: str, ctl: str) -> list[str]:
        out = [
            exe, "-p", PROMPT_FLAG, "-o", "json", "--skip-trust",
            "--approval-mode", "default",
            "--admin-policy", os.path.join(ctl, POLICY),
            "-e", "none",
        ]  # fmt: skip
        if model:
            out += ["-m", model]
        return out

    def parse(self, done: Completed, ctl: str) -> Parsed:
        env = first_json(done.stdout)
        if not isinstance(env, dict) or ("response" not in env and "error" not in env):
            env = first_json(done.stderr) or {}
        err = env.get("error") if isinstance(env.get("error"), dict) else None
        if done.code != 0 or err:
            msg = (err or {}).get("message") or done.stderr.strip()[-600:] or f"exit {done.code}"
            code = as_int((err or {}).get("code")) or done.code
            return Parsed(error=str(msg), signed_out=code == AUTH_EXIT)
        stats = env.get("stats") if isinstance(env.get("stats"), dict) else {}
        models = stats.get("models") if isinstance(stats.get("models"), dict) else {}
        tin = tout = 0
        for m in models.values():
            tok = m.get("tokens") if isinstance(m, dict) else None
            if isinstance(tok, dict):
                tin += as_int(tok.get("prompt"))
                tout += as_int(tok.get("candidates"))
        return Parsed(
            text=str(env.get("response") or "").strip(),
            tokens_in=tin if models else None,
            tokens_out=tout if models else None,
            model=next(iter(models), ""),
        )


ADAPTER = GeminiAdapter(
    key="gemini",
    binary="gemini",
    provider="google",
    package="@google/gemini-cli",
    models=(),  # no name written here: names go stale. The client uses its own default.
    passthrough=("GEMINI_CLI_HOME", "GOOGLE_CLOUD_PROJECT"),
    # GOOGLE_GENAI_USE_GCA: with no sign-in method chosen in its own settings,
    # the plan's way (its account sign-in) — never an API key, which the
    # allowlisted environment does not carry anyway.
    set_env={"GEMINI_CLI_NO_RELAUNCH": "true", "GOOGLE_GENAI_USE_GCA": "true"},
)
