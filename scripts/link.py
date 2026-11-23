#!/usr/bin/env python3
"""Keep a folder on this computer in step with a workspace on another computer.

    python3 link.py <host url> <token> <folder> [--once] [--every SECONDS]

The host shows both lines (fetch this file, start it) once, when the folder is
linked on its Files screen. Every few seconds this looks at the folder (no
watcher: only files whose size or modified time changed are read again), tells
the host what is there, sends what the host asks for, and writes the results
the host offers into "second-self results/" inside the folder. It never
changes, overwrites or deletes anything else in the folder.

Left out: hidden files (but CI config), dependency and cache folders
(node_modules, __pycache__, venv, ...), build output beside a project file
(dist, build, target, ... next to package.json, pyproject.toml, ...), and what
the folder's own .gitignore files say. Past the host's file limit the most
relevant files go (text first, newest first) and one line says how many were
left out. If the host is away it waits quietly and tries again. Ctrl-C stops it.

What it keeps: one state file per linked folder (each file's size, modified
time and fingerprint, and which results it wrote) in this computer's own
place for it (LINK_STATE_DIR, else the user's application data), never in
the folder. In a git work tree, "second-self results/" and this file are
added to the repository's local exclude file (.git/info/exclude), so the
work tree stays clean; .gitignore is never touched.

Standard library only; Python 3.8 or newer. Plain http is readable by anyone on
the network: use it on a network you trust, or reach the host over https.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

RESULTS = "second-self results"  # the host names it in every answer
STATE_PREFIX = ".second-self-link-"  # an older client kept its state in the folder
PART_PREFIX = ".second-self-part-"
CHUNK = 1024 * 1024
EVERY = 5.0
ONCE_ROUNDS = 6
MAX_FILES = 5000  # until the host says
MAX_ENTRIES = 40000  # paths told to the host in one pass
EXCLUDE_NOTE = "# kept out of git by the folder link"


def say(line: str) -> None:
    print(time.strftime("%H:%M:%S") + "  " + line, flush=True)


def device() -> str:
    """This computer's name, as the host shows it next to the folder."""
    name = socket.gethostname()
    return name[: -len(".local")] if name.endswith(".local") else name


# --- what is left out (the host's backend/intake_ai/ignore.py, kept in step) -------------

ALWAYS = frozenset(
    "node_modules bower_components jspm_packages __pycache__ site-packages venv "
    "thumbs.db desktop.ini".split()
)
ALWAYS_SUFFIXES = (".egg-info", ".pyc", ".pyo")
BUILD = frozenset("dist build out target coverage htmlcov vendor pods".split())
MANIFESTS = frozenset(
    "package.json pyproject.toml setup.py setup.cfg cargo.toml go.mod pom.xml build.gradle "
    "build.gradle.kts settings.gradle composer.json gemfile mix.exs podfile package.swift "
    "cmakelists.txt makefile foundry.toml hardhat.config.js hardhat.config.ts deno.json "
    "pubspec.yaml build.sbt".split()
)
MANIFEST_SUFFIXES = (".csproj", ".fsproj", ".sln")
CI_FILES = frozenset({".gitlab-ci.yml", ".travis.yml"})
CI_DIRS = frozenset({".circleci"})
BINARY_EXTS = frozenset(
    "mp4 mov m4v mkv webm avi wmv mts m2ts mxf 3gp mpg mpeg mp3 wav aac m4a flac ogg oga opus aif "
    "aiff wma jpg jpeg png gif webp heic heif tif tiff bmp ico icns raw cr2 cr3 nef arw dng psd "
    "pdf doc docx odt pages epub xls xlsx ods numbers ppt pptx key odp parquet sqlite sqlite3 db "
    "zip tar gz tgz bz2 xz 7z rar jar war whl egg dmg iso exe dll so dylib a o obj lib bin class "
    "pyc pyo wasm woff woff2 ttf otf eot prproj aep fcpbundle drp veg".split()
)


def _hidden_ok(parts: list, i: int) -> bool:
    seg = parts[i]
    if seg in CI_DIRS:
        return True
    if seg in CI_FILES:
        return i == len(parts) - 1
    if seg == ".github":
        return i == len(parts) - 1 or parts[i + 1] == "workflows"
    return False


def hidden(parts: list) -> bool:
    return any(p.startswith(".") and not _hidden_ok(parts, i) for i, p in enumerate(parts))


def by_name(name: str) -> bool:
    low = name.lower()
    return low in ALWAYS or low.endswith(ALWAYS_SUFFIXES)


def has_manifest(names) -> bool:
    return any(n.lower() in MANIFESTS or n.lower().endswith(MANIFEST_SUFFIXES) for n in names)


def skipped(name: str) -> bool:
    """One name, alone: hidden, or a dependency or cache folder."""
    return name.startswith(".") or by_name(name)


def _glob(pat: str) -> str:
    out, i, n = [], 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if pat.startswith("**", i):
                j = i + 2
                if j < n and pat[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                out.append(".*")
                i = j
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and pat[j] in "!^":
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(r"\[")
            else:
                body = pat[i + 1 : j]
                if body[:1] in ("!", "^"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pat[i + 1]))
            i += 2
            continue
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


class GitIgnore:
    """The .gitignore lines met so far, each with the folder it was found in."""

    def __init__(self) -> None:
        self.rules: list = []

    def add(self, base: str, text: str) -> None:
        base = base.strip("/")
        for raw in text.splitlines():
            line = raw.rstrip("\r")
            if not line.strip() or line.startswith("#"):
                continue
            line = re.sub(r"(?<!\\)\s+$", "", line)
            neg = line.startswith("!")
            if neg:
                line = line[1:]
            elif line.startswith("\\"):
                line = line[1:]
            dir_only = line.endswith("/")
            line = line.rstrip("/")
            if not line:
                continue
            anchored = "/" in line
            line = line.lstrip("/")
            try:
                rx = re.compile(("^" if anchored else "^(?:.*/)?") + _glob(line) + "$")
            except re.error:
                continue
            self.rules.append((base, rx, neg, dir_only))

    def ignored(self, rel: str, is_dir: bool) -> bool:
        hit = False
        for base, rx, neg, dir_only in self.rules:
            if base:
                if not rel.startswith(base + "/"):
                    continue
                sub = rel[len(base) + 1 :]
            else:
                sub = rel
            if dir_only and not is_dir:
                continue
            if rx.match(sub):
                hit = not neg
        return hit


def leave_out(rel: str, is_dir: bool, siblings, git: GitIgnore) -> bool:
    parts = [p for p in rel.split("/") if p]
    if not parts or hidden(parts) or by_name(parts[-1]):
        return True
    if is_dir and parts[-1].lower() in BUILD and has_manifest(siblings):
        return True
    return git.ignored("/".join(parts), is_dir)


def relevance(rel: str, modified: float) -> tuple:
    """Text before other files, newest first, then by path."""
    ext = rel.rsplit("/", 1)[-1].rpartition(".")[2].lower() if "." in rel.rsplit("/", 1)[-1] else ""
    return (1 if ext in BINARY_EXTS else 0, -modified, rel)


class Gone(Exception):
    """The host ended this link: the token no longer works."""


class Away(Exception):
    """The host could not be reached."""


class Busy(Away):
    """The host asked to wait (too many calls, or it is restarting)."""


class Refused(Exception):
    def __init__(self, status: int, detail: str):
        self.status, self.detail = status, detail
        super().__init__(f"{status} {detail}")


class Host:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/") + "/api/folder-links"
        self.token = token

    def open(self, method: str, path: str, data=None, headers=None, timeout: float = 60):
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("User-Agent", "folder-link/1")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            try:
                detail = str(json.loads(e.read() or b"{}").get("detail") or e.reason)
            except (ValueError, AttributeError, OSError):
                detail = str(e.reason)
            if e.code == 401:
                raise Gone(detail) from None
            if e.code == 429 or e.code >= 500:
                raise Busy(f"{e.code} {detail}") from None
            raise Refused(e.code, detail) from None
        except (urllib.error.URLError, OSError) as e:
            raise Away(str(getattr(e, "reason", e))) from None

    def json(self, path: str, body: dict) -> dict:
        data = json.dumps(body).encode()
        with self.open("POST", path, data, {"Content-Type": "application/json"}) as r:
            return json.loads(r.read() or b"{}")


# --- this computer's folder ---------------------------------------------------------


def state_home() -> str:
    """Where this computer keeps a folder link's state: LINK_STATE_DIR, else
    the user's own application data."""
    if os.environ.get("LINK_STATE_DIR"):
        return os.environ["LINK_STATE_DIR"]
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "second-self", "links")


class State:
    """What this client remembers about one linked folder, kept outside it."""

    def __init__(self, root: str, host: Host):
        key = host.url + "\n" + host.token
        old = os.path.join(root, STATE_PREFIX + hashlib.sha256(key.encode()).hexdigest()[:10] + ".json")
        name = hashlib.sha256((key + "\n" + os.path.realpath(root)).encode()).hexdigest()[:16]
        self.path = os.path.join(state_home(), name + ".json")
        self.inside = False  # kept in the folder: its own place could not be written
        try:
            os.makedirs(state_home(), exist_ok=True)
        except OSError:
            self.path, self.inside = old, True
        data: dict = {}
        for path in (self.path, old):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                break
            except (OSError, ValueError):
                continue
        self.files: dict = data.get("files") or {}  # path → [size, mtime_ns, sha256]
        self.delivered: dict = data.get("delivered") or {}  # result id → path written
        self.unacked: list = data.get("unacked") or []  # writes the host has not heard of
        self.results: str = data.get("results") or RESULTS
        self.max_file: int = int(data.get("max_file") or 200 * 1024 * 1024)
        self.max_files: int = int(data.get("max_files") or MAX_FILES)
        self.left_out: int = -1  # last said; -1: not yet
        if not self.inside and os.path.exists(old):
            self.save()
            if os.path.exists(self.path):  # moved out of the folder: the old file goes
                _remove(old)
                _remove(old + ".tmp")

    def save(self) -> None:
        tmp = self.path + ".tmp"
        body = {"files": self.files, "delivered": self.delivered, "unacked": self.unacked,
                "results": self.results, "max_file": self.max_file,
                "max_files": self.max_files}  # fmt: skip
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(body, f)
            os.replace(tmp, self.path)
        except OSError:
            pass


# --- a git work tree: keep what this writes out of it -------------------------------------


def git_dir(root: str):
    """``(work tree top, git dir)`` when ``root`` is inside a git work tree."""
    here = os.path.realpath(root)
    while True:
        dot = os.path.join(here, ".git")
        if os.path.isdir(dot):
            return here, dot
        if os.path.isfile(dot):  # a worktree or submodule: "gitdir: <path>"
            try:
                with open(dot, encoding="utf-8") as f:
                    line = f.read(4096).strip()
            except OSError:
                return None
            if not line.startswith("gitdir:"):
                return None
            gd = os.path.normpath(os.path.join(here, line[len("gitdir:"):].strip()))
            try:
                with open(os.path.join(gd, "commondir"), encoding="utf-8") as f:
                    gd = os.path.normpath(os.path.join(gd, f.read().strip()))
            except OSError:
                pass
            return here, gd
        up = os.path.dirname(here)
        if up == here:
            return None
        here = up


def keep_out_of_git(root: str, names: list) -> list:
    """Add ``names`` (relative to ``root``) to the repository's local exclude
    file, once each. Returns the names added. Never touches .gitignore."""
    found = git_dir(root)
    if not found:
        return []
    top, gd = found
    rel = os.path.relpath(os.path.realpath(root), top).replace(os.sep, "/")
    lines = ["/" + (n if rel == "." else rel + "/" + n) for n in names]
    path = os.path.join(gd, "info", "exclude")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        text = ""
    have = set(text.splitlines())
    new = [ln for ln in lines if ln not in have]
    if not new:
        return []
    head = "" if not text or text.endswith("\n") else "\n"
    if EXCLUDE_NOTE not in have:
        head += ("\n" if text else "") + EXCLUDE_NOTE + "\n"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(head + "\n".join(new) + "\n")
    except OSError:
        return []
    return [names[i] for i, ln in enumerate(lines) if ln in new]


def scan(root: str, own: set, results: str) -> dict:
    """``{relative path: (size, mtime_ns)}`` of every file that is sent: what
    ``leave_out`` says (with the .gitignore files on the way down), links,
    and the results folder are skipped."""
    found = {}
    git = GitIgnore()
    for folder, dirs, names in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(folder, root)
        top = rel_dir == "."
        rel_dir = "" if top else rel_dir.replace(os.sep, "/")
        if ".gitignore" in names:
            try:
                with open(os.path.join(folder, ".gitignore"), "rb") as f:
                    git.add(rel_dir, f.read(256 * 1024).decode("utf-8", errors="replace"))
            except OSError:
                pass
        here = set(dirs) | set(names)
        kept = []
        for d in sorted(dirs):
            rel = d if top else rel_dir + "/" + d
            full = os.path.join(folder, d)
            if os.path.islink(full) or (top and d.casefold() == results.casefold()):
                continue
            if leave_out(rel, True, here, git) or os.path.isfile(os.path.join(full, "pyvenv.cfg")):
                continue
            kept.append(d)
        dirs[:] = kept
        for name in names:
            full = os.path.join(folder, name)
            rel = name if top else rel_dir + "/" + name
            if os.path.abspath(full) in own or leave_out(rel, False, here, git):
                continue
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            found[rel] = (st.st_size, st.st_mtime_ns)
    return found


def sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)


def fingerprint(state: State, root: str, rel: str, size: int, mtime: int) -> str:
    """Read a file again only when its size or modified time changed. Empty
    when it is over the host's size cap or cannot be read."""
    cached = state.files.get(rel)
    if cached and cached[0] == size and cached[1] == mtime:
        return cached[2]
    if size > state.max_file:
        return ""
    try:
        sha = sha256_of(os.path.join(root, *rel.split("/")))
    except OSError:
        return ""
    state.files[rel] = [size, mtime, sha]
    return sha


def send(host: Host, root: str, rel: str, state: State) -> bool:
    full = os.path.join(root, *rel.split("/"))
    known = state.files.get(rel)
    try:
        st = os.stat(full)
    except OSError:
        return False
    if not known or known[0] != st.st_size or known[1] != st.st_mtime_ns:
        return False  # changed since it was looked at: next pass
    headers = {
        "Content-Length": str(st.st_size),
        "Content-Type": "application/octet-stream",
        "X-Path": urllib.parse.quote(rel, safe=""),
        "X-Sha256": known[2],
        # when the file itself last changed: what "newest" means on the host
        "X-Modified": f"{st.st_mtime:.3f}",
    }
    with open(full, "rb") as f:
        host.open("PUT", "/file", f, headers, timeout=300).close()
    return True


def _safe_parts(rel: str, results: str) -> list | None:
    parts = rel.split("/")
    if len(parts) < 2 or parts[0] != results:
        return None
    for p in parts:
        if p in ("", ".", "..") or p.startswith(".") or "\\" in p or ":" in p or "\x00" in p:
            return None
    return parts


def _numbered(name: str, n: int) -> str:
    stem, dot, ext = name.rpartition(".")
    return f"{stem}-{n}.{ext}" if dot and stem else f"{name}-{n}"


def fetch(host: Host, root: str, item: dict, state: State, told: set) -> str | None:
    """Write one accepted result into the results folder. Never replaces a
    file that is there: a different file of the same name gets ``-2``, ``-3``…"""
    aid, rel, want = str(item["artifact_id"]), str(item["path"]), str(item["sha256"])
    if aid in state.delivered:  # written before; the host only needs to hear it
        state.unacked.append({"artifact_id": aid, "path": state.delivered[aid]})
        return None
    parts = _safe_parts(rel, state.results)
    if parts is None:
        return None  # an unusable name from the host: never written
    real_root = os.path.realpath(root)
    folder = os.path.join(root, *parts[:-1])
    if not os.path.realpath(folder).startswith(real_root + os.sep):
        if folder not in told:  # e.g. the results folder links elsewhere
            told.add(folder)
            say("results not written: the results folder points outside this folder")
        return None
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, PART_PREFIX + aid)
    digest = hashlib.sha256()
    try:
        with host.open("GET", "/result/" + urllib.parse.quote(aid), timeout=300) as r:
            with open(tmp, "wb") as out:
                while True:
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    digest.update(chunk)
                    out.write(chunk)
    except BaseException:
        _remove(tmp)
        raise
    if digest.hexdigest() != want:
        _remove(tmp)
        return None  # came in damaged: next pass
    name, n = parts[-1], 2
    final = os.path.join(folder, name)
    while True:
        if os.path.lexists(final):
            try:
                same = os.path.getsize(final) == os.path.getsize(tmp) and sha256_of(final) == want
            except OSError:
                same = False
            if same:
                _remove(tmp)
                break
            final = os.path.join(folder, _numbered(name, n))
            n += 1
            continue
        try:
            os.link(tmp, final)  # fails if something is there: never overwrites
            _remove(tmp)
            break
        except FileExistsError:
            continue
        except OSError:  # no hard links on this disk
            try:
                if os.path.lexists(final):
                    continue
                os.rename(tmp, final)
                break
            except FileExistsError:
                continue
    written = os.path.relpath(final, root).replace(os.sep, "/")
    state.delivered[aid] = written
    state.unacked.append({"artifact_id": aid, "path": written})
    return written


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


class Pass:
    def __init__(self) -> None:
        self.changes = 0
        self.in_step = False
        self.files = 0


def one_pass(host: Host, root: str, state: State, own: set, told: set, answered=None) -> Pass:
    out = Pass()
    found = scan(root, own, state.results)
    # past the host's limit: the most relevant are fingerprinted and may come in;
    # the rest are only named (still here, so never noted as removed)
    ranked = sorted(found.items(), key=lambda kv: relevance(kv[0], kv[1][1] / 1e9))
    told_host = ranked[:MAX_ENTRIES]
    files = [
        {"path": rel, "sha256": fingerprint(state, root, rel, size, mtime) if i < state.max_files else "",
         "bytes": size, "modified": round(mtime / 1e9, 3)}
        for i, (rel, (size, mtime)) in enumerate(told_host)
    ]  # fmt: skip
    for rel in set(state.files) - {rel for rel, _ in ranked[: state.max_files]}:
        del state.files[rel]
    acks = list(state.unacked)
    left = max(0, len(ranked) - state.max_files)
    answer = host.json("/manifest", {"device": device(), "files": files, "delivered": acks,
                                     "left_out": max(0, len(ranked) - len(told_host))})  # fmt: skip
    state.unacked = state.unacked[len(acks):]
    if answered is not None:
        answered()  # the host answered: say so before what follows
    results = answer.get("results_folder")
    if isinstance(results, str) and results and not skipped(results) and "/" not in results:
        state.results = results
    limit = (answer.get("limits") or {}).get("max_file_bytes")
    if isinstance(limit, int) and limit > 0:
        state.max_file = limit
    most = (answer.get("limits") or {}).get("max_files")
    if isinstance(most, int) and most > 0:
        state.max_files = most
    said = answer.get("left_out")
    left = said if isinstance(said, int) else left
    if left != state.left_out and (left or state.left_out > 0):
        say(f"{left} {'file' if left == 1 else 'files'} left out: a linked folder brings in at most "
            f"{state.max_files}" if left else "nothing left out")  # fmt: skip
    state.left_out = left
    state.save()
    for rel in answer.get("upload") or []:
        try:
            if send(host, root, rel, state):
                say("sent " + rel)
                out.changes += 1
        except Refused as e:
            if e.status != 409 and rel not in told:  # 409: it changed while sent; next pass
                told.add(rel)
                say(f"not sent {rel}: {e.detail}")
    for item in answer.get("download") or []:
        try:
            written = fetch(host, root, item, state, told)
        except Refused:
            continue
        except OSError as e:
            say(f"could not write a result: {e}")
            continue
        if written:
            say("got " + written)
            out.changes += 1
    for rel in answer.get("removed") or []:
        say("noted as removed " + rel)
        out.changes += 1
    for rel in answer.get("too_large") or []:
        if rel not in told:
            told.add(rel)
            say("too large, left out " + rel)
    state.save()
    out.in_step = bool(answer.get("in_step")) and not state.unacked
    out.files = min(len(ranked), state.max_files)
    return out


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="Keep a folder in step with a workspace.")
    ap.add_argument("host", help="the host's address, e.g. http://192.168.1.20:5173")
    ap.add_argument("token", help="the link's token, shown once when it was linked")
    ap.add_argument("folder", help="the folder to keep in step")
    ap.add_argument("--once", action="store_true", help="one pass, then stop")
    ap.add_argument("--every", type=float, default=EVERY, help="seconds between looks")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.folder)
    if not os.path.isdir(root):
        print(f"not a folder: {root}", file=sys.stderr)
        return 2
    host = Host(args.host, args.token)
    state = State(root, host)
    own = {os.path.abspath(__file__), os.path.abspath(state.path)}
    mine = [state.results + "/"] + [
        os.path.relpath(p, root).replace(os.sep, "/") for p in sorted(own)
        if os.path.dirname(p) == root or p.startswith(root + os.sep)
    ]  # fmt: skip
    if state.inside:
        mine.append(STATE_PREFIX + "*")
    added = keep_out_of_git(root, mine)
    if added:
        say("kept out of git (.git/info/exclude): " + ", ".join(added))
    told: set = set()
    if args.once:
        try:
            for _ in range(ONCE_ROUNDS):
                p = one_pass(host, root, state, own, told)
                if p.in_step:
                    say(f"in step · {p.files} file{'' if p.files == 1 else 's'}")
                    return 0
            say("not in step yet; run again")
            return 1
        except Gone as e:
            say(f"this folder is no longer linked ({e})")
            return 2
        except Away as e:
            say(f"host not reachable ({e})")
            return 1
        except Refused as e:
            say(f"host refused: {e.detail}")
            return 1
    say(f"keeping {root} in step with {args.host}")
    away, was_in_step, wait, refused = False, False, 1.0, ""

    def back() -> None:
        nonlocal away, wait
        if away:
            say("host is back")
            away, wait = False, 1.0

    try:
        while True:
            delay = max(1.0, args.every)
            try:
                p = one_pass(host, root, state, own, told, back)
                refused = ""
                if p.in_step and not was_in_step:
                    say(f"in step · {p.files} file{'' if p.files == 1 else 's'}")
                was_in_step = p.in_step
                if not p.in_step and p.changes:
                    delay = 0.5  # it moved; more to do: carry on
            except Away as e:
                if not away:
                    say(("host busy" if isinstance(e, Busy) else "host not reachable")
                        + "; trying again")  # fmt: skip
                    away = True
                was_in_step = False
                wait = min(60.0, wait * 2)
                delay = wait
            except Refused as e:
                if e.detail != refused:  # once, not every minute
                    say(f"host refused: {e.detail}")
                    refused = e.detail
                was_in_step = False
                delay = 60.0
            except Gone as e:
                say(f"this folder is no longer linked ({e}); stopping")
                return 2
            time.sleep(delay)
    except KeyboardInterrupt:
        say("stopped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
