"""Demo history for the reviewer and the Home charts: 14 days of a recurring
project ("Weekly social cuts") with real rows — done tasks with runs, review
gates a person decided (a few sent back with notes), the reviewer's shadow
predictions (about 90% agreement, one visible false accept ten days ago),
a few reviewer-decided items, and the model spend behind them.

Registered on ``backend.seed.SEEDERS`` after the engine demo. Idempotent:
does nothing once the project exists. Deterministic (no randomness).

``seed_history_for`` writes the same shape of record for any ``History``
(the plumbing demo uses it with chores and price checks).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from .. import db
from ..engine import insert_task
from ..engine.projects import create_milestone

KEY = "WSC"
DAYS = 14

CLIPS = ["Studio tour", "Behind the lens", "Client spotlight", "Gear minute", "Edit breakdown",
         "Colour pass", "Q&A cut", "Launch teaser"]  # fmt: skip
REJECT_NOTES = [
    "Audio drifts out of sync after 0:40; re-export from the master.",
    "Too dark in the first five seconds; lift the shadows.",
    "Wrong aspect: socials need 9:16, this is 16:9.",
]
ACCEPT_TEXT = "This is right: {w}×{h} h264, {s:.0f}s. It matches what I asked for; ship it."
REJECT_TEXT = "This is wrong: {why} It does not match what I asked for; send it back to redo."
ESCALATE_TEXT = "I am not sure about this; I need to look at it myself before deciding."


@dataclass(frozen=True)
class History:
    """One recurring project's reviewed work. The defaults are the studio's
    record; another workspace sets its own length, daily pattern and how often
    the reviewer was wrong, so no two demos show the same figures."""

    key: str
    name: str
    goal: str
    subjects: list[str]
    reject_notes: list[str]
    main_kind: str  # the everyday kind; every seventh item is research
    main_title: str  # "{s}" is the subject
    research_title: str
    accept_text: Callable[[int], str]  # the reviewer's words on item n
    milestone: str = "Every week"
    per_day: Callable[[int], int] | None = None  # reviews on the day ``back`` days ago
    days: int = DAYS  # how far back the record starts
    research_every: int = 7  # every nth item is research
    reject_every: int = 8  # every nth item a person sent back (the reviewer agreed)
    escalate_every: int = 19  # every nth item the reviewer would have asked about
    miss_days: tuple[int, ...] = (10,)  # days ago with a visible false accept
    delegated_days: int = 3  # the most recent days in which the reviewer decided some
    research_unsure_every: int = 0  # every nth research item the reviewer would have asked about
    # files each item left behind: ``results(conn, project=, task=, n=, kind=, subject=,
    # created=, done=)`` stores the source it worked from and what it produced
    results: Callable[..., None] | None = None


MEDIA = History(
    key=KEY,
    name="Weekly social cuts",
    goal="Cut, transcode and review the weekly social clips.",
    subjects=CLIPS,
    reject_notes=REJECT_NOTES,
    main_kind="ops",
    main_title="Transcode {s} to 1080p mp4",
    research_title="Research: posting times for {s}",
    accept_text=lambda n: ACCEPT_TEXT.format(w=1920, h=1080, s=30 + n % 20),
)


def _pmf(decision: str) -> dict:
    base = {"accept": 0.2, "reject": 0.2, "escalate": 0.2}
    base[decision] = 0.6
    return base


def _clips(files, research_note: Callable[[str], str]):
    """Results for a stream of cuts: each export has the clip it was made from
    (filed an hour before) and the 1080p file it produced; each research item
    has its short write-up."""
    from ..engine.demo import _file, _result, _slug  # noqa: PLC0415

    def results(conn, *, project, task, kind, subject, created, done, **_) -> None:
        stem = f"{_slug(subject)}-{created:%m%d}"
        if kind == "research":
            _result(conn, task, f"{stem}-notes.md", research_note(subject),
                    at=created + timedelta(minutes=4))  # fmt: skip
            return
        source = _file(conn, project, f"{stem}.mp4", files.clip(720),
                       at=created - timedelta(minutes=50))  # fmt: skip
        _result(conn, task, f"{stem}-1080p.mp4", files.clip(1080), source=source,
                at=created + timedelta(minutes=4))  # fmt: skip

    return results


def _posting_times(subject: str) -> str:
    return f"""
# Posting times: {subject}

Looked at when the last eight clips of this kind were posted and how they did
in the first day.

- Weekday mornings did best; Friday afternoons worst.
- Suggested slot: Tuesday or Wednesday, 8 to 9am.
"""


def seed_history(conn, session) -> None:
    from ..engine.demo import Media  # noqa: PLC0415

    files = Media()
    try:
        seed_history_for(conn, session, replace(MEDIA, results=_clips(files, _posting_times)))
    finally:
        files.close()


def seed_history_for(conn, session, h: History) -> None:
    if db.query_one(conn, "SELECT 1 AS x FROM projects WHERE key = %s", (h.key,)):
        return
    now = datetime.now(UTC)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    project = db.query_one(
        conn,
        """
        INSERT INTO projects (tenant_id, key, name, goal, created_at)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
        """,
        (conn.tenant_id, h.key, h.name, h.goal, day0 - timedelta(days=h.days + 1)),
    )
    ms = create_milestone(conn, project_id=project["id"], name=h.milestone)
    n = n_research = 0
    for back in range(h.days - 1, 0, -1):  # 13 days ago … yesterday (today stays live)
        day = day0 - timedelta(days=back)
        per_day = h.per_day(back) if h.per_day else 2 + (back % 3)  # 2–4 reviews a day
        for i in range(per_day):
            n += 1
            kind = "research" if n % h.research_every == 0 else h.main_kind
            n_research += kind == "research"
            subject = h.subjects[n % len(h.subjects)]
            created = day + timedelta(hours=9 + i * 2)
            decided = created + timedelta(hours=1, minutes=10 * i)
            if n % 9 == 0:  # some waited overnight for a person
                decided += timedelta(days=1)
            if decided > now:
                decided = now - timedelta(minutes=5)
            rejected = n % h.reject_every == 3
            miss = back in h.miss_days and i == 0  # the visible false accept
            note = h.reject_notes[n % len(h.reject_notes)] if (rejected or miss) else None
            title = (h.research_title if kind == "research" else h.main_title).format(s=subject)
            t = insert_task(conn, project_id=project["id"], milestone_id=ms["id"], title=title,
                            kind=kind, spec={"instructions": title}, source="plan", stage="done",
                            gate_policy={"plan": False})  # fmt: skip
            tokens_in, tokens_out = 900 + 37 * n, 240 + 11 * n
            cost = 1_800 + 90 * n
            run = db.query_one(
                conn,
                """
                INSERT INTO runs (tenant_id, task_id, attempt, status, stage, started_at,
                    finished_at, tokens_in, tokens_out, cost_micros, claimed_by, created_at)
                VALUES (%s, %s, 1, 'succeeded', 'run', %s, %s, %s, %s, %s, 'seed', %s) RETURNING id
                """,
                (conn.tenant_id, t["id"], created, created + timedelta(minutes=4), tokens_in,
                 tokens_out, cost, created),
            )  # fmt: skip
            db.execute(
                conn,
                "INSERT INTO llm_calls (tenant_id, app, model, tokens_in, tokens_out, cost_micros,"
                " run_id, duration_ms, created_at) VALUES (%s, %s, 'demo-model', %s, %s, %s, %s,"
                " 2400, %s)",
                (conn.tenant_id, "research_ai" if kind == "research" else "runner_ai",
                 tokens_in, tokens_out, cost, run["id"], created + timedelta(minutes=3)),
            )  # fmt: skip
            delegated = (
                back <= h.delegated_days and i == per_day - 1 and kind == h.main_kind
                and not rejected
            )
            status = "rejected" if rejected or miss else "accepted"
            prop = db.query_one(
                conn,
                """
                INSERT INTO proposals (tenant_id, project_id, milestone_id, task_id, run_id, kind,
                    title, body, status, signature, category, source_app, created_at,
                    decided_at, decision_note, decided_via, decided_by_user_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, '', %s, %s, 'review_gate', 'worker', %s,
                        %s, %s, %s, %s) RETURNING id
                """,
                (conn.tenant_id, project["id"], ms["id"], t["id"], run["id"],
                 "insight" if kind == "research" else "change", f"{title} — done", status,
                 f"gate:review:{kind}", created, decided, note,
                 "delegate" if delegated else "human", None if delegated else session.user_id),
            )  # fmt: skip
            if rejected or miss:
                # sent back, then the second run passed
                done = decided + timedelta(hours=2)
                if done > now:
                    done = now - timedelta(minutes=1)
            else:
                done = decided
            db.execute(
                conn,
                "UPDATE tasks SET status = 'done', stage = 'done', created_at = %s, done_at = %s,"
                " last_checkpoint_at = %s, tokens_in = %s, tokens_out = %s, cost_micros = %s"
                " WHERE id = %s",
                (created, done, done, tokens_in, tokens_out, cost, t["id"]),
            )
            actual = "reject" if (rejected or miss) else "accept"
            if delegated:
                predicted, mode, act = "accept", "delegated", None
            elif miss:
                predicted, mode, act = "accept", "shadow", actual
            elif rejected:
                predicted, mode, act = "reject", "shadow", actual
            elif n % h.escalate_every == 5 or (
                kind == "research" and h.research_unsure_every
                and n_research % h.research_unsure_every == 0
            ):  # honest "I'd ask you" on something you accepted
                predicted, mode, act = "escalate", "shadow", actual
            else:
                predicted, mode, act = "accept", "shadow", actual
            text = {"accept": h.accept_text(n),
                    "reject": REJECT_TEXT.format(why=note or "the output is incomplete."),
                    "escalate": ESCALATE_TEXT}[predicted]  # fmt: skip
            db.execute(
                conn,
                """
                INSERT INTO reviewer_predictions (tenant_id, proposal_id, project_id, task_id, kind,
                    stage, mode, predicted, pmf, review_text, reason, evidence, actual, agreed,
                    actual_note, decided_at, created_at)
                VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (conn.tenant_id, prop["id"], project["id"], t["id"], kind, mode, predicted,
                 db.Jsonb(_pmf(predicted)), text, text,
                 db.Jsonb({"checks": [{"name": "run_finished", "ok": True, "hard": True,
                                       "detail": "run 1 succeeded"}], "complete": True}),
                 act, (predicted == act) if act else None, note if act else None,
                 decided if act else None, created + timedelta(minutes=5)),
            )  # fmt: skip
            db.execute(
                conn,
                "INSERT INTO llm_calls (tenant_id, app, model, tokens_in, tokens_out, cost_micros,"
                " duration_ms, created_at) VALUES (%s, 'delegate_ai', 'demo-model', 700, 60, 420,"
                " 900, %s)",
                (conn.tenant_id, created + timedelta(minutes=5)),
            )
            receipt = ("Reviewer accepted: " if delegated else
                       ("Rejected: " if (rejected or miss) else "Accepted: ")) + f"{title} — done"  # fmt: skip
            db.execute(
                conn,
                """
                INSERT INTO checkpoints (tenant_id, run_id, task_id, project_id, kind, summary,
                    data, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (conn.tenant_id, run["id"], t["id"], project["id"],
                 "accepted" if status == "accepted" else "rejected", receipt,
                 db.Jsonb({"proposal_id": str(prop["id"]), "note": note,
                           "decided_via": "delegate" if delegated else "human"}), decided),
            )  # fmt: skip
            if h.results:
                h.results(conn, project=project, task={**t, "run_id": run["id"]}, n=n,
                          kind=kind, subject=subject, created=created, done=done)  # fmt: skip
    db.execute(
        conn,
        "UPDATE milestones SET status = 'done' WHERE id = %s",
        (ms["id"],),
    )
    # Let the compiler see the record: an earned scope parks ONE fact proposal.
    from .. import priors  # noqa: PLC0415

    priors.maybe_compile(conn, session, reason="manual")
