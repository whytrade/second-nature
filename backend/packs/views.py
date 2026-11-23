# OWNER: PACKS
"""Pack views: what a pack shows in the app, written as data.

A pack may ship ``packs/<key>/views.toml`` beside ``pack.toml``. Each view is
a page the app draws from its own few parts (sections of rows, a row opens to
show more, at most one verb on a row and one control on a section). A pack
writes no interface code and no styles: it names its own tools and fields.

    [[view]]                    a page at /v/<pack>/<key>, listed in the sidebar
    key, name, mark             mark: one of the app's mark names

    [[view.section]]            a group of rows
    key, name, mark?
    read                        one of this pack's READ tools; run through
                                ``tools.call`` (audited) each time the view opens
    input = {}                  fixed input for it (validated against its model)
    rows                        the list field of its output; each item is a row
    title                       the item field that titles the row
    facts = []                  up to three short item fields shown on the row
    details = []                item fields shown, labelled, when the row opens
    text / video / image        an item field shown when the row opens: words,
                                or an address in this app (``/api/...``)

    [view.section.verb]         at most one verb on each row
    label, tool                 one of this pack's tools, any effect
    from_row = {input = "path"} tool input field = the row's field
    input = {}                  fixed input (a prefill when the field is asked)
    ask = []                    input fields asked in a short form before it runs

    [view.section.control]      at most one control on the section: like a
                                verb, without ``from_row``

Everything is checked against the tools' typed models when the views load,
each view on its own (``ViewError`` names the file and what is wrong): a view
that fails hides only itself, and ``failures_of`` says why in a sentence. The
views are checked again when ``views.toml`` changes or the pack's tools load
again (``packs.load_tools``), so nothing restarts. A verb runs as the person
who pressed it, through ``tools.call``; a tool whose effect is
send/spend/delete/publish is never run from a view: it becomes a task at the
run gate, exactly as the engine gates it (``run_verb``).
"""

from __future__ import annotations

import logging
import re
import tomllib
import types
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from .. import db, tools
from ..session import Session
from . import UnknownPack, available, file_stamp, installed, load_error, tools_version

FILE = "views.toml"
log = logging.getLogger(__name__)
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_MARK = re.compile(r"^[a-z][a-z0-9]{1,23}$")
MAX_VIEWS = 4
MAX_SECTIONS = 6
MAX_FACTS = 3
MAX_DETAILS = 8
MAX_ASK = 6
MAX_ROWS = 200
NAME_MAX = 40
LABEL_MAX = 24

_VIEW_KEYS = {"key", "name", "mark", "section"}
_SECTION_KEYS = {"key", "name", "mark", "read", "input", "rows", "title", "facts", "details",
                 "text", "video", "image", "verb", "control"}  # fmt: skip
_VERB_KEYS = {"label", "tool", "from_row", "input", "ask"}


class ViewError(ValueError):
    """A view that cannot be drawn: says which file and what is wrong."""


@dataclass(frozen=True)
class Verb:
    label: str
    tool: str
    from_row: dict[str, str] = field(default_factory=dict)  # tool input field -> row field
    input: dict[str, Any] = field(default_factory=dict)
    ask: tuple[str, ...] = ()


@dataclass(frozen=True)
class Section:
    key: str
    name: str
    read: str
    rows: str
    title: str
    mark: str | None = None
    input: dict[str, Any] = field(default_factory=dict)
    facts: tuple[str, ...] = ()
    details: tuple[str, ...] = ()
    text: str | None = None
    video: str | None = None
    image: str | None = None
    verb: Verb | None = None
    control: Verb | None = None


@dataclass(frozen=True)
class View:
    pack: str
    key: str
    name: str
    mark: str
    sections: tuple[Section, ...]


# --- parsing: shape only ------------------------------------------------------------------


def _text(where: str, raw: dict, key: str, *, limit: int = NAME_MAX, required: bool = True) -> str:
    value = raw.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ViewError(f"{where}: {key!r} must be a non-empty string")
    if len(value) > limit:
        raise ViewError(f"{where}: {key!r} is longer than {limit} characters")
    return value.strip()


def _key(where: str, raw: dict) -> str:
    value = raw.get("key")
    if not isinstance(value, str) or not _KEY.match(value):
        raise ViewError(f"{where}: 'key' must be lowercase letters, digits or _ (got {value!r})")
    return value


def _mark(where: str, value: Any, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not _MARK.match(value):
        raise ViewError(f"{where}: 'mark' must be one of the app's mark names (got {value!r})")
    return value


def _names(where: str, raw: dict, key: str, limit: int) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ViewError(f"{where}: {key!r} must be a list of field names")
    if len(value) > limit:
        raise ViewError(f"{where}: {key!r} has {len(value)} fields; at most {limit}")
    if len(set(value)) != len(value):
        raise ViewError(f"{where}: {key!r} names a field twice")
    return tuple(value)


def _table(where: str, raw: dict, key: str) -> dict[str, Any]:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        raise ViewError(f"{where}: {key!r} must be a table")
    return dict(value)


def _unknown(where: str, raw: dict, allowed: set[str]) -> None:
    extra = sorted(set(raw) - allowed)
    if extra:
        raise ViewError(f"{where}: unknown {'keys' if len(extra) > 1 else 'key'} {extra}")


def _verb(where: str, raw: Any, *, on_row: bool) -> Verb | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ViewError(f"{where}: must be a table")
    _unknown(where, raw, _VERB_KEYS if on_row else _VERB_KEYS - {"from_row"})
    from_row = _table(where, raw, "from_row")
    if not all(isinstance(v, str) and v for v in from_row.values()):
        raise ViewError(f"{where}: 'from_row' maps tool input fields to row field names")
    return Verb(
        label=_text(where, raw, "label", limit=LABEL_MAX),
        tool=_text(where, raw, "tool", limit=120),
        from_row=from_row,
        input=_table(where, raw, "input"),
        ask=_names(where, raw, "ask", MAX_ASK),
    )


def _section(where: str, raw: Any) -> Section:
    if not isinstance(raw, dict):
        raise ViewError(f"{where}: must be a table")
    _unknown(where, raw, _SECTION_KEYS)
    key = _key(where, raw)
    where = f"{where} {key!r}"
    one = {k: raw.get(k) for k in ("text", "video", "image")}
    for k, v in one.items():
        if v is not None and (not isinstance(v, str) or not v):
            raise ViewError(f"{where}: {k!r} must be a field name")
    return Section(
        key=key,
        name=_text(where, raw, "name"),
        mark=_mark(where, raw.get("mark"), required=False),
        read=_text(where, raw, "read", limit=120),
        input=_table(where, raw, "input"),
        rows=_text(where, raw, "rows", limit=64),
        title=_text(where, raw, "title", limit=64),
        facts=_names(where, raw, "facts", MAX_FACTS),
        details=_names(where, raw, "details", MAX_DETAILS),
        text=one["text"],
        video=one["video"],
        image=one["image"],
        verb=_verb(f"{where} verb", raw.get("verb"), on_row=True),
        control=_verb(f"{where} control", raw.get("control"), on_row=False),
    )


def _listed(raw: dict, source: str) -> list[Any]:
    """The file's ``[[view]]`` tables; what is wrong with the file as a whole raises."""
    _unknown(source, raw, {"view"})
    listed = raw.get("view", [])
    if not isinstance(listed, list) or not listed:
        raise ViewError(f"{source}: declare views as [[view]] tables")
    if len(listed) > MAX_VIEWS:
        raise ViewError(f"{source}: {len(listed)} views; a pack has at most {MAX_VIEWS}")
    return listed


def _view(pack: str, source: str, i: int, v: Any) -> View:
    """One ``[[view]]`` table, shape-checked."""
    where = f"{source} view {i + 1}"
    if not isinstance(v, dict):
        raise ViewError(f"{where}: must be a table")
    _unknown(where, v, _VIEW_KEYS)
    key = _key(where, v)
    where = f"{source} view {key!r}"
    sections = v.get("section", [])
    if not isinstance(sections, list) or not sections:
        raise ViewError(f"{where}: needs at least one [[view.section]]")
    if len(sections) > MAX_SECTIONS:
        raise ViewError(f"{where}: {len(sections)} sections; at most {MAX_SECTIONS}")
    secs = tuple(_section(f"{where} section", s) for s in sections)
    if len({s.key for s in secs}) != len(secs):
        raise ViewError(f"{where}: two sections share a key")
    return View(pack=pack, key=key, name=_text(where, v, "name"),
                mark=_mark(where, v.get("mark"), required=True) or "", sections=secs)  # fmt: skip




# --- checking: against the tools' typed models -----------------------------------------


def _list_item(model: type[BaseModel], name: str) -> type[BaseModel] | None:
    """The row model when ``model.name`` is ``list[SomeModel]``, else None."""
    info = model.model_fields.get(name)
    if info is None:
        return None
    ann = info.annotation
    if typing.get_origin(ann) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        ann = args[0] if len(args) == 1 else None
    if typing.get_origin(ann) is not list:
        return None
    (item,) = typing.get_args(ann) or (None,)
    return item if isinstance(item, type) and issubclass(item, BaseModel) else None


def _own_tool(where: str, pack: str, name: str) -> tools.RegisteredTool:
    try:
        reg = tools.get(name)
    except tools.ToolNotFound:
        raise ViewError(f"{where}: no tool named {name!r}") from None
    if reg.pack != pack:
        raise ViewError(f"{where}: {name!r} belongs to pack {reg.pack!r}; a view uses its own tools")
    return reg


def _schema_field(model: type[BaseModel], name: str) -> dict[str, Any]:
    """One input field's JSON schema, with ``$ref`` and ``Optional`` unwrapped."""
    schema = model.model_json_schema()
    prop = dict(schema.get("properties", {}).get(name) or {})
    defs = schema.get("$defs", {})
    if "anyOf" in prop:
        options = [o for o in prop["anyOf"] if o.get("type") != "null"]
        if len(options) == 1:
            prop = {**options[0], **{k: v for k, v in prop.items() if k != "anyOf"}}
    ref = prop.pop("$ref", None)
    if ref:
        prop = {**defs.get(ref.rsplit("/", 1)[-1], {}), **prop}
    return prop


def form_field(model: type[BaseModel], name: str, value: Any = None) -> dict[str, Any]:
    """What the app needs to ask one input field: a Field (text, number) or a
    Pick (a few named choices, yes/no). Raises ViewError for a field a short
    form cannot ask (lists, tables, nested models)."""
    info = model.model_fields[name]
    prop = _schema_field(model, name)
    has = value is not None
    default = value if has else (None if info.is_required() else info.get_default(call_default_factory=True))
    out: dict[str, Any] = {
        "name": name,
        "label": prop.get("title") or name.replace("_", " ").capitalize(),
        "required": info.is_required() and not has,
        "value": default,
    }
    kind = prop.get("type")
    if "enum" in prop or "const" in prop:
        options = prop.get("enum") or [prop["const"]]
        return {**out, "kind": "pick", "options": [str(o) for o in options]}
    if kind == "boolean":
        return {**out, "kind": "pick", "options": ["yes", "no"],
                "value": None if default is None else ("yes" if default else "no")}  # fmt: skip
    if kind in ("integer", "number"):
        limits = {k: prop[k] for k in ("minimum", "maximum") if k in prop}
        return {**out, "kind": "number", "step": 1 if kind == "integer" else "any", **limits}
    if kind == "string":
        return {**out, "kind": "text", "max": prop.get("maxLength")}
    raise ViewError(f"input field {name!r} ({kind or 'complex'}) cannot be asked in a short form")


def _check_verb(where: str, pack: str, verb: Verb, item: type[BaseModel] | None) -> None:
    reg = _own_tool(where, pack, verb.tool)
    fields = reg.input_model.model_fields
    for target, source in verb.from_row.items():
        if target not in fields:
            raise ViewError(f"{where}: {verb.tool} has no input field {target!r}")
        if item is None or source not in item.model_fields:
            raise ViewError(f"{where}: rows have no field {source!r}")
    for name in [*verb.input, *verb.ask]:
        if name not in fields:
            raise ViewError(f"{where}: {verb.tool} has no input field {name!r}")
    both = set(verb.ask) & set(verb.from_row)
    if both:
        raise ViewError(f"{where}: {sorted(both)} come from the row; they cannot also be asked")
    for name in verb.ask:
        try:
            form_field(reg.input_model, name, verb.input.get(name))
        except ViewError as e:
            raise ViewError(f"{where}: {e}") from None
    missing = [n for n, f in fields.items()
               if f.is_required() and n not in verb.from_row and n not in verb.input and n not in verb.ask]  # fmt: skip
    if missing:
        raise ViewError(f"{where}: {verb.tool} needs {missing}; take them from_row, input or ask")


def check(view: View) -> View:
    """Check every name in ``view`` against the typed tools it uses."""
    tools.load_all()
    for s in view.sections:
        where = f"{view.pack}/{FILE} view {view.key!r} section {s.key!r}"
        reg = _own_tool(where, view.pack, s.read)
        if reg.effect != "read":
            raise ViewError(f"{where}: {s.read!r} has effect {reg.effect!r}; a section reads")
        try:
            reg.input_model.model_validate(s.input)
        except ValidationError as e:
            said = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
            raise ViewError(f"{where}: input for {s.read!r} is not valid ({said})") from None
        item = _list_item(reg.output_model, s.rows)
        if item is None:
            raise ViewError(f"{where}: {s.read!r} output has no list of rows named {s.rows!r}")
        for name in (s.title, *s.facts, *s.details, s.text, s.video, s.image):
            if name is not None and name not in item.model_fields:
                raise ViewError(f"{where}: rows of {s.read!r} have no field {name!r}")
        if s.verb is not None:
            _check_verb(f"{where} verb", view.pack, s.verb, item)
        if s.control is not None:
            _check_verb(f"{where} control", view.pack, s.control, None)
    return view


def _each(pack: str, text: str, source: str) -> list[tuple[str | None, View | ViewError]]:
    """Every view the file declares, each parsed and checked on its own: the
    view, or the ViewError saying why it does not show. A problem with the
    file as a whole (not TOML, no ``[[view]]``, too many views) raises."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ViewError(f"{source}: not valid TOML: {e}") from None
    out: list[tuple[str | None, View | ViewError]] = []
    keys: set[str] = set()
    for i, v in enumerate(_listed(raw, source)):
        key = v.get("key") if isinstance(v, dict) else None
        key = key if isinstance(key, str) and _KEY.match(key) else None
        try:
            if key in keys:
                raise ViewError(f"{source} view {key!r}: another view has this key")
            out.append((key, check(_view(pack, source, i, v))))
        except ViewError as e:
            out.append((key, e))
        if key:
            keys.add(key)
    return out


def load(pack: str, text: str, source: str = FILE) -> list[View]:
    """Parse and check one ``views.toml``; the first problem raises."""
    found = _each(pack, text, f"{pack}/{source}")
    for _, v in found:
        if isinstance(v, ViewError):
            raise v
    return [v for _, v in found if isinstance(v, View)]


@dataclass(frozen=True)
class Failed:
    """A view that does not show, and why in a plain sentence. ``key`` is
    None when it is the pack or its whole ``views.toml`` that does not load."""

    pack: str
    key: str | None
    reason: str


def _sentence(e: ViewError) -> str:
    """``<where>: <what>`` as a sentence: what is wrong, then where."""
    where, _, what = str(e).partition(": ")
    return f"{what[:1].upper()}{what[1:]} ({where})." if what else str(e)


def _sort(pack: str, path: Path) -> tuple[tuple[View, ...], tuple[Failed, ...]]:
    wrong = load_error(pack)  # pack.toml or tools.py: the pack's own files
    failed = [Failed(pack, None, wrong)] if wrong else []
    found: list[tuple[str | None, View | ViewError]] = []
    if path.is_file():
        try:
            found = _each(pack, path.read_text(encoding="utf-8"), f"{pack}/{FILE}")
        except ViewError as e:
            failed.append(Failed(pack, None, _sentence(e)))
        except (OSError, UnicodeDecodeError) as e:
            failed.append(Failed(pack, None, f"{pack}/{FILE} does not read: {e}."))
    failed += [Failed(pack, k, _sentence(v)) for k, v in found if isinstance(v, ViewError)]
    for f in failed:
        log.warning("pack view not shown: %s", f.reason)
    return tuple(v for _, v in found if isinstance(v, View)), tuple(failed)


_loaded: dict[str, tuple[Any, tuple[View, ...], tuple[Failed, ...]]] = {}


def _state(pack: str) -> tuple[tuple[View, ...], tuple[Failed, ...]]:
    """A pack's views that check and those that do not. Checked again when
    ``views.toml`` changes or the pack's tools load again, so an added or
    edited view shows on the next open, with no restart."""
    tools.load_all()  # loads again any pack whose files changed
    info = next((p for p in available() if p.key == pack), None)
    if info is None or info.path is None:
        raise UnknownPack(pack)
    path = info.path / FILE
    stamp = (file_stamp(path), tools_version(pack))
    hit = _loaded.get(pack)
    if hit is None or hit[0] != stamp:
        hit = (stamp, *_sort(pack, path))
        _loaded[pack] = hit
    return hit[1], hit[2]


def views_of(pack: str) -> tuple[View, ...]:
    """A pack's views that check (none when it ships no ``views.toml``)."""
    return _state(pack)[0]


def failures_of(pack: str) -> tuple[Failed, ...]:
    """What of a pack does not show, each with its reason."""
    return _state(pack)[1]


# --- per tenant ---------------------------------------------------------------------------


class NotShown(LookupError):
    """No such view here. ``reason`` says why when the view is declared but
    does not show (for the person adding it), else None."""

    def __init__(self, pack: str, key: str, reason: str | None = None):
        super().__init__(f"no view {pack}/{key} in this workspace")
        self.reason = reason


def for_tenant(conn: db.TenantConn) -> list[View]:
    """The views of the packs this workspace installed, in pack order. A view
    that does not check hides only itself."""
    on = installed(conn)
    return [v for p in available() if p.key in on for v in views_of(p.key)]


def failed_for(conn: db.TenantConn) -> list[Failed]:
    """What of this workspace's installed packs does not show, and why."""
    on = installed(conn)
    return [f for p in available() if p.key in on for f in failures_of(p.key)]


def _why_not(conn: db.TenantConn, pack: str, key: str) -> str | None:
    info = next((p for p in available() if p.key == pack), None)
    if info is None:
        return None
    if pack not in installed(conn):
        return f"{info.name} is not installed in this workspace. Install it in Settings, Packs."
    shown, failed = _state(pack)
    mine = [f for f in failed if f.key == key]
    whole = [f for f in failed if f.key is None]
    if mine or (whole and not shown and not any(f.key for f in failed)):
        return " ".join(f.reason for f in (*whole, *mine))
    return None


def find(conn: db.TenantConn, pack: str, key: str) -> View:
    """One view of an installed pack; NotShown otherwise (another
    workspace's packs are not this one's business)."""
    for v in for_tenant(conn):
        if v.pack == pack and v.key == key:
            return v
    raise NotShown(pack, key, _why_not(conn, pack, key))


def failure(f: Failed) -> dict[str, Any]:
    return {"pack": f.pack, "key": f.key, "reason": f.reason}


def summary(view: View) -> dict[str, Any]:
    return {"pack": view.pack, "key": view.key, "name": view.name, "mark": view.mark}


def _value(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    return str(v)


def _address(v: Any) -> str | None:
    """Only an address in this app is shown (never a page elsewhere)."""
    s = _value(v)
    return s if s.startswith("/api/") and "//" not in s else None


def _verb_out(verb: Verb | None) -> dict[str, Any] | None:
    if verb is None:
        return None
    reg = tools.get(verb.tool)
    return {
        "label": verb.label,
        "effect": reg.effect,
        "asks_a_person": reg.effect in tools.GATED_EFFECTS,
        "ask": [form_field(reg.input_model, n, verb.input.get(n)) for n in verb.ask],
    }


def _row(s: Section, item: dict[str, Any], labels: dict[str, str]) -> dict[str, Any]:
    return {
        "title": _value(item.get(s.title)) or "Untitled",
        "facts": [t for t in (_value(item.get(f)) for f in s.facts) if t],
        "details": [{"label": labels.get(f, f), "value": _value(item.get(f))}
                    for f in s.details if _value(item.get(f))],  # fmt: skip
        "text": _value(item.get(s.text)) if s.text else None,
        "video": _address(item.get(s.video)) if s.video else None,
        "image": _address(item.get(s.image)) if s.image else None,
        # what the row's verb takes from it, by tool input name
        "args": {t: item.get(f) for t, f in (s.verb.from_row.items() if s.verb else ())},
    }


def read_section(conn: db.TenantConn, session: Session, view: View, s: Section) -> dict[str, Any]:
    """One section with its rows: its read tool runs through ``tools.call``
    (validated, audited) as the person looking."""
    out: dict[str, Any] = {
        "key": s.key,
        "name": s.name,
        "mark": s.mark,
        "verb": _verb_out(s.verb),
        "control": _verb_out(s.control),
        "rows": [],
        "error": None,
    }
    try:
        result = tools.call(s.read, dict(s.input), conn=conn, session=session)
    except tools.ToolError as e:
        return {**out, "error": str(e.original)[:200] or "It could not be read"}
    except (tools.GateDenied, tools.ToolValidationError):
        return {**out, "error": "It could not be read"}
    item = _list_item(tools.get(s.read).output_model, s.rows)
    labels = {n: (f.title or n.replace("_", " ").capitalize())
              for n, f in (item.model_fields.items() if item else ())}  # fmt: skip
    items = result.model_dump(mode="json").get(s.rows) or []
    return {**out, "rows": [_row(s, i, labels) for i in items[:MAX_ROWS]]}


def read(conn: db.TenantConn, session: Session, view: View) -> dict[str, Any]:
    return {"view": summary(view), "sections": [read_section(conn, session, view, s) for s in view.sections]}


class NotAsked(ValueError):
    """The request named an input the verb does not ask for."""


def _payload(verb: Verb, row: dict[str, Any] | None, asked: dict[str, Any]) -> dict[str, Any]:
    extra = sorted(set(asked) - set(verb.ask))
    if extra:
        raise NotAsked(f"{verb.label} does not ask for {extra}")
    if row is not None and set(row) - set(verb.from_row):
        raise NotAsked(f"{verb.label} takes only {sorted(verb.from_row)} from a row")
    payload = {**{t: (row or {}).get(t) for t in verb.from_row}, **verb.input}
    reg = tools.get(verb.tool)
    for name in verb.ask:
        if name in asked and asked[name] not in (None, ""):
            value = asked[name]
            if _schema_field(reg.input_model, name).get("type") == "boolean":
                value = value in (True, "yes")
            payload[name] = value
    return payload


def run_verb(
    conn: db.TenantConn,
    session: Session,
    view: View,
    section: str,
    *,
    row: dict[str, Any] | None,
    asked: dict[str, Any],
) -> dict[str, Any]:
    """Run a section's row verb (``row`` given) or its control.

    A read or write tool runs now, as the person who pressed it, through
    ``tools.call``. A send/spend/delete/publish tool does not run here: it
    becomes a one-off task whose spec is that call, and the engine's own run
    gate (``gates.needs_human``) decides — parked for a person with a pending
    proposal, unless a confirmed prior covers that exact tool, in which case
    the task is queued and the worker passes the gate with its receipt."""
    s = next((x for x in view.sections if x.key == section), None)
    if s is None:
        raise LookupError(f"no section {section!r} in {view.pack}/{view.key}")
    verb = s.verb if row is not None else s.control
    if verb is None:
        raise LookupError(f"{view.pack}/{view.key} {section!r} has no {'verb' if row is not None else 'control'}")
    payload = _payload(verb, row, asked)
    reg = tools.get(verb.tool, conn)
    if reg.effect not in tools.GATED_EFFECTS:
        out = tools.call(verb.tool, payload, conn=conn, session=session)
        return {"status": "ok", "tool": verb.tool, "output": out.model_dump(mode="json")}
    return _ask_a_person(conn, session, view, verb, reg, payload)


def _ask_a_person(conn, session, view: View, verb: Verb, reg, payload: dict) -> dict[str, Any]:
    from ..engine import gates  # noqa: PLC0415 — the engine imports packs
    from ..engine import tasks as task_ops  # noqa: PLC0415

    try:
        reg.input_model.model_validate(payload)
    except ValidationError as ve:
        errors = ve.errors(include_url=False)
        tools.log_refusal(reg, payload, session=session, reason=f"invalid input: {errors}")
        raise tools.ToolValidationError(reg.name, errors) from ve
    made = tools.call(
        "tasks.create",
        {
            "title": f"{verb.label} ({view.name})"[:300],
            "kind": "ops",
            "description": f"Asked from {view.name}.",
            "spec": {"tool": reg.name, "args": payload},
            # pressing the verb was the plan; the run gate still asks
            "gate_policy": {"plan": False},
        },
        conn=conn,
        session=session,
    )
    task = task_ops.require_task(conn, made.task_id)
    gate = gates.needs_human(conn, task, "run", reg.name)
    if not gate.human:
        return {"status": "queued", "tool": reg.name, "task": task["ref"]}
    proposal = gates.park(
        conn,
        task,
        "run",
        kind="change",
        title=f"Run {reg.name} for {task['ref']}?",
        body=f"{task['title']}. {gate.reason}.",
        payload={"tool": reg.name, "args": payload},
    )
    tools.log_refusal(
        reg,
        payload,
        session=session,
        reason=f"view {view.pack}/{view.key}: not run, proposal {proposal['id']} asks a person",
    )
    return {
        "status": "needs_person",
        "tool": reg.name,
        "task": task["ref"],
        "proposal_id": str(proposal["id"]),
    }
