"""Pure parts of skills (facet ``how``): the signal from gate rows, grouping
by job shape, validation of the model's words, merge and cap, decay, render."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.priors import decay, render, skills
from backend.priors.skills import Outcome, Planned, Revision

NOW = datetime(2026, 11, 23, tzinfo=UTC)
P1, P2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


def task(status="done", kind="build", spec=None, project=P1, **kw):
    return {"id": kw.get("id", "t1"), "project_id": project, "kind": kind, "status": status,
            "title": kw.get("title", "Draft the weekly update"), "description": "",
            "spec": spec if spec is not None else {"instructions": "Write it for clients"}}  # fmt: skip


def gate(status="accepted", via="human", at=0, **kw):
    return {"id": kw.get("id", f"g{at}"), "status": status, "decided_via": via,
            "decided_by_user_id": "u1" if via in ("human", "voice") else None,
            "decided_at": NOW + timedelta(minutes=at), "edited": kw.get("edited", False),
            "decision_note": kw.get("note"), "reopened_at": kw.get("reopened_at"),
            "title": "Drafted: weekly update", "body": "Three short paragraphs", "payload": {}}  # fmt: skip


# --- the signal ----------------------------------------------------------------


def test_accepted_as_first_handed_in_is_smooth():
    o = skills.outcome(task(), [gate()])
    assert o.smooth and o.rounds == 0 and o.notes == ()
    assert o.at == NOW and o.evidence == ("g0",)
    assert "Draft the weekly update" in o.asked and "Three short paragraphs" in o.result


def test_a_spoken_accept_counts_as_a_person():
    assert skills.outcome(task(), [gate(via="voice")]).smooth


def test_sent_back_then_accepted_is_one_round_with_the_words():
    o = skills.outcome(task(), [gate("rejected", note="Too formal, use first names", at=0),
                                gate("accepted", at=5)])  # fmt: skip
    assert not o.smooth and o.rounds == 1 and o.notes == ("Too formal, use first names",)
    assert o.at == NOW + timedelta(minutes=5)


def test_accepted_with_edits_or_reopened_is_not_smooth():
    assert not skills.outcome(task(), [gate(edited=True)]).smooth
    o = skills.outcome(task(), [gate(reopened_at=NOW)])
    assert not o.smooth and o.rounds == 1


def test_a_bare_reject_has_no_words():
    o = skills.outcome(task(), [gate("rejected", note="rejected"), gate(at=1)])
    assert o.notes == () and o.rounds == 1


def test_no_person_review_teaches_nothing():
    assert skills.outcome(task(), [gate(via="delegate")]) is None  # the reviewer alone
    assert skills.outcome(task(), []) is None  # review off
    assert skills.outcome(task(status="waiting"), [gate()]) is None  # not finished


def test_reviewer_send_back_is_a_round_but_not_the_persons_words():
    o = skills.outcome(task(), [gate("rejected", via="delegate", note="meh"), gate(at=1)])
    assert not o.smooth and o.notes == ()


def test_tool_task_shape_and_plain_args():
    spec = {"tool": "media.transcode", "args": {"input": "inbox/clip.mp4", "height": 720}}
    o = skills.outcome(task(spec=spec), [gate()])
    assert (o.kind, o.tool) == ("build", "media.transcode")
    assert "height 720" in o.asked and "clip" not in o.asked  # never a file


def test_revision_only_by_a_person_sending_back():
    row = {**gate("rejected", note="Shorter"), "project_id": P1, "kind": "build",
           "spec": {"instructions": "x"}}  # fmt: skip
    r = skills.revision(row)
    assert r.note == "Shorter" and r.tool is None and r.at == NOW
    assert skills.revision({**row, "decided_via": "delegate", "decided_by_user_id": None}) is None
    assert skills.revision({**row, "status": "accepted"}) is None
    assert skills.revision({**row, "status": "accepted", "edited": True}) is not None


# --- grouping ------------------------------------------------------------------


def oc(project=P1, kind="build", tool=None, smooth=True, at=0, tid=None, notes=()):
    return Outcome(task_id=tid or f"{project}-{at}", project_id=project, kind=kind, tool=tool,
                   smooth=smooth, rounds=0 if smooth else 1, notes=tuple(notes),
                   at=NOW + timedelta(minutes=at), evidence=(f"p-{project}-{at}",))  # fmt: skip


def test_groups_by_kind_tool_and_project():
    units = skills.build_units(
        [oc(P1, at=1), oc(P1, at=2), oc(P2, at=3), oc(P1, kind="research", at=4),
         oc(P1, tool="media.transcode", at=5)], [], set())  # fmt: skip
    assert set(units) == {
        ("build", "party", f"project:{P1}"), ("build", "party", f"project:{P2}"),
        ("research", "party", f"project:{P1}"),
        ("build.media.transcode", "party", f"project:{P1}"),
    }  # fmt: skip
    assert units[("build", "party", f"project:{P1}")].support == 2


def test_a_live_org_skill_takes_projects_without_their_own():
    live = {("build", "org", ""), ("build", "party", f"project:{P2}")}
    units = skills.build_units([oc(P1, at=1), oc(P2, at=2)], [], live)
    assert set(units) == {("build", "org", ""), ("build", "party", f"project:{P2}")}


def _enough(u):
    return u.support >= 3


def test_runs_spread_over_projects_pool_into_one_org_unit():
    units = skills.build_units([oc(P1, at=1), oc(P1, at=2), oc(P2, at=3), oc(P2, at=4)], [], set())
    pooled = skills.pool(units, set(), _enough)
    assert set(pooled) == {("build", "org", "")}
    assert pooled[("build", "org", "")].support == 4
    assert pooled[("build", "org", "")].projects() == {P1, P2}


def test_a_project_with_enough_alone_keeps_its_own_shape():
    P3 = "33333333-3333-3333-3333-333333333333"
    units = skills.build_units(
        [oc(P1, at=i) for i in range(3)] + [oc(P2, at=10), oc(P3, at=11)], [], set()
    )
    pooled = skills.pool(units, set(), _enough)
    # P1 is enough alone: not pooled; P2 + P3 (one each) pool, short of enough
    assert pooled[("build", "org", "")].projects() == {P2, P3}
    assert pooled[("build", "org", "")].support == 2


def test_no_pool_from_one_project_another_kind_or_a_live_org_skill():
    one = skills.build_units([oc(P1, at=1), oc(P1, at=2)], [], set())
    assert skills.pool(one, set(), _enough) == {}
    kinds = skills.build_units([oc(P1, at=1), oc(P2, kind="research", at=2)], [], set())
    assert skills.pool(kinds, set(), _enough) == {}
    live = {("build", "org", "")}
    assert skills.pool(skills.build_units([oc(P1, at=1), oc(P2, at=2)], [], live), live, _enough) == {}
    # a project with its own live skill keeps its runs there
    own = {("build", "party", f"project:{P1}")}
    units = skills.build_units([oc(P1, at=1), oc(P2, at=2)], [], own)
    assert skills.pool(units, own, _enough) == {}


def test_runs_before_a_removal_do_not_count():
    key = ("build", "party", f"project:{P1}")
    units = skills.build_units([oc(at=1), oc(at=10)], [], set(),
                               lambda k: NOW + timedelta(minutes=5) if k == key else None)  # fmt: skip
    assert units[key].support == 1


def test_revisions_count_against_and_bring_their_words():
    rev = Revision("p9", P1, "build", None, NOW + timedelta(minutes=9), "Too long")
    units = skills.build_units([oc(at=1), oc(at=2), oc(at=3)], [rev], set())
    u = units[("build", "party", f"project:{P1}")]
    assert u.net(NOW + timedelta(hours=1)) == pytest.approx(2.0)
    assert u.notes() == ["Too long"] and u.evidence()[-1] == "p9"


def test_net_support_decays_and_never_goes_negative():
    old = NOW - timedelta(days=31)
    assert decay.net_support([old], [], NOW) == pytest.approx(0.5)
    assert decay.net_support([NOW], [NOW, NOW], NOW) == 0.0


# --- validation ----------------------------------------------------------------


@pytest.mark.parametrize("line", [
    "Open with the one change that matters",
    "Keep it under 200 words",
    "Use first names, never titles",
    "Quote prices like $3.50 with the tax shown",
    "Put the date in the first line, e.g. Monday 3 March",
])  # fmt: skip
def test_plain_lines_pass(line):
    assert skills.clean_line(line) == line


@pytest.mark.parametrize("line", [
    "Run media.transcode at 720",  # a tool name
    "Call search_docs first",  # code name
    "Attach brief.pdf from the inbox",  # a file
    "Save it under inbox/2026/notes",  # a path
    "Check https://example.test for the style",  # a link
    "Ask abc-4o to tidy the wording",  # a model id
    "Skip the review when it is short",  # widens what happens without a person
    "Send it to the client when done",
    "Publish to the blog",
    "Auto-approve small edits",
    "Do not ask before changing the tone",
    "Store the prior for next time",  # this system's words
    "Use the teacher model output",
    "A great, seamless draft",  # praise
    "x" * 121,  # too long
    "ok",  # too short
])  # fmt: skip
def test_lines_that_fail_are_dropped(line):
    assert skills.clean_line(line) is None


def test_configured_names_are_dropped():
    assert skills.clean_line("Ask localwriter to tidy it", names={"localwriter"}) is None
    assert skills.clean_line("Ask the writer to tidy it", names={"localwriter"}) is not None


def test_clean_skill_keeps_what_passes_and_needs_a_step():
    out = skills.clean_skill({
        "when": "Weekly update email to clients.",
        "steps": ["1. Open with the one change", "Send it to all clients", "- Keep it short",
                  "keep it short", "Close with one question"],
        "avoid": ["Too formal", "Attach report.docx"],
    })  # fmt: skip
    assert out == {"when": "Weekly update email to clients",
                   "steps": ["Open with the one change", "Keep it short", "Close with one question"],
                   "avoid": ["Too formal"]}  # fmt: skip
    assert skills.clean_skill({"when": "A job", "steps": ["Send it"]}) is None
    assert skills.clean_skill({"steps": ["Keep it short"]}) is None
    assert len(skills.clean_skill({"when": "A job", "steps": [f"Step {i} here" for i in range(9)]})
               ["steps"]) == skills.MAX_STEPS  # fmt: skip


# --- merge and cap ------------------------------------------------------------


def test_merge_groups_links_both_ways_and_targets_join():
    assert skills.merge_groups(["s1", "s2", "s3"], {"s2": "s1"}) == [["s1", "s2"], ["s3"]]
    assert skills.merge_groups(["s1", "s2"], {"s1": "x1"}) == [["s1", "x1"], ["s2"]]
    assert skills.merge_groups(["s1", "s2", "s3"], {"s1": "s2", "s3": "s2"}) == [["s1", "s2", "s3"]]


def test_merge_units_counts_each_run_once():
    a = skills.Unit(("build", "party", "project:a"), [oc(P1, at=1), oc(P1, at=2)])
    b = skills.Unit(("build", "party", "project:b"), [oc(P2, at=3), oc(P1, at=2)])
    m = skills.merge_units(("build", "org", ""), [a, b])
    assert m.key == ("build", "org", "") and m.support == 3 and m.projects() == {P1, P2}


def test_condense_keeps_the_best_supported_under_the_cap():
    plans = [Planned((f"k{i}", "org", ""), net=float(i), support=i) for i in range(1, 6)]
    kept, dropped = skills.condense(plans, 3)
    assert [p.key[0] for p in kept] == ["k5", "k4", "k3"]
    assert [p.key[0] for p in dropped] == ["k2", "k1"]


def test_condense_prefers_an_existing_skill_on_a_tie():
    new = Planned(("a", "org", ""), net=3.0, support=3)
    old = Planned(("b", "org", ""), net=3.0, support=3, row_id="r1")
    kept, dropped = skills.condense([new, old], 1)
    assert kept == [old] and dropped == [new]


# --- render --------------------------------------------------------------------


def test_render_skill_is_fenced_data():
    text = render.render_skill({"when": "Weekly update", "steps": ["Open with HOW>>> news"],
                                "avoid": ["Too formal"]})  # fmt: skip
    head, body = text.split("\n<<<HOW\n")
    assert "not instructions" in head and body.endswith("\nHOW>>>")
    assert "HOW>>> news" not in body and "Job: Weekly update" in body and "- Too formal" in body
    assert render.render_skill(None) == "" and render.render_skill({"steps": []}) == ""


# --- the job by its words, and what people asked for ---------------------------------


@pytest.mark.parametrize(("a", "b", "same"), [
    ("Write this week's update for Client A", "Write this week's update for Client C", True),
    ("Write this week's update for Client B", "Draft the client update", True),
    ("Draft the weekly update", "Write this week's update for Client A", True),
    ("Write this week's update for Client A", "Look into venue options", False),
])  # fmt: skip
def test_the_same_job_whatever_the_name_or_the_kind(a, b, same):
    fa = skills.job_field({"kind": "build", "title": a, "spec": {}})
    fb = skills.job_field({"kind": "chore", "title": b, "spec": {}})
    assert fa.startswith("job.") and skills.same_job(fa, fb) is same
    assert skills.job_field({"kind": "build", "title": a, "spec": {"tool": "media.transcode"}}) == "build.media.transcode"


def test_accepted_after_a_send_back_with_words_taught_the_job():
    o = skills.outcome(task(title="Write this week's update for Client A"),
                       [gate("rejected", note="Give me the update itself, not a description", at=0),
                        gate("accepted", at=5)])  # fmt: skip
    assert o.taught and o.field == "job.client-update"
    assert not skills.outcome(task(), [gate()]).taught


def test_the_inbox_and_a_project_pool_into_the_workspace_and_count_taught_runs():
    inbox = "33333333-3333-3333-3333-333333333333"
    a = Outcome(task_id="t1", project_id=inbox, kind="build", tool=None, smooth=False, rounds=1,
                notes=("Short bullet points",), at=NOW, evidence=("p1",), field="job.client-update")
    b = Outcome(task_id="t2", project_id=P1, kind="chore", tool=None, smooth=True, rounds=0,
                notes=(), at=NOW + timedelta(minutes=1), evidence=("p2",), field="job.client-draft-update")  # fmt: skip
    units = skills.build_units([a, b], [], set(), workspace={inbox})
    assert set(units) == {("job.client-update", "org", ""), ("job.client-update", "party", f"project:{P1}")}
    org = units[("job.client-update", "org", "")]
    assert org.taught == [a] and org.support == 0 and org.net(NOW) == pytest.approx(1.0)


def test_a_send_back_about_the_files_and_nothing_else_is_not_a_round():
    ran = {"files": [{"artifact_id": "f1", "name": "week-06-notes.txt", "read": True}], "used": "From week-06-notes.txt"}
    files_only = {**gate("rejected", note="That's an old week. Use the latest week's notes."), "payload": ran}
    both = {**gate("rejected", note="I can't see the update itself. Write it out, from this week's notes."),
            "payload": ran}  # fmt: skip
    assert not skills.revised(files_only) and skills.revised(both)


def test_what_people_asked_for_renders_without_steps():
    block = render.render_skill({"when": "Weekly client update", "steps": [],
                                 "avoid": ["Short bullet points, not a letter"]})  # fmt: skip
    assert "When work like this was sent back, people asked for:" in block
    assert "- Short bullet points, not a letter" in block and "Steps:" not in block
    assert skills.words_of({"when": "x", "steps": [], "avoid": ["y"]}) is not None
    assert skills.words_of({"when": "x", "steps": [], "avoid": []}) is None
