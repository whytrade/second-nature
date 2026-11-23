"""Pure parts of the priors engine: decay math, resolution ordering, the
render token budget, hook calling."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from backend.priors import Resolved, confirm, decay, render
from backend.priors import resolver as resolve

NOW = datetime(2026, 11, 23, tzinfo=UTC)


# --- decay -------------------------------------------------------------------


def test_weight_halves_every_half_life():
    assert decay.weight(NOW, NOW, 30, 0) == 1.0
    assert decay.weight(NOW - timedelta(days=30), NOW, 30, 0) == pytest.approx(0.5)
    assert decay.weight(NOW - timedelta(days=60), NOW, 30, 0) == pytest.approx(0.25)
    assert decay.weight(None, NOW, 30, 0) == 0.0
    # future timestamps never amplify
    assert decay.weight(NOW + timedelta(days=5), NOW, 30, 0) == 1.0


def test_grace_window_counts_fully_then_decays():
    assert decay.weight(NOW - timedelta(hours=20), NOW, 30, 1) == 1.0
    assert decay.weight(NOW - timedelta(days=31), NOW, 30, 1) == pytest.approx(0.5)


def test_half_life_is_configurable(monkeypatch):
    monkeypatch.setenv("PRIORS_HALF_LIFE_DAYS", "10")
    monkeypatch.setenv("PRIORS_DECAY_GRACE_DAYS", "0")
    assert decay.weight(NOW - timedelta(days=10), NOW) == pytest.approx(0.5)
    assert decay.decayed_support(4, NOW - timedelta(days=20), NOW) == pytest.approx(1.0)


def test_stale_threshold_has_hysteresis():
    from backend.priors import config

    cfg = config.get()
    assert cfg.stale_support < cfg.min_support
    # 3 fresh supports clear the bar; 30 days later they are not stale yet …
    assert decay.decayed_support(3, NOW, NOW) >= cfg.min_support
    assert decay.decayed_support(3, NOW - timedelta(days=30), NOW) >= cfg.stale_support
    # … but 60 days later they are.
    assert decay.decayed_support(3, NOW - timedelta(days=60), NOW) < cfg.stale_support


# --- resolution ordering -----------------------------------------------------


def row(scope_kind, trust, *, confirmed=None, derived=None, age_days=0):
    stamp = NOW - timedelta(days=age_days)
    is_confirmed = trust in ("confirmed", "contested")
    return {
        "id": uuid.uuid4(),
        "facet": "media",
        "field": "transcode.height",
        "mode": "hard",
        "scope_kind": scope_kind,
        "scope_ref": "" if scope_kind == "org" else "project:x",
        "trust": trust,
        "confirmed_value": confirmed,
        "confirmed_at": stamp if is_confirmed else None,
        "derived_value": derived,
        "compiled_at": stamp,
        "derived_support": 3,
        "derived_total": 3,
    }


def pick(rows):
    return resolve._to_resolved(min(rows, key=resolve._sort_key))


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        # trust before specificity: confirmed@org beats derived@party/work_item
        ([row("org", "confirmed", confirmed=720), row("party", "derived", derived=480)], 720),
        ([row("work_item", "derived", derived=1), row("org", "confirmed", confirmed=2)], 2),
        # same trust: most specific wins
        ([row("org", "derived", derived=1080), row("party", "derived", derived=480)], 480),
        ([row("party", "confirmed", confirmed=1), row("work_item", "confirmed", confirmed=2)], 2),
        ([row("party_class", "derived", derived=1), row("org", "derived", derived=2)], 1),
        # contested ranks with confirmed and resolves to the confirmed value
        ([row("org", "contested", confirmed=720, derived=1080), row("party", "derived", derived=3)], 720),
    ],
)
def test_resolution_matrix(rows, expected):
    assert pick(rows).value == expected


def test_contested_resolves_to_confirmed_value_with_contested_trust():
    r = pick([row("org", "contested", confirmed=720, derived=1080)])
    assert (r.value, r.trust) == (720, "contested")


def test_applicable_scopes_imply_org():
    assert resolve.applicable(None) == [("org", "")]
    assert resolve.applicable([("party", "project:1"), ("bogus", "x")]) == [
        ("org", ""),
        ("party", "project:1"),
    ]


def test_eligibility_excludes_stale_and_valueless():
    assert not resolve._eligible(row("org", "stale", derived=1))
    assert not resolve._eligible(row("org", "derived", derived=None))
    assert resolve._eligible(row("org", "derived", derived=0))
    # a JSON-null confirmed value is still a confirmation
    assert resolve._eligible(row("org", "confirmed", confirmed=None))


# --- render budget -----------------------------------------------------------


def resolved(field, value, trust="derived"):
    return Resolved(uuid.uuid4(), "style", field, value, trust, "soft", "org", "", 3, 4)


@pytest.fixture
def fake_store(monkeypatch):
    state = {"fields": [], "diffs": []}
    monkeypatch.setattr(render, "resolve_all", lambda conn, facet, scopes: state["fields"])
    monkeypatch.setattr(render, "_labels", lambda conn, ids: {})
    monkeypatch.setattr(render, "correction_lines", lambda conn, facets, scopes: state["diffs"])
    return state


def test_render_confirmed_first_and_derived_marked(fake_store):
    fake_store["fields"] = [resolved("tone", "friendly"), resolved("length", "concise", "confirmed")]
    fake_store["diffs"] = ["- transcode.height: 1080 → 720 (3×)"]
    text, used = render.render_soft(None, ["style"], token_budget=400)
    lines = text.splitlines()
    assert lines[0] == render.HEADER
    assert lines[1] == "- Length: concise"
    assert lines[2] == "- Tone: friendly (unconfirmed; seen 3 of 4)"
    assert lines[3] == render.CORRECTIONS_HEADER
    assert lines[4] == "- transcode.height: 1080 → 720 (3×)"
    assert [u.field for u in used] == ["length", "tone"]


def test_render_respects_token_budget_not_count(fake_store):
    from backend.llm import estimate_tokens

    fake_store["fields"] = [resolved(f"f{i}", "x" * 200) for i in range(10)]
    for budget in (40, 120, 400):
        text, used = render.render_soft(None, ["style"], token_budget=budget)
        assert estimate_tokens(text) <= budget
        assert len(used) == max(0, text.count("\n"))
    # a tiny budget yields nothing at all rather than a dangling header
    assert render.render_soft(None, ["style"], token_budget=10) == ("", [])


def test_render_empty(fake_store):
    assert render.render_soft(None, ["style"]) == ("", [])


# --- hook calling --------------------------------------------------------------


def test_hooks_can_take_positional_or_named_args():
    ctx = {
        "conn": "C",
        "session": "S",
        "field": {"field": "pack.media"},
        "value": {"suggested": True},
        "field_id": "id",
        "facet": "capabilities",
        "key": "media",
    }
    assert confirm._call_hook(lambda conn, session, field: (conn, session, field["field"]), ctx) == (
        "C",
        "S",
        "pack.media",
    )
    assert confirm._call_hook(lambda conn, session, *, key: (conn, key), ctx) == ("C", "media")
    assert confirm._call_hook(lambda *a, **k: (a, sorted(k)), ctx) == (
        ("C", "S", {"field": "pack.media"}),
        ["facet", "field_id", "key", "value"],
    )
    assert confirm._call_hook(lambda conn, session, field, value: value, ctx) == {"suggested": True}
