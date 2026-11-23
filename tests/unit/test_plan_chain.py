"""Which step a final result's send-back words are about (``chain.concerns``)."""

from __future__ import annotations

from backend.engine.chain import Plan, concerns

PLAN = Plan("p", [
    {"id": "1", "title": "Sort week-06 notes by client", "spec": {}},
    {"id": "2", "title": "Draft this week's update per client", "spec": {}},
    {"id": "3", "title": "Check drafts against notes and guide", "spec": {}},
])  # fmt: skip


def _at(note: str, **kw) -> str:
    return concerns(PLAN, note, **kw)["id"]


def test_a_step_named_by_its_place():
    assert _at("The second step left Client C out") == "2"
    assert _at("step 1 is wrong") == "1"
    assert _at("the 9th step") == "3"  # no such step: the last


def test_a_step_named_by_its_words():
    assert _at("Sort Client B's points under Client B, not A") == "1"
    assert _at("The update for each client should be shorter") == "2"


def test_the_last_step_when_it_cannot_be_told():
    assert _at("Shorter, please.") == "3"
    assert _at("") == "3"
    assert _at("The drafts are too long") == "3"  # two steps say drafts: not told apart
    assert _at(None) == "3"


def test_a_send_back_about_the_files_concerns_every_step():
    assert _at("Wrong week", about_files=True) == "1"
