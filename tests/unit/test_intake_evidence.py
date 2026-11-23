"""Evidence made by code from a person's own material: plain, checkable facts
with the rows or lines behind them. No database, no model."""

from __future__ import annotations

from datetime import date, datetime

from backend.intake_ai import evidence

JOBS = "\n".join(
    ["Date,Job,Address,Amount,Paid,Van"]
    + [
        f"2025-0{1 + i % 9}-{10 + i % 18},{'WH install' if i % 3 == 0 else 'Drain clear'},"
        f"{i} Elm Ct,\"${100 + i * 10:,}\",{'' if i % 5 == 0 else '2025-10-01'},Van {1 + i % 3}"
        for i in range(40)
    ]
)
CALLS = "\n".join([
    "2025-09-02 Mrs Lee: call back about the leak",
    "2025-09-03 Tom: call back re quote Q-1145",
    "- [ ] order valves",
    "- [x] book van service",
    "2025-09-08 Ann: please Call back tomorrow",
    "random note",
])  # fmt: skip


def _drop() -> list[dict]:
    quotes = [
        {"relative_path": f"Shop/quotes/Q-{1140 + i}.pdf", "bytes": 100}
        for i in range(12) if i != 4
    ]  # fmt: skip
    return [
        {"relative_path": "Shop/jobs.csv", "bytes": len(JOBS), "text": JOBS},
        {"relative_path": "Shop/notes/calls.txt", "bytes": len(CALLS), "text": CALLS},
        {"relative_path": "Shop/.DS_Store", "bytes": 1},
        *quotes,
    ]


def _by_detail(found: dict) -> dict[str, dict]:
    return {e["detail"]: e for e in found["evidence"]}


def test_tables_lines_and_names_become_checkable_facts():
    found = evidence.build(_drop())
    details = _by_detail(found)
    # empty cells, and what the rows they sit on add up to
    unpaid = details["Paid is empty on 8 of 40 rows, Amount $2,200"]
    assert unpaid["file"] == "jobs.csv" and unpaid["id"] == "E1"  # strongest first
    assert unpaid["peek"]["columns"] == ["Date", "Job", "Amount", "Paid"]
    assert all(row[-1] == "" for row in unpaid["peek"]["rows"]) and len(unpaid["peek"]["rows"]) == 3
    # repeated phrases (as written), and open checklist items
    phrase = details["3 lines say “call back”"]
    assert phrase["file"] == "notes/calls.txt" and len(phrase["peek"]["lines"]) == 3
    assert "1 of 2 checklist items open" in details
    # a numbered series of names (gaps in numbering are not a finding)
    assert details["11 PDFs, Q-1140 to Q-1151"]["file"] == "quotes/"
    # the shape of the table: rows and their date range
    assert any(d.startswith("40 rows, Jan 10 to Sep 27, 2025: Date, Job") for d in details)
    # hidden files are never read or counted
    assert not any(".DS_Store" in e["file"] for e in found["evidence"])
    ids = [e["id"] for e in found["evidence"]]
    assert ids == [f"E{n}" for n in range(1, len(ids) + 1)]
    # one line per top-level item, with the first thing found there
    assert found["files"] == [
        {"file": "jobs.csv", "fact": "Paid is empty on 8 of 40 rows, Amount $2,200"},
        {"file": "notes/", "fact": "1 of 2 checklist items open"},
        {"file": "quotes/", "fact": "11 PDFs, Q-1140 to Q-1151"},
    ]


def test_items_in_one_place_missing_from_another():
    sheet = "Quote,Client\nQ-0101,Ada\nQ-0102,Bo\nQ-0104,Cy\n"
    clients = "Client,Phone\nAda,1\nBo,2\nCy,3\nDee,4\n"
    files = [{"relative_path": f"quotes/Q-010{n}.pdf", "bytes": 1} for n in range(1, 6)]
    files += [{"relative_path": "quotes.csv", "bytes": 1, "text": sheet},
              {"relative_path": "clients.csv", "bytes": 1, "text": clients}]  # fmt: skip
    details = _by_detail(evidence.build(files))
    gone = details["2 of 5 in quotes/ have no Quote row in quotes.csv"]
    assert gone["peek"]["lines"] == ["Q-0103", "Q-0105"]
    assert details["1 of 4 Client values in clients.csv are not in quotes.csv"]["peek"]["lines"] == ["Dee"]


def test_unreadable_formats_are_named_and_counted_only(tmp_path):
    files = [{"relative_path": f"Books/2025/{n}.xlsx", "bytes": 10} for n in ("jan", "feb")]
    files.append({"relative_path": "Books/scan.pdf", "bytes": 10})
    found = evidence.build(files)
    assert [(e["file"], e["detail"]) for e in found["evidence"]] == [("2025/", "2 XLSXs")]
    assert found["files"] == [{"file": "2025/", "fact": "2 XLSXs"},
                              {"file": "scan.pdf", "fact": "1 document"}]  # fmt: skip
    # only plain text formats are opened; anything else, or binary, is not read
    (tmp_path / "a.xlsx").write_bytes(b"PK\x03\x04")
    (tmp_path / "b.csv").write_bytes(b"x,y\x00\n")
    (tmp_path / "c.md").write_text("# Notes\n")
    assert evidence.read_text(tmp_path / "a.xlsx") is None
    assert evidence.read_text(tmp_path / "b.csv") is None
    assert evidence.read_text(tmp_path / "c.md") == "# Notes\n"


def test_dates_numbers_and_their_formats():
    assert evidence.parse_date("Paid 2025-08-14") == date(2025, 8, 14)
    assert evidence.parse_date("08/14/2025") == date(2025, 8, 14)
    assert evidence.parse_date("14/08/2025") == date(2025, 8, 14)
    assert evidence.parse_date("Aug 14, 2025") == date(2025, 8, 14)
    assert evidence.parse_date("14 August 2025") == date(2025, 8, 14)
    assert evidence.parse_date("no date here") is None
    assert evidence.parse_number("$1,450.00") == (1450.0, "$")
    assert evidence.parse_number("(25)") == (-25.0, "")
    assert evidence.parse_number("12%") is None and evidence.parse_number("abc") is None
    assert evidence.fmt_number(18420, "$") == "$18,420"
    assert evidence.fmt_range(date(2025, 1, 3), date(2025, 11, 2)) == "Jan 3 to Nov 2, 2025"


def test_earlier_requests_and_own_words_are_evidence_too():
    history = {"agent_sessions": {
        "conversations": 4, "from": "2026-09-28", "to": "2026-10-05",
        "openers": ["Fix the booking form validation on the site"],
        "topics": [{"phrase": "booking form", "count": 3}],
        "examples": {"booking form": ["Fix the booking form validation on the site"]},
    }}  # fmt: skip
    items = evidence.from_history(history)
    assert [(e["id"], e["file"], e["detail"]) for e in items] == [
        ("H1", "Agent sessions", "3 requests about “booking form”"),
        ("H2", "Agent sessions", "4 conversations, Sep 28 to Oct 5, 2026"),
    ]
    assert items[0]["peek"]["lines"] == ["Fix the booking form validation on the site"]
    assert evidence.history_files(history) == [
        {"file": "Agent sessions", "fact": "3 requests about “booking form”"}]  # fmt: skip
    assert evidence.words_item("  We fix   pipes ") == {
        "id": "words", "file": "Your words", "detail": "We fix pipes", "peek": {}}  # fmt: skip
    assert evidence.words_item("   ") is None


WEEKS = {
    n: f"Week {n} notes (week of {5 + 7 * (n - 1) if n < 5 else n - 4} {'Oct' if n < 5 else 'Nov'} 2026)\n"
       f"Client A: step {n} of the audit.\nClient B: call {n} with finance.\n"
       + (f"Client C: call {n}.\n" if n in (1, 2) else "")
    for n in range(1, 7)
}  # fmt: skip


def _weeks(order=(2, 4, 3, 1, 5, 6), modified=None) -> list[dict]:
    return [{"relative_path": f"week-0{n}-notes.txt", "bytes": len(WEEKS[n]), "text": WEEKS[n],
             **({"modified": modified[n]} if modified else {})} for n in order]  # fmt: skip


def test_newer_material_supersedes_older_without_a_date_in_the_words():
    found = evidence.build(_weeks(), today=date(2026, 11, 25))
    ev = {e["detail"]: e for e in found["evidence"]}
    # the newest of a series says so and comes first; each older one names it and sinks
    newest = ev["3 lines, newest of 6"]
    assert newest["file"] == "week-06-notes.txt" and newest["newest"] is True
    older = ev["4 lines; newest is week-06-notes.txt"]
    assert older["newest"] is False and older["series"] == newest["series"]
    ids = [e["id"] for e in found["evidence"]]
    assert ids.index(newest["id"]) < ids.index(older["id"])
    # a label across the series: one fact for its latest line, wherever that is
    assert ev["Latest on “Client B”"]["peek"]["lines"] == ["Client B: call 6 with finance."]
    assert ev["Latest on “Client C”"]["file"] == "week-02-notes.txt"
    # no date is worded into a fact for it
    assert not any("2026" in e["detail"] or "Nov" in e["detail"] for e in found["evidence"])
    assert newest["date"] == "2026-11-02"  # kept for checks, never shown


def test_the_files_own_modified_time_decides_what_is_newest():
    # week 3 was changed last on the person's computer: it is the newest
    times = {n: 1_700_000_000_000 + n * 1000 for n in range(1, 7)}
    times[3] = 1_800_000_000_000
    found = evidence.build(_weeks(modified=times), today=date(2026, 11, 25))
    newest = [e for e in found["evidence"] if e.get("newest") and "lines" in e["detail"]]
    assert [e["file"] for e in newest] == ["week-03-notes.txt"]
    # the same time on every file (one copy, one moment) tells nothing: what is written decides
    same = evidence.build(_weeks(modified=dict.fromkeys(range(1, 7), 1_700_000_000_000)))
    assert [e["file"] for e in same["evidence"] if e.get("newest") and "lines" in e["detail"]] == [
        "week-06-notes.txt"
    ]


def test_dates_without_a_year_are_read_against_what_they_were_written_in():
    hint = date(2026, 11, 9)
    got = [d for d, _, _ in evidence.mentions("Signing set for 20 Nov; review on Dec 3rd.", hint)]
    assert got == [date(2026, 11, 20), date(2026, 12, 3)]
    assert [d for d, _, _ in evidence.mentions("Back on 5 Jan", date(2026, 12, 20))] == [date(2027, 1, 5)]
    assert evidence.mentions("Decided with 4 people; nova 3", hint) == []


# --- a code repository ---------------------------------------------------------------------

README = """# <img src="logo.svg"> Shopfront
**A small shop's website and its stock sync.**

Run `make dev`.
"""
PACKAGE = """{
  "name": "shopfront",
  "description": "Storefront and stock sync",
  "scripts": {"dev": "vite", "build": "vite build", "test": "vitest"},
  "dependencies": {"react": "18", "zod": "3"},
  "devDependencies": {"vite": "5"}
}
"""
APP = "import x from 'y'\n\n// TODO: retry when the stock feed times out\nexport const a = 1\n# not a todo here\n"
SYNC = "def sync():\n    pass  # FIXME(ana): prices in cents\n\n\ndef stock():\n    # TODO move to a job\n    return 1\n"
CI = "name: CI\non: push\njobs:\n  test:\n    steps:\n      - run: npm test\n"
DAY = 86_400_000


def _repo() -> list[dict]:
    t0 = 1_790_000_000_000  # one copy, long ago; then a few files changed since
    files = {
        "shop/README.md": (README, t0), "shop/package.json": (PACKAGE, t0),
        "shop/src/app.tsx": (APP, t0 + 30 * DAY), "shop/src/sync.py": (SYNC, t0 + 31 * DAY),
        "shop/src/util.ts": ("export const u = 1\n", t0), "shop/src/cart.ts": ("export {}\n", t0),
        "shop/tests/test_sync.py": ("def test_sync():\n    assert True\n", t0 + 31 * DAY),
        "shop/src/app.test.tsx": ("it('works', () => {})\n", t0),
        "shop/.github/workflows/ci.yml": (CI, t0),
        "shop/assets/logo.png": (None, t0),
    }  # fmt: skip
    return [{"relative_path": rel, "bytes": len(text or "x"), "modified": when,
             **({"text": text} if text is not None else {})}
            for rel, (text, when) in files.items()]  # fmt: skip


def test_any_text_is_read_by_its_content_and_binaries_are_not(tmp_path):
    (tmp_path / "app.py").write_text("print('hi')\n")
    (tmp_path / "Makefile").write_text("dev:\n\tuv run app\n")
    (tmp_path / "notes.ts").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")  # a text name, not text
    (tmp_path / "clip.mp4").write_text("looks like text")  # never a text format
    (tmp_path / "latin.txt").write_bytes("caf\xe9 au lait\n".encode("latin-1"))
    assert evidence.read_text(tmp_path / "app.py") == "print('hi')\n"
    assert evidence.read_text(tmp_path / "Makefile").startswith("dev:")
    assert evidence.read_text(tmp_path / "notes.ts") is None
    assert evidence.read_text(tmp_path / "clip.mp4") is None
    assert evidence.read_text(tmp_path / "latin.txt").startswith("caf")
    # a lockfile or minified code is text, but never worth a drop's reading budget
    assert evidence.readable("package-lock.json") and not evidence.worth_reading("package-lock.json")
    assert not evidence.worth_reading("app.min.js") and evidence.worth_reading("App.tsx")


def test_a_repository_says_what_it_is_what_changed_and_what_is_open():
    found = evidence.build(_repo())
    ev = {e["detail"]: e for e in found["evidence"]}
    about = ev["Titled “Shopfront”: “A small shop's website and its stock sync.”"]
    assert about["file"] == "README.md" and about["id"] == "E1"
    assert about["peek"]["lines"][1] == "**A small shop's website and its stock sync.**"
    pkg = ev["“shopfront”, “Storefront and stock sync”, 3 dependencies, scripts: dev, build, test"]
    assert pkg["peek"]["lines"] == ['"name": "shopfront",', '"description": "Storefront and stock sync",',
                                    '"scripts": {"dev": "vite", "build": "vite build", "test": "vitest"},']  # fmt: skip
    # open TODO/FIXME lines, with their file and line (a mention in prose is not one)
    assert ev["2 lines marked TODO or FIXME"]["file"] == "src/sync.py"
    assert ev["2 lines marked TODO or FIXME"]["peek"]["lines"] == [
        "line 2: pass # FIXME(ana): prices in cents", "line 6: # TODO move to a job"]  # fmt: skip
    assert ev["1 line marked TODO or FIXME"]["peek"]["lines"] == [
        "line 3: // TODO: retry when the stock feed times out"]  # fmt: skip
    # what changed last, by the files' own times
    day = lambda ms: datetime.fromtimestamp(ms / 1000).date()  # noqa: E731
    t0 = 1_790_000_000_000
    recent = ev[f"3 files changed last, {evidence.fmt_range(day(t0 + 30 * DAY), day(t0 + 31 * DAY))}"]
    assert recent["peek"]["lines"] == ["src/sync.py", "tests/test_sync.py", "src/app.tsx"]
    assert ev["2 test files"]["peek"]["lines"][0] == "tests/test_sync.py"
    assert ev["1 CI workflow: ci.yml"]["peek"]["lines"] == ["name: CI", "- run: npm test"]
    # its main parts, by language
    assert ev["5 files: 4 TypeScript, 1 Python"]["file"] == "src/"
    assert ev["5 files: 4 TypeScript, 1 Python"]["peek"]["lines"] == ["app.test.tsx", "app.tsx", "cart.ts"]
    ids = [e["id"] for e in found["evidence"]]
    assert ids == [f"E{n}" for n in range(1, len(ids) + 1)]
    assert {f["file"] for f in found["files"]} >= {"README.md", "package.json", "src/", "tests/"}


def test_a_recommendation_citing_repository_facts_passes_the_same_checks():
    from backend.intake_ai import check

    ev = {e["id"]: e for e in evidence.build(_repo())["evidence"]}
    todo = next(k for k, e in ev.items() if e["detail"] == "2 lines marked TODO or FIXME")
    ok = check.check_want({"title": "The 2 open notes in sync.py, done", "cites": [todo],
                           "why": "You left “prices in cents” open in sync.py; you would review the fix."},
                          ev)  # fmt: skip
    assert ok is not None and ok["cites"] == [todo]
    # a number the cited fact does not carry is dropped, as for any material
    assert check.check_want({"title": "The 5 open notes in sync.py, done", "cites": [todo],
                             "why": "You left “prices in cents” open in sync.py."}, ev) is None  # fmt: skip
