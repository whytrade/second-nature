"""The policy: one readable, versioned face over what the system follows.

A policy is the ordered set of rules in force for a scope — the whole
organisation (``org``) or one project (``project:<id>``) — rendered as plain
sentences. Rules come from three sources:

| Source | What | Written by |
|---|---|---|
| ``written`` | free-text rules (``policy_rules``) | a person, via ``policy.add_rule`` / ``policy.retire_rule`` |
| ``prior`` | confirmed priors (gates, tool args, soft preferences) | the confirm door |
| ``reviewer`` | reviewer trust scopes (earned / confirmed / paused) | the trust state machine + the confirm door |

Models never write here: they propose amendments as ``fact`` proposals, which
``GET /api/policy`` lists as ``pending`` (a diff against the policy). A
``require`` rule only ever makes the system ask MORE (the reviewer escalates
what it cannot show complies; a skipped review gate parks again); a written
rule never auto-passes anything by itself.

Versions: ``record()`` re-renders every scope and appends a ``policy_versions``
row (append-only) for each scope whose rules changed — called from the confirm
door, the rule tools and the end of every compile. A project's versions track
the project's OWN rules; the org's rules are inherited at read time.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from .. import db

SOURCES = ("written", "prior", "reviewer")
CAUSES = (
    "confirm", "forget", "rule_added", "rule_retired", "reviewer_earned", "reviewer_demoted",
    "contested",
)  # fmt: skip
STAGE_NOUNS = {"plan": "plans", "run": "runs", "review": "reviews", "approve": "approvals"}
REVIEWER_PREFIX = "delegate.review."


class PolicyError(ValueError):
    pass


# --- scopes -------------------------------------------------------------------


def parse_scope(conn, scope: str | None) -> tuple[str, str]:
    """``org`` | ``project:<uuid>`` → (scope_kind, scope_ref). The project must
    exist in this tenant (RLS makes another tenant's project not exist)."""
    scope = (scope or "org").strip()
    if scope == "org":
        return "org", ""
    if scope.startswith("project:"):
        ref = scope.split(":", 1)[1]
        try:
            UUID(ref)
        except ValueError:
            raise LookupError("project not found") from None
        if db.query_one(conn, "SELECT 1 AS x FROM projects WHERE id = %s", (ref,)) is None:
            raise LookupError("project not found")
        return "project", ref
    raise PolicyError("scope must be 'org' or 'project:<id>'")


def scope_str(kind: str, ref: str) -> str:
    return "org" if kind == "org" else f"project:{ref}"


def _field_scope(scope_kind: str, scope_ref: str) -> tuple[str, str]:
    if scope_kind == "party" and scope_ref.startswith("project:"):
        return "project", scope_ref.split(":", 1)[1]
    return "org", ""


# --- sentences ------------------------------------------------------------------


def _value(v: Any) -> str:
    from ..priors.catalog import display_value  # noqa: PLC0415

    return display_value(v, limit=60)


def prior_sentence(facet: str, field: str, value: Any, label: str | None, where: str) -> str:
    """One plain sentence for a prior's effect. ``where`` = " in <project>" or ""."""
    if facet == "gates" and field.startswith("auto_pass."):
        parts = field.split(".")
        if len(parts) == 3 and parts[1] in STAGE_NOUNS:
            noun = f"{parts[2].capitalize()} {STAGE_NOUNS[parts[1]]}"
            if value is True:
                return f"{noun}{where} pass without asking"
            return f"{noun}{where} always ask you"
        if len(parts) >= 3 and parts[1] == "tool":
            tool = ".".join(parts[2:])
            return f"{tool}{where} runs without asking" if value is True else (
                f"{tool}{where} always asks you")  # fmt: skip
    if facet == "capabilities" and field.startswith("pack."):
        return f"Uses the {label or field.split('.', 1)[1]}"
    if "." in field and facet not in ("gates", "capabilities", "style", "research"):
        tool, arg = field.rsplit(".", 1)
        verb = tool.split(".")[-1].replace("_", " ").capitalize()
        if arg == "height" and isinstance(value, int):
            return f"{verb} to {value}p{where}"
        if arg == "format" and isinstance(value, str):
            return f"{verb} to {value}{where}"
        if arg == "crf":
            return f"{verb} at crf {_value(value)}{where}"
        return f"{verb} with {arg.replace('_', ' ')} {_value(value)}{where}"
    return f"{label or field}: {_value(value)}{where}"


def reviewer_sentence(kind: str, project: str, value: Any = True) -> str:
    if value is False:
        return f"{kind.capitalize()} reviews in {project} stay with you"
    return f"The reviewer handles {kind} reviews in {project}"


def _detail(rule: dict) -> str:
    bits = [rule["trust"]]
    if rule["source"] == "reviewer" and rule.get("agreement") is not None:
        bits.append(f"{round(rule['agreement'] * 100)}% over {rule.get('samples') or 0}")
        if rule["trust"] == "earned":
            bits.append("awaiting your confirm")
    elif rule.get("total"):
        bits.append(f"{rule.get('support', 0)}/{rule['total']}")
    if rule["source"] == "written":
        bits = [rule.get("enforce") or "advise"]
        if rule.get("applies_to"):
            bits.append(", ".join(rule["applies_to"]))
    return " · ".join(bits)


def line(rule: dict) -> str:
    return f"{rule['sentence']} ({_detail(rule)})"


# --- loading ------------------------------------------------------------------------


def _iso(v) -> str | None:
    return v.isoformat() if v is not None else None


def _load(conn) -> dict[str, Any]:
    from ..delegate_ai.stats import scope_states  # noqa: PLC0415

    projects = {
        str(r["id"]): r["name"]
        for r in db.query(conn, "SELECT id, name FROM projects WHERE NOT is_inbox")
    }
    fields = db.query(
        conn,
        """
        SELECT ff.*, f.key AS facet FROM facet_fields ff
        JOIN facets f ON f.tenant_id = ff.tenant_id AND f.id = ff.facet_id
        -- skills (how) only shape drafts: they are never a rule in force
        WHERE ff.forgotten_at IS NULL AND f.key NOT IN ('edits', 'how')
        """,
    )
    written = db.query(
        conn, "SELECT * FROM policy_rules WHERE status = 'active' ORDER BY created_at, id"
    )
    return {
        "projects": projects,
        "fields": fields,
        "written": written,
        "scopes": scope_states(conn),
    }


def _where(scope: tuple[str, str], projects: dict[str, str]) -> str:
    if scope[0] == "project":
        return f" in {projects.get(scope[1]) or 'this project'}"
    return ""


def _build(data: dict[str, Any]) -> dict[tuple[str, str], list[dict]]:
    """Every scope's OWN rules, ordered: written, then priors, then reviewer."""
    projects = data["projects"]
    out: dict[tuple[str, str], list[dict]] = {}

    def put(scope: tuple[str, str], rule: dict) -> None:
        rule["scope"] = scope_str(*scope)
        out.setdefault(scope, []).append(rule)

    for r in data["written"]:
        sc = (r["scope_kind"], r["scope_ref"])
        put(sc, {
            "id": str(r["id"]), "key": f"rule:{r['id']}", "source": "written",
            "sentence": r["text"].strip(), "trust": "written", "enforce": r["enforce"],
            "applies_to": list(r["applies_to"] or []), "rule_id": str(r["id"]),
            "editable": True, "since": _iso(r["created_at"]),
        })  # fmt: skip

    reviewer_fields: dict[tuple[str, str], dict] = {}
    for f in data["fields"]:
        if f["facet"] == "gates" and f["field"].startswith(REVIEWER_PREFIX):
            sc = _field_scope(f["scope_kind"], f["scope_ref"])
            reviewer_fields[(f["field"][len(REVIEWER_PREFIX):], sc[1])] = f
            continue
        if f["confirmed_at"] is None or f["trust"] not in ("confirmed", "contested"):
            continue  # derived/stale: not in force (a derived one is a pending amendment)
        sc = _field_scope(f["scope_kind"], f["scope_ref"])
        value = f["confirmed_value"]
        put(sc, {
            "id": str(f["id"]), "key": f"prior:{f['id']}", "source": "prior",
            "sentence": prior_sentence(f["facet"], f["field"], value, f["label"],
                                       _where(sc, projects)),
            "trust": f["trust"], "support": f["derived_support"], "total": f["derived_total"],
            "field_id": str(f["id"]), "editable": True, "since": _iso(f["confirmed_at"]),
            "_rank": 0 if f["facet"] == "gates" else (1 if f["mode"] == "hard" else 2),
        })  # fmt: skip

    states = {(s["kind"], (s["project"] or {}).get("id") or ""): s for s in data["scopes"]}
    for key in sorted(set(states) | set(reviewer_fields)):
        kind, pid = key
        if not pid:
            continue
        s = states.get(key) or {}
        f = reviewer_fields.get(key)
        confirmed = f is not None and f["confirmed_at"] is not None
        if confirmed:
            value = f["confirmed_value"]
            if f["trust"] == "contested":
                trust = "contested"
            elif value is True and s.get("state") != "confirmed":
                trust = "paused"
            else:
                trust = "confirmed"
        elif s.get("state") == "earned":
            value, trust = True, "earned"
        else:
            continue
        sc = ("project", pid)
        put(sc, {
            "id": f"reviewer:{kind}:{pid}", "key": f"reviewer:{kind}:{pid}",
            "source": "reviewer",
            "sentence": reviewer_sentence(kind, projects.get(pid) or "this project", value),
            "trust": trust, "agreement": s.get("agreement"), "samples": s.get("samples", 0),
            "support": s.get("samples", 0), "total": s.get("samples", 0),
            "field_id": str(f["id"]) if f is not None else None, "editable": f is not None,
            "since": _iso(f["confirmed_at"] if confirmed else f["compiled_at"]) if f else None,
        })  # fmt: skip

    order = {"written": 0, "prior": 1, "reviewer": 2}
    for rules in out.values():
        # written rules keep the order they were written in (stable sort)
        rules.sort(key=lambda r: (order[r["source"]], r.get("_rank", 0),
                                  r["sentence"] if r["source"] != "written" else ""))  # fmt: skip
        for r in rules:
            r.pop("_rank", None)
            r["line"] = line(r)
    return out


def _identity(rules: list[dict]) -> list[list[str]]:
    """What makes two versions different: which rules, worded how, at which
    trust. Support counts move with every decision and are not a change."""
    return [[r["key"], r["sentence"], r["trust"]] for r in rules]


def render(rules: list[dict]) -> str:
    return "\n".join(f"- {line(r)}" for r in rules)


# --- read ---------------------------------------------------------------------------


def latest_version(conn, kind: str, ref: str) -> dict | None:
    return db.query_one(
        conn,
        "SELECT * FROM policy_versions WHERE scope_kind = %s AND scope_ref = %s"
        " ORDER BY version DESC LIMIT 1",
        (kind, ref),
    )


def rules_for(conn, kind: str, ref: str, data: dict | None = None) -> list[dict]:
    """The rules in force for a scope: a project gets its own rules then the
    org's (``inherited: true``)."""
    data = data or _load(conn)
    built = _build(data)
    own = [dict(r, inherited=False) for r in built.get((kind, ref), [])]
    if kind == "project":
        own += [dict(r, inherited=True) for r in built.get(("org", ""), [])]
    return own


def _proposal_sentence(p: dict, projects: dict[str, str]) -> tuple[tuple[str, str], str, str]:
    pay = p["payload"] or {}
    sc = _field_scope(pay.get("scope_kind") or "org", pay.get("scope_ref") or "")
    facet, field, value = pay.get("facet") or "", pay.get("field") or "", pay.get("value")
    if facet == "gates" and field.startswith(REVIEWER_PREFIX):
        sentence = reviewer_sentence(field[len(REVIEWER_PREFIX):],
                                     projects.get(sc[1]) or "this project", value)  # fmt: skip
        key = f"reviewer:{field[len(REVIEWER_PREFIX):]}:{sc[1]}"
    else:
        sentence = prior_sentence(facet, field, value, pay.get("label"), _where(sc, projects))
        key = f"prior:{pay.get('field_id')}"
    return sc, key, sentence


def pending_for(conn, kind: str, ref: str, data: dict | None = None,
                rules: list[dict] | None = None) -> list[dict]:  # fmt: skip
    """Fact proposals awaiting the person, as amendments to this scope's policy."""
    data = data or _load(conn)
    rules = rules if rules is not None else rules_for(conn, kind, ref, data)
    by_key = {r["key"]: r for r in rules}
    out = []
    for p in db.query(
        conn, "SELECT * FROM proposals WHERE kind = 'fact' AND status = 'pending' ORDER BY created_at"
    ):
        sc, key, sentence = _proposal_sentence(p, data["projects"])
        if sc != (kind, ref) and not (kind == "project" and sc == ("org", "")):
            continue
        cur = by_key.get(key)
        value = (p["payload"] or {}).get("value")
        if cur is None:
            change = "add"
        elif value is False and (p["payload"] or {}).get("facet") == "gates":
            change = "remove"
        else:
            change = "change"
        out.append({"proposal_id": str(p["id"]), "sentence": sentence, "kind": change,
                    "scope": scope_str(*sc), "body": p["body"] or ""})  # fmt: skip
    return out


def current(conn, scope: str | None) -> dict:
    kind, ref = parse_scope(conn, scope)
    data = _load(conn)
    rules = rules_for(conn, kind, ref, data)
    v = latest_version(conn, kind, ref)
    out: dict[str, Any] = {
        "scope": scope_str(kind, ref),
        "version": v["version"] if v else 0,
        "rules": rules,
        "pending": pending_for(conn, kind, ref, data, rules),
    }
    if kind == "project":
        ov = latest_version(conn, "org", "")
        out["org_version"] = ov["version"] if ov else 0
        out["name"] = data["projects"].get(ref, "")
    return out


def diff_rules(before: list[dict], after: list[dict]) -> dict[str, list]:
    b = {r["key"]: r for r in before}
    a = {r["key"]: r for r in after}
    return {
        "added": [a[k]["sentence"] for k in a if k not in b],
        "removed": [b[k]["sentence"] for k in b if k not in a],
        "changed": [
            {"from": f"{b[k]['sentence']} ({b[k]['trust']})",
             "to": f"{a[k]['sentence']} ({a[k]['trust']})"}
            for k in a if k in b and (a[k]["sentence"], a[k]["trust"])
            != (b[k]["sentence"], b[k]["trust"])
        ],
    }  # fmt: skip


def history(conn, scope: str | None, limit: int = 100) -> dict:
    kind, ref = parse_scope(conn, scope)
    rows = db.query(
        conn,
        "SELECT * FROM policy_versions WHERE scope_kind = %s AND scope_ref = %s"
        " ORDER BY version",
        (kind, ref),
    )
    versions, prev = [], []
    for r in rows:
        rules = r["rules"] or []
        versions.append({
            "version": r["version"], "cause": r["cause"], "cause_ref": r["cause_ref"],
            "created_at": _iso(r["created_at"]), "rendered": r["rendered"],
            "diff": diff_rules(prev, rules),
        })  # fmt: skip
        prev = rules
    versions.reverse()
    return {"scope": scope_str(kind, ref), "versions": versions[: max(1, min(limit, 500))]}


def export_markdown(conn, scope: str | None) -> str:
    """The whole policy of a scope as one markdown document. Stable: the same
    policy exports byte-identically (no wall clock, fixed ordering)."""
    cur = current(conn, scope)
    title = "Whole organisation" if cur["scope"] == "org" else cur.get("name") or cur["scope"]
    out = [f"# Policy: {title}", "", f"Scope `{cur['scope']}` · version {cur['version']}"]
    if cur["scope"] != "org":
        out[-1] += f" (organisation version {cur.get('org_version', 0)})"
    sections = [
        ("Written rules", "written"),
        ("Confirmed from your decisions", "prior"),
        ("The reviewer", "reviewer"),
    ]
    for heading, source in sections:
        for inherited in (False, True):
            rows = [r for r in cur["rules"] if r["source"] == source
                    and r.get("inherited", False) == inherited]  # fmt: skip
            if not rows:
                continue
            suffix = " (from the organisation)" if inherited else ""
            out += ["", f"## {heading}{suffix}", ""]
            out += [f"- {r['line']}" for r in rows]
    if cur["pending"]:
        out += ["", "## Proposed amendments (awaiting you)", ""]
        out += [f"- {p['kind']}: {p['sentence']}" for p in cur["pending"]]
    if not cur["rules"] and not cur["pending"]:
        out += ["", "No rules yet."]
    return "\n".join(out) + "\n"


# --- write: versions ----------------------------------------------------------------


def _infer_cause(before: list[dict], after: list[dict]) -> str:
    b = {r["key"]: r for r in before}
    a = {r["key"]: r for r in after}
    for k, r in a.items():
        old = b.get(k)
        if r["source"] == "reviewer" and (old is None or old["trust"] != r["trust"]):
            if r["trust"] in ("earned", "confirmed") and (old is None or old["trust"] == "earned"
                                                          or old["trust"] == "paused"):
                return "reviewer_earned" if r["trust"] == "earned" else "confirm"
            return "reviewer_demoted" if r["trust"] in ("paused", "contested") else "contested"
        if r["trust"] == "contested" and (old is None or old["trust"] != "contested"):
            return "contested"
    if any(b[k]["source"] == "reviewer" for k in b if k not in a):
        return "reviewer_demoted"
    return "contested"


def record(conn, *, cause: str | None = None, cause_ref: str | None = None) -> list[dict]:
    """Append a version for every scope whose own rules changed. ``cause``
    None = infer it from the change (compile: reviewer_earned / reviewer_demoted
    / contested). Serialised per tenant; returns the versions appended."""
    if cause is not None and cause not in CAUSES:
        raise PolicyError(f"unknown cause {cause!r}")
    db.query_one(
        conn, "SELECT pg_advisory_xact_lock(hashtext(%s)) AS x", (f"policy:{conn.tenant_id}",)
    )
    data = _load(conn)
    built = _build(data)
    latest = {
        (r["scope_kind"], r["scope_ref"]): r
        for r in db.query(
            conn,
            """
            SELECT DISTINCT ON (scope_kind, scope_ref) * FROM policy_versions
            ORDER BY scope_kind, scope_ref, version DESC
            """,
        )
    }
    scopes = sorted(set(built) | set(latest))
    added = []
    for sc in scopes:
        if sc[0] == "project" and sc[1] not in data["projects"]:
            continue
        rules = built.get(sc, [])
        prev = latest.get(sc)
        prev_rules = (prev or {}).get("rules") or []
        if prev is None and not rules:
            continue
        if _identity(prev_rules) == _identity(rules):
            continue
        stored = [{k: r.get(k) for k in ("key", "id", "source", "sentence", "trust",
                                         "enforce", "field_id", "rule_id")} for r in rules]  # fmt: skip
        row = db.query_one(
            conn,
            """
            INSERT INTO policy_versions
                (tenant_id, scope_kind, scope_ref, project_id, version, rendered, rules, cause,
                 cause_ref)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, scope_kind, scope_ref, version) DO NOTHING
            RETURNING *
            """,
            (
                conn.tenant_id, sc[0], sc[1], sc[1] if sc[0] == "project" else None,
                (prev["version"] if prev else 0) + 1, render(rules), db.Jsonb(stored),
                cause or _infer_cause(prev_rules, rules), cause_ref,
            ),
        )  # fmt: skip
        if row is not None:
            added.append(row)
    return added


def record_quietly(conn, **kw) -> None:
    """``record`` in a savepoint: a versioning hiccup never undoes the decision
    it describes (the next change re-renders and catches up)."""
    import logging  # noqa: PLC0415

    try:
        with conn.raw.transaction():
            record(conn, **kw)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("policy version not recorded")


# --- written rules -------------------------------------------------------------------


def _human(session) -> None:
    if session is None or getattr(session, "is_system", False) or session.user_id is None:
        raise PermissionError("policy rules are written by a person")


def _valid_applies_to(items: list[str], conn=None) -> list[str]:
    from .. import tools  # noqa: PLC0415
    from ..engine import KINDS  # noqa: PLC0415

    out = []
    for raw in items or []:
        item = str(raw).strip()
        if not item:
            continue
        if item not in KINDS:
            try:
                tools.get(item, conn)
            except tools.ToolNotFound:
                raise PolicyError(
                    f"applies_to: {item!r} is neither a task kind ({', '.join(KINDS)}) nor a tool"
                ) from None
        if item not in out:
            out.append(item)
    return out


def add_rule(conn, session, *, scope: str, text: str, applies_to: list[str] | None = None,
             enforce: str = "advise") -> dict:  # fmt: skip
    _human(session)
    kind, ref = parse_scope(conn, scope)
    text = " ".join((text or "").split())
    if not 3 <= len(text) <= 500:
        raise PolicyError("a rule is 3 to 500 characters")
    if enforce not in ("advise", "require"):
        raise PolicyError("enforce must be 'advise' or 'require'")
    row = db.query_one(
        conn,
        """
        INSERT INTO policy_rules
            (tenant_id, scope_kind, scope_ref, project_id, text, applies_to, enforce,
             created_by_user_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (conn.tenant_id, kind, ref, ref if kind == "project" else None, text,
         _valid_applies_to(applies_to or [], conn), enforce, session.user_id),
    )  # fmt: skip
    record(conn, cause="rule_added", cause_ref=str(row["id"]))
    return row


def retire_rule(conn, session, rule_id) -> dict:
    _human(session)
    row = db.query_one(
        conn,
        """
        UPDATE policy_rules SET status = 'retired', retired_at = now()
        WHERE id = %s AND status = 'active' RETURNING *
        """,
        (str(rule_id),),
    )
    if row is None:
        if db.query_one(conn, "SELECT 1 AS x FROM policy_rules WHERE id = %s", (str(rule_id),)):
            raise PolicyError("rule already retired")
        raise LookupError("rule not found")
    record(conn, cause="rule_retired", cause_ref=str(row["id"]))
    return row


def rule_view(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "scope": scope_str(row["scope_kind"], row["scope_ref"]),
        "text": row["text"],
        "applies_to": list(row["applies_to"] or []),
        "enforce": row["enforce"],
        "status": row["status"],
        "created_at": _iso(row["created_at"]),
        "retired_at": _iso(row["retired_at"]),
    }


# --- for the reviewer, the planner and the gates ------------------------------------------


def applicable(conn, project_id, *, kind: str | None = None, tool: str | None = None,
               enforce: str | None = None) -> list[dict]:  # fmt: skip
    """Active written rules in force for work in ``project_id`` (org + that
    project), filtered by ``applies_to`` (empty = everything)."""
    rows = db.query(
        conn,
        """
        SELECT * FROM policy_rules WHERE status = 'active'
          AND (scope_kind = 'org' OR (scope_kind = 'project' AND project_id = %s))
          AND (%s::text IS NULL OR enforce = %s)
        ORDER BY (enforce = 'require') DESC, created_at, id
        """,
        (str(project_id) if project_id else None, enforce, enforce),
    )
    out = []
    for r in rows:
        targets = list(r["applies_to"] or [])
        if targets and kind not in targets and tool not in targets:
            continue
        out.append(r)
    return out


def rules_block(rules: list[dict], budget_tokens: int) -> tuple[str, list[dict]]:
    """Rules as prompt lines within a token budget (require first)."""
    from ..llm import estimate_tokens  # noqa: PLC0415

    lines, used, spent = [], [], 0
    for r in rules:
        tag = "require" if r["enforce"] == "require" else "advise"
        ln = f"- [{tag}] {' '.join(str(r['text']).split())[:300]}"
        cost = estimate_tokens(ln + "\n")
        if spent + cost > budget_tokens:
            break
        lines.append(ln)
        used.append(r)
        spent += cost
    return "\n".join(lines), used


def dumps(v: Any) -> str:
    return json.dumps(v, default=str, sort_keys=True)
