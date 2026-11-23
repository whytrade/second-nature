"""What a model says about a person is checked against the evidence it cites;
what fails is dropped, never repaired. No database, no model."""

from __future__ import annotations

from datetime import date

from backend.intake_ai import check

EV = {
    "E1": {"id": "E1", "file": "jobs.csv", "detail": "Paid is empty on 37 of 214 rows, Amount $18,420",
           "peek": {"columns": ["Date", "Address", "Amount", "Paid"],
                    "rows": [["Aug 14, 2025", "9 Elm Ct", "$1,450", ""]]}},
    "E2": {"id": "E2", "file": "notes/calls.txt", "detail": "9 lines say “call back”",
           "peek": {"lines": ["Mrs Lee: call back about the leak"]}},
    "words": {"id": "words", "file": "Your words", "detail": "Plumbing, 3 vans", "peek": {}},
}  # fmt: skip


def _want(**kw) -> dict:
    base = {"id": "w1", "title": "Get the 37 unpaid jobs paid, $18,420", "cites": ["E1"],
            "why": "Your jobs.csv has 37 rows with Paid empty, the oldest from Aug 14.",
            "needs": "The sheet is here; nothing linked can send email.",
            "limit": "It can draft the reminders. It cannot send them here."}  # fmt: skip
    return {**base, **kw}


def test_a_grounded_want_passes_whole():
    w = check.check_want(_want(), EV)
    assert w == {**_want(), "title": "Get the 37 unpaid jobs paid, $18,420"}


def test_numbers_must_come_from_what_is_cited():
    # 38 is in no cited detail: dropped, not corrected to 37
    assert check.check_want(_want(title="Get the 38 unpaid jobs paid"), EV) is None
    # the same number cited from the wrong evidence is not grounded either
    assert check.check_want(_want(cites=["E2"]), EV) is None
    # a why may use the rows behind the fact (Aug 14 is in the peek) …
    assert check.check_want(_want(why="Your oldest unpaid job is 9 Elm Ct, $1,450."), EV)
    # … but a title may not: titles rest on the details only
    assert check.check_want(_want(title="Chase the $1,450 job at 9 Elm Ct"), EV) is None
    # the person's own words count as a source
    assert check.check_who({"claim": "Plumbing repairs, 3 vans", "cites": ["E1"]}, EV)
    assert check.check_who({"claim": "Plumbing repairs, 4 vans", "cites": ["E1"]}, EV) is None


def test_cites_must_exist_and_quotes_must_be_real():
    assert check.check_want(_want(cites=["E9"]), EV) is None
    assert check.check_want(_want(cites=[]), EV) is None
    assert check.check_want(_want(cites=["E1", "nope"]), EV) is None
    ok = _want(title="Turn the 9 “call back” notes into jobs", cites=["E2"],
               why="Mrs Lee asked you to call back about the leak.")  # fmt: skip
    assert check.check_want(ok, EV)
    made_up = {**ok, "title": "Turn the 9 “ring me” notes into jobs"}
    assert check.check_want(made_up, EV) is None


def test_length_praise_self_talk_and_internal_names_are_dropped():
    assert check.check_want(_want(title="Get " + "very " * 10 + "paid"), EV) is None
    assert check.check_want(_want(title="Seamless invoicing for the 37 jobs"), EV) is None
    assert check.check_want(_want(why="I want to chase the 37 rows in jobs.csv for you."), EV) is None
    assert check.check_want(_want(why="Run media.transcode on the 37 rows of jobs.csv."), EV) is None
    assert check.check_want(_want(why="E1 shows 37 rows in jobs.csv."), EV) is None
    # a file name the material carries is not internal
    assert check.check_want(_want(why="Your notes/calls.txt has 9 lines that say “call back”.",
                                  cites=["E2"], title="Answer the 9 call backs"), EV)  # fmt: skip
    # a why must rest on something concrete from what it cites
    assert check.check_want(_want(why="This would help a lot."), EV) is None
    # a bad needs/limit is left out; the want stands
    w = check.check_want(_want(needs="Needs media.send linked.", limit="Takes 99 minutes."), EV)
    assert w is not None and "needs" not in w and "limit" not in w


def test_at_most_five_wants_and_ids_are_unique():
    raw = [_want(id="w1", title=f"Chase the 37 rows, batch {n}") for n in range(1, 8)]
    raw[1]["title"] = raw[0]["title"]  # a repeat
    got = check.check_wants(raw, {**EV, "E1": {**EV["E1"], "detail": EV["E1"]["detail"] + " 1 2 3 4 5 6 7"}})
    assert len(got) == check.MAX_WANTS
    assert len({w["id"] for w in got}) == len(got)


def test_dropped_says_why_or_falls_back_plainly():
    before = [{"id": "w1", "title": "A"}, {"id": "w2", "title": "B"}, {"id": "w3", "title": "C"}]
    after = [{"id": "w1", "title": "A"}, {"id": "w9", "title": "c"}]
    out = check.check_dropped([{"id": "w2", "why": "It rested on the print shop"}], before, after, EV)
    assert out == [{"title": "B", "why": "It rested on the print shop"}]
    out = check.check_dropped([{"id": "w2", "why": "Great news, 12 things changed"}], before, after, EV)
    assert out == [{"title": "B", "why": "Not in the new reading"}]


def test_questions_cite_one_thing_and_hand_over_only_known_kinds():
    q = {"about": "decide", "text": "What do you want to keep deciding yourself?", "cite": "answer",
         "options": [{"label": "Everything", "hands_over": []},
                     {"label": "Only the drafts", "hands_over": ["research", "chore"]},
                     {"label": "Sending too", "hands_over": ["send"]}]}  # fmt: skip
    got = check.check_question(q, EV, answers=["By hand"], asked=[], pick="Get the 37 jobs paid")
    assert got == {"about": "decide", "text": q["text"], "cite": "answer",
                   "options": [{"label": "Everything", "hands_over": []},
                               {"label": "Only the drafts", "hands_over": ["chore", "research"]}]}  # fmt: skip
    # "answer" needs an earlier answer; an unknown about is dropped
    assert check.check_question(q, EV, answers=[], asked=[], pick="x") is None
    # an unknown id is replaced by what the pick rests on, or the last answer
    assert check.check_question({**q, "cite": "E7"}, EV, answers=["a"], asked=[], pick="x")["cite"] == "answer"
    got = check.check_question({**q, "cite": "E7"}, EV, answers=[], asked=[], pick="x", pick_cites=["E1"])
    assert got["cite"] == "E1"
    # their own voice is fine in an option, never in the question
    own = {**q, "about": "now", "options": [{"label": "I text them"}, {"label": "I call them myself"}]}
    assert [o["label"] for o in check.check_question(own, EV, answers=["a"], asked=[], pick="x")["options"]] == [
        "I text them", "I call them myself"]  # fmt: skip
    assert check.check_question({**q, "about": "budget"}, EV, answers=["a"], asked=[], pick="x") is None
    # not a question, asked before, or a number from nowhere
    assert check.check_question({**q, "text": "Tell me more"}, EV, answers=["a"], asked=[], pick="x") is None
    assert check.check_question(q, EV, answers=["a"], asked=[q["text"].upper()], pick="x") is None
    many = {**q, "about": "now", "text": "How do you chase the 40 unpaid jobs now?", "cite": "E1"}
    assert check.check_question(many, EV, answers=[], asked=[], pick="x") is None
    assert check.check_question({**many, "text": "How do you chase the 37 unpaid jobs now?"}, EV,
                                answers=[], asked=[], pick="x")  # fmt: skip
    # fewer than two usable options: no question
    one = {**q, "options": [{"label": "Everything"}]}
    assert check.check_question(one, EV, answers=["a"], asked=[], pick="x") is None


SERIES = {
    "E1": {"id": "E1", "file": "week-06-notes.txt", "detail": "Latest on “Client B”",
           "peek": {"lines": ["Client B: quote 9% under current. Contract signing set for 20 Nov."]},
           "date": "2026-11-09", "series": "/week-#-notes.txt", "newest": True},
    "E2": {"id": "E2", "file": "week-05-notes.txt", "detail": "4 lines; newest is week-06-notes.txt",
           "peek": {"lines": ["Client A: spot check of 50 bins found 1 error."]},
           "date": "2026-11-02", "series": "/week-#-notes.txt", "newest": False},
    "E3": {"id": "E3", "file": "clients.csv", "detail": "3 rows: client, contact_role, update_day",
           "peek": {"columns": ["client", "update_day"], "rows": [["Client A", "Monday"]]}},
    "E4": {"id": "E4", "file": "how-i-write-updates.md", "detail": "4 lines",
           "peek": {"lines": ["- One short update per client per week."]}},
    "E5": {"id": "E5", "file": "week-04-notes.txt", "detail": "4 lines; newest is week-06-notes.txt",
           "peek": {"lines": ["Client A: 260 of 340 bins relabelled."]},
           "date": "2026-10-26", "series": "/week-#-notes.txt", "newest": False},
}  # fmt: skip
TODAY = date(2026, 11, 25)


def _w(**kw) -> dict:
    base = {"id": "w1", "title": "Client B's weekly update, numbers first", "cites": ["E1", "E3"],
            "why": "The new quote is 9% under current for Client B."}  # fmt: skip
    return {**base, **kw}


def test_what_rests_on_superseded_material_is_dropped():
    assert check.check_want(_w(), SERIES, TODAY)
    # resting on week 5 alone, when week 6 says newer: dropped
    stale = _w(cites=["E2"], why="Client A's spot check of 50 bins found 1 error.",
               title="Client A's weekly update")  # fmt: skip
    assert check.check_want(stale, SERIES, TODAY) is None
    # with the newest beside it, older material is context
    assert check.check_want({**stale, "cites": ["E1", "E2"]}, SERIES, TODAY)


def test_a_past_date_is_never_said_as_still_to_come():
    ahead = _w(why="Contract signing is set for 20 Nov, 9% under current.")
    assert check.check_want(ahead, SERIES, TODAY) is None
    assert check.check_want(ahead, SERIES, date(2026, 11, 15))  # before the 20th it is ahead
    assert check.check_want(_w(why="Contract signing was set for 20 Nov, 9% under current."), SERIES, TODAY)


def test_a_file_never_cited_or_a_line_count_does_not_ground_a_claim():
    # "Week 4 notes" is a file it does not cite; the 4 of "4 lines" grounds only "4 lines"
    made_up = _w(cites=["E3", "E4"], title="Check update timing",
                 why="Client A's update day is Monday, but Week 4 notes show a pause.")  # fmt: skip
    assert check.check_want(made_up, SERIES, TODAY) is None
    assert check.check_want({**made_up, "why": "Client A's update day is Monday."}, SERIES, TODAY)
    assert check.check_want({**made_up, "why": "Your 4 lines say one short update per client."},
                            SERIES, TODAY)  # fmt: skip
    # a needs naming a file it does not cite is left out; the want stands
    w = check.check_want(_w(needs="The week-04-notes.txt line about pausing."), SERIES, TODAY)
    assert w is not None and "needs" not in w


def test_a_limit_naming_something_the_material_never_mentions_is_left_out():
    w = check.check_want(_w(limit="Cannot send email or save to Client B's server here."), SERIES, TODAY)
    assert w is not None and "limit" not in w
    w = check.check_want(_w(limit="It can draft the update. It cannot send email here."), SERIES, TODAY)
    assert w["limit"] == "It can draft the update. It cannot send email here."
