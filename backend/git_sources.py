"""Git sources: a repository brought in by pasting its address, kept in step by the host.

The workspace owner drops or pastes a repository's address, or a folder that is
a repository, on the smart drop (setup or Files → Add): see "addresses in what
was dropped or pasted" below.
The host keeps its own shallow clone and takes the tracked files in by the
path a linked folder's files come in by (``folder_links.take_in``: the same
ignore rules, the same file limit with the most relevant first and a count of
what was left out, a changed file replacing the stored content, a file no
longer there marked gone and kept). A git source is a row of ``folder_links``
with ``kind = 'git'``: no token, nothing running on another computer.

Pulling:

* the first pull runs right after the source is added, off the request (the
  screen polls); after that a source is pulled only when it is about to be
  used: a task of its project is starting (``refresh``). Never on a clock: a
  workspace nobody is working in runs no git at all. A pull does no more
  than ``git ls-remote`` when the remote head has not moved;
* ``next_pull_at`` is "a pull is wanted" (NULL = not wanted); moving it
  forward is the claim: one pull per source at a time;
* unlinking stops it: a pull in flight is killed and the clone is removed
  (files already brought in stay).

The address (``parse_address``, a pure function): ``https://``, ``ssh://`` or
the scp-like ``user@host:path``; nothing else — no ``file://``, local paths,
``ext::`` or any other transport, no leading "-", no credentials, no control
characters, at most 500 characters. It is checked again before every pull.

Git itself: an argument list (never a shell) with ``--`` before the address;
``protocol.allow=never`` with only https and ssh allowed; ``--depth 1``, one
branch, no tags, no submodules; symlinks checked out as plain files (and
never followed when files are read); no hooks; no prompts of any kind
(``GIT_TERMINAL_PROMPT=0``, no askpass, ssh in batch mode, its own session so
it cannot reach a terminal); a time limit; a size ceiling on the clone; an
allowlisted environment (no database address, no keys). A private repository
works only when this computer's own git can already reach it (its ssh keys or
a stored sign-in); the app keeps no token. On a server (``APP_ENV=prod``) the
computer's sign-ins are its operator's, so git runs with none of them (an empty
home, no ssh agent or keys, no git config), follows no redirect, and never
reaches the server's own machine or private network (``guard``; link-local and
cloud metadata addresses are refused everywhere). What git says is never
shown: a failure is one plain line.

The clone: ``DATA_DIR/clones/<tenant>/<source>``, beside the workspaces'
stored files and never among them.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from . import db, folder_links, netguard, tools
from .config import settings
from .session import Role, Session

log = logging.getLogger(__name__)

MAX_ADDRESS = 500
MB = 1024 * 1024
LS_REMOTE_TIMEOUT = 60

# What a person reads when a pull did not work; git's own words are never shown.
NO_GIT = "Git isn't installed on the server"
NOT_FOUND = "Not found, or the server can't open it"
UNREACHABLE = "Can't reach it"
TOO_SLOW = "Took too long"
EMPTY = "Nothing in it yet"
COULD_NOT = "Couldn't pull it"
NOT_OPENED = "The server doesn't open that address"


def too_large() -> str:
    return f"Over {settings.git_max_mb} MB, too large to bring in"


# --- the address --------------------------------------------------------------------


class AddressRejected(ValueError):
    """An address this host will not fetch; the message says what to paste instead."""


@dataclass(frozen=True)
class Address:
    """An address that passed ``parse_address``: ``url`` is exactly what git is
    given, ``name`` what the source is called."""

    url: str
    name: str
    local: bool = False  # a file:// repository: only ever from local_repository

    @classmethod
    def local_repository(cls, path: Path) -> Address:
        """A repository on this computer, as ``file://``. For tests only: no
        input reaches it, and ``parse_address`` refuses every local path."""
        p = Path(path).resolve()
        return cls(url=p.as_uri(), name=repo_name(p.name), local=True)


_HOST = r"(?:[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9][A-Za-z0-9-]*)*|\[[0-9A-Fa-f:.]+\])"
_USER = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
_PCHAR = r"[A-Za-z0-9._~%+=:@,/-]"
_HTTPS = re.compile(
    rf"https://(?P<host>{_HOST})(?::(?P<port>[0-9]{{1,5}}))?(?P<path>/{_PCHAR}*)", re.I
)
_SSH = re.compile(
    rf"ssh://(?:(?P<user>{_USER})@)?(?P<host>{_HOST})(?::(?P<port>[0-9]{{1,5}}))?(?P<path>/{_PCHAR}*)",
    re.I,
)
# scp-like: the path never starts with "-" or ":" (an option, or "transport::")
_SCP = re.compile(
    rf"(?:(?P<user>{_USER})@)?(?P<host>{_HOST}):(?P<path>[A-Za-z0-9._~%+=@,/]{_PCHAR}*)"
)
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})|%[01][0-9A-Fa-f]|%7[Ff]")
_CTRL_OR_SPACE = re.compile(r"[\x00-\x20\x7f]")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

USE = "Paste an https:// or ssh address"


def repo_name(last: str) -> str:
    """What a source is called: the repository's own name, without ``.git``."""
    name = unquote(last or "").rstrip("/").rsplit("/", 1)[-1]
    if name.lower().endswith(".git"):
        name = name[:-4]
    return folder_links.segment(name, fallback="Repository")


def _port_ok(port: str | None) -> bool:
    return port is None or 0 < int(port) < 65536


def parse_address(raw: object) -> Address:
    """A pasted repository address, checked strictly, or ``AddressRejected``.

    Accepted: ``https://host[:port]/path``, ``ssh://[user@]host[:port]/path``
    and ``[user@]host:path``. Refused: anything else (``file://``, a local
    path, ``ext::`` and other transports, http, git://), a leading "-",
    credentials, control characters or spaces, more than 500 characters."""
    if not isinstance(raw, str):
        raise AddressRejected(USE)
    s = raw.strip()
    if not s:
        raise AddressRejected(USE)
    if len(s) > MAX_ADDRESS:
        raise AddressRejected("That address is too long")
    if _CTRL_OR_SPACE.search(s) or _BAD_ESCAPE.search(s):
        raise AddressRejected("An address has no spaces or hidden characters")
    if s.startswith("-"):
        raise AddressRejected(USE)
    if "::" in s:  # git's "<transport>::<address>"
        raise AddressRejected(USE)
    m = _SCHEME.match(s)
    if m:
        scheme = m.group(1).lower()
        rest = s[m.end() :]
        userinfo = rest.split("/", 1)[0].rpartition("@")[0]
        if scheme == "https":
            if userinfo:
                raise AddressRejected("Leave the sign-in out of the address")
            hit = _HTTPS.fullmatch("https://" + rest)
        elif scheme == "ssh":
            if ":" in userinfo:
                raise AddressRejected("Leave the sign-in out of the address")
            hit = _SSH.fullmatch("ssh://" + rest)
        else:
            raise AddressRejected(USE)
        if not hit or not _port_ok(hit.group("port")) or not hit.group("path").strip("/"):
            raise AddressRejected(USE)
        user = (hit.groupdict().get("user") or "") and f"{hit.group('user')}@"
        port = f":{hit.group('port')}" if hit.group("port") else ""
        url = f"{scheme}://{user}{hit.group('host').lower()}{port}{hit.group('path')}"
        return Address(url=url, name=repo_name(hit.group("path")))
    # no scheme: only the scp-like form; a path on a computer is refused
    if s[0] in "/.~\\" or re.match(r"[A-Za-z]:", s):  # a path, or a drive letter
        raise AddressRejected(USE)
    if "@" in s and ":" in s.rsplit("@", 1)[0]:  # user:password@host:path
        raise AddressRejected("Leave the sign-in out of the address")
    hit = _SCP.fullmatch(s)
    if not hit or not hit.group("path").strip("/"):
        raise AddressRejected(USE)
    return Address(url=s, name=repo_name(hit.group("path")))


def _address(stored: str) -> Address:
    """A stored address, checked again before each pull (the seam tests
    replace to pull a repository on this computer)."""
    return parse_address(stored)


# --- addresses in what was dropped or pasted ------------------------------------------
#
# Smart drop: nothing to choose. Pasted or dragged text is searched for addresses
# (one or many, split by commas, spaces or lines); a repository's web page counts
# when its address is unambiguous; a dropped repository folder's git config gives its
# remote. A sign-in inside an address is dropped here, never kept or shown.

MAX_TEXT = 20000
MAX_FOUND = 20  # as many as a workspace may link

# Page parts after <owner>/<repository> on a git host's web pages: cut there.
_PAGE_PARTS = frozenset(
    "tree blob blame raw commits commit compare branches tags releases issues pulls pull "
    "merge_requests wiki actions projects security pulse graphs network settings discussions "
    "milestones labels packages deployments activity stargazers watchers forks archive "
    "src find edit new".split()
)  # fmt: skip
_SPLIT = re.compile(r"[\s,;|]+")
_MD_LINK = re.compile(r"\[[^\]\n]*\]\((\S+?)\)")
_WRAP = "<>()[]{}\"'`“”‘’"
_TRAIL = ".,;:!?"


def _strip_sign_in(raw: str) -> str:
    """The address without a sign-in: ``scheme://user:secret@`` loses its user part
    (an ssh user name alone is kept: it is not a secret); https keeps no user at all."""
    m = _SCHEME.match(raw)
    if not m:
        return raw
    scheme, rest = m.group(1).lower(), raw[m.end() :]
    where, slash, path = rest.partition("/")
    user, at, host = where.rpartition("@")
    if not at:
        return raw
    if scheme == "ssh" and ":" not in user:
        return raw
    return f"{m.group(1)}://{host}{slash}{path}"


def _web_page(raw: str) -> str | None:
    """A repository's web page as its https address: query and fragment dropped,
    and the page parts after the repository (``/tree/main``, ``/-/blob/…``). None
    when the path names no repository (fewer than two parts and no ``.git``)."""
    rest = raw[len("https://") :]
    rest = re.split(r"[?#]", rest, maxsplit=1)[0]
    host, _, path = rest.partition("/")
    parts = [p for p in path.split("/") if p]
    if "-" in parts:  # "/-/" ends the repository's path on some hosts
        parts = parts[: parts.index("-")]
    dotgit = next((i for i, p in enumerate(parts) if p.lower().endswith(".git")), None)
    if dotgit is not None:
        parts = parts[: dotgit + 1]
    else:
        cut = next((i for i, p in enumerate(parts) if i >= 2 and p.lower() in _PAGE_PARTS), None)
        if cut is not None:
            parts = parts[:cut]
        if len(parts) < 2:
            return None
    return f"https://{host}/{'/'.join(parts)}"


def as_address(raw: object, *, from_text: bool = True) -> Address | None:
    """One pasted token (or a git remote, ``from_text=False``) as a checked
    address, or None. A web page of a repository becomes its address; a sign-in
    is dropped. From text the scp-like form needs a user (``git@host:…``) or a
    ``.git`` ending and a path, so ordinary words with a colon are never taken."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    while s and (s[0] in _WRAP or s[-1] in _WRAP + _TRAIL):
        s = s[1:] if s[0] in _WRAP else s[:-1]
    if not s or len(s) > MAX_ADDRESS:
        return None
    s = _strip_sign_in(s)
    if s.lower().startswith("https://"):
        page = _web_page(s)
        if page is None:
            return None
        s = page
    elif from_text and not s.lower().startswith("ssh://"):
        user, at, rest = s.rpartition("@")
        host, colon, path = (rest if at else s).partition(":")
        if not colon or "//" in s or not (at or path.lower().endswith(".git")):
            return None
        if "/" not in path.strip("/") and not path.lower().endswith(".git"):
            return None
    try:
        return parse_address(s)
    except AddressRejected:
        return None


def repo_key(url: str) -> str:
    """One repository whatever form its address takes (https or ssh, with or
    without ``.git``, any case): host and path, nothing else."""
    s = _strip_sign_in(url.strip())
    m = _SCHEME.match(s)
    if m:
        where, _, path = s[m.end() :].partition("/")
        host = where.rpartition("@")[2].split(":")[0] if not where.startswith("[") else where
    else:
        where, _, path = s.partition(":")
        host = where.rpartition("@")[2]
    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    return f"{host.lower()}/{path.rstrip('/').lower()}"


def addresses_in(text: object) -> list[Address]:
    """Every repository address in pasted or dragged text, once each, in order
    (at most ``MAX_FOUND``). Anything that is not an address is passed over."""
    if not isinstance(text, str):
        return []
    text = _MD_LINK.sub(r" \1 ", text[:MAX_TEXT])
    out: list[Address] = []
    seen: set[str] = set()
    for token in _SPLIT.split(text):
        a = as_address(token)
        if a is None or repo_key(a.url) in seen:
            continue
        seen.add(repo_key(a.url))
        out.append(a)
        if len(out) >= MAX_FOUND:
            break
    return out


_SECTION = re.compile(r'^\s*\[\s*([A-Za-z0-9.-]+)(?:\s+"((?:[^"\\]|\\.)*)")?\s*\]\s*(.*)$')
_KEY = re.compile(r"^\s*([A-Za-z][A-Za-z0-9-]*)\s*(?:=\s*(.*))?$")


def _config_value(raw: str) -> str:
    """A git config value: quotes removed, a comment (``#`` or ``;`` outside quotes) cut."""
    out, quoted, i = [], False, 0
    while i < len(raw):
        c = raw[i]
        if c == "\\" and i + 1 < len(raw):
            out.append({"n": "\n", "t": "\t", "b": "\b"}.get(raw[i + 1], raw[i + 1]))
            i += 2
            continue
        if c == '"':
            quoted = not quoted
        elif c in "#;" and not quoted:
            break
        else:
            out.append(c)
        i += 1
    return "".join(out).strip()


def remotes_of(config: object) -> list[tuple[str, str]]:
    """``(name, url)`` of each remote a git config names, in order."""
    if not isinstance(config, str):
        return []
    out: list[tuple[str, str]] = []
    remote: str | None = None
    for line in config[:MAX_TEXT].splitlines():
        sec = _SECTION.match(line)
        if sec:
            name, sub = sec.group(1).lower(), sec.group(2)
            if name == "remote" and sub is not None:
                remote = sub
            elif name.startswith("remote."):  # the old [remote.origin] form
                remote = name[len("remote.") :]
            else:
                remote = None
            line = sec.group(3)
            if not line.strip():
                continue
        if remote is None:
            continue
        kv = _KEY.match(line)
        if kv and kv.group(1).lower() == "url" and kv.group(2):
            url = _config_value(kv.group(2))
            if url and all(n != remote for n, _ in out):
                out.append((remote, url))
    return out


def remote_of(config: object) -> Address | None:
    """The address of a dropped repository folder: its ``origin`` remote (or the
    first one it names), without a sign-in, checked. None when it has no remote
    this host can pull (a local path, another transport)."""
    remotes = remotes_of(config)
    if not remotes:
        return None
    url = next((u for n, u in remotes if n == "origin"), remotes[0][1])
    return as_address(url, from_text=False)


# --- running git --------------------------------------------------------------------


class PullFailed(Exception):
    """A pull that did not work: ``said`` in plain words, ``detail`` for the log only."""

    def __init__(self, said: str, detail: str = "") -> None:
        super().__init__(said)
        self.said = said
        self.detail = detail


_KEEP_ENV = frozenset(
    "HOME PATH TMPDIR TEMP TMP USER LOGNAME USERNAME SSH_AUTH_SOCK XDG_CONFIG_HOME "
    "XDG_RUNTIME_DIR HTTP_PROXY HTTPS_PROXY NO_PROXY ALL_PROXY http_proxy https_proxy no_proxy "
    "all_proxy SSL_CERT_FILE SSL_CERT_DIR GIT_SSL_CAINFO GIT_SSL_CAPATH CURL_CA_BUNDLE "
    "SYSTEMROOT SystemRoot COMSPEC PATHEXT APPDATA LOCALAPPDATA USERPROFILE PROGRAMDATA "
    "HOMEDRIVE HOMEPATH".split()
)
_CONFIG = {
    "protocol.allow": "never",
    "protocol.https.allow": "always",
    "protocol.ssh.allow": "always",
    "core.symlinks": "false",
    "core.hooksPath": os.devnull,
    "core.fsmonitor": "false",
    "submodule.recurse": "false",
    "fetch.recurseSubmodules": "false",
    "gc.autoDetach": "false",
    "credential.interactive": "never",
    "advice.detachedHead": "false",
}
_running: dict[UUID, subprocess.Popen] = {}
_running_lock = threading.Lock()


def available() -> bool:
    return shutil.which("git") is not None


# On a server (APP_ENV=prod) the computer's own sign-ins belong to its operator,
# not to the workspaces on it: git gets an empty home of its own, no ssh agent,
# no ssh keys or ssh config, and no system or user git config (so no stored
# sign-in and no credential helper).
_SERVER_DROP_ENV = frozenset(
    "SSH_AUTH_SOCK XDG_CONFIG_HOME APPDATA LOCALAPPDATA USERPROFILE HOMEDRIVE HOMEPATH".split()
)
_SERVER_SSH = (
    "ssh -o BatchMode=yes -F /dev/null -o IdentitiesOnly=yes -o IdentityAgent=none "
    "-o IdentityFile=/dev/null"
)
_server_home: Path | None = None


def _empty_home() -> Path:
    """A home folder with nothing in it, made once per process (mode 0700)."""
    global _server_home
    if _server_home is None or not _server_home.is_dir():
        _server_home = Path(tempfile.mkdtemp(prefix="sn-git-home-"))
    return _server_home


def _env() -> dict[str, str]:
    """The child's whole environment: what git needs to reach a repository the
    way this computer already can, and nothing that would let it ask. On a
    server, not even the way this computer already can (see above)."""
    env = {k: v for k, v in os.environ.items() if k in _KEEP_ENV}
    env.update(
        LC_ALL="C",
        GIT_TERMINAL_PROMPT="0",
        GIT_ASKPASS="",
        SSH_ASKPASS="",
        SSH_ASKPASS_REQUIRE="never",
        GCM_INTERACTIVE="never",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes",
        GIT_LFS_SKIP_SMUDGE="1",
        GIT_PROTOCOL_FROM_USER="0",
    )
    if not settings.is_own_computer:
        for k in _SERVER_DROP_ENV:
            env.pop(k, None)
        env.update(HOME=str(_empty_home()), GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_SSH_COMMAND=_SERVER_SSH)  # fmt: skip
    return env


def _git(addr: Address, *args: str) -> list[str]:
    exe = shutil.which("git")
    if exe is None:
        raise PullFailed(NO_GIT)
    config = dict(_CONFIG)
    if addr.local:
        config["protocol.file.allow"] = "always"
    if not settings.is_own_computer:
        config["http.followRedirects"] = "false"  # only the address that was checked
    out = [exe]
    for k, v in config.items():
        out += ["-c", f"{k}={v}"]
    return [*out, *args]


def _size(path: Path) -> int:
    total = 0
    for folder, _, names in os.walk(path, followlinks=False):
        for n in names:
            try:
                total += os.lstat(os.path.join(folder, n)).st_size
            except OSError:
                pass
    return total


def _kill(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


_NOT_FOUND = (
    "not found", "authentication failed", "could not read username", "could not read password",
    "permission denied", "host key verification failed", "terminal prompts disabled",
    "error: 401", "error: 403", "error: 404", "does not appear to be a git repository",
    "access denied", "invalid username or password", "access rights",
)  # fmt: skip
_UNREACHABLE = (
    "could not resolve", "connection refused", "timed out", "network is unreachable",
    "failed to connect", "couldn't connect", "no route to host", "ssl", "unable to access",
    "connection reset", "connection closed",
)  # fmt: skip


def _plain(stderr: str) -> str:
    low = stderr.lower()
    if any(s in low for s in _NOT_FOUND):
        return NOT_FOUND
    if any(s in low for s in _UNREACHABLE):
        return UNREACHABLE
    return COULD_NOT


def _run(cmd: list[str], *, key: UUID | None, timeout: float, watch: Path | None = None) -> str:
    """One git command, no shell, no stdin, its own session. Its output on
    success; ``PullFailed`` in plain words otherwise, and when it runs past
    ``timeout`` or ``watch`` (the clone) grows past GIT_MAX_MB (it is killed)."""
    extra: dict = {}
    if os.name == "nt":
        extra["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        extra["start_new_session"] = True
    ceiling = settings.git_max_mb * MB
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(cmd, env=_env(), stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=err, **extra)  # fmt: skip
        except FileNotFoundError:
            raise PullFailed(NO_GIT) from None
        except OSError as e:
            raise PullFailed(COULD_NOT, str(e)) from None
        if key is not None:
            with _running_lock:
                _running[key] = proc
        try:
            deadline, look = time.monotonic() + timeout, 0.0
            while True:
                try:
                    code = proc.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    now = time.monotonic()
                    if now >= deadline:
                        _kill(proc)
                        raise PullFailed(TOO_SLOW) from None
                    if watch is not None and now >= look:
                        look = now + 1.0
                        if _size(watch) > ceiling:
                            _kill(proc)
                            raise PullFailed(too_large()) from None
        finally:
            if key is not None:
                with _running_lock:
                    if _running.get(key) is proc:
                        del _running[key]
        err.seek(0, os.SEEK_END)
        err.seek(max(0, err.tell() - 8192))
        said = err.read().decode("utf-8", errors="replace")
        if code != 0:
            raise PullFailed(_plain(said), said[-500:])
        out.seek(0)
        return out.read(MB).decode("utf-8", errors="replace")


def stop(link_id: UUID) -> None:
    """Kill a pull of this source in flight, if there is one."""
    with _running_lock:
        proc = _running.pop(link_id, None)
    if proc is not None:
        _kill(proc)


def stop_all() -> None:
    """The app is stopping: kill every pull in flight (their clones stay as
    they were; the next pull starts again)."""
    with _running_lock:
        keys = list(_running)
    for k in keys:
        stop(k)


def _host_port(addr: Address) -> tuple[str, int]:
    """Where git will connect for this address: its host and port."""
    if addr.url.startswith(("https://", "ssh://")):
        parts = urlsplit(addr.url)
        default = 443 if parts.scheme == "https" else 22
        return (parts.hostname or "", parts.port or default)
    hit = _SCP.fullmatch(addr.url)
    return ((hit.group("host") if hit else "").strip("[]"), 22)


def guard(addr: Address) -> None:
    """Every address the repository's name resolves to must be one git may
    open from here: never link-local or a cloud's metadata address; on a
    server (APP_ENV=prod) never this machine or its private network either.
    Checked before every command that reaches the remote."""
    if addr.local:
        return
    host, port = _host_port(addr)
    if not host:
        raise PullFailed(NOT_OPENED)
    try:
        netguard.check_host(host, port, allow_private=settings.is_own_computer)
    except netguard.BlockedURL as e:
        if "cannot resolve" in str(e):
            raise PullFailed(UNREACHABLE, str(e)) from None
        raise PullFailed(NOT_OPENED, str(e)) from None


def remote_head(addr: Address, *, key: UUID | None = None) -> str:
    """The commit the remote's HEAD names now (``git ls-remote``)."""
    guard(addr)
    out = _run(_git(addr, "ls-remote", "--", addr.url, "HEAD"), key=key,
               timeout=min(LS_REMOTE_TIMEOUT, settings.git_timeout_s))  # fmt: skip
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == "HEAD" and _SHA.fullmatch(sha.strip()):
            return sha.strip()
    raise PullFailed(EMPTY)


def fetch(addr: Address, dest: Path, *, key: UUID | None = None) -> None:
    """Bring the clone at ``dest`` to the remote's current head: a shallow
    clone the first time (into a sibling folder, then moved into place), a
    shallow fetch after. A clone that no longer works is started again."""
    guard(addr)
    timeout = settings.git_timeout_s
    if (dest / ".git").is_dir():
        d = str(dest)
        try:
            _run(_git(addr, "-C", d, "fetch", "--quiet", "--depth", "1", "--no-tags",
                      "--no-recurse-submodules", "--", addr.url, "HEAD"),
                 key=key, timeout=timeout, watch=dest)  # fmt: skip
            _run(_git(addr, "-C", d, "reset", "--quiet", "--hard", "FETCH_HEAD"), key=key,
                 timeout=timeout)  # fmt: skip
            _run(_git(addr, "-C", d, "clean", "-ffdxq"), key=key, timeout=timeout)
        except PullFailed as e:
            if e.said != COULD_NOT:
                raise
            shutil.rmtree(dest, ignore_errors=True)
    if not (dest / ".git").is_dir():
        shutil.rmtree(dest, ignore_errors=True)
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = dest.parent / f".{dest.name}.{uuid4().hex[:8]}"
        try:
            _run(_git(addr, "clone", "--quiet", "--depth", "1", "--single-branch", "--no-tags",
                      "--no-recurse-submodules", "--", addr.url, str(tmp)),
                 key=key, timeout=timeout, watch=tmp)  # fmt: skip
            os.replace(tmp, dest)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if _size(dest) > settings.git_max_mb * MB:
        shutil.rmtree(dest, ignore_errors=True)
        raise PullFailed(too_large())


def head_of(addr: Address, dest: Path) -> tuple[str, datetime | None]:
    """The clone's commit and when it was made."""
    out = _run(_git(addr, "-C", str(dest), "log", "-1", "--format=%H %ct", "HEAD"), key=None,
               timeout=60)  # fmt: skip
    sha, _, when = out.strip().partition(" ")
    if not _SHA.fullmatch(sha):
        raise PullFailed(COULD_NOT, out[:200])
    try:
        return sha, datetime.fromtimestamp(int(when), tz=UTC)
    except (ValueError, OverflowError, OSError):
        return sha, None


# --- where clones live --------------------------------------------------------------


def clone_root() -> Path:
    return Path(settings.data_dir) / "clones"


def clone_dir(tenant_id: UUID, link_id: UUID) -> Path:
    return clone_root() / str(tenant_id) / str(link_id)


def forget(tenant_id: UUID, link_id: UUID) -> None:
    """A source was unlinked: stop a pull in flight and remove its clone."""
    stop(link_id)
    shutil.rmtree(clone_dir(tenant_id, link_id), ignore_errors=True)


# --- one pull -----------------------------------------------------------------------


def _claim(tenant_id: UUID, link_id: UUID) -> tuple[dict, Session] | None:
    """Take the pull of one due source: ``next_pull_at`` moves past the
    longest a pull may take, so nobody else starts it meanwhile. Returns the
    row and the session the pull acts as (the person who added it, on this
    source), or None when it is not due, not live, or someone took it."""
    lease = settings.git_timeout_s * 4 + LS_REMOTE_TIMEOUT + 120
    with db.tenant_conn(Session.system(tenant_id)) as conn:
        row = db.query_one(
            conn,
            """
            UPDATE folder_links SET next_pull_at = now() + make_interval(secs => %s)
            WHERE id = %s AND kind = 'git' AND unlinked_at IS NULL AND next_pull_at <= now()
            RETURNING *
            """,
            (lease, link_id),
        )
        if row is None:
            return None
        user = db.query_one(
            conn, "SELECT id, role, name, email FROM users WHERE id = %s", (row["created_by"],)
        )
    if user is None:
        return None
    session = Session(tenant_id=tenant_id, user_id=user["id"], role=Role(user["role"]),
                      name=user["name"], email=user["email"], link_id=row["id"],
                      link_name=row["name"])  # fmt: skip
    return row, session


def _set(session: Session, sql: str, params: tuple) -> None:
    with db.tenant_conn(session) as conn:
        db.execute(conn, f"UPDATE folder_links SET {sql} WHERE id = %s AND unlinked_at IS NULL",
                   (*params, session.link_id))  # fmt: skip


def _pull(session: Session, row: dict) -> bool:
    """One pull; True when files came in (False: the remote had not moved)."""
    addr = _address(row["address"])
    key = row["id"]
    dest = clone_dir(session.tenant_id, key)
    remote = remote_head(addr, key=key)
    have = row["head"] if (dest / ".git").is_dir() else None
    if remote == have and row["in_step"]:
        _set(session, "last_seen_at = now(), in_step_at = now()", ())  # nothing moved
        return False
    if remote != have:
        _set(session, "in_step = false", ())  # "Catching up" while it comes in
        fetch(addr, dest, key=key)
    head, when = head_of(addr, dest)
    folder_links.take_in(session, dest, modified=when)
    _set(session, "head = %s", (head,))
    return True


def _landed(tenant_id: UUID, link_id: UUID) -> None:
    """Files came in: a source brought on the start screen is read with the
    rest of what was brought (``onboarding.source_landed``; this is already
    off the request). Never stops the pull."""
    from . import onboarding  # noqa: PLC0415

    try:
        onboarding.source_landed(tenant_id, link_id)
    except Exception:  # noqa: BLE001
        log.exception("git source %s: reading what came in failed", link_id)


def pull(tenant_id: UUID, link_id: UUID) -> bool:
    """Pull one git source if it is due and nobody else is pulling it; True
    when this call did the pull. A failure is kept on the source in plain
    words (cleared by the next pull that works); either way no further pull
    is wanted until the source is next used. A source unlinked meanwhile
    loses its clone."""
    claimed = _claim(tenant_id, link_id)
    if claimed is None:
        return False
    row, session = claimed
    said: str | None = None
    moved = False
    try:
        moved = _pull(session, row)
    except AddressRejected:
        said = USE
    except PullFailed as e:
        said = e.said
        if e.detail:
            log.info("git source %s: %s", link_id, e.detail[-300:].replace("\n", " "))
    except (folder_links.Gone, tools.GateDenied):
        pass  # unlinked while it was pulled
    except Exception:  # noqa: BLE001 — one source never stops the others
        log.exception("git source %s: pull failed", link_id)
        said = COULD_NOT
    with db.tenant_conn(session) as conn:
        live = db.query_one(
            conn,
            """
            UPDATE folder_links SET failure = %s, next_pull_at = NULL
            WHERE id = %s AND unlinked_at IS NULL RETURNING id
            """,
            (said, link_id),
        )
    if live is None:
        forget(tenant_id, link_id)
    elif moved and said is None:
        _landed(tenant_id, link_id)
    return True


def again(session: Session, link_id: UUID) -> bool:
    """A source whose last pull did not work, dropped or pasted again: its
    failure cleared and a pull wanted now (the caller starts it). True when
    it was such a source."""
    with db.tenant_conn(session) as conn:
        row = db.query_one(
            conn,
            """
            UPDATE folder_links SET failure = NULL, next_pull_at = now()
            WHERE id = %s AND kind = 'git' AND unlinked_at IS NULL AND failure IS NOT NULL
            RETURNING id
            """,
            (link_id,),
        )
    return row is not None


# --- pulled when used ----------------------------------------------------------------

FRESH_SECONDS = 60  # a source looked at this recently is not looked at again


def refresh(tenant_id: UUID, project_id: UUID | None) -> int:
    """Work in a project is about to start: bring its git sources up to date
    first, and the workspace's own. Each is one look
    at the remote head unless it moved. A source looked at in the last
    FRESH_SECONDS, or being pulled right now, is left alone. Returns how many
    this call pulled; a pull that fails keeps its line on the source and the
    work goes ahead on the copy already here."""
    if not available():
        return 0
    with db.tenant_conn(Session.system(tenant_id)) as conn:
        rows = db.query(
            conn,
            """
            UPDATE folder_links SET next_pull_at = now()
            WHERE kind = 'git' AND unlinked_at IS NULL
              AND (project_id IS NULL OR project_id = %s)
              AND (next_pull_at <= now() OR (next_pull_at IS NULL AND (
                    last_seen_at IS NULL
                    OR last_seen_at < now() - make_interval(secs => %s))))
            RETURNING id
            """,
            (project_id, FRESH_SECONDS),
        )
    return sum(pull(tenant_id, r["id"]) for r in rows)
