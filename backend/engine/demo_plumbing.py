"""Demo data for "Demo Plumbing Co.": a small plumbing firm mid-week.

The same shape as the studio demo (``demo.py``, whose helpers this reuses) in
a trade's terms. Projects are the streams of work the firm always has, not
single jobs: ``Jobs`` (every booked job; each job is a milestone, several live
at once), ``Call-outs and servicing``, ``Quotes and invoices`` (a month of
reviewed work behind the reviewer's agreement figure, plus this week's items)
and ``Suppliers and van stock`` (a plan waiting for a decision).
Only the core and research packs: the work is chores, price checks and
drafted messages, not tool runs.

Run by ``backend.seed.run_plumbing`` (``PLUMBING_SEEDERS``). Idempotent: each
seeder does nothing once its first project exists.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

from .. import db, tools
from . import lenses
from .demo import (
    Media,
    _ago,
    _capabilities,
    _confirm,
    _cp,
    _derive,
    _file,
    _owner_name,
    _people,
    _project,
    _proposal,
    _result,
    _set_compiled,
    _slug,
    _task,
    _today_at,
)
from .projects import create_milestone

MARKER_KEY = "JOB"
HISTORY_KEY = "QIN"

PEOPLE = [
    ("Callum Reyes", "Lead plumber", "human"),
    ("Bradley Gibbs", "Office and accounts", "human"),
    ("Dan Whitlock", "Apprentice", "human"),
    ("Runner", "Agent runner", "agent"),
]

PACKS = [
    ("research", 'You mentioned "quotes", "supplier prices".',
     ["web research", "source summaries"]),
]  # fmt: skip


def _evidence(conn, *, signature, facet, field, kind, value, support,
              scope=("org", "")) -> None:  # fmt: skip
    """The signal row a derived value rests on. The studio demo writes none,
    so its guesses turn stale at the first compile; with a row behind them
    these stay guesses until a person confirms or forgets them."""
    db.execute(
        conn,
        """
        INSERT INTO corrections (tenant_id, signature, facet, field, scope_kind, scope_ref,
                                 kind, to_value, support, total)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (conn.tenant_id, signature, facet, field, *scope, kind, db.Jsonb(value), support,
         support),
    )  # fmt: skip


def _review(conn, task, milestone, *, title, body, instructions, at) -> None:
    """A finished run parked at its review gate, the way the worker parks it."""
    _cp(conn, task=task, run_id=task["run_id"], kind="review_requested",
        summary=f"Review requested: {title}", at=at)  # fmt: skip
    _proposal(conn, kind="change", title=title, body=body, created=at,
              project_id=task["project_id"], milestone_id=milestone["id"], task_id=task["id"],
              run_id=task["run_id"], signature=f"gate:review:{task['kind']}",
              category="review_gate", source_app="worker",
              source={"label": task["ref"], "detail": "Run 1"},
              payload={"instructions": instructions})  # fmt: skip


def _visit(conn, project, milestone, title, *, weekday, note, hours=None, who=None,
           place=None, sheet=None) -> dict:  # fmt: skip
    """A piece of work that happens on a day of THIS week (``weekday`` 0 = Monday),
    at a place, by a person: the when / where / who a lens reads. Days already
    gone are done (finished that day, never today, so today's figures stand);
    today's and later ones wait on the person who will do them. A finished one
    leaves a site note (``note``), made from the job sheet when there is one."""
    today = datetime.now(UTC).date()
    day = today - timedelta(days=today.weekday()) + timedelta(days=weekday)
    start, end = (time.fromisoformat(h) for h in hours) if hours else (None, None)
    past = day < today
    booked = datetime.combine(day, time(7), UTC) - timedelta(days=4)
    finished = datetime.combine(day, end or time(16), UTC)
    t = _task(conn, project, milestone, title, "build",
              status="done" if past else "waiting", stage="done" if past else "run",
              created=booked, done=finished if past else None,
              waiting_on=None if past or who is None else who["name"],
              gate_policy={"review": False})  # fmt: skip
    db.execute(
        conn,
        "UPDATE tasks SET on_day = %s, from_time = %s, to_time = %s, place = %s,"
        " assignee_person_id = %s WHERE id = %s",
        (day, start, end, place, who["id"] if who else None, t["id"]),
    )
    if past:
        where = place or milestone.get("place") or milestone["name"]
        _result(conn, t, f"site-note-{_slug(where)}-{_slug(title)}.md",
                f"# {title}\n\n{where}, {day:%A}.\n\n{note}\n",
                source=sheet, at=finished - timedelta(minutes=5))  # fmt: skip
        _cp(conn, task=t, kind="finished", summary=note, at=finished)
    return t


def _sources(conn, files: Media, *, job: dict, cos: dict, stk: dict) -> dict[str, dict]:
    """What the office and the vans filed: a folder per job (job sheet, quote,
    site photos), the service contracts and call-out log, supplier price lists
    and the van stock count."""
    d = _ago
    out: dict[str, dict] = {}

    def put(project, rel, body, at):
        row = _file(conn, project, rel, body, at=at)
        if row:
            out[rel] = row

    put(job, "9 Orchard Close/job-sheet.md", """
# Job sheet: 9 Orchard Close

Kitchen mixer replacement. Customer: Mrs Okoye.
- Old mixer seized; isolation valves under the sink do not close.
- Replace mixer and both isolation valves. Half a day.
- Done and tested. No leaks after 20 minutes at pressure.
""", d(days=11, hours=4))
    put(job, "14 Mill Lane/job-sheet.md", """
# Job sheet: 14 Mill Lane

Upstairs bathroom refit. Customer: Mr and Mrs Castellano.
- Strip out bath, basin, toilet. New shower tray and screen where the bath was.
- Rough-in: new waste run for the tray, move basin feeds 400 mm.
- Final fit: tray, screen, basin, toilet, towel rail.
- Found on first visit: lead supply pipe under the bath.
""", d(days=11, hours=6))
    put(job, "14 Mill Lane/site-notes.md", """
# Site notes: 14 Mill Lane

- Water off at the street; stop tap in the hall cupboard is stiff.
- Joists run front to back; waste must go between them.
- Customer asked on site to move the towel rail to the opposite wall.
- Parking: permit bay outside, permit from the customer.
""", d(days=3))
    put(job, "22 Harbour Street/job-sheet.md", """
# Job sheet: 22 Harbour Street

Hot water unit swap. Customer: Mr Lindgren.
- Existing 250 L electric unit, 14 years old, leaking at the base.
- Like-for-like replacement, new tempering valve, same position.
- Hot water off for about four hours on the day.
""", d(days=4))
    put(job, "Unit 5 Dock Road/job-sheet.md", """
# Job sheet: Unit 5, Dock Road

Kitchen re-pipe. Customer: Dock Road Cafe.
- Replace corroded copper from the riser to the kitchen: about 18 m.
- Water off for the whole building while the riser is cut in: six units.
- Building manager needs two days' notice.
""", d(days=6, hours=6))
    for rel, at in [
        ("14 Mill Lane/photos/bathroom-before-1.jpg", d(days=11, hours=5)),
        ("14 Mill Lane/photos/bathroom-before-2.jpg", d(days=11, hours=5)),
        ("14 Mill Lane/photos/lead-pipe-under-bath.jpg", d(days=11, hours=5)),
        ("14 Mill Lane/photos/towel-rail-wall.jpg", d(days=3)),
        ("22 Harbour Street/photos/old-unit.jpg", d(days=4)),
        ("22 Harbour Street/photos/unit-rating-plate.jpg", d(days=4)),
        ("Unit 5 Dock Road/photos/kitchen-riser.jpg", d(days=6, hours=5)),
        ("Unit 5 Dock Road/photos/corroded-joint.jpg", d(days=6, hours=5)),
        ("9 Orchard Close/photos/mixer-fitted.jpg", d(days=7)),
    ]:
        put(job, rel, files.still(), at)

    put(cos, "service-contracts.csv", """
customer,address,service,due
Hartley,3 Park View,hot water unit,next month
Dock Road Cafe,Unit 5 Dock Road,backflow test,next month
Nguyen,7 Bridge Street,hot water unit,this month
Rental: Elm Court 1-6,Elm Court,gas appliance check,next month
High Street cafe,12 High Street,grease trap,this month
""", d(days=30))
    put(cos, "call-out-log.csv", """
day,address,fault,contract,hours
Mon,31 Station Road,burst flexi hose,no,1.5
Mon,7 Bridge Street,no hot water,yes,1.0
Tue,12 High Street,blocked floor waste,yes,2.0
Tue,3 Park View,relief valve dripping,yes,0.5
Wed,31 Station Road,follow-up: replace second hose,no,0.5
""", d(hours=20))
    put(cos, "rental-access-dates.csv", """
property,manager,asked,reply
Elm Court 1,Harbour Property,yes,Tuesday am
Elm Court 2,Harbour Property,yes,Tuesday am
Elm Court 3,Harbour Property,yes,Thursday pm
Elm Court 4,Harbour Property,yes,Thursday pm
Elm Court 5,Quay Lettings,yes,
Elm Court 6,Quay Lettings,yes,
""", d(hours=28))

    put(stk, "supplier-price-list.csv", """
part,unit,canal_street,northside,dockside
15 mm copper,3 m length,21.40,22.10,23.00
15 mm elbow,each,1.10,1.25,1.05
flexi hose 300 mm,each,6.80,7.20,6.50
isolation valve 15 mm,each,7.90,8.40,8.10
pressure relief valve,each,52.00,48.00,55.00
tempering valve,each,96.00,101.00,99.00
basin waste,each,14.50,13.90,15.20
""", d(hours=2, minutes=40))
    put(stk, "van-stock-count.csv", """
part,van_1,van_2,minimum
15 mm elbow,14,6,10
flexi hose 300 mm,3,5,4
isolation valve 15 mm,2,7,4
basin waste,1,2,2
PTFE tape,6,2,4
""", d(hours=2, minutes=40))
    return out


def seed_plumbing(conn, session) -> None:
    if db.query_one(conn, "SELECT 1 AS x FROM projects WHERE key = %s", (MARKER_KEY,)):
        return
    today_at = _today_at
    people = _people(conn, PEOPLE)
    owner_name = _owner_name(conn, session)
    inbox = db.query_one(conn, "SELECT * FROM projects WHERE is_inbox")
    tools.load_all()
    _capabilities(conn, session, PACKS)

    job = _project(
        conn,
        "JOB",
        "Jobs",
        "Every booked job, from the first visit to the final invoice: on the day promised, at "
        "the price quoted.",
        _ago(days=40),
    )
    cos = _project(
        conn,
        "COS",
        "Call-outs and servicing",
        "Answer urgent call-outs the same day and keep every service visit booked a month "
        "ahead.",
        _ago(days=38),
    )
    stk = _project(
        conn,
        "STK",
        "Suppliers and van stock",
        "Keep both vans stocked with the forty most-used parts and cut supplier trips to one "
        "a week.",
        _ago(hours=3),
    )

    files = Media()
    src = _sources(conn, files, job=job, cos=cos, stk=stk)
    files.close()

    # --- Jobs: each booked job is a milestone -------------------------------------
    orchard = create_milestone(
        conn, project_id=job["id"], name="9 Orchard Close: kitchen mixer replacement",
        place="9 Orchard Close", position=0
    )
    mill = create_milestone(
        conn, project_id=job["id"], name="14 Mill Lane: bathroom refit",
        place="14 Mill Lane", position=1
    )
    harbour = create_milestone(
        conn, project_id=job["id"], name="22 Harbour Street: hot water unit swap",
        place="22 Harbour Street", position=2
    )
    dock = create_milestone(
        conn, project_id=job["id"], name="Unit 5, Dock Road: kitchen re-pipe",
        place="Unit 5, Dock Road", position=3
    )
    db.execute(conn, "UPDATE milestones SET status = 'done' WHERE id = %s", (orchard["id"],))

    # 9 Orchard Close: finished and paid
    o1 = _task(conn, job, orchard, "Price the mixer and isolation valves", "research",
               status="done", stage="done", created=_ago(days=11), done=_ago(days=10),
               spec={"instructions": "Compare prices for a kitchen mixer and two isolation "
                     "valves across three suppliers."},
               tokens=(5200, 900), cost=8400, run_status="succeeded")  # fmt: skip
    _cp(conn, task=o1, run_id=o1["run_id"], kind="started", summary="Started run 1: research",
        at=_ago(days=10, hours=2))  # fmt: skip
    _cp(conn, task=o1, run_id=o1["run_id"], kind="spend", summary="6100 tokens ($0.0084)",
        data={"tokens_in": 5200, "tokens_out": 900, "cost_micros": 8400},
        at=_ago(days=10, hours=1))  # fmt: skip
    _result(conn, o1, "orchard-close-mixer-prices.md", """
# Mixer and isolation valves: three suppliers

| Supplier | Mixer | Isolation valve (each) | Lead time |
|---|---|---|---|
| Canal Street | $148 | $7.90 | in stock |
| Northside | $155 | $8.40 | in stock |
| Dockside | $139 | $8.10 | 3 days |

Cheapest in stock: Canal Street.
""", source=src.get("9 Orchard Close/job-sheet.md"), at=_ago(days=10, minutes=30))
    _cp(conn, task=o1, kind="accepted", summary="Accepted: Mixer priced at three suppliers",
        at=_ago(days=10))  # fmt: skip
    o2 = _task(conn, job, orchard, "Send the final invoice", "chore",
               status="done", stage="done", created=_ago(days=8), done=_ago(days=6))  # fmt: skip
    _result(conn, o2, "orchard-close-final-invoice-draft.md", """
# Invoice (draft): 9 Orchard Close

| Line | Amount |
|---|---|
| Kitchen mixer, supplied and fitted | $268 |
| Two isolation valves | $32 |
| Labour, half a day | $120 |
| **Total** | **$420** |

Payment terms 14 days.
""", source=src.get("9 Orchard Close/job-sheet.md"), at=_ago(days=6, minutes=40))
    _cp(conn, task=o2, kind="accepted", summary="Accepted: Final invoice for $420, paid in 3 days",
        at=_ago(days=6))  # fmt: skip

    # 14 Mill Lane: rough-in under way, final fit held up
    m1 = _task(conn, job, mill, "Write the refit quote", "build",
               status="done", stage="done", created=_ago(days=11), done=_ago(days=6))  # fmt: skip
    quote = _result(conn, m1, "mill-lane-quote-v2.md", """
# Quote v2: 14 Mill Lane, bathroom refit

| Line | Amount |
|---|---|
| Strip-out and waste removal | $780 |
| Rough-in: wastes and feeds | $1,640 |
| Shower tray, screen, basin, toilet, towel rail (supplied) | $2,310 |
| Final fit, 3 days | $1,750 |
| **Total** | **$6,480** |

Valid 30 days. 40% on start, 40% after rough-in, 20% on handover.
""", source=src.get("14 Mill Lane/job-sheet.md"), at=_ago(days=7, minutes=30))
    _cp(conn, task=m1, kind="note", summary="Quote v2 sent to Callum Reyes to check labour days",
        at=_ago(days=7))  # fmt: skip
    _cp(conn, task=m1, kind="accepted", summary="Accepted: Quote v2 at $6,480, valid 30 days",
        at=_ago(days=6))  # fmt: skip

    m2 = _task(conn, job, mill, "Book the waste bin for strip-out", "chore",
               status="done", stage="done", created=_ago(hours=5), done=today_at(95),
               spec={"instructions": "Book a small waste bin for Monday, permit included."},
               gate_policy={"review": False}, run_status="succeeded",
               run_started=today_at(97))  # fmt: skip
    _cp(conn, task=m2, run_id=m2["run_id"], kind="started", summary="Started run 1: instructions",
        at=today_at(97))  # fmt: skip
    _result(conn, m2, "mill-lane-waste-bin-request-draft.txt", """
Waste bin request (draft)
Address: 14 Mill Lane
Size: small. Drop: Monday 8am. Collect: Friday.
Street permit: yes, include in the price.
Contact on site: Callum Reyes.
""", source=src.get("14 Mill Lane/job-sheet.md"), at=today_at(96))
    _cp(conn, task=m2, run_id=m2["run_id"], kind="finished",
        summary="Waste bin request drafted: Monday 8am, street permit included",
        data={"auto": True}, at=today_at(95))  # fmt: skip

    invoice = "Draft the stage-one invoice: 40% of the quote, due in 14 days."
    m3 = _task(conn, job, mill, "Draft the stage-one invoice", "chore",
               status="waiting", stage="review", created=_ago(hours=5), waiting_on=owner_name,
               spec={"instructions": invoice}, run_status="succeeded",
               run_started=today_at(70))  # fmt: skip
    _cp(conn, task=m3, run_id=m3["run_id"], kind="started", summary="Started run 1: instructions",
        at=today_at(70))  # fmt: skip
    _result(conn, m3, "mill-lane-stage-one-invoice-draft.md", """
# Invoice (draft): 14 Mill Lane, stage one

40% of quote v2 ($6,480).

| Line | Amount |
|---|---|
| Strip-out | $312 |
| Rough-in labour | $1,430 |
| Pipework materials | $850 |
| **Total** | **$2,592** |

Payment terms 14 days.
""", source=quote, at=today_at(66))
    _review(conn, m3, mill, title="Draft the stage-one invoice: $2,592, due in 14 days",
            body="40% of the $6,480 quote. Lines: strip-out, rough-in labour, pipework "
                 "materials. Payment terms 14 days.",
            instructions=invoice, at=today_at(65))  # fmt: skip

    m4 = _task(conn, job, mill, "Write the rough-in materials list", "build",
               status="running", created=_ago(hours=2), run_status="running",
               run_started=_ago(minutes=3),
               spec={"instructions": "List pipe, fittings and fixings for the rough-in from "
                     "the site notes, with quantities."})  # fmt: skip
    _cp(conn, task=m4, run_id=m4["run_id"], kind="started", summary="Started run 1: instructions",
        at=_ago(minutes=3))  # fmt: skip

    m5 = _task(conn, job, mill, "Schedule the final fit", "chore",
               status="waiting", created=_ago(days=6), waiting_on="Bradley Gibbs")  # fmt: skip
    _cp(conn, task=m5, kind="blocked", summary="Waiting on Bradley Gibbs: shower tray delivery",
        at=_ago(days=5))  # fmt: skip
    _proposal(conn, kind="blocker", title="Shower tray delivery has no date",
              body="The supplier missed the promised day and has not given a new one. The "
                   "final fit at 14 Mill Lane can't be booked without it.",
              created=_ago(days=5), project_id=job["id"], milestone_id=mill["id"],
              task_id=m5["id"], waiting_on="Bradley Gibbs", source_app="human",
              source={"label": "Bradley Gibbs"}, category="external")  # fmt: skip

    m6 = _task(conn, job, mill, "Update the quote for the towel rail move", "chore",
               status="waiting", created=_ago(days=1), waiting_on=owner_name,
               run_status="blocked", run_started=_ago(hours=20))  # fmt: skip
    _cp(conn, task=m6, run_id=m6["run_id"], kind="question",
        summary="Asked: Charge for moving the towel rail, or absorb it?",
        at=_ago(hours=20))  # fmt: skip
    _proposal(conn, kind="question", title="Charge for moving the towel rail, or absorb it?",
              body="The customer at 14 Mill Lane asked on site to move the towel rail to the "
                   "opposite wall. About two hours and $35 of pipe and fittings; not in the "
                   "quote.",
              created=_ago(hours=20), project_id=job["id"], milestone_id=mill["id"],
              task_id=m6["id"], run_id=m6["run_id"], source_app="worker",
              source={"label": m6["ref"], "detail": "Run 1"},
              options=[{"key": "A", "label": "Re-quote", "detail": "Add $145 as a variation."},
                       {"key": "B", "label": "Absorb it", "detail": "No change to the price."},
                       {"key": "C", "label": "Materials only", "detail": "Charge $35, no labour.",
                        "added_by": "Bradley Gibbs"}],
              leaning="A",
              votes=[{"option": "A", "person_id": str(people["Callum Reyes"]["id"]),
                      "name": "Callum Reyes"},
                     {"option": "C", "person_id": str(people["Bradley Gibbs"]["id"]),
                      "name": "Bradley Gibbs"}])  # fmt: skip

    _proposal(conn, kind="risk", title="Lead supply pipe under the bath",
              body="Found at 14 Mill Lane during the first visit. If it has to come out, that "
                   "adds about a day and is not in the quote.",
              created=_ago(days=2), project_id=job["id"], milestone_id=mill["id"],
              source_app="human", source={"label": "Callum Reyes"})  # fmt: skip

    # 22 Harbour Street: unit chosen, install being arranged
    h1 = _task(conn, job, harbour, "Compare prices for a 250 L hot water unit", "research",
               status="done", stage="done", created=_ago(hours=5), done=today_at(40),
               spec={"instructions": "Compare prices and lead times for a 250 L electric hot "
                     "water unit across three suppliers."},
               tokens=(4100, 720), cost=6300, run_status="succeeded",
               run_started=today_at(60))  # fmt: skip
    _cp(conn, task=h1, run_id=h1["run_id"], kind="started", summary="Started run 1: research",
        at=today_at(60))  # fmt: skip
    prices = _result(conn, h1, "harbour-street-hot-water-unit-prices.md", """
# 250 L electric hot water unit: three suppliers

| Supplier | Price | Lead time |
|---|---|---|
| Canal Street | $1,180 | in stock, delivered Thursday |
| Northside | $1,240 | in stock |
| Dockside | $1,150 | 2 weeks |

Cheapest that arrives this week: Canal Street.
""", source=src.get("22 Harbour Street/job-sheet.md"), at=today_at(45))
    _cp(conn, task=h1, kind="accepted",
        summary="Accepted: 250 L unit at $1,180, in stock, delivered Thursday",
        data={"by": owner_name}, at=today_at(40))  # fmt: skip
    h4 = _task(conn, job, harbour, "Draft the order for the 250 L unit", "chore",
               status="done", stage="done", created=_ago(hours=3), done=today_at(32),
               run_status="succeeded", run_started=today_at(38))  # fmt: skip
    _result(conn, h4, "harbour-street-unit-order-draft.txt", """
Order (draft) to Canal Street
1 x 250 L electric hot water unit, $1,180
1 x tempering valve, $96
Deliver Thursday to 22 Harbour Street. Account: trade.
""", source=prices, at=today_at(34))
    _cp(conn, task=h4, kind="accepted", summary="Accepted: Order for the 250 L unit, $1,180",
        data={"by": owner_name}, at=today_at(32))  # fmt: skip
    h2 = _task(conn, job, harbour, "Draft the install-day text for the customer", "chore",
               created=_ago(minutes=20),
               spec={"instructions": "Draft a text for the customer: arrival window, hot "
                     "water off for about four hours."})  # fmt: skip
    _cp(conn, task=h2, kind="note", summary="Queued", at=_ago(minutes=1))
    h3 = _task(conn, job, harbour, "Arrange disposal of the old unit", "chore",
               status="waiting", created=_ago(days=3), waiting_on="Dan Whitlock")  # fmt: skip
    _cp(conn, task=h3, kind="note", summary="Asked two recyclers for a pick-up day; one replied",
        at=_ago(hours=28))  # fmt: skip

    # Unit 5, Dock Road: quote accepted, materials and shut-off being lined up
    d1 = _task(conn, job, dock, "Write the re-pipe quote", "build",
               status="done", stage="done", created=_ago(days=6), done=_ago(days=4))  # fmt: skip
    _result(conn, d1, "dock-road-quote.md", """
# Quote: Unit 5, Dock Road, kitchen re-pipe

| Line | Amount |
|---|---|
| Copper and fittings, 18 m | $1,120 |
| Labour, 3 days | $2,400 |
| Shut-off, drain-down and test | $430 |
| **Total** | **$3,950** |

Valid 30 days.
""", source=src.get("Unit 5 Dock Road/job-sheet.md"), at=_ago(days=4, minutes=45))
    _cp(conn, task=d1, kind="accepted", summary="Accepted: Quote at $3,950, valid 30 days",
        at=_ago(days=4))  # fmt: skip
    d2 = _task(conn, job, dock, "Draft the copper and fittings order", "chore",
               status="running", created=_ago(hours=3), run_status="running",
               run_started=_ago(minutes=6),
               spec={"instructions": "Draft the supplier order for the re-pipe from the quote's "
                     "materials lines."})  # fmt: skip
    _cp(conn, task=d2, run_id=d2["run_id"], kind="started", summary="Started run 1: instructions",
        at=_ago(minutes=6))  # fmt: skip
    d3 = _task(conn, job, dock, "Book the water shut-off with the building manager", "chore",
               status="waiting", created=_ago(days=2), waiting_on="Callum Reyes")  # fmt: skip
    _cp(conn, task=d3, kind="note", summary="Building manager offered Tuesday or Thursday",
        at=_ago(hours=26))  # fmt: skip
    notice = "Draft a notice for the other units: water off Tuesday 9 to 1."
    d4 = _task(conn, job, dock, "Draft the water shut-off notice", "chore",
               status="waiting", stage="review", created=_ago(hours=4), waiting_on=owner_name,
               spec={"instructions": notice}, run_status="succeeded",
               run_started=today_at(55))  # fmt: skip
    _cp(conn, task=d4, run_id=d4["run_id"], kind="started", summary="Started run 1: instructions",
        at=today_at(55))  # fmt: skip
    _result(conn, d4, "dock-road-shut-off-notice-draft.md", """
# Water off on Tuesday, 9am to 1pm (draft)

To the other units at Dock Road: the water will be off while a pipe is replaced.

- Fill a kettle and a bucket before 9.
- Do not run dishwashers or washing machines during those hours.
- Questions: the office, weekdays 8 to 5.
""", source=src.get("Unit 5 Dock Road/job-sheet.md"), at=today_at(51))
    _review(conn, d4, dock, title="Draft the water shut-off notice: Tuesday 9 to 1, six units",
            body="One page for the other units at Dock Road: water off Tuesday 9am to 1pm, "
                 "who to call, what to fill beforehand.",
            instructions=notice, at=today_at(50))  # fmt: skip

    # The week on site: who is where on which day. Callum is due at two jobs at
    # once on Tuesday; Friday's bin collection is nobody's yet.
    callum, dan = people["Callum Reyes"], people["Dan Whitlock"]
    mill_sheet = src.get("14 Mill Lane/job-sheet.md")
    dock_sheet = src.get("Unit 5 Dock Road/job-sheet.md")
    for ms, sheet, title, weekday, hours, who, note in [
        (mill, mill_sheet, "Strip out the bathroom", 0, ("08:00", "16:00"), callum,
         "Bath, basin and toilet out. Bin two-thirds full."),
        (mill, mill_sheet, "Lift the floor for the waste run", 1, ("08:00", "15:00"), dan,
         "Boards up between the joists. Clear run to the stack."),
        (mill, mill_sheet, "Check the lead pipe under the bath", 1, ("12:00", "14:00"), callum,
         "Lead runs 1.2 m to the stop tap. It can stay if the joint is remade."),
        (mill, mill_sheet, "Rough-in: waste run and basin feeds", 2, ("08:00", "16:00"), callum,
         "Waste run in at 1:40 fall. Basin feeds moved 400 mm."),
        (mill, mill_sheet, "Pressure test the rough-in", 4, ("08:00", "10:00"), dan,
         "Held at pressure for 30 minutes. No drop."),
        (mill, mill_sheet, "Waste bin collected", 4, None, None, "Bin collected. Permit returned."),
        (dock, dock_sheet, "Cut in the riser, water off", 1, ("09:00", "13:00"), callum,
         "Riser cut in and valved. Water back on at 12:40."),
        (dock, dock_sheet, "Run the new copper to the kitchen", 3, ("08:00", "16:00"), dan,
         "18 m run, clipped every 1.2 m. Two joints left to solder."),
        (dock, dock_sheet, "Test and hand back", 4, ("08:00", "11:00"), callum,
         "Tested and flushed. Building manager signed the hand-back."),
        (harbour, src.get("22 Harbour Street/job-sheet.md"), "Swap the hot water unit", 3,
         ("08:00", "12:00"), callum, "New unit in and heating. Hot water was off for 3.5 hours."),
    ]:
        _visit(conn, job, ms, title, weekday=weekday, hours=hours, who=who, note=note,
               sheet=sheet)  # fmt: skip

    # scope ×2 on two jobs, each pointing somewhere different
    for title, ms, dest, who, created in [
        ("Fit an outside tap while the water is off", mill, "this_milestone", "Callum Reyes",
         _ago(hours=30)),
        ("Offer a yearly hot water unit service", harbour, f"project:{cos['id']}",
         "Dan Whitlock", _ago(hours=18)),
    ]:
        _proposal(conn, kind="scope", title=title, created=created, project_id=job["id"],
                  milestone_id=ms["id"], destination=dest, source_app="human",
                  source={"label": who}, payload={"title": title, "kind": "build"})  # fmt: skip

    # --- Call-outs and servicing ----------------------------------------------------
    week_ms = create_milestone(conn, project_id=cos["id"], name="This week", position=0)
    follow_ms = create_milestone(conn, project_id=cos["id"], name="Follow-ups", position=1)

    c1 = _task(conn, cos, week_ms, "Price a replacement pressure relief valve", "research",
               status="done", stage="done", created=_ago(days=1), done=today_at(130),
               tokens=(3100, 640), cost=4900, run_status="succeeded",
               run_started=today_at(140))  # fmt: skip
    _cp(conn, task=c1, run_id=c1["run_id"], kind="started", summary="Started run 1: research",
        at=today_at(140))  # fmt: skip
    _cp(conn, task=c1, run_id=c1["run_id"], kind="spend", summary="3740 tokens ($0.0049)",
        data={"tokens_in": 3100, "tokens_out": 640, "cost_micros": 4900},
        at=today_at(132))  # fmt: skip
    _result(conn, c1, "relief-valve-prices.md", """
# Pressure relief valve: three suppliers

| Supplier | Price | Stock |
|---|---|---|
| Northside | $48 | in stock, next-day delivery |
| Canal Street | $52 | in stock |
| Dockside | $55 | none |
""", source=src.get("call-out-log.csv"), at=today_at(132))
    _cp(conn, task=c1, run_id=c1["run_id"], kind="auto_approved",
        summary="Auto-approved review: Skip the review gate for research tasks",
        data={"stage": "review", "label": "Skip the review gate for research tasks",
              "trust": "confirmed"}, at=today_at(131))  # fmt: skip
    _cp(conn, task=c1, run_id=c1["run_id"], kind="finished",
        summary="In stock at 2 of 3 suppliers; cheapest is $48 with next-day delivery",
        data={"auto": True}, at=today_at(130))  # fmt: skip
    for title, summary, minutes, name, source, body in [
        ("Draft tomorrow's service visit texts", "Done: 5 confirmation texts drafted", 150,
         "service-visit-texts-draft.txt", "service-contracts.csv", """
7 Bridge Street: We will be with you tomorrow between 8 and 10 for your yearly service.
12 High Street: We will be with you tomorrow between 10 and 12 for the grease trap.
3 Park View: We will be with you tomorrow between 1 and 3 for your yearly service.
Elm Court 1 and 2: Tuesday morning, as agreed with your property manager.
Unit 5 Dock Road: backflow test tomorrow after 3.
"""),
        ("Log yesterday's call-outs against contracts", "Done: 5 call-outs logged, 2 outside "
         "contract", 110, "call-outs-against-contracts.csv", "call-out-log.csv", """
address,fault,hours,covered
31 Station Road,burst flexi hose,1.5,no: bill at call-out rate
7 Bridge Street,no hot water,1.0,yes
12 High Street,blocked floor waste,2.0,yes
3 Park View,relief valve dripping,0.5,yes
31 Station Road,second hose,0.5,no: bill at call-out rate
"""),
    ]:
        t = _task(conn, cos, week_ms, title, "chore", status="done", stage="done",
                  created=_ago(hours=6), done=today_at(minutes),
                  gate_policy={"review": False})  # fmt: skip
        _result(conn, t, name, body, source=src.get(source), at=today_at(minutes + 1))
        _cp(conn, task=t, kind="finished", summary=summary, data={"auto": True},
            at=today_at(minutes))  # fmt: skip
    c2 = _task(conn, cos, week_ms, "Draft the service reminder text", "build",
               created=_ago(minutes=20), gate_policy={"review": False},
               spec={"instructions": "Draft a two-line text reminding a customer their "
                     "yearly service is due, with a way to book."})  # fmt: skip
    _cp(conn, task=c2, kind="note", summary="Queued", at=_ago(minutes=1))
    c3 = _task(conn, cos, follow_ms, "Collect rental access dates", "chore",
               status="waiting", created=_ago(days=3), waiting_on="Dan Whitlock")  # fmt: skip
    _cp(conn, task=c3, kind="note", summary="Asked 6 property managers for access dates; "
        "4 replied", at=_ago(hours=28))  # fmt: skip
    c4 = _task(conn, cos, follow_ms, "Quote a water filter install", "build",
               status="cancelled", created=_ago(days=8))  # fmt: skip
    _cp(conn, task=c4, kind="note", summary="Cancelled: customer withdrew", at=_ago(days=7))

    # call-outs dropped into the week, and the service round: each at its own address
    for title, weekday, hours, place, who, note in [
        ("Fix the burst flexi hose", 0, ("10:30", "12:00"), "31 Station Road", dan,
         "Hose replaced. The second hose is the same age."),
        ("Restore the hot water", 0, ("14:00", "15:00"), "7 Bridge Street", dan,
         "Thermostat reset. Covered by the contract."),
        ("Clear the blocked floor waste", 1, ("15:30", "17:00"), "12 High Street", dan,
         "Cleared with the snake. Grease trap is due."),
        ("Yearly service", 2, ("08:00", "10:00"), "7 Bridge Street", dan,
         "Anode half gone. Relief valve tested."),
        ("Grease trap service", 2, ("10:00", "12:00"), "12 High Street", dan,
         "Trap emptied and resealed."),
        ("Yearly service", 2, ("13:00", "15:00"), "3 Park View", dan,
         "Relief valve replaced. No other faults."),
        ("Gas appliance checks, flats 3 and 4", 3, ("13:00", "16:00"), "Elm Court", callum,
         "Both flats passed. Flat 4 hob flame adjusted."),
    ]:
        _visit(conn, cos, week_ms, title, weekday=weekday, hours=hours, place=place, who=who,
               note=note)  # fmt: skip

    # This workspace's work happens on days, at places: it is looked at as a week.
    for project in (job, cos):
        lenses.remember(conn, "schedule", project_id=project["id"])
    lenses.remember(conn, "schedule")

    _priors(conn, session, cos=cos, job=job)

    # --- Suppliers and van stock: a fresh plan waiting for a decision ---------------
    _cp(conn, project_id=stk["id"], kind="note", summary="Project STK created", at=_ago(hours=3))
    plan = {
        "milestones": [
            {"name": "Count", "tasks": [
                {"title": "List the forty most-used parts", "kind": "research",
                 "description": "From the last three months of job sheets.",
                 "spec": {"instructions": "List the forty most-used parts from recent job "
                          "sheets, with how many were used."}},
                {"title": "Write a van stock checklist", "kind": "chore",
                 "spec": {"instructions": "A one-page checklist of van stock with minimum "
                          "quantities."}},
            ]},
            {"name": "Price", "tasks": [
                {"title": "Compare trade account terms", "kind": "research",
                 "spec": {"instructions": "Compare trade account terms at three suppliers: "
                          "discount, credit days, delivery."}},
            ]},
            {"name": "Reorder", "tasks": [
                {"title": "Draft the weekly reorder message", "kind": "chore",
                 "spec": {"instructions": "A reorder message template listing parts below "
                          "minimum."}},
            ]},
        ]
    }  # fmt: skip
    p = _proposal(conn, kind="plan", title="Plan: Suppliers and van stock",
                  body="3 milestones, 4 tasks: Count, Price, Reorder.", created=_ago(hours=3),
                  project_id=stk["id"], source_app="planner_ai", signature="plan",
                  source={"label": "Planner", "detail": "From the goal: Keep both vans "
                          "stocked with the forty most-used parts and cut supplier trips to "
                          "one a week."},
                  payload=plan)  # fmt: skip
    _cp(conn, project_id=stk["id"], kind="plan_proposed",
        summary="Plan proposed: 3 milestones, 4 tasks", data={"proposal_id": str(p["id"])},
        at=_ago(hours=3))  # fmt: skip

    # --- Inbox one-offs ---------------------------------------------------------------
    i1 = _task(conn, inbox, None, "Renew the business insurance", "chore",
               status="done", stage="done", created=_ago(hours=6), done=today_at(25),
               gate_policy={"review": False})  # fmt: skip
    _result(conn, i1, "business-insurance-renewal-draft.txt", """
Business insurance renewal (draft answers)
Staff: 3. Vans: 2. Claims in the last 12 months: none.
Cover wanted: same as last year, 12 months.
To check before sending: the second van's registration.
""", at=today_at(26))
    _cp(conn, task=i1, kind="finished",
        summary="Done: renewal form drafted, cover to run 12 months",
        data={"auto": True}, at=today_at(25))  # fmt: skip
    i2 = _task(conn, inbox, None, "Order a spare drain snake", "chore",
               created=_ago(days=1), spec={"deferred": True})  # fmt: skip
    _cp(conn, task=i2, kind="note", summary="Created (later): Order a spare drain snake",
        at=_ago(days=1))  # fmt: skip


def _priors(conn, session, *, cos: dict, job: dict) -> None:
    """One field in each trust state, in a plumber's terms: confirmed (fee,
    quote validity, tone, a stream's research reviews), stale,
    derived and quiet (chore reviews in Jobs, supplier). The only fact in the
    queue is the one the compiler raises itself from the reviewer's record."""
    # confirmed: price checks for call-outs pass on their own
    row = _derive(conn, facet="gates", field="auto_pass.review.research",
                  scope_kind="party", scope_ref=f"project:{cos['id']}", value=True, mode="hard",
                  label="Skip the review gate for research tasks", support=4, total=4,
                  reason="Price checks in Call-outs and servicing accepted unchanged 4 of 4 "
                         "times")  # fmt: skip
    _confirm(conn, session, row["id"])

    # confirmed: what a call-out costs and how long a quote stands
    row = _derive(conn, facet="pricing", field="callout.fee", value=85, mode="hard",
                  label="Call-out fee ($)", support=5, total=5,
                  reason="Call-out fee set to $85 in 5 of 5 call-out quotes")  # fmt: skip
    _confirm(conn, session, row["id"])
    row = _derive(conn, facet="pricing", field="quote.validity_days", value=30, mode="hard",
                  label="Quote validity (days)", support=6, total=6,
                  reason="Quotes marked valid for 30 days in 6 of 6 quotes")  # fmt: skip
    _confirm(conn, session, row["id"])

    # confirmed: how customer messages read
    row = _derive(conn, facet="style", field="tone", value="plain, direct",
                  label="Writing tone for customer messages", support=3, total=3,
                  reason="Customer messages edited towards plain wording 3 of 3 times")  # fmt: skip
    _confirm(conn, session, row["id"])

    # stale: learned months ago, decayed out
    row = _derive(conn, facet="research", field="sources.min", value=3,
                  label="Suppliers to compare per price check", support=3, total=3,
                  reason="Price checks asked for at least 3 suppliers 3 of 3 times")  # fmt: skip
    _set_compiled(conn, row["id"], _ago(days=95), "stale")

    # derived, quiet: chores on booked jobs accepted unchanged nine times
    jobs = ("party", f"project:{job['id']}")
    _evidence(conn, signature="gate:review:chore:accept_unchanged", facet="gates",
              field="auto_pass.review.chore", scope=jobs, kind="accept_unchanged",
              value=True, support=9)  # fmt: skip
    _derive(conn, facet="gates", field="auto_pass.review.chore", value=True, mode="hard",
            scope_kind=jobs[0], scope_ref=jobs[1], support=9, total=9,
            label="Skip the review gate for chore tasks",
            reason="You accepted the review gate unchanged in 9 of 9 decisions in this "
                   "project.")  # fmt: skip

    # derived, quiet, whole firm: parts keep coming from the same supplier
    supplier = "Canal Street trade supply"
    _evidence(conn, signature="demo:suppliers.preferred", facet="suppliers", field="preferred",
              kind="note", value=supplier, support=5)  # fmt: skip
    _derive(conn, facet="suppliers", field="preferred", value=supplier,
            label="Preferred supplier", support=5, total=6,
            reason="Parts ordered from Canal Street trade supply in 5 of 6 orders")  # fmt: skip


def seed_plumbing_history(conn, session) -> None:
    """Quotes and invoices: a month of reviewed quotes, reminders and price
    checks (reviewer ring, Home charts) through the studio's history seeder,
    then this week's live items in the same stream."""
    from datetime import timedelta  # noqa: PLC0415

    from ..delegate_ai.demo import History, seed_history_for  # noqa: PLC0415

    if db.query_one(conn, "SELECT 1 AS x FROM projects WHERE key = %s", (HISTORY_KEY,)):
        return
    subjects = ["3 Park View", "14 Mill Lane", "31 Station Road", "9 Orchard Close",
                "the High Street cafe", "22 Harbour Street", "7 Bridge Street",
                "Unit 5, Dock Road"]  # fmt: skip

    def per_day(back: int) -> int:
        return (3, 4, 2, 3, 4, 3, 2)[back % 7]

    days = 30
    total = sum(per_day(back) for back in range(1, days))
    ledger: dict = {}

    def results(conn, *, project, task, n, kind, subject, created, **_) -> None:
        """Each reminder is a drafted text made from the invoice ledger; each
        price check is a short comparison."""
        if not ledger:
            rows = ["invoice,job,amount,terms_days,status"]
            for i in range(1, total + 1):
                status = "paid" if i < total - 12 else ("reminder drafted" if i % 3 else "open")
                rows.append(f"{1040 + i},{subjects[i % len(subjects)]},"
                            f"${180 + (i * 137) % 2400},14,{status}")  # fmt: skip
            ledger.update(_file(conn, project, "invoice-ledger.csv", "\n".join(rows),
                                at=created - timedelta(hours=2)))  # fmt: skip
        at = created + timedelta(minutes=4)
        if kind == "research":
            base = 20 + (n * 7) % 60
            _result(conn, task, f"parts-prices-{_slug(subject)}-{created:%m%d}.md", f"""
# Parts for {subject}: three suppliers

| Supplier | Parts total | Stock |
|---|---|---|
| Canal Street | ${base + 4} | in stock |
| Northside | ${base} | in stock |
| Dockside | ${base + 9} | 2 days |
""", at=at)
            return
        amount = 180 + (n * 137) % 2400
        _result(conn, task, f"reminder-inv-{1040 + n}-{_slug(subject)}.txt", f"""
Payment reminder (draft): invoice {1040 + n}, {subject}

Hello, a quick note that invoice {1040 + n} for ${amount} was due last week.
If it has already been paid, thank you, and please ignore this.
Payment details are on the invoice. Any questions, call the office.
""", source=ledger, at=at)

    seed_history_for(conn, session, History(
        key=HISTORY_KEY,
        name="Quotes and invoices",
        goal="Send every quote within a day and chase every invoice at day 10.",
        subjects=subjects,
        reject_notes=[
            "Labour is two days, not one; correct the total before it goes.",
            "This customer already paid by bank transfer on Friday; do not chase.",
            "The call-out fee is missing from the first line.",
        ],
        main_kind="chore",
        main_title="Draft the payment reminder for {s}",
        research_title="Price check: parts for {s}",
        accept_text=lambda n: (
            f"This is right: amount, due date and job address match the job sheet "
            f"(invoice {1040 + n}). It matches what I asked for; send it."
        ),
        # an older, steadier record than the studio's: a month, busiest midweek
        days=days,
        per_day=per_day,
        results=results,
        research_every=8,
        reject_every=11,
        escalate_every=37,
        miss_days=(24,),
        delegated_days=5,
        research_unsure_every=3,
    ))  # fmt: skip

    qin = db.query_one(conn, "SELECT * FROM projects WHERE key = %s", (HISTORY_KEY,))
    week = create_milestone(conn, project_id=qin["id"], name="This week", position=1)
    _file(conn, qin, "supplier-statement.csv", """
date,supplier,item,amount,job
3rd,Canal Street,15 mm copper x 6,128.40,14 Mill Lane
3rd,Canal Street,elbows and tees,41.20,14 Mill Lane
5th,Canal Street,kitchen mixer,148.00,9 Orchard Close
5th,Canal Street,isolation valves x 2,15.80,9 Orchard Close
9th,Northside,flexi hoses x 4,28.80,
11th,Canal Street,basin waste,14.50,
12th,Northside,pressure relief valve,48.00,3 Park View
""", at=_ago(hours=5))
    q1 = _task(conn, qin, week, "Match the supplier statement to job sheets", "ops",
               status="running", created=_ago(hours=4), run_status="running",
               run_started=_ago(minutes=135),
               spec={"instructions": "Match each line of this month's supplier statement to a "
                     "job sheet and list what is left over."})  # fmt: skip
    _cp(conn, task=q1, run_id=q1["run_id"], kind="started", summary="Started run 1: instructions",
        at=_ago(minutes=135))  # fmt: skip
    _cp(conn, task=q1, run_id=q1["run_id"], kind="note", summary="31 of 44 lines matched",
        at=_ago(minutes=120))  # fmt: skip
    q2 = _task(conn, qin, week, "Draft the receipt for 9 Orchard Close", "chore",
               status="done", stage="done", created=_ago(hours=5), done=_today_at(75),
               gate_policy={"review": False})  # fmt: skip
    _result(conn, q2, "orchard-close-receipt-draft.txt", """
Receipt (draft): 9 Orchard Close
Received with thanks: $420 for the kitchen mixer replacement.
Paid by bank transfer.
""", source=ledger or None, at=_today_at(76))
    _cp(conn, task=q2, kind="finished", summary="Done: receipt for $420 drafted",
        data={"auto": True}, at=_today_at(75))  # fmt: skip
    _proposal(conn, kind="insight", title="Invoices unpaid at day 10 mostly stay unpaid",
              body="Of last quarter's invoices, 62% were paid by day 10; only 5% more came in "
                   "over the next four days without a reminder.",
              created=_ago(hours=6), project_id=qin["id"], source_app="research_ai",
              source={"label": "Invoice ledger export", "detail": "Last quarter, 64 invoices"},
              category="market",
              payload={"finding": "Send the first reminder on day 10, not day 30.",
                       "series": {"label": "Invoices still unpaid", "unit": "%",
                                  "x_label": "every second day",
                                  "points": [100, 91, 75, 58, 45, 38, 35, 33]}})  # fmt: skip
