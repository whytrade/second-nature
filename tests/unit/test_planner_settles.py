"""Pure parts of "a question declares what it settles": catalog values and
the planner's question clean-up. No database."""

from __future__ import annotations

from backend.planner_ai.agent import normalize_question
from backend.priors import catalog


def test_delivery_fields_are_catalogued():
    assert "delivery" in catalog.FACETS
    assert {"delivery.platform", "delivery.format", "delivery.captions"} <= set(catalog.SETTLEABLE)
    assert catalog.field_label("delivery", "captions") == "Captions"


def test_choice_maps_listed_values_and_aliases():
    c = catalog.choice
    assert c("delivery.captions", "burn-in") == "burn-in"
    assert c("delivery.captions", "Burned in") == "burn-in"
    assert c("delivery.captions", "sidecar file") == "sidecar"
    assert c("delivery.captions", "whatever is fastest") is None
    assert c("delivery.format", "short-form vertical") == "short-form"
    assert c("delivery.format", "Long form") == "long-form"
    assert c("delivery.platform", "  a niche documentary site ") == "a niche documentary site"
    assert c("delivery.captions", None) is None and c("media.height", "720") is None


def test_suggestions_between_fields():
    s = catalog.suggestion
    assert s("delivery.captions", {"delivery.format": "A vertical cut for phones"})[1] == "burn-in"
    assert s("delivery.captions", {"delivery.format": "long-form"})[1] == "sidecar"
    assert s("delivery.captions", {"delivery.platform": "Social feeds"})[:2] == (
        "delivery.platform", "burn-in")  # fmt: skip
    assert s("delivery.captions", {"delivery.format": "A web-ready mp4"}) is None
    assert s("delivery.format", {"delivery.platform": "Social feeds"}) is None


def _q(**over):
    q = {
        "title": "Burn captions in, or ship a sidecar file?",
        "settles": "delivery.captions",
        "options": [
            {"key": "A", "label": "Burn in", "value": "burned-in"},
            {"key": "B", "label": "Sidecar file", "value": "sidecar"},
            {"key": "C", "label": "Decide later"},
        ],
        "leaning": "A",
    }
    return {**q, **over}


def test_settles_kept_with_canonical_option_values():
    q = normalize_question(_q())
    assert q["settles"] == "delivery.captions" and q["leaning"] == "A"
    assert [o.get("value") for o in q["options"]] == ["burn-in", "sidecar", None]


def test_unknown_field_or_unmapped_options_make_it_an_ordinary_question():
    for bad in (
        _q(settles="gates.auto_pass.review.ops"),
        _q(settles="media.transcode.height"),
        _q(options=[{"key": "A", "label": "Burn in"}, {"key": "B", "label": "Sidecar"}]),
        _q(options=[{"key": "A", "label": "One", "value": "burn-in"},
                    {"key": "B", "label": "Same", "value": "burned in"}]),
    ):  # fmt: skip
        q = normalize_question(bad)
        assert q["settles"] is None and all("value" not in o for o in q["options"])


def test_not_a_question():
    assert normalize_question(None) is None
    assert normalize_question({"title": "Only one?", "options": [{"label": "Yes"}]}) is None
    assert normalize_question(_q(leaning="Z"))["leaning"] is None
