"""copilot_ai without a database: the lexical matcher on the owner's own
sentences, ambiguity, unrelated talk, intent validation, what voice may not
commit, the prompt budget, and the fake reading only what it is sent."""

from __future__ import annotations

from pydantic import BaseModel

from backend.copilot_ai import agent, fake, lexical
from backend.copilot_ai.lexical import Item
from backend.llm import estimate_tokens


def queue() -> list[Item]:
    acts = ["accept", "reject", "later"]
    return [
        Item("blk", "i1", "blocker", "Licensed music track not cleared for the final mix",
             "Spring Launch Film", "SLF-9", acts=acts),
        Item("qst", "i2", "question", "Burn captions in, or ship a sidecar file?",
             "Spring Launch Film", "SLF-11",
             options=[{"key": "A", "label": "Burn in"}, {"key": "B", "label": "Sidecar .srt"},
                      {"key": "C", "label": "Both"}], acts=["answer", "reject", "later"],
             leaning="A"),
        Item("rev", "i3", "change", "Transcode master to 1080p mp4 — 1920×1080, mp4, 60.0s",
             "Spring Launch Film", "SLF-5", acts=[*acts, "hand_over"], review=True),
        Item("pln", "i4", "plan", "Plan: Podcast Season 2", "Podcast Season 2", acts=acts),
        Item("bmp", "i5", "scope", "Add a 6-second bumper for pre-roll", "Spring Launch Film",
             acts=acts),
        Item("doc", "i6", "insight", "Clients came for the documentary work", "Website Refresh",
             acts=acts),
    ]  # fmt: skip


def acts(utt: str, **kw) -> list[tuple]:
    return [(x["id"], x["action"], x["option"]) for x in lexical.match(utt, queue(), **kw)]


# --- the owner's sentences -------------------------------------------------------------------


def test_owners_example_sentence():
    out = lexical.match(
        "The licensed music track — that's fine, it's cleared, it's the client's own track… "
        "let's just do the burn-in for captions… that one I don't care about.",
        queue(), focus="bmp",
    )  # fmt: skip
    assert [(x["id"], x["action"], x["option"]) for x in out] == [
        ("blk", "accept", None), ("qst", "answer", "A"), ("bmp", "reject", None)]  # fmt: skip
    assert out[0]["note"] == "it's the client's own track"
    assert out[0]["confidence"] >= 0.8 and out[1]["confidence"] >= 0.8
    assert out[2]["destination"] == "not_doing" and out[2]["note"] == ""
    assert all(not x["ambiguous"] for x in out)


def test_synonyms_and_kinds():
    assert acts("the podcast plan looks good") == [("pln", "accept", None)]
    assert acts("park the podcast plan") == [("pln", "later", None)]
    assert acts("the documentary insight, I don't care") == [("doc", "reject", None)]
    assert acts("the transcode review — not now") == [("rev", "later", None)]
    assert acts("send the transcode back") == [("rev", "reject", None)]
    assert acts("let the reviewer take the transcode") == [("rev", "hand_over", None)]
    assert acts("for captions, go with the sidecar") == [("qst", "answer", "B")]
    assert acts("captions: option C") == [("qst", "answer", "C")]
    assert acts("SLF-9 approved") == [("blk", "accept", None)]
    # a negated accept is not an accept; "not … yet" is later
    assert acts("the music track is not cleared yet") == [("blk", "later", None)]
    assert acts("the bumper is not fine") == [("bmp", "reject", None)]


def test_question_accept_answers_with_the_leaning_unsure():
    [x] = lexical.match("captions: that's fine", queue())
    assert (x["action"], x["option"]) == ("answer", "A") and x["confidence"] < 0.6


def test_carry_deictic_and_same_for_the_next():
    assert acts("The bumper. Fine.") == [("bmp", "accept", None)]
    assert acts("that one's fine", focus="pln") == [("pln", "accept", None)]
    hist = [{"proposal_id": "pln", "action": "later"}]
    out = lexical.match("same for the next one", queue(), history=hist)
    assert [(x["id"], x["action"]) for x in out] == [("bmp", "later")]
    assert out[0]["confidence"] < 0.8


def test_two_items_in_one_breath():
    assert acts("the bumper and the documentary insight are fine") == [
        ("bmp", "accept", None), ("doc", "accept", None)]  # fmt: skip


def test_ambiguity_returns_candidates_never_a_pick():
    items = queue() + [Item("ms2", "i7", "risk", "Music licence may not cover paid social",
                            "Spring Launch Film", acts=["accept", "reject", "later"])]  # fmt: skip
    out = lexical.match("the music licence one is fine", items)
    assert {x["id"] for x in out} == {"blk", "ms2"}
    assert all(x["ambiguous"] and x["confidence"] <= 0.45 for x in out)


def test_unrelated_talk_decides_nothing():
    for utt in ("what a lovely morning", "hang on, my coffee is going cold", "hmm",
                "the film is coming along", "", "that's fine"):  # fmt: skip
        assert lexical.match(utt, queue()) == [], utt
    # a named item with no act is not a decision
    assert lexical.match("the podcast plan", queue()) == []


# --- validation -------------------------------------------------------------------------------


def test_validate_drops_foreign_invalid_and_disallowed():
    items = queue()
    raw = [
        {"id": "i2", "act": "answer", "option": "Z"},  # no such option
        {"id": "i2", "act": "accept"},  # questions are answered, not accepted
        {"id": "i99", "act": "accept"},  # not in context
        {"id": "i4", "act": "hand_over"},  # plans cannot be handed over
        {"id": "i1", "act": "none"},
        {"id": "i5", "act": "reject", "confidence": "high", "heard": "the bumper, no"},
        {"id": "i5", "act": "accept"},  # one intent per item
        {"id": "i2", "act": "answer", "option": "b", "confidence": 3, "heard": "words never said"},
    ]
    out = agent.validate(raw, items, "the bumper, no. sidecar", by_short=True)
    assert [(o["item"].id, o["action"], o["option"]) for o in out] == [
        ("bmp", "reject", None), ("qst", "answer", "B")]  # fmt: skip
    assert out[0]["confidence"] == 0.5 and out[0]["destination"] == "not_doing"
    assert out[1]["confidence"] == 0.5  # clamped, then capped: the span was not said
    assert agent.validate("not a list", items, "x", by_short=True) == []


def test_needs_confirm_is_code():
    base = {"kind": "change", "task_spec": {"tool": "media.transcode"}, "final_payload": None}
    assert agent.needs_confirm({**base, "kind": "fact"}, "accept").startswith("a learned fact")
    assert agent.needs_confirm({**base, "kind": "fact"}, "later") is None
    assert agent.needs_confirm({**base, "kind": "plan", "final_payload": {"m": 1}}, "accept")
    assert agent.needs_confirm({**base, "kind": "plan"}, "accept") is None
    assert agent.needs_confirm(base, "accept") is None


class _SendIn(BaseModel):
    to: str = "all"


class _SendOut(BaseModel):
    ok: bool


def test_needs_confirm_for_risky_tools():
    from backend import tools

    try:
        tools.get("_cp_send")
    except tools.ToolNotFound:

        @tools.tool(name="_cp_send", description="test: send", effect="send")
        def _send(inp: _SendIn) -> _SendOut:
            return _SendOut(ok=True)

    row = {"kind": "change", "task_spec": {"tool": "_cp_send"}, "final_payload": None}
    assert agent.needs_confirm(row, "accept") == "_cp_send has effect send"
    assert agent.needs_confirm(row, "reject") == "_cp_send has effect send"


# --- prompt budget + the fake --------------------------------------------------------------------


def test_prompt_is_small_for_a_six_item_queue():
    items = queue()
    msg = agent.build_message(items, "The licensed music track — that's fine, it's cleared",
                              focus="bmp", history=[{"proposal_id": "pln", "action": "later"}])  # fmt: skip
    queue_tokens = estimate_tokens("\n".join(agent.item_line(it) for it in items))
    total = estimate_tokens(agent.SYSTEM + msg)
    print(f"\n6-item queue: {queue_tokens} tokens of queue context, {total} prompt tokens in all")
    assert queue_tokens <= 400 and total <= 700
    assert "focus: i5" in msg and "recent: i4 later" in msg


def test_prompt_items_swap_in_a_named_folded_item():
    items = [Item(f"x{n}", f"i{n}", "scope", f"Scope number {n}", acts=["accept"]) for n in range(12)]
    items.append(Item("far", "i12", "risk", "Studio site may launch without two client logos",
                      acts=["accept"]))  # fmt: skip
    shown = agent.prompt_items(items, {"far"})
    assert len(shown) == agent.PROMPT_CAP and shown[-1].id == "far"
    assert agent.prompt_items(items, set()) == items[: agent.PROMPT_CAP]


def test_fake_reads_only_what_it_is_sent():
    items = queue()
    msg = agent.build_message(items, "let's just do the burn-in for captions", focus=None,
                              history=[])  # fmt: skip
    parsed, remark, focus, _ = fake.parse(msg)
    assert [p.short for p in parsed] == [it.short for it in items]
    assert parsed[1].options[0] == {"key": "A", "label": "Burn in"} and parsed[2].review
    assert remark == "let's just do the burn-in for captions" and focus is None
    from backend.llm import FakeRequest, LLMMessage

    out = fake.handle(FakeRequest(app="copilot_ai", system="", messages=[
        LLMMessage(role="user", content=msg)]))  # fmt: skip
    assert [(i["id"], i["act"], i["option"]) for i in out["intents"]] == [("i2", "answer", "A")]
    # an item it was not shown cannot be named
    msg2 = agent.build_message(items[:1], "let's just do the burn-in for captions", focus=None,
                               history=[])  # fmt: skip
    out2 = fake.handle(FakeRequest(app="copilot_ai", system="", messages=[
        LLMMessage(role="user", content=msg2)]))  # fmt: skip
    assert out2["intents"] == []
