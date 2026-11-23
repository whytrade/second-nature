"""Result forms: a declared form is checked; anything else is a document (no DB)."""

from __future__ import annotations

import pytest

from backend.engine import forms
from backend.llm import FakeRequest, LLMMessage
from backend.runner_ai import fake


def test_an_email_keeps_its_parts_and_reads_as_a_message():
    f = forms.parse({"kind": "email", "to": "Client", "subject": "Cut moves to Friday", "body": "Hi,\n\nFriday."}, "x")
    assert f == {"kind": "email", "to": ["Client"], "cc": [], "subject": "Cut moves to Friday", "body": "Hi,\n\nFriday."}
    assert forms.as_text(f) == "To: Client\nSubject: Cut moves to Friday\n\nHi,\n\nFriday."
    assert forms.main_text(f) == "Hi,\n\nFriday."


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "an email",
        {"kind": "poem", "text": "x"},
        {"kind": "email", "to": ["Client"], "body": "no subject"},
        {"kind": "table", "columns": ["a", "b"], "rows": [["1"]]},
        {"kind": "diff", "text": "not a diff at all"},
        {"kind": "answer", "text": "x" * 601},
    ],
)
def test_an_unknown_or_malformed_form_is_the_text_as_a_document(raw):
    assert forms.parse(raw, "The work as written.") == {"kind": "document", "text": "The work as written."}


def test_a_table_is_square_and_writes_as_csv():
    f = forms.parse({"kind": "table", "columns": ["Venue", "Cost"], "rows": [["Hall, east", 1200]]}, "x")
    assert f["rows"] == [["Hall, east", "1200"]]
    assert forms.as_text(f) == 'Venue,Cost\n"Hall, east",1200'


def test_a_diff_must_be_one():
    d = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
    assert forms.parse({"kind": "diff", "text": d}, "x")["kind"] == "diff"


def _ask(instructions: str, files: str = "") -> dict:
    msg = f"Task: {instructions}\nKind: build\n<<<TASK>>>\n{instructions}\n<<<END TASK>>>{files}"
    return fake.handle(FakeRequest(app="runner_ai", system="", messages=[LLMMessage(role="user", content=msg)]))


def test_the_fake_returns_each_form_without_narration():
    mail = _ask("Email the client that the cut moves to Friday")
    assert mail["form"]["kind"] == "email" and mail["form"]["to"] == ["Client"]
    assert "The cut moves to Friday." in mail["form"]["body"]
    assert _ask("Compare venues: Hall A, Hall B")["form"] == {
        "kind": "table", "columns": ["Item", "Note"], "rows": [["Hall A", ""], ["Hall B", ""]]}
    assert _ask("Find out when the licence ends")["form"]["kind"] == "answer"
    doc = _ask("Draft the launch post")
    assert doc["form"]["kind"] == "document" and doc["form"]["text"].startswith("# Draft the launch post")
    for out in (mail, doc):
        said = str(out)
        assert "First pass" not in said and "Using:" not in said and "Drafted:" not in said


def test_the_fake_titles_an_email_by_its_subject_and_signs_it_as_who_asked():
    unsigned = _ask("Email the client about the Friday cut")
    assert unsigned["title"] == unsigned["form"]["subject"] == "The Friday cut"
    assert unsigned["form"]["body"].endswith("Thanks")
    msg = "Task: Email the client\nKind: build\nAsked by: Demo Owner\n<<<TASK>>>\nEmail the client about the cut\n<<<END TASK>>>"
    signed = fake.handle(FakeRequest(app="runner_ai", system="", messages=[LLMMessage(role="user", content=msg)]))
    assert signed["form"]["body"].endswith("Thanks,\nDemo Owner")
