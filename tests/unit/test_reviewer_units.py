"""Pure parts of the reviewer: the SSR mapper and the trust state machine."""

from __future__ import annotations

from backend.delegate_ai import ssr, trust
from backend.engine.retitle import explained_title, retitle, retitle_plan

# --- SSR ---------------------------------------------------------------------------------


def test_pmf_is_a_distribution_and_deterministic():
    text = "This is right. It matches what I asked for; ship it."
    a, b = ssr.rate(text, ssr.ANCHOR_SETS), ssr.rate(text, ssr.ANCHOR_SETS)
    assert a == b and abs(sum(a.values()) - 1) < 1e-3
    assert set(a) == {"accept", "reject", "escalate"}


def test_texts_map_to_their_outcome():
    cases = {
        "Looks good to me, the output checks out. Accept.": "accept",
        "This is wrong, it does not match what I asked for; send it back.": "reject",
        "I cannot tell whether it is good. I need to look at it myself.": "escalate",
    }
    for text, want in cases.items():
        assert ssr.decide(ssr.rate(text, ssr.ANCHOR_SETS), 0.05)[0] == want, text


def test_average_over_anchor_sets():
    one = [{"accept": ["yes ship"], "reject": ["no redo"], "escalate": ["ask me"]}]
    two = one + [{"accept": ["no redo"], "reject": ["yes ship"], "escalate": ["ask me"]}]
    p1, p2 = ssr.rate("yes ship", one), ssr.rate("yes ship", two)
    assert p1["accept"] > p1["reject"]
    assert abs(p2["accept"] - p2["reject"]) < 1e-9  # opposite sets cancel out


def test_small_margin_escalates_and_ties_never_accept():
    assert ssr.decide({"accept": 0.40, "reject": 0.36, "escalate": 0.24}, 0.08)[0] == "escalate"
    assert ssr.decide({"accept": 0.5, "reject": 0.2, "escalate": 0.3}, 0.08)[0] == "accept"
    assert ssr.decide({"accept": 1 / 3, "reject": 1 / 3, "escalate": 1 / 3}, 0.0)[0] == "escalate"
    assert ssr.decide(ssr.rate("", ssr.ANCHOR_SETS), 0.01)[0] == "escalate"


def test_owner_notes_join_the_anchors_once_there_are_enough():
    notes = {"reject": ["the poster frame is too dark", "too dark again", "frame too dark"],
             "accept": []}  # fmt: skip
    sets = ssr.with_owner_anchors(notes, 3)
    # their own set, after the base sets (not mixed into each)
    assert len(sets) == len(ssr.ANCHOR_SETS) + 1 and "too dark again" in sets[-1]["reject"]
    text = "The frame is too dark."
    assert ssr.decide(ssr.rate(text, sets), 0.05)[0] == "reject"
    assert ssr.with_owner_anchors({"reject": notes["reject"][:2]}, 3) == ssr.ANCHOR_SETS


# --- trust ------------------------------------------------------------------------------


T = trust.Thresholds(min_samples=10, min_agreement=0.9, miss_window=10, window=30)


def _s(n, predicted="accept", actual="accept", age=0.5):
    return [trust.Sample(predicted, actual, age) for _ in range(n)]


def test_shadow_until_enough_agreeing_samples():
    assert trust.assess(_s(9), prior_confirmed=False, t=T).state == "shadow"
    a = trust.assess(_s(10), prior_confirmed=False, t=T)
    assert (a.state, a.agreement, a.samples) == ("earned", 1.0, 10)


def test_agreement_below_threshold_stays_shadow():
    samples = _s(8) + _s(2, predicted="reject", actual="accept")  # 80%: disagreements, no miss
    a = trust.assess(samples, prior_confirmed=False, t=T)
    assert a.state == "shadow" and a.agreement == 0.8 and a.misses == 0


def test_unsettled_and_old_samples_weigh_less_or_nothing():
    old = _s(10, age=200)  # decayed far below 10
    assert trust.assess(old, prior_confirmed=False, t=T).state == "shadow"
    unsettled = _s(20, actual=None)
    assert trust.assess(unsettled, prior_confirmed=False, t=T).agreement is None


def test_confirmed_needs_the_person_and_one_false_accept_demotes():
    good = _s(12)
    assert trust.assess(good, prior_confirmed=True, t=T).state == "confirmed"
    miss = [trust.Sample("accept", "reject", 0.1)] + good
    a = trust.assess(miss, prior_confirmed=True, t=T)
    assert a.state == "shadow" and a.demoted and a.misses == 1
    reopened = [trust.Sample("accept", "reopened", 0.1)] + good
    assert trust.assess(reopened, prior_confirmed=False, t=T).state == "shadow"
    # a miss that slid out of the last-10 window no longer blocks earning
    late = good[:10] + [trust.Sample("accept", "reject", 5.0)]
    assert trust.assess(late, prior_confirmed=False, t=T).state == "earned"


def test_escalations_are_not_agreement_but_not_misses():
    a = trust.assess(_s(10, predicted="escalate"), prior_confirmed=False, t=T)
    assert a.agreement == 0.0 and a.misses == 0 and a.state == "shadow"


def test_overall_state():
    assert trust.overall([]) == "shadow"
    assert trust.overall(["shadow", "earned"]) == "earned"
    assert trust.overall(["earned", "confirmed", "shadow"]) == "confirmed"


# --- retitle ----------------------------------------------------------------------------


def test_retitle_swaps_only_changed_values():
    assert retitle("Transcode to 1080p mp4", {"height": 1080, "format": "mp4"},
                   {"height": 720, "format": "webm"}) == "Transcode to 720p webm"  # fmt: skip
    assert retitle("Transcode the clip", {"height": 1080}, {"height": 720}) == "Transcode the clip"
    assert retitle("Shoot 10800 frames", {"height": 1080}, {"height": 720}) == "Shoot 10800 frames"


def test_retitle_plan_respects_a_title_the_person_wrote():
    t = {"title": "To 1080p", "spec": {"tool": "media.transcode", "args": {"height": 1080}}}
    edited = {**t, "spec": {"tool": "media.transcode", "args": {"height": 720}}}
    plan = {"milestones": [{"name": "M", "tasks": [t]}]}
    assert retitle_plan(plan, {"milestones": [{"name": "M", "tasks": [edited]}]}) == {
        (0, 0): "To 720p"
    }
    own = {**edited, "title": "My own title"}
    assert retitle_plan(plan, {"milestones": [{"name": "M", "tasks": [own]}]}) == {}
    assert explained_title(t, {**edited, "title": "To 720p"})
    assert not explained_title(t, own)


def test_owner_notes_carry_topics_and_must_not_turn_an_accept_into_a_reject():
    """Found by the simulation (ruler): "This is right: 2 sources … ship it"
    mapped to reject once "Research needs at least 2 sources; this has 1"
    notes were mixed into every anchor set."""
    from backend.delegate_ai import ssr

    notes = {"accept": [], "reject": ["Research needs at least 2 sources; this has 1."] * 3}
    text = "This is right: 2 sources. It matches what I asked for; ship it."
    pmf = ssr.rate(text, ssr.with_owner_anchors(notes, 3))
    assert ssr.decide(pmf, 0.08)[0] == "accept", pmf
    wrong = "This is wrong: you said research needs at least 2 sources, and here sources is 1."
    assert ssr.decide(ssr.rate(wrong, ssr.with_owner_anchors(notes, 3)), 0.08)[0] == "reject"


def test_a_set_the_review_does_not_resemble_cannot_outvote_one_it_matches():
    """Found by the simulation: with the owner's reject notes as anchors, a
    plain "this is right… ship it" mapped to REJECT — in the sets whose accept
    anchors share no words with it, a 0.05 overlap with a note (a shared
    "720") became a confident verdict after the shift by the minimum, and
    three such sets outvoted the one that matched at 0.42."""
    from backend.delegate_ai import ssr

    text = "This is right: 1280×720, 3.0s, sample-720p.mp4. It matches what I asked for; ship it."
    notes = {"accept": [], "reject": [
        "Send back: transcodes height must be 720; this one is height 1080.",
        "Send back: transcodes crf at most 26; this one used crf 28.",
        "The file is broken: the size on disk does not match. Run it again."]}  # fmt: skip
    pmf = ssr.rate(text, ssr.with_owner_anchors(notes, 3))
    assert ssr.decide(pmf, 0.08)[0] == "accept", pmf
