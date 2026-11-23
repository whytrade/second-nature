"""Vendor coding CLIs as model providers — the operator's plan, never its credentials.

The harness does not read, copy or store a plan's login. It runs the vendor's
own official client, signed in on this machine, in its headless mode: one
request → one subprocess → one answer. Every call is text in, text out: the
CLI's tools/permissions are switched off, it runs in an empty temporary
directory, the prompt travels on stdin, and the child sees only an allowlisted
environment (``runner.child_env``).

The client is found on PATH, or in the folder the app owns for it
(``DATA_DIR/clients/<key>``), where Log in sets up the vendor's own package
when it is missing (``login.py``, which also runs the client's own sign-in).

Registry: ``ADAPTERS`` (one module per CLI). ``detect()`` is what the
Connections screen reads; ``call()`` is what ``llm.CliProvider`` uses.
Gate: ``settings.plan_cli_allowed`` (ALLOW_PLAN_CLI), checked by callers.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..config import settings
from . import claude, codex, gemini, grok, runner
from .base import Adapter, Parsed, version_of

ADAPTERS: dict[str, Adapter] = {
    a.key: a for a in (claude.ADAPTER, codex.ADAPTER, gemini.ADAPTER, grok.ADAPTER)
}
BY_PROVIDER: dict[str, Adapter] = {a.provider: a for a in ADAPTERS.values()}

# Tests point this at the fake CLI's folder. Under APP_ENV=test with it unset no
# CLI (and no package runner) is ever found, so the suite can never reach a
# real, signed-in client.
search_path: str | None = None
DETECT_TTL = 30.0
PROBE_TIMEOUT = 8.0


class CliError(RuntimeError):
    pass


class SignedOut(CliError):
    pass


class Stopped(CliError):
    pass


def get_adapter(key: str) -> Adapter:
    try:
        return ADAPTERS[key]
    except KeyError:
        raise CliError(f"unknown CLI {key!r} ({'|'.join(ADAPTERS)})") from None


def best_model(key: str) -> str:
    """The strongest model the adapter lists ("" = the client's own default)."""
    a = get_adapter(key)
    return a.models[0] if a.models else ""


def own_dir(a: Adapter) -> Path:
    """The folder the app owns for this client (Log in sets it up there)."""
    return Path(settings.data_dir).resolve() / "clients" / a.key


def which(a: Adapter) -> str | None:
    if search_path is None and settings.app_env == "test":
        return None
    return shutil.which(a.binary, path=search_path) or shutil.which(
        a.binary, path=str(own_dir(a) / "node_modules" / ".bin")
    )


def package_runner() -> str | None:
    """The package runner that sets a missing client up (None = this machine has none)."""
    if search_path is None and settings.app_env == "test":
        return None
    return shutil.which("npm", path=search_path)


def _env(a: Adapter) -> dict[str, str]:
    return runner.child_env(a.passthrough, a.set_env)


# --- detection ------------------------------------------------------------------

_cache: tuple[float, dict] | None = None
_lock = threading.Lock()


def _probe(argv: list[str], a: Adapter) -> runner.Completed | None:
    with tempfile.TemporaryDirectory(prefix="sn-cli-") as cwd:
        try:
            return runner.run(
                argv, stdin="", cwd=cwd, env=_env(a), timeout=PROBE_TIMEOUT, max_stdout=64 * 1024
            )
        except (OSError, runner.CliTimeout, runner.CliOverflow):
            return None


def _status(a: Adapter, exe: str) -> tuple[bool | None, str | None]:
    """The client's own local login check, once: (signed in, the plan it reports)."""
    st = a.status_argv(exe)
    if not st:
        return None, None
    done = _probe(st, a)
    if not done:
        return None, None
    return a.status(done), a.plan(done)


def signed_in(a: Adapter, exe: str) -> bool | None:
    """The client's own local login check; no model call. None = it has none
    (or it did not say)."""
    return _status(a, exe)[0]


def _detect_one(a: Adapter) -> dict:
    exe = which(a)
    info = {"key": a.key, "binary": a.binary, "installed": bool(exe), "version": None,
            "signed_in": None, "plan": None, "path": exe, "models": list(a.models)}  # fmt: skip
    if not exe:
        info["signed_in"] = False
        return info
    v = _probe(a.version_argv(exe), a)
    info["version"] = version_of(v.stdout or v.stderr) if v else None
    info["signed_in"], plan = _status(a, exe)
    info["plan"] = plan if info["signed_in"] else None
    return info


def detect(refresh: bool = False) -> dict[str, dict]:
    """``{key: {binary, installed, version, signed_in, plan, path, models}}`` — for
    the server; the page gets ``login.plans()``. ``signed_in`` None = the CLI
    has no local check (only a real call would tell).
    Cached ~30 s; no model call is ever made here."""
    global _cache
    with _lock:
        if not refresh and _cache and time.monotonic() - _cache[0] < DETECT_TTL:
            return _cache[1]
    with ThreadPoolExecutor(max_workers=len(ADAPTERS)) as pool:
        found = dict(zip(ADAPTERS, pool.map(_detect_one, ADAPTERS.values()), strict=True))
    with _lock:
        _cache = (time.monotonic(), found)
    return found


def forget() -> None:
    global _cache
    with _lock:
        _cache = None


# --- one call -------------------------------------------------------------------

_TOKENISH = re.compile(
    r"(?i)(bearer\s+)\S+"
    r"|\b(?:sk|pk|rk|ghp|gho|xox[abp]|ya29|AIza)[-_A-Za-z0-9.]{8,}"
    r"|\beyJ[-_A-Za-z0-9]+\.[-_A-Za-z0-9]+\.[-_A-Za-z0-9]+"
    r"|\b[A-Za-z0-9+/_\-]{32,}={0,2}"
)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text or "")


def redact(text: str, limit: int = 400) -> str:
    text = strip_ansi(text)
    text = _TOKENISH.sub(lambda m: (m.group(1) or "") + "••••", text)
    return " ".join(text.split())[:limit]


SIGN_IN_HINT = "Log in under Settings → Connections"
# When each client last answered a real call (monotonic): for a client with no
# local login check, an answer is the only proof it is signed in.
_answered: dict[str, float] = {}


def answered(key: str) -> bool:
    return key in _answered


def call(
    key: str,
    prompt: str,
    *,
    model: str = "",
    timeout: float | None = None,
    stop: runner.Stop | None = None,
) -> Parsed:
    """Run the CLI once. Raises CliError (SignedOut, Stopped) with a redacted,
    human message."""
    a = get_adapter(key)
    exe = which(a)
    if not exe:
        raise CliError(f"{a.binary} is not set up on this server: {SIGN_IN_HINT}")
    limit = float(timeout or settings.plan_cli_timeout)
    with tempfile.TemporaryDirectory(prefix="sn-cli-") as base:
        work, ctl = os.path.join(base, "work"), os.path.join(base, "ctl")
        os.mkdir(work, 0o700)
        os.mkdir(ctl, 0o700)
        a.prepare(ctl)
        argv = a.argv(exe, model=model, work=work, ctl=ctl)
        try:
            done = runner.run(argv, stdin=prompt, cwd=work, env=_env(a), timeout=limit, stop=stop)
        except runner.CliTimeout:
            raise CliError(f"{a.binary} did not answer within {int(limit)} s") from None
        except runner.CliStopped:
            raise Stopped(f"{a.binary} was stopped") from None
        except runner.CliOverflow:
            raise CliError(
                f"{a.binary} wrote more than {runner.MAX_STDOUT // 1024 // 1024} MB; stopped"
            ) from None
        except OSError as e:
            raise CliError(f"{a.binary} could not start: {redact(str(e))}") from None
        out = a.parse(done, ctl)
    if out.signed_out:
        forget()
        _answered.pop(key, None)
        raise SignedOut(f"{a.binary} is not signed in on this server: {SIGN_IN_HINT}")
    if out.error is not None:
        raise CliError(f"{a.binary} failed (exit {done.code}): {redact(out.error)}")
    if not out.text.strip():
        raise CliError(f"{a.binary} returned no text")
    _answered[key] = time.monotonic()
    return out
