"""The demo workspaces' files: a real tree that tells the same story as the tasks."""

from __future__ import annotations

import re
import shutil
from datetime import UTC

import pytest

from backend import db, seed, tools
from backend.config import settings

from .engine_support import client_for

FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


@pytest.fixture(autouse=True)
def _default_names(monkeypatch):
    monkeypatch.setattr(settings, "plumbing_org", "")
    monkeypatch.setattr(settings, "plumbing_owner", "")


def _files(session) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            """
            SELECT a.id, a.path, a.bytes, a.sha256, a.origin, a.created_at, a.task_id,
                   s.path AS source_path, s.created_at AS source_at,
                   t.title AS task, t.created_at AS task_at, t.done_at AS task_done
            FROM artifacts a
            LEFT JOIN artifacts s ON s.id = a.derived_from
            LEFT JOIN tasks t ON t.id = a.task_id
            WHERE a.kind = 'file' ORDER BY a.path
            """,
        )


def _check_tree(session, *, projects: set[str], at_least: int) -> list[dict]:
    """What every demo's files must satisfy; returns the rows for more checks."""
    files = _files(session)
    assert len(files) >= at_least
    areas = {tuple(f["path"].split("/")[:2]) for f in files}
    for key in projects:  # each of these projects has things filed and things produced
        assert (key, "sources") in areas and (key, "results") in areas, key
    sources = [f for f in files if "/sources/" in f["path"]]
    results = [f for f in files if "/results/" in f["path"]]
    assert all(f["origin"] == "dropped" and f["task_id"] is None for f in sources)
    # every result names the task that made it, after that task began and by its end
    assert all(f["origin"] == "produced" and f["task"] for f in results)
    assert all(f["created_at"] >= f["task_at"] for f in results)
    assert all(f["task_done"] is None or f["created_at"] <= f["task_done"] for f in results)
    linked = [f for f in results if f["source_path"]]
    assert len(linked) >= len(results) // 2  # most results point at what they were made from
    assert all(f["source_at"] <= f["created_at"] for f in linked)
    # real bytes with a fingerprint, human names (no hex tails), nothing twice
    assert all(f["bytes"] and f["sha256"] for f in files)
    assert not any(db_name_has_hex(f["path"]) for f in files)
    assert len({f["path"] for f in files}) == len(files)

    with db.tenant_conn(session) as conn:
        v = tools.call("storage.verify", {}, conn=conn, session=session)
        no_result = db.query(
            conn,
            "SELECT t.title FROM tasks t WHERE t.status = 'done' AND t.kind <> 'ops'"
            " AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.task_id = t.id)",
        )
    assert v.checked == v.intact == len(files)
    assert not (v.missing or v.changed or v.unrecorded) and v.without_fingerprint == 0
    if FFMPEG:  # without it the video results are skipped (the seed says so)
        assert no_result == []  # a finished piece of work left something behind

    api = client_for(session).get("/api/files").json()
    assert api["total"] == len(files)
    return files


def db_name_has_hex(path: str) -> bool:
    return bool(re.search(r"-[0-9a-f]{8}(\.[A-Za-z0-9]+)?$", path))


def _by_path(files: list[dict]) -> dict[str, dict]:
    return {f["path"]: f for f in files}


def test_studio_files_match_its_projects():
    session = seed.run()
    before = len(_files(session))
    seed.run()
    assert len(_files(session)) == before  # idempotent
    files = _by_path(_check_tree(session, projects={"SLF", "WEB"}, at_least=25))

    assert "SLF/sources/docs/brief.md" in files and "POD/sources/season-2-notes.md" in files
    rename = files["SLF/results/selects-rename-log.csv"]
    assert rename["task"] == "Name and file the selects"
    assert rename["source_path"] == "SLF/sources/docs/shot-list.csv"
    assert files["WEB/results/page-weights.csv"]["task"] == "Audit current page weights"
    if not FFMPEG:
        return
    # the real media tools ran on the stored master and their outputs are filed with it
    master = "SLF/sources/footage/graded-master.mp4"
    cut = files["SLF/results/graded-master-1080p.mp4"]
    assert cut["source_path"] == master and cut["task"] == "Transcode master to 1080p mp4"
    thumb = files["SLF/results/graded-master-thumb.jpg"]
    assert thumb["source_path"] == master and thumb["task"] == "Grab poster thumbnail"
    footage = [f for p, f in files.items() if p.startswith("SLF/sources/footage/")]
    assert len(footage) >= 6 and len({f["sha256"] for f in footage}) == len(footage)
    # the weekly cuts: one clip in, one export out, per finished transcode
    weekly = [f for p, f in files.items() if p.startswith("WSC/results/") and p.endswith(".mp4")]
    assert len(weekly) >= 25
    assert all(f["source_path"].startswith("WSC/sources/") for f in weekly)
    total = sum(f["bytes"] for f in files.values())
    assert total < 60_000_000


def test_plumbing_files_match_its_jobs():
    session = seed.run_plumbing()
    before = len(_files(session))
    seed.run_plumbing()
    assert len(_files(session)) == before  # idempotent
    files = _by_path(_check_tree(session, projects={"JOB", "COS", "QIN"}, at_least=90))

    # a folder per job, each with its job sheet
    jobs = {p.split("/")[2] for p in files if p.startswith("JOB/sources/")}
    assert jobs == {"9 Orchard Close", "14 Mill Lane", "22 Harbour Street", "Unit 5 Dock Road"}
    assert all(f"JOB/sources/{j}/job-sheet.md" in files for j in jobs)
    # result → source → task, two steps deep
    invoice = files["JOB/results/mill-lane-stage-one-invoice-draft.md"]
    assert invoice["task"] == "Draft the stage-one invoice"
    assert invoice["source_path"] == "JOB/results/mill-lane-quote-v2.md"
    quote = files["JOB/results/mill-lane-quote-v2.md"]
    assert quote["source_path"] == "JOB/sources/14 Mill Lane/job-sheet.md"
    # a month of drafted reminders, each made from the ledger
    reminders = [f for p, f in files.items() if p.startswith("QIN/results/reminder-inv-")]
    assert len(reminders) >= 60
    assert {f["source_path"] for f in reminders} == {"QIN/sources/invoice-ledger.csv"}
    assert "STK/sources/supplier-price-list.csv" in files
    if FFMPEG:
        photos = [f for p, f in files.items() if "/photos/" in p]
        assert len(photos) >= 8 and len({f["sha256"] for f in photos}) == len(photos)
    assert sum(f["bytes"] for f in files.values()) < 30_000_000


# Names in the committed seeds are invented. None may carry a real brand, product or network.
REAL_NAMES = [
    "tiktok", "instagram", "youtube", "snapchat", "facebook", "twitter", "whatsapp", "telegram",
    "capcut", "midjourney", "chatgpt", "openai", "adobe", "premiere", "photoshop", "canva",
    "netflix", "spotify", "apple", "iphone", "google", "pixel", "samsung", "bitcoin", "ethereum",
    "nike", "disney", "fortnite", "minecraft", "dropbox", "airdrop", "gopro", "dji",
]  # fmt: skip


def _pile(session) -> list[dict]:
    with db.tenant_conn(session) as conn:
        return db.query(
            conn,
            """
            SELECT a.path, a.bytes, a.sha256, a.created_at, a.meta->>'kind' AS kind,
                   s.path AS source_path
            FROM artifacts a LEFT JOIN artifacts s ON s.id = a.derived_from
            WHERE a.meta ? 'pile' ORDER BY a.created_at
            """,
        )


def _check_pile(session, *, low: int, high: int, kinds: set[str]) -> list[dict]:
    pile = _pile(session)
    assert low <= len(pile) <= high
    # mostly still unsorted, under the day each thing was dropped; part filed since
    inbox = [f for f in pile if f["path"].startswith("inbox/")]
    filed = [f for f in pile if "/sources/" in f["path"]]
    assert len(inbox) + len(filed) == len(pile)
    assert len(inbox) > len(filed) >= 15
    assert all(f["path"].split("/")[1] == f"{f['created_at'].astimezone(UTC):%Y-%m-%d}"
               for f in inbox)
    # dropped over about two months, in clumps: some days busy, most days nothing
    days = [f["created_at"].date() for f in pile]
    per_day = {d: days.count(d) for d in set(days)}
    assert (max(days) - min(days)).days >= 45
    assert 12 <= len(per_day) <= 35 and max(per_day.values()) >= 8 and min(per_day.values()) <= 2
    # a mix of kinds and genuinely different sizes; the recorded size is the size on disk
    assert kinds <= {f["kind"] for f in pile}
    sizes = sorted(f["bytes"] for f in pile)
    assert sizes[0] < 20_000 and sizes[len(sizes) // 2] > 30_000 and sizes[-1] > 1_000_000
    assert sum(sizes) < 45_000_000
    from backend.packs.artifacts import store_for

    store = store_for(session)
    assert all(store.stat(f["path"]).bytes == f["bytes"] for f in pile)
    # a few trims and duplicates point at their originals; a duplicate is the same bytes
    assert sum(1 for f in pile if f["source_path"]) >= 3
    names = [f["path"].rsplit("/", 1)[-1] for f in pile]
    assert any(" - Trim." in n for n in names) and any(" (1)." in n for n in names)
    assert len({f["sha256"] for f in pile}) >= len(pile) - 4
    return pile


def _no_real_names(session) -> None:
    with db.tenant_conn(session) as conn:
        paths = [r["path"].lower() for r in db.query(
            conn, "SELECT path FROM artifacts WHERE kind = 'file'")]  # fmt: skip
    hits = [(p, w) for p in paths for w in REAL_NAMES if w in p]
    assert hits == []


@pytest.mark.skipif(not FFMPEG, reason="the pile's media needs ffmpeg")
def test_studio_pile_is_large_messy_and_invented():
    session = seed.run()
    _check_pile(session, low=80, high=150, kinds={"video", "image", "audio", "doc", "archive"})
    _no_real_names(session)


@pytest.mark.skipif(not FFMPEG, reason="the pile's media needs ffmpeg")
def test_plumbing_pile_is_phone_photos_scans_and_price_lists():
    session = seed.run_plumbing()
    pile = _check_pile(session, low=55, high=110, kinds={"image", "doc", "audio", "data"})
    names = [f["path"].rsplit("/", 1)[-1] for f in pile]
    assert sum(n.startswith("IMG_") and n.endswith(".jpg") for n in names) >= 25
    assert sum(n.endswith(".pdf") for n in names) >= 10
    assert sum(n.endswith(".csv") for n in names) >= 4
    _no_real_names(session)


def test_no_real_names_in_the_seed_modules():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "backend"
    for rel in ("engine/demo.py", "engine/demo_plumbing.py", "engine/demo_pile.py",
                "delegate_ai/demo.py"):  # fmt: skip
        text = (root / rel).read_text().lower()
        assert [w for w in REAL_NAMES if re.search(rf"\b{w}\b", text)] == [], rel
