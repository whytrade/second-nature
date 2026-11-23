"""Code's checks on a draft before a person sees it (``runner_ai.check``): the
shapes a small model hands back instead of the work, taken from a real run."""

from __future__ import annotations

import pytest

from backend.runner_ai import check

NOTES = """Week 7 notes (week of 16 Nov 2026)
Client A: one-page audit summary sent to ops manager. They want to extend the audit to the cold store, 92 bins, starting 12 Jan.
Client B: second carrier contract signed 20 Nov. First invoice under new rate expected 15 Dec.
"""
KNOWN = check.known_figures(NOTES, "Write this week's update for Client A")


@pytest.mark.parametrize("text", [
    "Created a brief, Monday-timed update for Client A using a plain and bullet-pointed tone.",
    "Compiled week-6 update for Client A noting the first monthly spot check is booked for 14 Dec.",
    "The draft acknowledges receipt of the bakery photo and confirms the newsletter.",
    "Sent a concise, warm email to Client C's founder: 'Hi there, hope you are well!'",
    "Generated update bullets for Client A based on week-07 notes (16 Nov).",
])  # fmt: skip
def test_a_line_about_the_work_is_not_the_work(text):
    p = check.problems(text, known=KNOWN)
    assert p.describes
    assert "Says what was done, not the text itself" in check.plain(p)


def test_a_claim_that_it_was_sent_is_caught():
    p = check.problems("Sent a concise, warm email to the founder.", known=KNOWN)
    assert p.sent and "never say it was sent" in check.retry_note(p, "x")


@pytest.mark.parametrize("text", [
    "[Draft content to be inserted here based on notes]",
    "Hi [Name] — week 7 went well. Cheers, [Your Name]",
    "Update: Week of [Date]\n- Audit summary sent",
    "Included placeholders [metric X] and [next step Y] for you to fill in.",
])  # fmt: skip
def test_gaps_left_to_fill_are_caught(text):
    p = check.problems(text, known=KNOWN)
    assert p.gaps and check.plain(p)[-1].startswith("Gaps to fill: [")


def test_figures_in_no_file_are_caught_and_figures_from_the_files_pass():
    bad = "- Revenue: $145,200 vs. $142,000 target.\n- Cold store audit: 85 bins from 7 Jan."
    p = check.problems(bad, known=KNOWN)
    assert p.figures == ["$145,200", "$142,000", "85"]
    assert check.plain(p) == ["Not in your files: $145,200, $142,000, 85"]
    good = "- Audit summary sent to your ops manager\n- Cold store next: 92 bins from 12 Jan\n- Contract signed 20 Nov"
    assert not check.problems(good, known=KNOWN)


def test_the_words_the_material_came_in_are_taken_out():
    text = ("No notes for that week. The FILES section has none. Based on the HOW block rule, "
            "the update starts from that week's notes.")  # fmt: skip
    assert check.problems(text, known=KNOWN).internal
    assert "FILES" not in check.salvage(text) and "HOW" not in check.salvage(text)


def test_salvage_keeps_the_work_and_drops_the_wrapping():
    text = ("Here is the update text for Client B, leading with changes:\n\n---\n\n"
            "- Contract signed 20 Nov\n- First invoice at the new rate 15 Dec\n\n---\n\nTone: Formal. Day: Tuesday.")  # fmt: skip
    assert check.salvage(text) == "- Contract signed 20 Nov\n- First invoice at the new rate 15 Dec"
    quoted = "Wrote a short note to the founder: 'Hi! The bakery story is approved and the holiday hours box goes in on 4 Dec.'"
    assert check.salvage(quoted).startswith("Hi! The bakery story is approved")


@pytest.mark.parametrize(("title", "named"), [
    ("Drafted 5 headline options", "5 headline options"),
    ("Drafted: Design case-study page template", "Design case-study page template"),
    ("Wrote a note to the venue about parking", "Note to the venue about parking"),
    ("Cut list for the teaser", "Cut list for the teaser"),
    ("Drafted", "Drafted"),
])  # fmt: skip
def test_a_title_names_the_thing_not_how_it_was_made(title, named):
    assert check.unnarrated(title) == named


def test_a_plain_update_passes():
    text = "- One-page audit summary sent to your ops manager\n- Cold store audit next: 92 bins, from 12 Jan"
    assert not check.problems(text, known=KNOWN)
    assert not check.problems("- [x] done\n- [ ] next\nSee [the notes](https://example.invalid)", known=KNOWN).gaps
