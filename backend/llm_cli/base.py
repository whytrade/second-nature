"""The adapter contract: how to build one headless call for a vendor CLI and how
to read its answer. Each adapter module states which of its flags were checked
against the CLI's own ``--help`` (see docs/connections.md)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .runner import Completed

_VERSION = re.compile(r"\d+\.\d+(?:\.\d+)?(?:[-+.][0-9A-Za-z.\-]+)?")


@dataclass
class Parsed:
    text: str = ""
    tokens_in: int | None = None
    tokens_out: int | None = None
    model: str = ""
    error: str | None = None
    signed_out: bool = False


@dataclass(frozen=True)
class Adapter:
    key: str  # what settings store: settings.llm.cli / apps.<app> = "cli:<key>[:model]"
    binary: str
    provider: str  # the API-key tile this plan belongs to (connections.PROVIDERS key)
    package: str  # the vendor's own package: what Log in sets up when the client is missing
    # Strongest first: Log in picks the first and saves it; Settings may pick
    # another. Empty = the client's own default.
    models: tuple[str, ...] = ()
    # Where the client's own sign-in page lives: a sign-in link the client
    # prints is offered to the person only when it is on one of these hosts.
    login_hosts: tuple[str, ...] = ()
    passthrough: tuple[str, ...] = ()  # the CLI's own config-dir variables
    set_env: dict[str, str] = field(default_factory=dict)
    # The client's docs do not say it reads the request from stdin: Log in's
    # check sends a code on stdin only and passes only when it comes back.
    stdin_unverified: bool = False

    def argv(self, exe: str, *, model: str, work: str, ctl: str) -> list[str]:
        raise NotImplementedError

    def login_argv(self, exe: str) -> list[str] | None:
        """The client's own sign-in command (it opens this machine's browser).
        None = the client has none: its first call signs in."""
        return None

    def prepare(self, ctl: str) -> None:
        """Write any control files the call needs (into ``ctl``, never ``work``)."""

    def parse(self, done: Completed, ctl: str) -> Parsed:
        raise NotImplementedError

    def version_argv(self, exe: str) -> list[str]:
        return [exe, "--version"]

    def status_argv(self, exe: str) -> list[str] | None:
        """A local login check that makes no model call; None = there is none."""
        return None

    def status(self, done: Completed) -> bool | None:
        return None

    def plan(self, done: Completed) -> str | None:
        """The plan the signed-in account is on, as the same local login check
        reports it (one short word, e.g. its tier); None when it reports none.
        Read from that check's output only: never guessed, never an account detail."""
        return None


_PLAN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,23}")


def plan_label(value: Any) -> str | None:
    """A reported plan as a plain label ("max" → "Max"); None unless it is one short word or two."""
    if not isinstance(value, str) or not _PLAN_WORD.fullmatch(value.strip()):
        return None
    v = value.strip().replace("_", " ")
    return v[:1].upper() + v[1:]


def version_of(text: str) -> str | None:
    m = _VERSION.search(text or "")
    return m.group(0) if m else None


def first_json(text: str) -> Any | None:
    """The first JSON object in ``text`` (log lines before it are skipped)."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(text or ""):
        if ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def as_int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0
