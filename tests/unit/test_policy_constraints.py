"""The lexical constraint grammar behind ``require`` rules (and the fake
reviewer's reading of owner notes)."""

from __future__ import annotations

import pytest

from backend.policy.constraints import check, parse, subject_present


@pytest.mark.parametrize(
    "text, want",
    [
        ("Research needs at least two sources", ["sources at least 2"]),
        ("Never accept a cut longer than 60 seconds", ["duration_s at most 60"]),
        ("Cuts must be shorter than 2 minutes", ["duration_s under 120"]),
        ("Transcode to 720p", ["height = 720"]),
        ("Send back: transcodes height must be 720 and crf at most 26; this one is height 1080.",
         ["height = 720", "crf at most 26"]),
        ("Keep files under 5 MB", ["bytes under 5000000"]),
        ("Deliver in webm", ["format = webm"]),
        ("Delivery notes go in the shared sheet now", []),
    ],
)
def test_parse(text, want):
    assert [c.text() for c in parse(text)] == want


def test_check_against_evidence_values():
    cs = parse("Research needs at least two sources")
    assert check(cs, {"sources": 3})[0][1] is True
    assert check(cs, {"sources": 1})[0][1] is False
    assert check(cs, {"height": 720})[0][1] is None  # the evidence cannot show it
    assert check(parse("Deliver in webm"), {"format": "MP4"})[0][1] is False


def test_subject_presence_ignores_the_words_every_rule_uses():
    assert subject_present("Research needs at least two sources", "Competitor pricing research")
    assert not subject_present("Never accept a result that is late", "Transcode cut 3")
