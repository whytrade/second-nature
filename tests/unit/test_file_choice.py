"""Which files a task rests on when it names none: code's choice from an index
(``engine.choose``), no database, no model."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from backend.engine import choose as c

TODAY = date(2026, 11, 25)
NOW = datetime(2026, 11, 25, 9, 0)


def entry(eid, name, *, days=1, size=900, text=True, head="", body=""):
    return c.Entry(eid, name, NOW - timedelta(days=days), size, text, head, body)


INDEX = [
    entry("a5", "ClientA/week5-notes.md", days=8, head="Week 5: kickoff call"),
    entry("a6", "ClientA/week6-notes.md", days=1, head="Week 6: launch moved to Friday"),
    entry("b6", "ClientB/week6-notes.md", days=1, head="Week 6"),
    entry("cl", "clients.csv", days=30, size=300, head="name,contact,tone"),
    entry("st", "style.md", days=30, size=400, head="How we write updates"),
    entry("inv", "invoices/2025-10.csv", days=40, size=4000, head="date,amount"),
    entry("pdf", "ClientA/contract.pdf", days=60, size=90_000, text=False),
]


def picked(words, feedback="", index=INDEX, **kw):
    return c.pick(index, c.ask_of(words, feedback, today=TODAY), today=TODAY, **kw)


def test_name_match_takes_the_clients_notes_and_leaves_another_clients_out():
    got = picked("Write the update for Client A")
    assert got.ids[0] == "a6" and "b6" not in got.ids and "a5" not in got.ids  # one of a series
    assert got.confident
    assert picked("Write the update for Client B").ids[0] == "b6"


@pytest.mark.parametrize("words", [
    "Write this week's update for Client A", "Latest update for Client A",
    "Newest notes for Client A", "Client A: summarise the most recent notes",
])  # fmt: skip
def test_this_week_and_latest_take_the_newest_of_a_series(words):
    got = picked(words)
    assert got.ids[0] == "a6" and "a5" not in got.ids


def test_last_week_and_a_week_number_take_that_one():
    assert picked("Write last week's update for Client A").ids[0] == "a5"
    got = picked("Summarise week 5 for Client A")
    assert got.ids[0] == "a5" and "a6" not in got.ids and got.confident
    assert picked("Client A update for wk6").ids[0] == "a6"


def test_dated_names_resolve_this_week_today_and_a_date():
    idx = [entry("d1", "ClientA/2026-11-10-notes.md", days=15),
           entry("d2", "ClientA/2026-11-24-notes.md", days=1),
           entry("d3", "ClientA/notes-nov-17.md", days=8)]  # fmt: skip
    assert picked("This week's update for Client A", index=idx).ids == ["d2"]
    assert picked("Client A update from the Nov 17 notes", index=idx).ids == ["d3"]
    assert picked("Client A update from 2026-11-10", index=idx).ids == ["d1"]
    stale = [i for i in idx if i.id != "d2"]
    # nothing dated this week: "this week's update" is written from the newest notes there are
    got = picked("This week's update for Client A", index=stale)
    assert got.ids == ["d3"] and got.confident and not got.missed
    assert c.when_of("notes for today", TODAY) == ("day", TODAY)
    assert c.when_of("yesterday's call", TODAY) == ("day", TODAY - timedelta(days=1))


WEEKS = [  # weekly notes for every client: no client in the name, the week's date in the first line
    entry(f"w{n}", f"week-0{n}-notes.txt", days=1, size=330,
          head=f"Week {n} notes (week of {d} 2026)",
          body=f"Week {n} notes (week of {d} 2026)\nClient A: bins.\nClient B: freight.\nClient C: newsletter.\n")
    for n, d in ((1, "5 Oct"), (4, "26 Oct"), (6, "9 Nov"), (7, "16 Nov"))
] + [entry("cl", "clients.csv", days=1, size=200, head="client,contact_role,preferred_tone",
           body="client,contact_role,preferred_tone\nClient A,Operations manager,brief\n"),
     entry("how", "how-i-write-updates.md", days=1, size=200, head="How I write the weekly updates")]  # fmt: skip


@pytest.mark.parametrize("words", [
    "Write this week's update for Client A", "Write the update for Client B",
    "Latest notes for Client C", "Client A update",
])  # fmt: skip
def test_the_newest_notes_are_found_when_the_names_say_no_client(words):
    got = picked(words, index=WEEKS)
    assert got.ids[0] == "w7" and not {"w1", "w4", "w6"} & set(got.ids)
    assert got.confident  # code is sure: no model call to choose
    assert "cl" in got.ids  # the clients list comes along (and the how-to when the task says "update")


def test_newest_is_the_file_changed_last_as_a_folder_sorted_by_date_modified():
    idx = [entry("w2", "week-02-notes.txt", days=1, body="Client A: rework"),
           entry("w3", "week-03-notes.txt", days=5, body="Client A: kickoff")]  # fmt: skip
    assert picked("Write this week's update for Client A", index=idx).ids == ["w2"]


def test_a_date_in_the_first_line_answers_a_date_said_back():
    got = picked("Write this week's update for Client A", "Use this week's notes, week of 9 Nov", index=WEEKS)
    assert got.ids[0] == "w6"


def test_small_reference_files_come_along_when_they_match_the_tasks_nouns():
    got = picked("Write this week's update for Client A")
    assert got.ids == ["a6", "st", "cl"]  # the notes first, then the style note and the clients list
    assert "inv" not in got.ids  # shares nothing with the task
    assert "pdf" not in got.ids  # not text, and a readable match exists
    big = [entry("cl", "clients.csv", size=500_000, head="name,contact")]
    assert c.pick(big, c.ask_of("Client list check", today=TODAY), today=TODAY).ids == ["cl"]


def test_nothing_fits():
    got = picked("Fix the printer")
    assert got.ids == [] and not got.confident
    assert not c.ask_of("Fix the printer", today=TODAY).material
    # an unknown client: only reference files match, which is not confident (a model may pick)
    got = picked("Write this week's update for Client C")
    assert set(got.ids) <= {"st", "cl"} and not got.confident
    assert c.ask_of("Write this week's update for Client C", today=TODAY).material
    assert picked("Anything", index=[]).ids == []


def test_a_task_that_asks_for_no_material_takes_only_a_file_it_calls_by_name():
    idx = [entry("note", "Untitled.txt", size=60, head="ask Theo about the music",
                 body="ask Theo about the music\npick up cards\nreturn the turntable"),
           entry("bud", "budget.csv", size=300, head="line,amount")]  # fmt: skip
    words = "Write an email to Theo asking whether the score licence covers paid social"
    assert not c.ask_of(words, today=TODAY).material
    assert picked(words, index=idx).ids == []  # a note that mentions Theo is not given to it
    assert picked("Send the budget to the venue", index=idx).ids == ["bud"]
    # asked for material, the same note comes along as before
    assert picked("Write Theo an update from my notes", index=idx).ids == ["note"]


def test_the_choice_is_capped():
    idx = [entry(f"n{i}", f"Notes/client-{chr(97 + i)}-notes.md", head="notes") for i in range(12)]
    got = picked("Summarise all the notes", index=idx)
    assert len(got.ids) == c.MAX_PICK


def test_files_said_to_be_wrong_are_left_out():
    got = picked("Write this week's update for Client A", exclude={"a6"})
    assert got.ids[0] == "a5"
    # the words sent back win on time over the task's
    assert picked("Write this week's update for Client A", "wrong week, use week 5").ids[0] == "a5"


def test_a_name_shared_by_two_files_is_told_apart_by_its_folder():
    names = c.labels(INDEX)
    assert names["a5"] == "week5-notes.md" and names["a6"] == "ClientA/week6-notes.md"
    assert names["cl"] == "clients.csv"


RAN = {"files": [{"artifact_id": "f1", "name": "ClientA/week6-notes.md", "read": True}],
       "used": "From week6-notes.md"}  # fmt: skip


@pytest.mark.parametrize(("note", "about", "wrong"), [
    ("Wrong week", True, True),
    ("That's last week's notes", True, True),
    ("Not the right file", True, True),
    ("These are old notes", True, True),
    ("Use week5-notes.md instead", True, False),
    ("Use last week's", True, False),
    ("week6-notes.md is not it", True, False),
    ("Too long, use first names", False, False),
    ("Wrong tone", False, False),
    ("Wrong date in the first line", False, False),
    ("rejected", False, False),
])  # fmt: skip
def test_a_send_back_about_the_files_is_told_apart_from_one_about_the_writing(note, about, wrong):
    assert c.about_files(note, RAN) is about
    assert c.wrong_files(note, RAN) == (["f1"] if wrong else [])


def test_only_a_run_that_recorded_its_files_can_have_a_files_correction():
    assert not c.about_files("Wrong week", {"summary": "x"})
    assert c.about_files("Wrong week", {"files": [], "used": "No file fit this; none was used"})
    assert c.wrong_files("Wrong week", {"files": [], "used": "No file fit this"}) == []


def test_dates_and_weeks_in_names():
    assert c.date_in("notes-nov-20.md", TODAY) == date(2026, 11, 20)
    assert c.date_in("20261124-call.txt", TODAY) == date(2026, 11, 24)
    assert c.date_in("market 12 items", TODAY) is None
    assert c.date_in("Dec 30 plan", TODAY) == date(2025, 12, 30)  # not far ahead: last year's
    assert c.week_in("w06.md") == 6 and c.week_in("draw2.png") is None
