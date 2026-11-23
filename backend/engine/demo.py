"""Demo data for "Demo Studio": a small media/product studio mid-week.

Registered on ``backend.seed.SEEDERS`` by ``backend/seed.py``.
Idempotent: does nothing if the demo's first project already exists.
Timestamps are back-dated so Home reads like a real day: a few receipts done
today, one task silent long enough to surface as stale, a blocker five days old.
"""

from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import db, tools
from ..priors import store
from . import insert_task
from .projects import create_milestone

log = logging.getLogger(__name__)

MARKER_KEY = "SLF"

PEOPLE = [
    ("Mara Lindqvist", "Editor", "human"),
    ("Theo Okafor", "Producer", "human"),
    ("Ines Duarte", "Designer", "human"),
    ("Runner", "Agent runner", "agent"),
]


def _ago(**kw) -> datetime:
    return datetime.now(UTC) - timedelta(**kw)


def _cp(conn, *, task=None, project_id=None, run_id=None, kind, summary, data=None, at=None):
    at = at or datetime.now(UTC)
    db.execute(
        conn,
        """
        INSERT INTO checkpoints (tenant_id, run_id, task_id, project_id, kind, summary, data, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            conn.tenant_id,
            run_id,
            task["id"] if task else None,
            task["project_id"] if task else project_id,
            kind,
            summary,
            db.Jsonb(data or {}),
            at,
        ),
    )
    if task:
        db.execute(
            conn,
            "UPDATE tasks SET last_checkpoint_at = greatest(coalesce(last_checkpoint_at, %s), %s)"
            " WHERE id = %s",
            (at, at, task["id"]),
        )


def _project(conn, key, name, goal, created) -> dict:
    return db.query_one(
        conn,
        """
        INSERT INTO projects (tenant_id, key, name, goal, created_at)
        VALUES (%s, %s, %s, %s, %s) RETURNING *
        """,
        (conn.tenant_id, key, name, goal, created),
    )


def _task(
    conn,
    project,
    milestone,
    title,
    kind,
    *,
    status="queued",
    stage="run",
    spec=None,
    description="",
    created,
    done=None,
    waiting_on=None,
    gate_policy=None,
    tokens=(0, 0),
    cost=0,
    run_status=None,
    run_started=None,
    run_error=None,
) -> dict:
    t = insert_task(
        conn,
        project_id=project["id"],
        milestone_id=milestone["id"] if milestone else None,
        title=title,
        kind=kind,
        description=description,
        spec=spec or {},
        gate_policy={"plan": False, **(gate_policy or {})},
        source="plan" if milestone else "manual",
        stage=stage,
    )
    db.execute(
        conn,
        """
        UPDATE tasks SET status = %s, created_at = %s, done_at = %s, waiting_on = %s,
            tokens_in = %s, tokens_out = %s, cost_micros = %s, last_checkpoint_at = %s
        WHERE id = %s
        """,
        (status, created, done, waiting_on, tokens[0], tokens[1], cost, created, t["id"]),
    )
    t.update(status=status, created_at=created, done_at=done)
    t["run_id"] = None
    if run_status:
        run = db.query_one(
            conn,
            """
            INSERT INTO runs (tenant_id, task_id, attempt, status, stage, started_at, finished_at,
                              tokens_in, tokens_out, cost_micros, error, claimed_by, created_at)
            VALUES (%s, %s, 1, %s, 'run', %s, %s, %s, %s, %s, %s, 'seed', %s) RETURNING id
            """,
            (
                conn.tenant_id,
                t["id"],
                run_status,
                run_started or created,
                done if run_status in ("succeeded", "failed") else None,
                tokens[0],
                tokens[1],
                cost,
                run_error,
                run_started or created,
            ),
        )
        t["run_id"] = run["id"]
    return t


def _proposal(conn, *, kind, title, created, body="", **kw) -> dict:
    cols: dict[str, Any] = {
        "tenant_id": conn.tenant_id,
        "kind": kind,
        "title": title,
        "body": body,
        "created_at": created,
        "payload": db.Jsonb(kw.pop("payload", {})),
        "votes": db.Jsonb(kw.pop("votes", [])),
        "priors_used": db.Jsonb(kw.pop("priors_used", [])),
    }
    for k in ("options", "source"):
        if k in kw:
            cols[k] = db.Jsonb(kw.pop(k))
    cols.update(kw)
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    return db.query_one(
        conn,
        f"INSERT INTO proposals ({names}) VALUES ({marks}) RETURNING *",
        tuple(cols.values()),
    )


# --- files: a believable body of sources and results ---------------------------
#
# Every file is real (bytes on disk, written through ``store_file``): short text
# and CSV written here, and small clips / stills cut from the bundled sample
# with ffmpeg. A source is filed as a person would have dropped it; a result
# names the task that produced it and the source it was made from.

SAMPLE = Path(__file__).resolve().parents[2] / "packs" / "media" / "samples" / "sample.mp4"
_warned: set[str] = set()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _have_ffmpeg() -> bool:
    ok = bool(shutil.which("ffmpeg")) and SAMPLE.is_file()
    if not ok and "ffmpeg" not in _warned:
        _warned.add("ffmpeg")
        print("ffmpeg not found: seeding without video and image files")
    return ok


class Media:
    """Small clips and stills cut from the bundled sample, each different
    (start, length, tint), rendered a batch at a time into a scratch folder.
    ``clip()`` / ``still()`` / ``card()`` return a local path to hand to
    ``_file`` / ``_result``, or None when ffmpeg is missing. ``close()`` removes
    what was not used."""

    BATCH = 16

    def __init__(self) -> None:
        self.ok = _have_ffmpeg()
        self.dir = Path(tempfile.mkdtemp(prefix="sn-seed-")) if self.ok else None
        self.n = 0
        self.ready: dict[tuple, list[Path]] = {}

    def _run(self, args: list[str]) -> bool:
        try:
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
                check=True, timeout=120, capture_output=True,
            )  # fmt: skip
            return True
        except (subprocess.SubprocessError, OSError):
            log.exception("demo: ffmpeg failed; seeding without the remaining media files")
            self.ok = False
            return False

    def _take(self, kind: str, height: int) -> Path | None:
        if not self.ok:
            return None
        pool = self.ready.setdefault((kind, height), [])
        if not pool:
            args: list[str] = ["-i", str(SAMPLE)]
            made = []
            for _ in range(self.BATCH):
                self.n += 1
                n = self.n
                tint = f"scale=-2:{height},hue=h={(n * 37) % 360}"
                if kind == "clip":
                    out = self.dir / f"{n}.mp4"
                    args += ["-ss", f"{(n * 0.23) % 2.0:.2f}", "-t", f"{0.35 + (n % 5) * 0.1:.2f}",
                             "-vf", tint, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "42",
                             "-pix_fmt", "yuv420p", "-an", str(out)]  # fmt: skip
                else:
                    out = self.dir / f"{n}.jpg"
                    args += ["-ss", f"{(n * 0.19) % 2.8:.2f}", "-frames:v", "1", "-vf", tint,
                             "-q:v", "6", str(out)]  # fmt: skip
                made.append(out)
            if not self._run(args):
                return None
            pool.extend(made)
        return pool.pop(0)

    def clip(self, height: int = 720) -> Path | None:
        return self._take("clip", height)

    def still(self, height: int = 540) -> Path | None:
        return self._take("still", height)

    def card(self, size: int = 1080) -> Path | None:
        """A plain white card with a rule and a small mark: a layout, no words."""
        if not self.ok:
            return None
        self.n += 1
        out = self.dir / f"{self.n}.png"
        y = 380 + (self.n * 53) % 240
        w = 420 + (self.n * 97) % 420
        boxes = (f"drawbox=x=90:y={y}:w={w}:h=8:color=0x222222:t=fill,"
                 f"drawbox=x=90:y={size - 120}:w=200:h=14:color=black:t=fill")  # fmt: skip
        ok = self._run(["-f", "lavfi", "-i", f"color=white:s={size}x{size}", "-frames:v", "1",
                        "-vf", boxes, str(out)])  # fmt: skip
        return out if ok else None

    def close(self) -> None:
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)


def _stored(conn, body, **kw) -> dict | None:
    from ..packs.artifacts import store_file  # noqa: PLC0415

    if body is None:  # a media file and no ffmpeg
        return None
    if isinstance(body, Path):
        return store_file(conn, path=body, **kw)
    data = body if isinstance(body, bytes) else (body.strip("\n") + "\n").encode()
    return store_file(conn, src=io.BytesIO(data), **kw)


def _dated(conn, row: dict | None, at: datetime | None) -> dict | None:
    if row is not None and at is not None:
        db.execute(conn, "UPDATE artifacts SET created_at = %s WHERE id = %s", (at, row["id"]))
        row["created_at"] = at
    return row


def _file(
    conn, project: dict | None, rel: str, body, *, at=None, source=None, meta=None
) -> dict | None:
    """A source someone filed into a project (``<KEY>/sources/<rel>``; the
    dated inbox folder without a project). ``body`` is text, bytes or a local
    path from ``Media``."""
    row = _stored(conn, body, name=rel.rsplit("/", 1)[-1], relative_path=rel, origin="dropped",
                  project_id=project["id"] if project else None, meta=meta,
                  derived_from=source["id"] if source else None)  # fmt: skip
    return _dated(conn, row, at)


def _result(conn, task: dict, name: str, body, *, source=None, at=None) -> dict | None:
    """A file a task produced (``<KEY>/results/<name>``), linked to the task,
    its run and the source it was made from, with the journal's "Saved" line."""
    row = _stored(conn, body, name=name, origin="produced", task_id=task["id"],
                  run_id=task.get("run_id"), derived_from=source["id"] if source else None)  # fmt: skip
    if row is not None:
        _dated(conn, row, at)
        _cp(conn, task=task, run_id=task.get("run_id"), kind="artifact", summary=f"Saved {name}",
            data={"artifact_id": str(row["id"]), "path": row["path"]}, at=at)  # fmt: skip
    return row


def _human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _media(conn, session, source: str = "sample") -> dict[str, Any] | None:
    """Run the real media tools on ``source`` (a stored file's key, or the
    bundled sample): audited, no journal rows — the seed writes its own
    back-dated checkpoints from these outputs. None when ffmpeg/ffprobe are
    missing."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return None
    try:
        probe = tools.call("media.probe", {"input": source}, conn=conn, session=session)
        tc = tools.call(
            "media.transcode",
            {"input": source, "height": 1080, "format": "mp4", "crf": 28},
            conn=conn,
            session=session,
        )
        th = tools.call(
            "media.thumbnail", {"input": source, "at_seconds": 1.5}, conn=conn, session=session
        )
    except Exception:  # noqa: BLE001 — demo data must not need a working ffmpeg
        log.exception("demo: media tools failed; seeding without real artifacts")
        return None
    return {
        "probe": probe.model_dump(mode="json"),
        "transcode": tc.model_dump(mode="json"),
        "thumbnail": th.model_dump(mode="json"),
    }


def _file_result(conn, session, out: dict, project: dict) -> str:
    """A tool's output (made outside a run, so filed under the inbox) moved to
    the project's results through ``storage.move``. Returns its file name;
    ``out["output_path"]`` becomes where it now lives."""
    moved = tools.call(
        "storage.move",
        {"artifact_id": out["artifact_id"], "project_key": project["key"], "area": "results"},
        conn=conn, session=session,
    )  # fmt: skip
    out["output_path"] = moved.path
    return moved.path.rsplit("/", 1)[-1]


def _attach(conn, artifact_id: str, task: dict, at: datetime | None = None) -> None:
    """Link a tool's output to the task that asked for it, dated when it ran."""
    db.execute(
        conn,
        "UPDATE artifacts SET task_id = %s, run_id = %s, project_id = %s,"
        " created_at = coalesce(%s, created_at) WHERE id = %s",
        (task["id"], task.get("run_id"), task["project_id"], at, artifact_id),
    )


def _confirm(conn, session, field_id, value=None) -> None:
    args: dict[str, Any] = {"field_id": str(field_id)}
    if value is not None:
        args["value"] = value
    tools.call("priors.confirm", args, conn=conn, session=session)


def _derive(conn, **kw) -> dict:
    row, _ = store.upsert_derived(conn, **kw)
    return row


def _set_compiled(conn, field_id, at: datetime, trust: str | None = None) -> None:
    db.execute(
        conn,
        "UPDATE facet_fields SET compiled_at = %s, trust = coalesce(%s, trust) WHERE id = %s",
        (at, trust, field_id),
    )


MEDIA_PACKS = [
    ("media", 'You mentioned "film", "video", "podcast".',
     ["video transcode", "thumbnails", "media probe"]),
    ("research", 'You mentioned "research".', ["web research", "source summaries"]),
]  # fmt: skip


def _capabilities(conn, session, packs=MEDIA_PACKS) -> None:
    """What onboarding would have produced: packs suggested from what the
    owner said they do (for the studio: media + research from "a small
    media/product studio"), each confirmed (which installs the pack through
    the capability hook)."""
    for key, why, needs in packs:
        row = _derive(
            conn, facet="capabilities", field=f"pack.{key}",
            value={"suggested": True, "why": why, "needs": needs},
            support=1, total=1, reason=why, source="onboarding", mode="hard",
        )  # fmt: skip
        _confirm(conn, session, row["id"])


def _derive_and_raise(conn, c) -> None:
    """A compiler candidate, stored as derived and parked as a fact proposal."""
    from ..priors_ai.agent import _raise_fact  # noqa: PLC0415

    row, change = store.upsert_derived(
        conn, facet=c.facet, field=c.field, value=c.value, mode=c.mode, label=c.label,
        scope_kind=c.scope_kind, scope_ref=c.scope_ref, support=c.support, total=c.total,
        reason=c.reason)  # fmt: skip
    _raise_fact(conn, row, change, c)


def _people(conn, rows) -> dict[str, dict]:
    people = {}
    for name, title, kind in rows:
        row = db.query_one(conn, "SELECT id, name FROM people WHERE name = %s", (name,))
        if row is None:
            row = db.query_one(
                conn,
                "INSERT INTO people (tenant_id, name, title, kind) VALUES (%s, %s, %s, %s)"
                " RETURNING id, name",
                (conn.tenant_id, name, title, kind),
            )
        people[name] = row
    return people


def _owner_name(conn, session) -> str:
    owner = db.query_one(conn, "SELECT name FROM people WHERE user_id = %s", (session.user_id,))
    return (owner or {}).get("name") or session.name


def _today_at(minutes_ago: int) -> datetime:
    """Earlier today, but never before midnight UTC."""
    now = datetime.now(UTC)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return max(now - timedelta(minutes=minutes_ago), today + timedelta(minutes=1))


def _studio_sources(conn, files: Media, *, slf: dict, web: dict, pod: dict) -> dict:
    """What the studio filed into its projects before any task ran. Returns the
    graded master (the bundled clip, stored as the film's master)."""
    d = _ago
    for rel, body, at in [
        ("docs/brief.md", """
# Spring Launch Film: brief

One 60-second film for the spring launch, plus three social cutdowns.

- Audience: existing customers first, new ones second.
- Feel: daylight, hands at work, no voice-over.
- Deliver by April 30: broadcast master, web master, 15s vertical, 9:16 cutdown, 6s bumper.
- Sign-off: Theo Okafor.
""", d(days=11, hours=20)),
        ("docs/shot-list.csv", """
scene,take,description,location,status
kitchen,01,wide of the bench at first light,studio,selected
kitchen,02,close on hands and tools,studio,selected
street,01,exterior with the sign,front of studio,selected
street,02,passers-by through the window,front of studio,hold
product,01,turntable hero,studio,selected
product,02,detail of the label,studio,selected
""", d(days=11, hours=20)),
        ("docs/client-notes.md", """
# Client notes on rough cut v3

- Open on the kitchen wide, not the street.
- Hold the product hero half a second longer.
- Logo card at the end only; nothing before second 50.
- Captions wanted on every social version.
""", d(days=7)),
        ("docs/music-licence.txt", """
Score: "Daylight" (library track)
Licence on file: broadcast, organic web.
Not listed: paid social placements.
Asked the library for an extension; no reply yet.
""", d(days=5)),
        ("docs/transcript.txt", """
00:00 [music in]
00:04 Morning in the studio.
00:11 Everything starts on this bench.
00:23 Made by hand, one at a time.
00:41 Ready for spring.
00:52 [logo card]
""", d(days=6)),
        ("docs/cutdown-retention.csv", """
second,viewers_remaining_pct
0,100
1,96
2,91
3,88
4,84
5,80
6,77
7,74
8,72
9,70
10,52
11,49
12,47
13,45
14,44
""", d(hours=7)),
    ]:
        _file(conn, slf, rel, body, at=at)
    for name in ["SLF_kitchen_01", "SLF_kitchen_02", "SLF_street_01", "SLF_street_02",
                 "SLF_product_01", "SLF_product_02"]:  # fmt: skip
        _file(conn, slf, f"footage/{name}.mp4", files.clip(720), at=d(days=11))
    for name in ["bench-wide", "hands-close", "product-hero"]:
        _file(conn, slf, f"stills/{name}.jpg", files.still(), at=d(days=11))
    master = _file(conn, slf, "footage/graded-master.mp4", SAMPLE.read_bytes(), at=d(hours=8))

    for rel, body, at in [
        ("docs/site-brief.md", """
# Website refresh: brief

- A case-study section: problem, process, result, credits.
- Every page under 1 MB.
- Retire the blog.
- Lead with the work clients ask about.
""", d(days=9)),
        ("docs/client-call-notes.md", """
# Client calls: why they got in touch

1. Bakery group: found us through the documentary reel.
2. Furniture maker: "We hired you because of the documentary work. Show that first."
3. Museum shop: referral; had not seen the site.
""", d(hours=10)),
        ("docs/logo-permissions.csv", """
client,asked,replied,permission
Bakery group,yes,yes,granted
Furniture maker,yes,yes,granted
Museum shop,yes,yes,granted with credit line
Bike workshop,yes,yes,declined
Florist,yes,no,
Print studio,yes,no,
""", d(hours=28)),
    ]:
        _file(conn, web, rel, body, at=at)
    for name in ["work-hero", "studio-front", "team-at-bench"]:
        _file(conn, web, f"images/{name}.jpg", files.still(), at=d(days=9))

    _file(conn, pod, "season-2-notes.md", """
# Podcast season 2: notes

Eight episodes by June. One guest each. Record across May.
Keep episodes under 35 minutes. Show notes with links and credits.
""", at=d(hours=3))
    _file(conn, pod, "guest-ideas.txt", """
A colourist who went freelance
A producer on budgeting small shoots
A sound recordist on bad rooms
An editor on cutting to music
""", at=d(hours=3))
    return master


def seed_demo(conn, session) -> None:
    if db.query_one(conn, "SELECT 1 AS x FROM projects WHERE key = %s", (MARKER_KEY,)):
        return
    today_at = _today_at
    people = _people(conn, PEOPLE)
    owner_name = _owner_name(conn, session)

    inbox = db.query_one(conn, "SELECT * FROM projects WHERE is_inbox")
    tools.load_all()
    _capabilities(conn, session)
    # --- Spring Launch Film -----------------------------------------------------
    slf = _project(
        conn,
        "SLF",
        "Spring Launch Film",
        "Cut, grade and deliver the 60-second spring launch film plus three social "
        "cutdowns by April 30.",
        _ago(days=12),
    )
    web = _project(
        conn,
        "WEB",
        "Website Refresh",
        "Rebuild the studio site with a case-study section and pages under 1 MB.",
        _ago(days=9),
    )
    pod = _project(
        conn,
        "POD",
        "Podcast Season 2",
        "Plan, record and publish eight episodes of the studio podcast by June.",
        _ago(hours=3),
    )

    files = Media()
    master = _studio_sources(conn, files, slf=slf, web=web, pod=pod)
    media = _media(conn, session, master["path"])
    if media:
        pr, tc, th = media["probe"], media["transcode"], media["thumbnail"]
        probe_line = (
            f"{pr['width']}×{pr['height']}, {pr['codec']}, {pr['duration_s']:.1f}s, "
            f"{_human_bytes(pr['bytes'])}"
        )
        tc_line = (
            f"ffmpeg: {pr['width']}x{pr['height']} → {tc['width']}x{tc['height']} h264, "
            f"{tc['duration_s']:.1f}s, {_human_bytes(tc['bytes'])}"
        )
        tc_name = _file_result(conn, session, tc, slf)
        th_name = _file_result(conn, session, th, slf)
        tc_out = {k: tc[k] for k in ("width", "height", "duration_s", "bytes", "output_path")}
    else:
        # no ffmpeg: the stored master is still the bundled clip, so say what it is
        probe_line = "1280×720, h264, 3.0s, 85.1 KB"
        tc_line = "ffmpeg: 1280x720 → 1920x1080 h264, 3.0s, 408.9 KB"
        pr = {"width": 1280, "height": 720, "duration_s": 3.0, "codec": "h264", "bytes": 87121}
        tc_out = {"width": 1920, "height": 1080, "duration_s": 3.0, "bytes": 418714}
        tc_name, th_name = "graded-master-1080p.mp4", "graded-master-thumb.jpg"

    lock_ms = create_milestone(conn, project_id=slf["id"], name="Edit lock", position=0)
    deliv_ms = create_milestone(conn, project_id=slf["id"], name="Deliverables", position=1)
    dist_ms = create_milestone(conn, project_id=slf["id"], name="Distribution", position=2)
    db.execute(conn, "UPDATE milestones SET status = 'done' WHERE id = %s", (lock_ms["id"],))

    t1 = _task(conn, slf, lock_ms, "Collect platform delivery specs", "research",
               status="done", stage="done", created=_ago(days=11), done=_ago(days=10),
               spec={"instructions": "List delivery specs for broadcast, web and social."},
               tokens=(5200, 900), cost=8400, run_status="succeeded")  # fmt: skip
    _cp(conn, task=t1, run_id=t1["run_id"], kind="started", summary="Started run 1: research",
        at=_ago(days=10, hours=2))  # fmt: skip
    _cp(conn, task=t1, run_id=t1["run_id"], kind="spend", summary="6100 tokens ($0.0084)",
        data={"tokens_in": 5200, "tokens_out": 900, "cost_micros": 8400},
        at=_ago(days=10, hours=1))  # fmt: skip
    _result(conn, t1, "delivery-specs.md", """
# Delivery specs

| Platform | Frame | Length | Captions |
|---|---|---|---|
| Broadcast | 1920x1080 | 60s | sidecar |
| Web | 1920x1080 | 60s | optional |
| Social feed | 1080x1350 | 15s | burned in or sidecar |
| Stories | 1080x1920 | 15s | burned in |
| Pre-roll | 1920x1080 | 6s | none |
""", at=_ago(days=10, minutes=30))
    _cp(conn, task=t1, kind="accepted", summary="Accepted: Delivery specs for 5 platforms",
        at=_ago(days=10))  # fmt: skip

    t2 = _task(conn, slf, lock_ms, "Assemble rough cut from selects", "build",
               status="done", stage="done", created=_ago(days=11), done=_ago(days=6))  # fmt: skip
    kitchen = db.query_one(
        conn, "SELECT id FROM artifacts WHERE path = 'SLF/sources/footage/SLF_kitchen_01.mp4'"
    )
    _result(conn, t2, "rough-cut-v3.mp4", files.clip(720), source=kitchen,
            at=_ago(days=7, minutes=20))  # fmt: skip
    _cp(conn, task=t2, kind="note", summary="Rough cut v3 shared with Theo Okafor",
        at=_ago(days=7))  # fmt: skip
    _cp(conn, task=t2, kind="accepted", summary="Accepted: Rough cut v3 locked at 60.0s",
        at=_ago(days=6))  # fmt: skip

    t3 = _task(conn, slf, lock_ms, "Name and file the selects", "chore",
               status="done", stage="done", created=_ago(days=11), done=_ago(days=9),
               gate_policy={"review": False})  # fmt: skip
    shots = db.query_one(
        conn, "SELECT id FROM artifacts WHERE path = 'SLF/sources/docs/shot-list.csv'"
    )
    _result(conn, t3, "selects-rename-log.csv", """
old_name,new_name
A001_C003.mp4,SLF_kitchen_01.mp4
A001_C007.mp4,SLF_kitchen_02.mp4
A002_C001.mp4,SLF_street_01.mp4
A002_C004.mp4,SLF_street_02.mp4
A003_C002.mp4,SLF_product_01.mp4
A003_C005.mp4,SLF_product_02.mp4
""", source=shots, at=_ago(days=9, minutes=5))
    _cp(conn, task=t3, kind="finished",
        summary="Done: 6 selects renamed to SLF_<scene>_<take>", at=_ago(days=9))  # fmt: skip

    t4 = _task(conn, slf, deliv_ms, "Probe the graded master", "ops",
               status="done", stage="done", created=_ago(hours=5), done=today_at(95),
               spec={"tool": "media.probe", "args": {"input": master["path"]}},
               gate_policy={"review": False}, run_status="succeeded",
               run_started=today_at(97))  # fmt: skip
    _cp(conn, task=t4, run_id=t4["run_id"], kind="started", summary="Started run 1: media.probe",
        at=today_at(97))  # fmt: skip
    _cp(conn, task=t4, run_id=t4["run_id"], kind="tool", summary=f"ffprobe: {probe_line}",
        data={"tool": "media.probe", "output": pr}, at=today_at(96))  # fmt: skip
    _cp(conn, task=t4, run_id=t4["run_id"], kind="finished",
        summary=f"Master is {probe_line}", data={"auto": True}, at=today_at(95))  # fmt: skip

    t5 = _task(conn, slf, deliv_ms, "Transcode master to 1080p mp4", "ops",
               status="waiting", stage="review", created=_ago(hours=5), waiting_on=owner_name,
               spec={"tool": "media.transcode",
                     "args": {"input": master["path"], "height": 1080, "format": "mp4", "crf": 28}},
               run_status="succeeded", run_started=today_at(70))  # fmt: skip
    _cp(conn, task=t5, run_id=t5["run_id"], kind="started",
        summary="Started run 1: media.transcode", at=today_at(70))  # fmt: skip
    _cp(conn, task=t5, run_id=t5["run_id"], kind="tool", summary=tc_line,
        data={"tool": "media.transcode", "output": tc_out}, at=today_at(66))  # fmt: skip
    if media:
        _attach(conn, tc["artifact_id"], t5, today_at(66))
        _cp(conn, task=t5, run_id=t5["run_id"], kind="artifact",
            summary=f"Saved {tc_name} ({_human_bytes(tc['bytes'])})",
            data={"artifact_id": tc["artifact_id"], "path": tc["output_path"]},
            at=today_at(66))  # fmt: skip
    review_title = (
        f"Transcode master to 1080p mp4 — {tc_out['width']}×{tc_out['height']}, mp4, "
        f"{tc_out['duration_s']:.1f}s, {_human_bytes(tc_out['bytes'])}"
    )
    _cp(conn, task=t5, run_id=t5["run_id"], kind="review_requested",
        summary=f"Review requested: {review_title}", at=today_at(65))  # fmt: skip
    _proposal(conn, kind="change", title=review_title,
              body=f"crf 28. Output: {tc_name}", created=today_at(65),
              project_id=slf["id"], milestone_id=deliv_ms["id"], task_id=t5["id"],
              run_id=t5["run_id"], signature="gate:review:ops", category="review_gate",
              source_app="worker", source={"label": t5["ref"], "detail": "Run 1"},
              payload={"tool": "media.transcode",
                       "args": {"input": master["path"], "height": 1080, "format": "mp4", "crf": 28},
                       "output": tc_out})  # fmt: skip

    t6 = _task(conn, slf, deliv_ms, "Grab poster thumbnail", "ops",
               status="done", stage="done", created=_ago(hours=5), done=today_at(40),
               spec={"tool": "media.thumbnail", "args": {"input": master["path"], "at_seconds": 1.5}},
               run_status="succeeded", run_started=today_at(60))  # fmt: skip
    _cp(conn, task=t6, run_id=t6["run_id"], kind="tool",
        summary=f"ffmpeg: frame at 1.5s of {pr['width']}x{pr['height']} → jpg",
        at=today_at(59))  # fmt: skip
    if media:
        _attach(conn, th["artifact_id"], t6, today_at(59))
        _cp(conn, task=t6, run_id=t6["run_id"], kind="artifact", summary=f"Saved {th_name}",
            data={"artifact_id": th["artifact_id"]}, at=today_at(59))  # fmt: skip
    _cp(conn, task=t6, kind="accepted", summary="Accepted: Poster frame at 1.5s",
        data={"by": owner_name}, at=today_at(40))  # fmt: skip

    t7 = _task(conn, slf, deliv_ms, "Cut the 15s vertical teaser", "build",
               status="running", created=_ago(hours=2), run_status="running",
               run_started=_ago(minutes=3),
               spec={"instructions": "Cut a 15-second 9:16 teaser from the locked edit."})  # fmt: skip
    _cp(conn, task=t7, run_id=t7["run_id"], kind="started", summary="Started run 1: instructions",
        at=_ago(minutes=3))  # fmt: skip

    t8 = _task(conn, slf, deliv_ms, "Export captions file", "ops",
               status="running", created=_ago(hours=4), run_status="running",
               run_started=_ago(minutes=48),
               spec={"instructions": "Export an .srt from the final transcript."})  # fmt: skip
    _cp(conn, task=t8, run_id=t8["run_id"], kind="started", summary="Started run 1: instructions",
        at=_ago(minutes=48))  # fmt: skip
    _cp(conn, task=t8, run_id=t8["run_id"], kind="note", summary="Transcript aligned to picture",
        at=_ago(minutes=41))  # fmt: skip

    t9 = _task(conn, slf, dist_ms, "Mix final audio stems", "build",
               status="waiting", created=_ago(days=6), waiting_on="Theo Okafor")  # fmt: skip
    _cp(conn, task=t9, kind="blocked", summary="Waiting on Theo Okafor: music licence",
        at=_ago(days=5))  # fmt: skip
    _proposal(conn, kind="blocker", title="Licensed music track not cleared for the final mix",
              body="The mix can't be finalised until the licence for the score covers "
                   "broadcast and paid social.",
              created=_ago(days=5), project_id=slf["id"], milestone_id=dist_ms["id"],
              task_id=t9["id"], waiting_on="Theo Okafor", source_app="human",
              source={"label": "Theo Okafor"}, category="external")  # fmt: skip

    t10 = _task(conn, slf, None, "Upload to the client review link", "chore",
                status="queued", created=_ago(days=2), spec={"deferred": True})  # fmt: skip
    _cp(conn, task=t10, kind="note", summary="Created (later): Upload to the client review link",
        at=_ago(days=2))  # fmt: skip
    # the one date this work has: the client sees it on Friday
    db.execute(
        conn,
        "UPDATE tasks SET on_day = (date_trunc('week', now() AT TIME ZONE 'UTC'))::date + 4"
        " WHERE id = %s",
        (t10["id"],),
    )

    t11 = _task(conn, slf, dist_ms, "Make 9:16 cutdown with captions", "ops",
                status="waiting", created=_ago(days=1), waiting_on=owner_name,
                run_status="blocked", run_started=_ago(hours=20))  # fmt: skip
    _cp(conn, task=t11, run_id=t11["run_id"], kind="question",
        summary="Asked: Burn captions in, or ship a sidecar file?", at=_ago(hours=20))  # fmt: skip
    _proposal(conn, kind="question", title="Burn captions in, or ship a sidecar file?",
              body="Paid social autoplays muted; some platforms reject burned-in text on ads.",
              created=_ago(hours=20), project_id=slf["id"], milestone_id=dist_ms["id"],
              task_id=t11["id"], run_id=t11["run_id"], source_app="worker",
              source={"label": t11["ref"], "detail": "Run 1"},
              payload={"settles": "delivery.captions"},
              options=[{"key": "A", "label": "Burn in", "value": "burn-in",
                        "detail": "Always visible; one file."},
                       {"key": "B", "label": "Sidecar .srt", "value": "sidecar",
                        "detail": "Platform renders it."},
                       {"key": "C", "label": "Both", "value": "both",
                        "detail": "Two exports per cutdown.", "added_by": "Ines Duarte"}],
              leaning="A",
              votes=[{"option": "A", "person_id": str(people["Mara Lindqvist"]["id"]),
                      "name": "Mara Lindqvist"},
                     {"option": "C", "person_id": str(people["Ines Duarte"]["id"]),
                      "name": "Ines Duarte"}])  # fmt: skip

    # scope ×4, each pointing somewhere different
    for title, dest, created in [
        ("Add a 6-second bumper for pre-roll", "this_milestone", _ago(hours=30)),
        ("Localised cutdowns (DE, FR)", "later", _ago(hours=26)),
        ("Director's commentary version", "not_doing", _ago(hours=22)),
        ("Reuse b-roll for the website hero loop", f"project:{web['id']}", _ago(hours=18)),
    ]:
        _proposal(conn, kind="scope", title=title, created=created, project_id=slf["id"],
                  destination=dest, source_app="human", source={"label": "Mara Lindqvist"},
                  payload={"title": title, "kind": "build"})  # fmt: skip

    _proposal(conn, kind="risk", title="Music licence may not cover paid social",
              body="Current licence lists broadcast and organic web. Paid placements start May 2.",
              created=_ago(days=2), project_id=slf["id"], source_app="human",
              source={"label": "Theo Okafor"})  # fmt: skip

    _proposal(conn, kind="insight", title="Viewers drop off after second 9 of the cutdowns",
              body="Retention on last season's 15s cutdowns falls from 70% to 52% between "
                   "seconds 9 and 10 — where the logo card sat.",
              created=_ago(hours=6), project_id=slf["id"], source_app="research_ai",
              source={"label": "Analytics export", "detail": "Last season, 3 cutdowns"},
              category="market",
              payload={"finding": "Retention falls 18 points at the logo card.",
                       "series": {"label": "Viewers remaining", "unit": "%",
                                  "x_label": "second",
                                  "points": [100, 96, 91, 88, 84, 80, 77, 74, 72, 70, 52, 49,
                                             47, 45, 44]}})  # fmt: skip

    # --- Website Refresh ------------------------------------------------------------
    content_ms = create_milestone(conn, project_id=web["id"], name="Content", position=0)
    build_ms = create_milestone(conn, project_id=web["id"], name="Build", position=1)

    w1 = _task(conn, web, content_ms, "Audit current page weights", "research",
               status="done", stage="done", created=_ago(days=8), done=today_at(130),
               tokens=(3100, 640), cost=4900, run_status="succeeded",
               run_started=today_at(140))  # fmt: skip
    _cp(conn, task=w1, run_id=w1["run_id"], kind="started", summary="Started run 1: research",
        at=today_at(140))  # fmt: skip
    _cp(conn, task=w1, run_id=w1["run_id"], kind="spend", summary="3740 tokens ($0.0049)",
        data={"tokens_in": 3100, "tokens_out": 640, "cost_micros": 4900},
        at=today_at(132))  # fmt: skip
    _result(conn, w1, "page-weights.csv", """
page,weight_mb
/,1.9
/work,4.8
/work/bakery,2.2
/work/furniture,1.7
/work/museum,1.4
/about,0.6
/studio,1.2
/contact,0.3
/services,0.9
/services/film,1.1
/services/photo,0.8
/news,0.7
""", at=today_at(132))
    _cp(conn, task=w1, run_id=w1["run_id"], kind="auto_approved",
        summary="Auto-approved review: Skip the review gate for research tasks",
        data={"stage": "review", "label": "Skip the review gate for research tasks",
              "trust": "confirmed"}, at=today_at(131))  # fmt: skip
    _cp(conn, task=w1, run_id=w1["run_id"], kind="finished",
        summary="7 of 12 pages over 1 MB; heaviest is /work at 4.8 MB", data={"auto": True},
        at=today_at(130))  # fmt: skip
    w2 = _task(conn, web, content_ms, "Draft case-study outline", "build",
               created=_ago(minutes=20), gate_policy={"review": False},
               spec={"instructions": "Outline a case-study page: problem, process, result, credits."})  # fmt: skip
    _cp(conn, task=w2, kind="note", summary="Queued", at=_ago(minutes=1))
    w3 = _task(conn, web, build_ms, "Design case-study page template", "build",
               created=_ago(minutes=19),
               spec={"instructions": "Propose a page template for case studies with a hero "
                     "video, three stills and a credits block."})  # fmt: skip
    _cp(conn, task=w3, kind="note", summary="Queued", at=_ago(minutes=1))
    w4 = _task(conn, web, content_ms, "Collect client logo permissions", "chore",
               status="waiting", created=_ago(days=3), waiting_on="Ines Duarte")  # fmt: skip
    _cp(conn, task=w4, kind="note", summary="Requests sent to 6 clients; 4 replied",
        at=_ago(hours=28))  # fmt: skip
    w5 = _task(conn, web, build_ms, "Port the old blog", "build",
               status="cancelled", created=_ago(days=8))  # fmt: skip
    _cp(conn, task=w5, kind="note", summary="Cancelled: blog retired", at=_ago(days=7))
    w6 = _task(conn, web, content_ms, "Benchmark three peer studio sites", "research",
               status="done", stage="done", created=_ago(days=8), done=_ago(days=4))  # fmt: skip
    _result(conn, w6, "peer-benchmark.md", """
# Three peer studio sites

| Site | Pages checked | Average weight | Case studies |
|---|---|---|---|
| Peer A | 8 | 1.1 MB | yes, video first |
| Peer B | 6 | 1.9 MB | stills only |
| Peer C | 9 | 1.2 MB | yes, with credits |

Average 1.4 MB per page.
""", at=_ago(days=4, minutes=40))
    _cp(conn, task=w6, kind="accepted", summary="Accepted: peers average 1.4 MB per page",
        at=_ago(days=4))  # fmt: skip

    _proposal(conn, kind="insight", title="Clients came for the documentary work",
              body="Two of three interviewed clients named the documentary reel as the reason "
                   "they got in touch.",
              created=_ago(hours=9), project_id=web["id"], source_app="human",
              source={"label": "Client call notes", "detail": "Interview 2 of 3"},
              category="people",
              payload={"finding": "Lead the case-study section with documentary work.",
                       "quote": "We hired you because of the documentary work — show that "
                                "first."})  # fmt: skip

    _priors(conn, session, web=web, slf=slf)

    # --- Podcast Season 2: a fresh plan waiting for a decision -----------------------
    _cp(conn, project_id=pod["id"], kind="note", summary="Project POD created", at=_ago(hours=3))
    plan = {
        "milestones": [
            {"name": "Line-up", "tasks": [
                {"title": "Shortlist eight guests", "kind": "research",
                 "description": "Names, angle, one reason each.",
                 "spec": {"instructions": "Shortlist eight guests for a studio podcast season."}},
                {"title": "Book recording slots", "kind": "chore",
                 "spec": {"instructions": "Propose eight recording slots across May."}},
            ]},
            {"name": "Record", "tasks": [
                {"title": "Write episode outlines", "kind": "build",
                 "spec": {"instructions": "Outline each episode: cold open, three beats, close."}},
            ]},
            {"name": "Publish", "tasks": [
                {"title": "Write show-notes template", "kind": "chore",
                 "spec": {"instructions": "A show-notes template with links and credits."}},
            ]},
        ]
    }  # fmt: skip
    p = _proposal(conn, kind="plan", title="Plan: Podcast Season 2",
                  body="3 milestones, 4 tasks: Line-up, Record, Publish.", created=_ago(hours=3),
                  project_id=pod["id"], source_app="planner_ai", signature="plan",
                  source={"label": "Planner", "detail": "From the goal: Plan, record and "
                          "publish eight episodes of the studio podcast by June."},
                  payload=plan)  # fmt: skip
    _cp(conn, project_id=pod["id"], kind="plan_proposed",
        summary="Plan proposed: 3 milestones, 4 tasks", data={"proposal_id": str(p["id"])},
        at=_ago(hours=3))  # fmt: skip

    # --- Inbox one-offs --------------------------------------------------------------------
    i1 = _task(conn, inbox, None, "Renew the studio domain", "chore",
               status="done", stage="done", created=_ago(hours=6), done=today_at(25),
               gate_policy={"review": False})  # fmt: skip
    _result(conn, i1, "domain-renewal-note.txt", """
Studio domain: renewal drafted for one year, to 2027-11-23.
Registrar account: the studio's. Card on file ends the same month; check it first.
""", at=today_at(26))
    _cp(conn, task=i1, kind="finished",
        summary="Done: renewal drafted, one year to 2027-11-23",
        data={"auto": True}, at=today_at(25))  # fmt: skip
    files.close()
    i2 = _task(conn, inbox, None, "Order spare SD cards", "chore",
               created=_ago(days=1), spec={"deferred": True})  # fmt: skip
    _cp(conn, task=i2, kind="note", summary="Created (later): Order spare SD cards",
        at=_ago(days=1))  # fmt: skip


def _priors(conn, session, *, web: dict, slf: dict) -> None:
    """One field in each trust state: derived (parked as a fact), confirmed,
    contested (a recompile disagrees with a confirmed value), stale."""
    from ..priors_ai.agent import Candidate  # noqa: PLC0415

    def derive_and_raise(c) -> None:
        _derive_and_raise(conn, c)

    # confirmed: research reviews in Website Refresh pass on their own
    row = _derive(conn, facet="gates", field="auto_pass.review.research",
                  scope_kind="party", scope_ref=f"project:{web['id']}", value=True, mode="hard",
                  label="Skip the review gate for research tasks", support=4, total=4,
                  reason="Research reviews in Website Refresh accepted unchanged 4 of 4 times")  # fmt: skip
    _confirm(conn, session, row["id"])

    # confirmed: transcode quality
    row = _derive(conn, facet="media", field="transcode.crf", value=28, mode="hard",
                  label="Transcode quality (crf)", support=5, total=5,
                  reason="crf set to 28 in 5 of 5 transcode plans")  # fmt: skip
    _confirm(conn, session, row["id"])

    # contested: confirmed "plain, direct"; recent edits lean warmer
    row = _derive(conn, facet="style", field="tone", value="plain, direct",
                  label="Writing tone", support=3, total=3,
                  reason="Summaries edited towards plain wording 3 of 3 times")  # fmt: skip
    _confirm(conn, session, row["id"])
    derive_and_raise(Candidate(
        facet="style", field="tone", value="warm, informal", mode="soft", support=4, total=5,
        label="Writing tone", reason="Show notes edited towards a warmer tone 4 of 5 times"))  # fmt: skip

    # stale: learned months ago, decayed out
    row = _derive(conn, facet="research", field="sources.min", value=3, label="Minimum sources",
                  support=3, total=3, reason="Research asked for at least 3 sources 3 of 3 times")  # fmt: skip
    _set_compiled(conn, row["id"], _ago(days=95), "stale")

    # derived: chores accepted unchanged six times, parked as a fact
    derive_and_raise(Candidate(
        facet="gates", field="auto_pass.review.chore", value=True, mode="hard",
        scope_kind="party_class", scope_ref="kind:chore", support=6, total=6,
        label="Skip the review gate for chore tasks",
        reason="Chore reviews were accepted unchanged 6 of 6 times. Confirming lets chores "
               "finish without a review; each one still leaves a receipt."))  # fmt: skip

    # derived, project-scoped: the film's transcodes keep landing at 1080
    _derive(conn, facet="media", field="transcode.height", value=1080, mode="hard",
            scope_kind="party", scope_ref=f"project:{slf['id']}", label="Transcode height",
            support=3, total=3, reason="Transcode height kept at 1080 in 3 of 3 plans")  # fmt: skip
