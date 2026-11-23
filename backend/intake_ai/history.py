"""What a person has already been doing with assistants: one more optional
source next to the drop.

Two sources, recognised by the SHAPE of the files, never by who made them:

* **a chat export** — a JSON list of conversations (or a zip holding a
  ``conversations.json``). Two conversation shapes are read:
  ``{title, create_time, mapping: {id: {message: {author: {role}, content:
  {parts}}}}}`` and ``{name, created_at, chat_messages: [{sender, text}]}``.
* **agent sessions** — JSONL transcripts, one event per line. A line is read
  when it carries a role and text in any of the shapes seen:
  ``{type, message: {role, content}}``, ``{role, message: {content}}``,
  ``{type: "response_item", payload: {role, content}}`` or flat
  ``{role, content}``; content is a string or a list of typed parts. They are
  found on this machine (``session_files``: ``*.jsonl`` inside a ``projects``
  or ``sessions`` folder of a dot-folder of the home folder) or sent by a
  browser on any computer from a folder dropped there (the browser finds the
  same layout and sends each file's opening ``HEAD_BYTES`` only). One reader,
  ``read_transcript``, reads both.

**Read locally, keep little in the summary.** From each conversation the
summary keeps only this: its title, its date, the person's own opening request
(one clipped line) and the names of tools that were called. Never the
assistant's replies, never a full transcript, and any line that looks like a
secret is dropped before clipping. ``summarise`` turns that into the stored
profile (counts, a date range, a few openers, recurring topics and tools) —
the only thing a model is ever given. An agent session is also kept on its own
so the person can read it again (``read_turns``: who said what in the part that
was sent, anything that looks like a secret masked); a chat export never is.
Agent sessions are kept per computer (``machine``: its host name here, else the
plainest true name the sessions themselves and the browser give: ``machine_of``),
so two computers never replace each other and reading one again replaces its own.

Everything read here is untrusted text. It is data: nothing in it is ever
followed, and prompts that include any of it fence it.

``look`` only COUNTS candidate files (names, not contents); nothing is opened
until a person asks for it, and the caller refuses both off this machine.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import relevant

MAX_FILES = 2000  # session files read at once (on this machine, or sent by a browser)
MAX_FILE_BYTES = 64 * 1024 * 1024
HEAD_BYTES = 256 * 1024  # of each session file: the opening request is near the top
MAX_LINES = 4000  # per session file, within its HEAD_BYTES
MAX_CONVERSATIONS = 5000
OPENER_CHARS = 160
TITLE_CHARS = 80
KEEP_OPENERS = 24
KEEP_TOPICS = 8
KEEP_TOOLS = 12
TOPIC_MIN = 3
SESSION_DIRS = ("projects", "sessions")  # where agents keep transcripts, under a dot-folder
SESSION_DEPTH = 4

SECRET = re.compile(
    r"(?i)(api[_-]?key|secret|token|passw(or)?d|bearer|authorization|private[_ -]key|credential)"
    r"|-----BEGIN|\bsk-[A-Za-z0-9_-]{12,}|\b(ghp|gho|xox[abp])[_-][A-Za-z0-9_-]{10,}|\bAKIA[0-9A-Z]{12,}"
    r"|[A-Za-z0-9+/_=-]{32,}"
)
_STOP = frozenset(
    "a an the and or but if then so to of in on for with at by from as is are was were be been it "
    "this that these those i me my we our you your he she they them can could would should will "
    "please help need want make write create get do does did how what why when where which who "
    "about into out up down over not no yes have has had just also more some any all there here "
    "use using used let lets new one two like".split()
)


class Unrecognised(ValueError):
    """The file is not a shape this module reads."""


# --- cleaning ---------------------------------------------------------------------


def clean_line(text: Any, limit: int) -> str:
    """The first usable line of ``text``: lines that look like secrets or
    machine-written wrappers are dropped, the rest is clipped."""
    if not isinstance(text, str):
        return ""
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line or line.startswith(("<", "{", "[", "```", "#!")) or SECRET.search(line):
            continue
        return line[:limit]
    return ""


def _when(v: Any) -> str:
    """ISO date (day) from an epoch number or an ISO string, or ''."""
    try:
        if isinstance(v, (int, float)) and v > 0:
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, UTC).date().isoformat()
        if isinstance(v, str) and len(v) >= 10:
            return datetime.fromisoformat(v[:10]).date().isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return ""


def _text(content: Any) -> str:
    """Text of a message body: a string, or the text parts of a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return _text(content.get("parts") or content.get("text"))
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, dict) and part.get("type") in (None, "text", "input_text", "output_text"):
                if isinstance(part.get("text"), str):
                    out.append(part["text"])
        return "\n".join(out)
    return ""


def _conversation(title: Any, when: Any, opener: Any, tools: list[str]) -> dict[str, Any] | None:
    opener = clean_line(opener, OPENER_CHARS)
    title = clean_line(title, TITLE_CHARS)
    if not opener and not title:
        return None
    return {"title": title, "date": _when(when), "opener": opener,
            "tools": [t[:40] for t in tools if isinstance(t, str) and t][:50]}  # fmt: skip


# --- a chat export -----------------------------------------------------------------


def _export_conversation(c: dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(c.get("mapping"), dict):  # a tree of messages keyed by id
        msgs = [n.get("message") for n in c["mapping"].values() if isinstance(n, dict)]
        msgs = [m for m in msgs if isinstance(m, dict)]
        msgs.sort(key=lambda m: m.get("create_time") or 0)
        opener = next(
            (_text(m.get("content")) for m in msgs
             if (m.get("author") or {}).get("role") == "user" and _text(m.get("content")).strip()),
            "",
        )  # fmt: skip
        return _conversation(c.get("title"), c.get("create_time"), opener, [])
    if isinstance(c.get("chat_messages"), list):  # a flat list of messages
        opener = next(
            (m.get("text") or _text(m.get("content")) for m in c["chat_messages"]
             if isinstance(m, dict) and m.get("sender") in ("human", "user")),
            "",
        )  # fmt: skip
        return _conversation(c.get("name") or c.get("title"), c.get("created_at"), opener, [])
    return None


def read_export(data: bytes) -> list[dict[str, Any]]:
    """Conversations of a chat export (the JSON itself, or a zip holding a
    ``conversations.json``). Raises ``Unrecognised`` for any other shape."""
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                name = next(
                    (n for n in z.namelist() if n.rsplit("/", 1)[-1] == "conversations.json"), None
                )
                if name is None or z.getinfo(name).file_size > MAX_FILE_BYTES:
                    raise Unrecognised("no conversations file in this archive")
                data = z.read(name)
        except zipfile.BadZipFile as e:
            raise Unrecognised("not a readable archive") from e
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError) as e:
        raise Unrecognised("not a conversations file") from e
    if isinstance(doc, dict) and isinstance(doc.get("conversations"), list):
        doc = doc["conversations"]
    if not isinstance(doc, list) or not any(
        isinstance(c, dict) and ("mapping" in c or "chat_messages" in c) for c in doc[:50]
    ):
        raise Unrecognised("not a conversations file")
    out = []
    for c in doc[:MAX_CONVERSATIONS]:
        conv = _export_conversation(c) if isinstance(c, dict) else None
        if conv is not None:
            out.append(conv)
    if not out:
        raise Unrecognised("no conversations with a request in them")
    return out


# --- agent sessions ----------------------------------------------------------------


MAX_TOOL_NAMES = 200  # per session, before ``_conversation`` keeps 50
CWD_CHARS = 400


def _event(o: dict[str, Any]) -> tuple[str, str, list[str], str, str]:
    """``(role, text, tool names, title, working directory)`` of one transcript
    line, any shape. Every field is checked for its type: the line may come
    from anyone."""
    msg, payload = o.get("message"), o.get("payload")
    inner = (msg if isinstance(msg, dict) else None) or (
        payload if isinstance(payload, dict) else None) or o  # fmt: skip
    role = o.get("role") or inner.get("role") or (
        o.get("type") if o.get("type") in ("user", "assistant") else ""
    )  # fmt: skip
    content = inner.get("content")
    tools: list[str] = []
    for part in content if isinstance(content, list) else []:
        if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name"):
            tools.append(str(part["name"]))
    if inner.get("call_id") and inner.get("name"):
        tools.append(str(inner["name"]))
    calls = o.get("tool_calls")
    for call in calls if isinstance(calls, list) else []:
        fn = call.get("function") if isinstance(call, dict) else None
        if isinstance(fn, dict) and fn.get("name"):
            tools.append(str(fn["name"]))
    title = o.get("customTitle") if isinstance(o.get("customTitle"), str) else ""
    cwd = o.get("cwd") if isinstance(o.get("cwd"), str) else inner.get("cwd")
    return str(role or ""), _text(content), tools, title, cwd if isinstance(cwd, str) else ""


_REMOTE_KEYS = ("repository_url", "repositoryUrl", "remote_url", "remoteUrl", "remote")


def _remote(o: dict[str, Any]) -> str:
    """The repository address a transcript line records for its working
    directory (a ``git`` record on the line or its payload), or ''. Used only
    to know the same project again (``relevant.repo_id``); never kept."""
    for holder in (o, o.get("payload") if isinstance(o.get("payload"), dict) else None):
        git = (holder or {}).get("git")
        for where in (git if isinstance(git, dict) else None, holder):
            for k in _REMOTE_KEYS:
                v = (where or {}).get(k)
                if isinstance(v, str) and 4 < len(v) <= 500 and relevant.remote_key(v):
                    return v
    return ""


def read_transcript(data: bytes) -> dict[str, Any] | None:
    """One session transcript → its conversation record, or None when it is
    not a transcript (no line with a person's request in a known shape).

    The one reader of agent sessions, wherever they come from: a file on this
    machine (``read_session``) or a file a browser sent (``read_uploaded``).
    Only the opening ``HEAD_BYTES`` and ``MAX_LINES`` are read; a line that is
    not JSON, nested past what can be read, or of a shape not known is
    skipped. Never raises on what it is given. ``cwd`` (the first recorded
    working directory) and ``remote`` (a repository address a line records)
    name the computer and group sessions into projects: ``summarise`` keeps
    neither, only the project folder's own name and a hash of the address."""
    opener, title, when, cwd, remote = "", "", "", "", ""
    tools: list[str] = []
    text = bytes(data[:HEAD_BYTES]).decode("utf-8", errors="replace")
    for line in text.split("\n", MAX_LINES)[:MAX_LINES]:
        if not line.strip():
            continue
        try:
            o = json.loads(line)
            if not isinstance(o, dict):
                continue
            role, said, used, named, where = _event(o)
            day = _when(o.get("timestamp"))
            first = clean_line(said, OPENER_CHARS) if not opener and role == "user" else ""
            repo = remote or _remote(o)
        except (ValueError, RecursionError):
            continue
        tools += used[: max(0, MAX_TOOL_NAMES - len(tools))]
        title = title or named
        when = when or day
        cwd = cwd or where[:CWD_CHARS]
        remote = repo
        opener = opener or first
    if not opener:
        return None
    conv = _conversation(title, when, opener, tools)
    if conv is not None and cwd:
        conv["cwd"] = cwd
    if conv is not None and remote:
        conv["remote"] = remote
    return conv


def read_session(path: Path) -> dict[str, Any] | None:
    """One session file on this machine: its opening part, read as any other."""
    try:
        with path.open("rb") as fh:
            data = fh.read(HEAD_BYTES)
    except OSError:
        return None
    return read_transcript(data)


def read_uploaded(files: list[bytes]) -> list[dict[str, Any]]:
    """Session files a browser sent (each one's opening part), read exactly as
    the ones on this machine; at most ``MAX_FILES``. The bytes are not kept."""
    out = []
    for data in files[:MAX_FILES]:
        conv = read_transcript(data)
        if conv is not None:
            out.append(conv)
    return out


# --- a session, kept to be read again ----------------------------------------------

MAX_TURNS = 400  # per session, within its HEAD_BYTES
TURN_CHARS = 12000
HIDDEN = "••••"
# a value given to a key-like name ("token: …", "password=…"), and "Bearer …"
_KEYED = re.compile(r"(?i)\b(api[_-]?key|secret|token|passw(?:or)?d|pwd|credentials?|authorization)"
                    r"(\s*[:=]\s*[\"']?)([^\s\"',;]{3,})")  # fmt: skip
_BEARER = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{8,})")
# what looks like a key whatever stands before it: a private key block, known key
# shapes, and long runs with a digit and a letter past hex (not a path, not a hash)
_KEYLIKE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|\bsk-[A-Za-z0-9_-]{12,}|\b(?:ghp|gho|ghs|ghu|xox[abp])[_-][A-Za-z0-9_-]{10,}|\bAKIA[0-9A-Z]{12,}"
    r"|(?=[A-Za-z0-9+=_-]*\d)(?=[A-Za-z0-9+=_-]*[g-zG-Z])[A-Za-z0-9+=_-]{40,}"
)


def mask(text: str) -> str:
    """``text`` with anything that looks like a sign-in or a key replaced by
    ``HIDDEN`` (the words around it stay readable)."""
    text = _KEYLIKE.sub(HIDDEN, text)
    text = _BEARER.sub(lambda m: m.group(1) + HIDDEN, text)
    return _KEYED.sub(lambda m: m.group(1) + m.group(2) + HIDDEN, text)


def _ident(o: dict[str, Any]) -> str:
    """The session's own id, where a line records one."""
    payload = o.get("payload") if isinstance(o.get("payload"), dict) else {}
    for v in (o.get("sessionId"), o.get("session_id"), payload.get("session_id"),
              payload.get("id") if o.get("type") == "session_meta" else None):  # fmt: skip
        if isinstance(v, str) and 4 <= len(v.strip()) <= 120:
            return f"s:{v.strip()}"
    return ""


def _stamp(v: Any) -> str:
    """An ISO time from an epoch number or an ISO string, or ''."""
    try:
        if isinstance(v, (int, float)) and v > 0:
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, UTC).isoformat()
        if isinstance(v, str) and len(v) >= 10:
            at = datetime.fromisoformat(v.replace("Z", "+00:00"))
            return (at if at.tzinfo else at.replace(tzinfo=UTC)).isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return ""


def read_turns(data: bytes) -> dict[str, Any] | None:
    """One session transcript as it is kept to be read again, or None when it
    is not a transcript (``read_transcript``). ``{ident, digest, record,
    started, turns, cut}``: ``record`` is ``read_transcript``'s (what the
    computer's summary is made from); ``ident`` the session's own id, else a
    fingerprint of its opening (one session, however often it is brought);
    ``digest`` what was sent; ``turns`` who said what, in order — the
    person's requests and the agent's replies as text, with the names of the
    tools a reply used (``[{role, text, tools?}]``). Tool output and
    machine-written lines are left out, and anything that looks like a secret
    is masked (``mask``). ``cut``: the session goes on past what was sent."""
    record = read_transcript(data)
    if record is None:
        return None
    raw = bytes(data[:HEAD_BYTES])
    lines = raw.decode("utf-8", errors="replace").split("\n")
    cut = len(raw) >= HEAD_BYTES or len(lines) > MAX_LINES
    ident, started = "", ""
    turns: list[dict[str, Any]] = []
    for line in lines[:MAX_LINES]:
        if not line.strip():
            continue
        try:
            o = json.loads(line)
            if not isinstance(o, dict):
                continue
            role, said, used, _, _ = _event(o)
        except (ValueError, RecursionError):
            continue
        ident = ident or _ident(o)
        started = started or _stamp(o.get("timestamp"))
        if o.get("isMeta") is True or o.get("isSidechain") is True:
            continue
        if not role and used:
            role = "assistant"  # a call the agent made, on a line of its own
        said = said.strip()
        if role not in ("user", "assistant") or (role == "user" and said.startswith("<")):
            continue  # someone else, or a wrapper the agent's program wrote
        if not said and not used:
            continue  # a tool's output coming back
        said = mask(said)[:TURN_CHARS]
        last = turns[-1] if turns else None
        if last is not None and last["role"] == role:
            if said:
                last["text"] = f"{last['text']}\n\n{said}".strip()[:TURN_CHARS]
            if used:
                last["tools"] = [*last.get("tools", []), *used]
            continue
        if len(turns) >= MAX_TURNS:
            cut = True
            break
        turns.append({"role": role, "text": said, **({"tools": used} if used else {})})
    for t in turns:
        if t.get("tools"):
            t["tools"] = list(dict.fromkeys(str(x)[:40] for x in t["tools"]))[:20]
    if not ident:
        ident = "h:" + hashlib.sha1(raw[:4096]).hexdigest()[:24]
    return {"ident": ident[:200], "digest": hashlib.sha1(raw).hexdigest(), "record": record,
            "started": started, "turns": turns, "cut": cut}  # fmt: skip


def session_files(home: Path) -> list[Path]:
    """Candidate transcript files under ``home``: ``*.jsonl`` inside a
    ``projects`` or ``sessions`` folder of a dot-folder. Names only — no file
    is opened here."""
    out: list[Path] = []
    try:
        dots = [d for d in home.iterdir() if d.name.startswith(".") and d.is_dir()]
    except OSError:
        return out
    for dot in sorted(dots):
        for sub in SESSION_DIRS:
            base = dot / sub
            if not base.is_dir() or base.is_symlink():
                continue
            stack = [(base, 0)]
            while stack and len(out) < MAX_FILES:
                folder, depth = stack.pop()
                try:
                    entries = sorted(folder.iterdir())
                except OSError:
                    continue
                for e in entries:
                    if e.is_symlink():
                        continue
                    if e.is_dir() and depth < SESSION_DEPTH:
                        stack.append((e, depth + 1))
                    elif e.suffix == ".jsonl" and e.is_file():
                        out.append(e)
    return out[:MAX_FILES]


def look(home: Path) -> int:
    """How many candidate session files there are (nothing is read)."""
    return len(session_files(home))


def read_sessions(home: Path) -> list[dict[str, Any]]:
    out = []
    for f in session_files(home):
        conv = read_session(f)
        if conv is not None:
            out.append(conv)
    return out


# --- which computer ----------------------------------------------------------------

# Where a recorded working directory says the person's home folder was: the kind
# of computer, and the name of their user folder in it.
_HOMES = (
    (re.compile(r"^(?:[A-Za-z]:|/mnt/[A-Za-z])[\\/]+Users[\\/]+([^\\/]+)", re.I), "Windows PC"),
    (re.compile(r"^/Users/([^/]+)"), "Mac"),
    (re.compile(r"^/home/([^/]+)"), "Linux computer"),
)
_USER_FOLDER = re.compile(r"^\w[\w .'-]{0,39}$")
_NOT_A_PERSON = frozenset({"public", "shared", "default", "default user", "all users"})


def home_of(cwd: str) -> tuple[str, str]:
    """``(kind of computer, user folder)`` a recorded working directory names
    (``C:\\Users\\Mara\\shop`` → ``("Windows PC", "Mara")``); either part is ''
    when it does not say."""
    for rx, kind in _HOMES:
        m = rx.match(cwd or "")
        if m:
            user = m.group(1).strip()
            plain = bool(_USER_FOLDER.match(user)) and user.casefold() not in _NOT_A_PERSON
            return kind, user if plain and not SECRET.search(user) else ""
    return "", ""


def device_kind(user_agent: str) -> str:
    """The kind of computer a browser says it runs on, or '' (a phone or a
    tablet, or it does not say)."""
    ua = user_agent or ""
    if re.search(r"iPhone|iPad|iPod|Android", ua):
        return ""
    if "Windows" in ua:
        return "Windows PC"
    if "Macintosh" in ua or "Mac OS X" in ua:
        return "Mac"
    if "Linux" in ua or "X11" in ua:
        return "Linux computer"
    return ""


def machine_label(user: str, kind: str) -> str:
    """"Mara's Windows PC", "Windows PC", "Mara's computer" or "another computer"."""
    if user:
        return f"{user}'s {kind or 'computer'}"
    return kind or "another computer"


def machine_of(conversations: list[dict[str, Any]], browser_kind: str = "") -> str:
    """The plainest true name for the computer sessions came from, asking no
    one: the user folder and kind of computer their recorded working
    directories name most (one with a user folder first), else the kind of
    computer the browser that sent them runs on."""
    seen: Counter[tuple[str, str]] = Counter(home_of(str(c.get("cwd") or "")) for c in conversations)
    seen.pop(("", ""), None)
    named = Counter({k: n for k, n in seen.items() if k[1]}) or seen
    kind, user = named.most_common(1)[0][0] if named else ("", "")
    return machine_label(user, kind or browser_kind)


def key_of(profile: dict[str, Any]) -> str:
    """Where a profile is kept on the answer: by source, and agent sessions by
    computer too (``agent_sessions:<computer>``), so each has its own."""
    machine = str(profile.get("machine") or "")
    if not machine:
        return str(profile["source"])
    slug = _NOT_WORD.sub("-", machine.casefold()).strip("-")[:60]
    return f"{profile['source']}:{slug}"


_NOT_WORD = re.compile(r"[^\w]+")


# --- the stored profile ------------------------------------------------------------


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z][a-z'-]{2,}", text.lower()) if w not in _STOP]


def _said(c: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    """One conversation's two-word phrases, single words and title phrases,
    as ``topics`` counts them."""
    title = _words(str(c.get("title") or ""))
    titled = {f"{a} {b}" for a, b in zip(title, title[1:], strict=False)}
    words = _words(f"{c.get('title') or ''} {c.get('opener') or ''}")
    return titled | {f"{a} {b}" for a, b in zip(words, words[1:], strict=False)}, set(words), titled


def topics(conversations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recurring two-word phrases (then single words) across openers and
    titles, counted once per conversation. Chosen by counting, not by a model."""
    pairs: Counter[str] = Counter()
    singles: Counter[str] = Counter()
    titled: set[str] = set()
    for c in conversations:
        two, one, named = _said(c)
        titled |= named
        pairs.update(two)
        singles.update(one)
    out: list[dict[str, Any]] = []
    covered: set[str] = set()
    # most frequent first; on a tie a phrase a title used, then alphabetical
    for p, n in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0] not in titled, kv[0])):
        if n < TOPIC_MIN or len(out) >= KEEP_TOPICS:
            break
        if covered & set(p.split()):
            continue  # overlaps a phrase already kept
        out.append({"phrase": p, "count": n})
        covered.update(p.split())
    for w, n in sorted(singles.items(), key=lambda kv: (-kv[1], kv[0])):
        if n >= TOPIC_MIN and w not in covered and len(out) < KEEP_TOPICS:
            out.append({"phrase": w, "count": n})
    return sorted(out, key=lambda t: -t["count"])  # stable: phrases before single words


def _mentions(c: dict[str, Any], phrase: str) -> bool:
    two, one, _ = _said(c)
    return phrase in (two if " " in phrase else one)


def _example(opener: str, phrase: str) -> bool:
    return all(w in _words(opener) for w in phrase.split())


def summarise(
    conversations: list[dict[str, Any]], source: str, machine: str | None = None
) -> dict[str, Any]:
    """The profile that is stored (on the onboarding answer, like the file
    profile): counts, a date range, a few clipped openers, recurring topics and
    tools; for agent sessions, the computer they came from (``machine``) and
    the projects they ran in (``projects``: see ``group``), with which project
    each kept opener and example came from (``openers_from``,
    ``examples_from``). No replies, no transcripts, no paths, no addresses."""
    dates = sorted(c["date"] for c in conversations if c.get("date"))
    tools: Counter[str] = Counter()
    for c in conversations:
        tools.update(set(c.get("tools") or []))
    found = topics(conversations)
    examples = {
        t["phrase"]: [c for c in conversations if c.get("opener") and _example(c["opener"], t["phrase"])][:3]
        for t in found
    }  # fmt: skip
    openers = [c for c in conversations if c.get("opener")][-KEEP_OPENERS:]
    out = {
        "source": source,  # "chat_export" | "agent_sessions"
        "conversations": len(conversations),
        "from": dates[0] if dates else "",
        "to": dates[-1] if dates else "",
        "openers": [c["opener"] for c in openers],
        "topics": found,
        "examples": {p: [c["opener"] for c in cs] for p, cs in examples.items()},
        "tools": dict(tools.most_common(KEEP_TOOLS)),
        **({"machine": machine[:80]} if machine else {}),
    }
    if source == "agent_sessions":
        projects, ref = group(conversations, [t["phrase"] for t in found])
        out["projects"] = projects
        out["openers_from"] = [ref[id(c)] for c in openers]
        out["examples_from"] = {p: [ref[id(c)] for c in cs] for p, cs in examples.items()}
    return out


# --- projects: agent sessions by where they ran ------------------------------------

MAX_PROJECTS = 200
PROJECTS_WITH_OPENERS = 12
PROJECT_OPENERS = 3
# folders that hold projects rather than being one: a session in a folder
# under one of these is never folded into it
CONTAINERS = frozenset(
    "code src source sources dev development projects project repos repositories repo git "
    "work workspace workspaces documents desktop downloads sites apps tmp temp".split()
)
NO_FOLDER, HOME_FOLDER, OTHER_FOLDERS = "~none", "~home", "~other"
PLACE_NAMES = {NO_FOLDER: "No folder recorded", HOME_FOLDER: "Home folder",
               OTHER_FOLDERS: "Other folders"}  # fmt: skip


def _path(cwd: str) -> tuple[list[str], int]:
    """A recorded working directory as its folder names, and how many of them
    are the home folder (0 when it is not under one). Cut at the first hidden
    folder below a visible one: ``code/site/.worktrees/x`` is ``code/site``."""
    parts = [p for p in re.split(r"[\\/]+", cwd.strip()) if p]
    home = 0
    for rx, _ in _HOMES:
        m = rx.match(cwd.strip())
        if m:
            home = len([p for p in re.split(r"[\\/]+", m.group(0)) if p])
            break
    for i in range(home + 1, len(parts)):
        if parts[i].startswith("."):
            parts = parts[:i]
            break
    return parts, home


# what in a folder's name looks like a key, not a word ("token-service" is a name)
_OPAQUE = re.compile(r"(?=[A-Za-z+/=]*[0-9])[A-Za-z0-9+/=]{24,}|\bsk-[A-Za-z0-9_-]{12,}"
                     r"|\b(ghp|gho|xox[abp])[_-]|\bAKIA[0-9A-Z]{12,}")


def _plain_name(name: str) -> bool:
    return bool(name.strip()) and not _OPAQUE.search(name)


def group(conversations: list[dict[str, Any]],
          phrases: list[str]) -> tuple[list[dict[str, Any]], dict[int, str]]:  # fmt: skip
    """Sessions by the project they ran in: ``[{id, name, norm, repo?, alt?,
    sessions, from, to, topics, openers?}]`` (most sessions first), and each
    conversation's project id (by ``id()``).

    A project is the folder a session ran in, as its own name (never the path
    or the user folder): a working directory below another one sessions also
    ran in is that one's (``site/web`` is ``site``), unless that one only holds
    projects (``CONTAINERS``). Folders with the same repository (a hash of its
    address, when a session recorded one) are one project; one that knows no
    repository joins a project of the same name. Sessions with no working
    directory, in the home folder itself, or past ``MAX_PROJECTS`` are
    counted under places that are no project (``~…`` ids): they cannot be
    left out on their own. ``topics``: how many of the project's sessions
    say each of ``phrases`` (as ``topics`` counts them)."""
    seen: dict[str, tuple[list[str], int]] = {}
    where: list[str] = []
    for c in conversations:
        parts, home = _path(str(c.get("cwd") or ""))
        if not parts:
            where.append(NO_FOLDER)
        elif len(parts) <= home:
            where.append(HOME_FOLDER)
        else:
            key = "/".join(parts).casefold()
            seen.setdefault(key, (parts, home))
            where.append(key)
    # fold a folder into the shallowest folder above it that sessions also ran in
    fold: dict[str, str] = {}
    for key in seen:
        up = [a for a, (parts, home) in seen.items()
              if key.startswith(a + "/") and len(parts) > home and relevant.norm(parts[-1]) not in CONTAINERS]  # fmt: skip
        fold[key] = min(up, key=len) if up else key
    groups: dict[str, list[dict[str, Any]]] = {}
    for c, w in zip(conversations, where, strict=True):
        groups.setdefault(fold.get(w, w), []).append(c)

    def piece(key: str, convs: list[dict[str, Any]]) -> dict[str, Any] | None:
        name = seen[key][0][-1]
        remotes = Counter(str(c["remote"]) for c in convs if c.get("remote"))
        url = remotes.most_common(1)[0][0] if remotes else ""
        if not _plain_name(name):
            name = f"Unnamed folder {hashlib.sha1(key.encode()).hexdigest()[:6]}"
        return relevant.work(name, repo=relevant.repo_id(url), alt=relevant.norm(relevant.repo_name(url)))

    # one project per piece of work: the same repository, or else the same name
    work: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    places: dict[str, list[dict[str, Any]]] = {}
    for key, convs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        p = piece(key, convs) if key in seen else None
        if p is None:
            places.setdefault(key if key.startswith("~") else NO_FOLDER, []).extend(convs)
            continue
        twin = next((i for i, (q, _) in enumerate(work) if relevant.same(p, q)), None)
        if twin is None:
            work.append((p, list(convs)))
            continue
        q, have = work[twin]
        if p.get("repo") and not q.get("repo"):  # the repository one of them knows
            q = {**q, "id": p["id"], "repo": p["repo"], **({"alt": p["alt"]} if p.get("alt") else {})}
        work[twin] = (q, have + list(convs))
    work.sort(key=lambda pc: -len(pc[1]))
    if len(work) > MAX_PROJECTS:
        places.setdefault(OTHER_FOLDERS, []).extend(c for _, cs in work[MAX_PROJECTS:] for c in cs)
        work = work[:MAX_PROJECTS]
    out: list[dict[str, Any]] = []
    ref: dict[int, str] = {}
    entries = [(p, cs) for p, cs in work] + [
        ({"id": k, "name": PLACE_NAMES[k]}, cs) for k, cs in places.items() if cs]
    for n, (p, convs) in enumerate(entries):
        dates = sorted(c["date"] for c in convs if c.get("date"))
        entry = {**{k: v for k, v in p.items() if k != "kind"}, "sessions": len(convs),
                 "from": dates[0] if dates else "", "to": dates[-1] if dates else "",
                 "topics": {ph: k for ph in phrases if (k := sum(1 for c in convs if _mentions(c, ph)))}}  # fmt: skip
        if n < PROJECTS_WITH_OPENERS and not p["id"].startswith("~"):
            latest = sorted((c for c in convs if c.get("opener")), key=lambda c: c.get("date") or "")
            entry["openers"] = [c["opener"] for c in latest[-PROJECT_OPENERS:]]
        out.append(entry)
        for c in convs:
            ref[id(c)] = p["id"]
    return out, ref


def piece_of(project: dict[str, Any]) -> dict[str, Any] | None:
    """A stored project as a piece of work, or None for a place that is no project."""
    if not str(project.get("id") or "").startswith(("r:", "n:")):
        return None
    return {"kind": "work", **{k: project[k] for k in ("id", "name", "norm", "repo", "alt") if k in project}}


def counted(prof: dict[str, Any], said: list[dict[str, Any]]) -> dict[str, Any]:
    """A stored summary as it counts now: what the person said is not relevant
    left out, by code, before anything is read from it.

    * agent sessions grouped by project: the projects left out are gone from
      the counts, the date range, the topics (each a sum over the projects
      kept) and the openers and examples (by ``openers_from`` /
      ``examples_from``); ``projects`` holds only the ones kept;
    * a chat export: a topic left out is gone, and so is every kept request
      line that says it;
    * a summary from before projects were kept: as it is (nothing in it can
      be told apart; bringing those sessions in again groups them).
    ``left_out``: how many of its pieces were left out."""
    if prof.get("source") == "chat_export" and said:
        off = [t["phrase"] for t in prof.get("topics") or []
               if relevant.left_out(relevant.topic(t["phrase"]), said)]  # fmt: skip
        if not off:
            return prof

        def keep(line: str) -> bool:
            return not any(_example(line, ph) for ph in off)

        return {**prof, "topics": [t for t in prof.get("topics") or [] if t["phrase"] not in off],
                "examples": {p: [x for x in xs if keep(x)] for p, xs in (prof.get("examples") or {}).items()
                             if p not in off},
                "openers": [x for x in prof.get("openers") or [] if keep(x)], "left_out": len(off)}  # fmt: skip
    projects = [p for p in prof.get("projects") or [] if isinstance(p, dict) and p.get("id")]
    if not projects or not said:
        return prof
    off = {p["id"] for p in projects if relevant.left_out(piece_of(p), said)}
    if not off:
        return prof
    kept = [p for p in projects if p["id"] not in off]
    dates = sorted(d for p in kept for d in (p.get("from"), p.get("to")) if d)
    found = []
    for t in prof.get("topics") or []:
        n = sum(int((p.get("topics") or {}).get(t["phrase"]) or 0) for p in kept)
        if n >= TOPIC_MIN:
            found.append({"phrase": t["phrase"], "count": n})
    src = prof.get("examples_from") or {}
    return {
        **prof,
        "conversations": sum(int(p.get("sessions") or 0) for p in kept),
        "from": dates[0] if dates else "", "to": dates[-1] if dates else "",
        "topics": sorted(found, key=lambda t: -t["count"]),
        "examples": {ph: [x for x, r in zip(xs, src.get(ph) or [], strict=False) if r not in off]
                     for ph, xs in (prof.get("examples") or {}).items()},
        "openers": [x for x, r in zip(prof.get("openers") or [], prof.get("openers_from") or [], strict=False)
                    if r not in off],
        "projects": kept, "left_out": len(off),
    }  # fmt: skip


def merge(a: dict[str, Any] | None, b: dict[str, Any]) -> dict[str, Any]:
    """Profiles by source, and agent sessions by computer (``key_of``): reading
    one again replaces its own profile and no other."""
    out = dict(a or {})
    out[key_of(b)] = b
    return out
