"""Log in to a plan from the machine the app runs on: one button, one job.

A person on this machine presses Log in; one background job per client runs:

1. **Set up** — only when the client is missing. The vendor's own package
   into the folder the app owns for it: ``npm install --prefix
   DATA_DIR/clients/<key> <package>``. Constant argv (no user input), the
   official registry (the person's own npm settings are not read), the
   allowlisted environment, a time limit; nothing global, no sudo.
   ``llm_cli.which`` finds it there. No package runner on this machine →
   ``cannot_set_up``.
2. **Sign in** — the client's own sign-in command: constant argv, the same
   allowlisted environment every call gets, an empty temporary folder, stdin
   held open and empty, a time limit. The client opens this machine's browser
   on the vendor's own sign-in page; the app never sees a password or token.
   Its output is never shown: a sign-in link it prints is offered ("Open
   sign-in") only when it is https on one of the adapter's ``login_hosts``;
   anything else is dropped. While it waits, the client's local login check
   is asked every ``CHECK_EVERY`` s; a client without one is signed in when
   its sign-in ends by itself with exit 0 (and is not asked again once a
   call answered). A client without a sign-in command signs in on its first
   call (step 3, given the sign-in time limit).
3. **Check** — once signed in, ONE tiny real call through ``llm_cli.call``
   (the hardened path, unchanged) with the strongest listed model. Answered →
   ``signed_in`` and every ``on_answer`` saves the choice; not answered →
   ``not_answering``. Once per sign-in, never per poll. For a client whose
   stdin reading is unverified (``Adapter.stdin_unverified``) the request is
   a random code sent on stdin only: an answer without it is not an answer.

The job's process group is killed when its time limit passes or when nobody
has asked for its state for ``ABANDON_S`` (the page polls ``plans()``). At
most one job per client. Nothing streams.
"""

from __future__ import annotations

import atexit
import logging
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .. import llm_cli
from . import runner
from .base import Adapter

log = logging.getLogger(__name__)

SET_UP_TIMEOUT = 900.0
LOGIN_TIMEOUT = 300.0
CHECK_TIMEOUT = 90.0
CHECK_EVERY = 4.0
GRACE = 5.0  # signed in: the client may finish on its own before it is stopped
ABANDON_S = 90.0
MAX_OUTPUT = 16 * 1024  # read for a sign-in link only; never shown
PROMPT = "Reply with the word ok."
CODE_PROMPT = "Reply with this code and nothing else: {code}"
REGISTRY = "https://registry.npmjs.org/"

BUSY = ("setting_up", "signing_in", "checking")
# Kept on the row until the next Log in; any other end leaves the row as it was.
STICKY = ("not_answering", "cannot_set_up", "set_up_failed")

# (key, model, result) — result is the check call, given to the first only.
OnAnswer = Callable[[str, str, object], None]


@dataclass
class Job:
    key: str
    state: str
    callbacks: list[OnAnswer] = field(default_factory=list)
    link: str | None = None
    done: bool = False
    seen: float = field(default_factory=time.monotonic)
    _stop: threading.Event = field(default_factory=threading.Event)

    def touch(self) -> None:
        self.seen = time.monotonic()

    def stop(self) -> None:
        self._stop.set()

    def is_set(self) -> bool:
        """Stop now: asked to, or nobody is looking any more."""
        return self._stop.is_set() or time.monotonic() - self.seen > ABANDON_S


_jobs: dict[str, Job] = {}
_lock = threading.Lock()


def start(key: str, on_answer: OnAnswer | None = None) -> Job:
    """Log in to ``key`` (or join the job already under way for it)."""
    a = llm_cli.get_adapter(key)
    with _lock:
        job = _jobs.get(key)
        if job is not None and not job.done:
            job.touch()
            if on_answer is not None:
                job.callbacks.append(on_answer)
            return job
        job = Job(key=key, state="checking" if llm_cli.which(a) else "setting_up",
                  callbacks=[on_answer] if on_answer else [])  # fmt: skip
        _jobs[key] = job
    threading.Thread(target=_run, args=(job,), name=f"sn-login-{key}", daemon=True).start()
    return job


def touch() -> None:
    """The page asked: every sign-in under way stays alive."""
    for job in list(_jobs.values()):
        if not job.done:
            job.touch()


def plans() -> list[dict]:
    """One row per client: ``{key, provider, state, link, models, plan?}``. State:
    signed_in · log_in · setting_up · signing_in · checking · not_answering ·
    cannot_set_up · set_up_failed. ``plan``: the plan the client's own login
    check reports for the signed-in account (absent when it reports none).
    Local checks only (cached); no model call."""
    found = llm_cli.detect()
    rows = []
    for key, a in llm_cli.ADAPTERS.items():
        job = _jobs.get(key)
        info = found.get(key) or {}
        row = {
            "key": key,
            "provider": a.provider,
            "state": _state(key, info, job),
            "link": job.link if job is not None and job.state == "signing_in" else None,
            "models": list(a.models),
        }
        if row["state"] == "signed_in" and info.get("plan"):
            row["plan"] = info["plan"]
        rows.append(row)
    return rows


def _state(key: str, found: dict, job: Job | None) -> str:
    if job is not None and job.state in BUSY:
        return job.state
    status = found.get("signed_in")
    if status is None and found.get("installed"):
        status = True if llm_cli.answered(key) else None
    if job is not None and job.state in STICKY:
        if job.state == "not_answering" and status is not False:
            return job.state
        if job.state != "not_answering" and not found.get("installed"):
            return job.state
    return "signed_in" if status else "log_in"


def stop_all(wait: float = 10.0) -> None:
    """Stop every job and forget them (tests; shutdown)."""
    with _lock:
        jobs = list(_jobs.values())
        _jobs.clear()
    for job in jobs:
        job.stop()
    end = time.monotonic() + wait
    while any(not j.done for j in jobs) and time.monotonic() < end:
        time.sleep(0.05)


# A server that stops (or reloads) takes any sign-in under way with it.
atexit.register(stop_all, 3.0)


# --- the job ----------------------------------------------------------------------


def _run(job: Job) -> None:
    a = llm_cli.ADAPTERS[job.key]
    try:
        exe = llm_cli.which(a)
        if not exe:
            job.state = "setting_up"
            exe = _set_up(job, a)
            if exe is None:
                return
        if a.login_argv(exe) is None:
            # No sign-in command: the first call signs in (and is the check).
            job.state = "checking" if llm_cli.answered(a.key) else "signing_in"
            _check(job, a, timeout=LOGIN_TIMEOUT, signs_in=True)
            return
        # No local check: an answer in this process is the only word that it is signed in.
        known = llm_cli.answered(a.key) if a.status_argv(exe) is None else False
        if not known and llm_cli.signed_in(a, exe) is not True:
            job.state = "signing_in"
            if not _sign_in(job, a, exe):
                job.state = "stopped" if job.is_set() else "not_signed_in"
                return
        job.state = "checking"
        _check(job, a, timeout=CHECK_TIMEOUT, signs_in=False)
    except Exception:  # noqa: BLE001 — a failed job is a row, never a crash
        log.exception("log in to %s failed", job.key)
        job.state = "not_signed_in"
    finally:
        job.link = None
        llm_cli.forget()
        job.done = True


def _set_up(job: Job, a: Adapter) -> str | None:
    npm = llm_cli.package_runner()
    if not npm:
        job.state = "cannot_set_up"
        return None
    dest = llm_cli.own_dir(a)
    dest.mkdir(parents=True, exist_ok=True)
    # An empty settings file in place of the person's own: the official
    # registry, whatever another config names.
    rc = dest.parent / "npmrc"
    rc.write_text("")
    env = runner.child_env(set_env={
        "npm_config_userconfig": str(rc), "npm_config_globalconfig": str(rc),
        "npm_config_registry": REGISTRY, "npm_config_audit": "false",
        "npm_config_fund": "false", "npm_config_update_notifier": "false",
        "npm_config_loglevel": "error",
    })  # fmt: skip
    argv = [npm, "install", "--prefix", str(dest), a.package]
    try:
        done = runner.run(argv, stdin="", cwd=str(dest), env=env, timeout=SET_UP_TIMEOUT, stop=job)
    except runner.CliStopped:
        job.state = "stopped"
        return None
    except (runner.CliTimeout, runner.CliOverflow, OSError):
        job.state = "set_up_failed"
        return None
    llm_cli.forget()
    exe = llm_cli.which(a)
    if done.code != 0 or not exe:
        log.warning("setting up %s failed: exit %s", a.key, done.code)
        job.state = "set_up_failed"
        return None
    return exe


def _sign_in(job: Job, a: Adapter, exe: str) -> bool:
    """Run the client's own sign-in until it ends, the local check says signed
    in, its time limit passes, or nobody is looking. True = signed in."""
    argv = a.login_argv(exe) or []
    seen = bytearray()
    with tempfile.TemporaryDirectory(prefix="sn-login-") as cwd:
        proc = subprocess.Popen(  # noqa: S603 — constant argv, no shell, absolute exe
            argv,
            stdin=subprocess.PIPE,  # held open, never written: no pasted code is waited on as EOF
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            env=runner.child_env(a.passthrough, a.set_env),
            start_new_session=True,
        )

        def pump() -> None:
            while chunk := proc.stdout.read1(4096):
                room = MAX_OUTPUT - len(seen)
                if room > 0:
                    seen.extend(chunk[:room])
                    if job.link is None:
                        job.link = sign_in_link(a, seen.decode("utf-8", "replace"))

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        deadline = time.monotonic() + LOGIN_TIMEOUT
        check_at = time.monotonic() + CHECK_EVERY
        signed = False
        ended: int | None = None  # the client's own exit code, when it ended by itself
        try:
            while proc.poll() is None and not job.is_set() and time.monotonic() < deadline:
                if time.monotonic() >= check_at:
                    if llm_cli.signed_in(a, exe) is True:
                        signed = True
                        try:
                            proc.wait(timeout=GRACE)
                        except subprocess.TimeoutExpired:
                            pass
                        break
                    check_at = time.monotonic() + CHECK_EVERY
                time.sleep(0.2)
            ended = proc.poll()
        finally:
            runner.kill_group(proc)  # the client and anything it started
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.wait()
            reader.join(timeout=2)
    if job.is_set():
        return False
    if a.status_argv(exe) is None:
        # No local check: the client's own sign-in finishing cleanly is the only word.
        return ended == 0
    return signed or llm_cli.signed_in(a, exe) is True


def _check(job: Job, a: Adapter, *, timeout: float, signs_in: bool) -> None:
    from ..llm import LLMResult  # noqa: PLC0415

    model = llm_cli.best_model(a.key)
    code = secrets.token_hex(4) if a.stdin_unverified else ""
    prompt = CODE_PROMPT.format(code=code) if code else PROMPT
    t0 = time.monotonic()
    try:
        out = llm_cli.call(a.key, prompt, model=model, timeout=timeout, stop=job)
    except llm_cli.Stopped:
        job.state = "stopped"
        return
    except llm_cli.SignedOut:
        job.state = "not_signed_in" if signs_in else "not_answering"
        return
    except llm_cli.CliError as e:
        log.warning("log in to %s: the check did not answer: %s", a.key, e)
        job.state = "not_answering"
        return
    if code and code not in out.text:
        # It answered something, but not the request it was given on stdin.
        log.warning("log in to %s: the answer did not carry the request sent on stdin", a.key)
        llm_cli._answered.pop(a.key, None)
        job.state = "not_answering"
        return
    result = LLMResult(
        text="", model=out.model or model or a.key, tokens_in=out.tokens_in or 0,
        tokens_out=out.tokens_out or 0, app="connection_test",
        duration_ms=int((time.monotonic() - t0) * 1000), cost_micros=0, billing="plan",
    )  # fmt: skip
    for i, cb in enumerate(job.callbacks):
        try:
            cb(a.key, model, result if i == 0 else None)
        except Exception:  # noqa: BLE001 — one workspace's save never fails the sign-in
            log.exception("saving the plan for a workspace failed")
    job.state = "signed_in"


_URL = re.compile(r"https://[^\s\"'<>`\\]+")


def sign_in_link(a: Adapter, text: str) -> str | None:
    """The first https link in ``text`` whose host is exactly one of the
    adapter's sign-in hosts (no port, no user part); None otherwise."""
    for m in _URL.finditer(llm_cli.strip_ansi(text)):
        url = m.group(0).rstrip(".,;:)]}")
        if len(url) > 4096:
            continue
        try:
            u = urlsplit(url)
            host = u.hostname
        except ValueError:
            continue
        if u.scheme == "https" and host in a.login_hosts and u.netloc == host:
            return url
    return None
