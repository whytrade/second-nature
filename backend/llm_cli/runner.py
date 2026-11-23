"""One CLI call: list args (no shell), the prompt on stdin (never argv), a
scrubbed environment, an empty temporary working directory, a hard timeout and
a capped output. Nothing here knows which vendor it runs."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

MAX_STDOUT = 2 * 1024 * 1024  # a text answer never needs more; past it the call is stopped
MAX_STDERR = 64 * 1024  # kept for the error message; the rest is drained and dropped

# What every vendor CLI needs to find its own install, its own login and the
# network: home, path, locale, XDG dirs, proxy + CA settings. Nothing else of
# the harness's environment (DATABASE_URL, LLM_API_KEY, SMTP_URL, bot tokens…)
# reaches the child.
BASE_ENV = (
    "HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
    "ALL_PROXY", "all_proxy", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
)  # fmt: skip


def child_env(passthrough: Iterable[str] = (), set_env: dict[str, str] | None = None) -> dict:
    """Allowlist only: BASE_ENV + the CLI's own config-dir variables."""
    env = {k: os.environ[k] for k in (*BASE_ENV, *passthrough) if os.environ.get(k)}
    env.update({"NO_COLOR": "1", "TERM": "dumb"})
    env.update(set_env or {})
    return env


class CliTimeout(Exception):
    pass


class CliOverflow(Exception):
    pass


class CliStopped(Exception):
    pass


class Stop(Protocol):
    """Anything with ``is_set()`` (a ``threading.Event``, a sign-in job): once
    it says yes the child and its group are killed."""

    def is_set(self) -> bool: ...


@dataclass
class Completed:
    code: int
    stdout: str
    stderr: str
    duration_ms: int


def kill_group(proc: subprocess.Popen) -> None:
    # The CLIs are node/native launchers that may spawn children: kill the group.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run(
    argv: list[str],
    *,
    stdin: str,
    cwd: str,
    env: dict[str, str],
    timeout: float,
    max_stdout: int = MAX_STDOUT,
    stop: Stop | None = None,
) -> Completed:
    """Run once. Raises CliTimeout, CliOverflow, CliStopped (``stop`` said
    yes), or OSError (not installed)."""
    t0 = time.monotonic()
    proc = subprocess.Popen(  # noqa: S603 — list args, no shell, absolute exe
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )
    out, err = bytearray(), bytearray()
    overflow = threading.Event()

    def pump(stream, buf: bytearray, limit: int, stop: bool) -> None:
        while chunk := stream.read1(65536):
            room = limit - len(buf)
            if len(chunk) > room:
                buf.extend(chunk[: max(room, 0)])
                if stop:
                    overflow.set()
                    kill_group(proc)
                    return
                continue  # stderr: keep draining so the child never blocks
            buf.extend(chunk)

    def feed() -> None:
        try:
            proc.stdin.write(stdin.encode("utf-8"))
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    threads = [
        threading.Thread(target=feed, daemon=True),
        threading.Thread(target=pump, args=(proc.stdout, out, max_stdout, True), daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, err, MAX_STDERR, False), daemon=True),
    ]
    for t in threads:
        t.start()
    timed_out = stopped = False
    deadline = t0 + timeout
    while proc.poll() is None:
        left = deadline - time.monotonic()
        if left <= 0:
            timed_out = True
            break
        if stop is not None and stop.is_set():
            stopped = True
            break
        try:
            proc.wait(timeout=min(left, 0.25) if stop is not None else left)
        except subprocess.TimeoutExpired:
            pass
    if timed_out or stopped:
        kill_group(proc)
        proc.wait()
    kill_group(proc)  # anything the CLI left running in its group goes with it
    for t in threads:
        t.join(timeout=5)
    if timed_out:
        raise CliTimeout(timeout)
    if stopped:
        raise CliStopped()
    if overflow.is_set():
        raise CliOverflow(max_stdout)
    return Completed(
        code=proc.returncode,
        stdout=out.decode("utf-8", "replace"),
        stderr=err.decode("utf-8", "replace"),
        duration_ms=int((time.monotonic() - t0) * 1000),
    )
