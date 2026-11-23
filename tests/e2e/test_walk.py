"""End to end, real stack: onboarding → a video project → a real ffmpeg run →
decisions → priors that change the next run. Asserts what the UI shows AND
what the API/database hold. The steps share one browser session and run in
order (each builds on the last).

Run: ``make e2e`` (needs the test Postgres on :5433, ffmpeg, web/node_modules).
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import subprocess
import zipfile

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import Page, expect  # noqa: E402

from .stack import REPO as REPO_ROOT  # noqa: E402
from .stack import Api, Stack, eventually  # noqa: E402

pytestmark = pytest.mark.e2e

# Name-only start (loopback, APP_ENV=test): the sign-in address is generated from the name,
# with a random part (a new name always makes a new workspace).
EMAIL = "ada-moreno-%@local.invalid"
GOAL = "Cut the launch video into an mp4 for the site or a webm?"
SAMPLE = REPO_ROOT / "packs" / "media" / "samples" / "sample.mp4"
EXPORT = REPO_ROOT / "tests" / "fixtures" / "history" / "export_tree.json"


def home(page: Page, stack: Stack) -> None:
    page.goto(f"{stack.web}/")
    expect(page.get_by_test_id("home")).to_be_visible()


def paste(page: Page, text: str) -> None:
    """A paste on the page itself (no field focused), as a person pressing paste would send it."""
    page.evaluate("""(t) => { const dt = new DataTransfer(); dt.setData('text/plain', t);
      document.body.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})) }""", text)


def card(page: Page, kind: str, text: str | re.Pattern):
    return page.locator(f"[data-testid=proposal-{kind}]", has_text=text)


def unfold(item):
    """On Home or a project's page an item is one line until its title is pressed; then it
    opens where it is."""
    expect(item).to_be_visible()
    if item.get_attribute("data-open") is None:
        item.get_by_test_id("row-title").first.click()
    expect(item).to_have_attribute("data-open", "true")
    return item


def open_step(plan, title_like: str):
    """A plan's step opens to its settings, one field each."""
    step = plan.get_by_test_id("plan-task").filter(has_text=title_like).first
    if step.get_attribute("data-open") is None:
        step.get_by_test_id("row-title").click()
    return step


def tenant_id(stack: Stack) -> str:
    return str(stack.db.value("SELECT tenant_id FROM users WHERE email LIKE %s", EMAIL))


def project_by_name(stack: Stack, name: str) -> dict:
    return stack.db.one("SELECT * FROM projects WHERE name = %s", name)


def task_by_title(stack: Stack, project_id, title_like: str) -> dict:
    return stack.db.one(
        "SELECT t.*, p.key || '-' || t.seq AS ref FROM tasks t JOIN projects p ON p.id = t.project_id"
        " WHERE t.project_id = %s AND t.title LIKE %s ORDER BY t.seq DESC LIMIT 1",
        project_id, title_like,
    )  # fmt: skip


def create_project_ui(page: Page, stack: Stack, name: str, goal: str) -> dict:
    page.get_by_test_id("new-project").click()
    page.get_by_test_id("new-project-name").fill(name)
    page.get_by_test_id("new-project-goal").fill(goal)
    page.get_by_test_id("new-project-submit").click()
    expect(page.get_by_test_id("project-name")).to_have_text(name)
    return project_by_name(stack, name)


def accept_plan_with_height(page: Page, stack: Stack, project_name: str, height: int) -> dict:
    """On Home: open the plan, set the transcode height, Accept. Returns the proposal row."""
    home(page, stack)
    plan = card(page, "plan", f"Plan: {project_name}")
    expect(plan).to_be_visible()
    unfold(plan)
    arg = open_step(plan, "Transcode").get_by_test_id("arg-height")
    arg.fill(str(height))
    plan.get_by_test_id("verb").click()
    expect(plan).to_have_count(0)
    pid = project_by_name(stack, project_name)["id"]
    return eventually(
        lambda: stack.db.one(
            "SELECT * FROM proposals WHERE project_id = %s AND kind = 'plan' AND status <> 'pending'",
            pid,
        )
    )


def ffprobe_height(path) -> int:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return json.loads(out.stdout)["streams"][0]["height"]


# --- a. onboarding ----------------------------------------------------------------


JOBS = "\n".join(
    ["Date,Job,Address,Amount,Paid"]
    + [f"2025-0{1 + i % 9}-1{i % 9},Repair,{i} Elm Ct,${100 + i},{'' if i % 4 == 0 else 'yes'}"
       for i in range(20)]
).encode()  # fmt: skip
CALLS = b"Mon: call back Mrs Lee\nTue: call back Tom\nWed: please call back Ann\nThu: quote sent\n"


def new_workspace(pg) -> None:
    """The form for a new workspace: at once on a computer with none, else behind its button."""
    pg.locator('[data-testid="onb-new"], [data-testid="onb-name"]').first.wait_for()
    if pg.get_by_test_id("onb-new").count():
        pg.get_by_test_id("onb-new").click()


def test_onboarding_walk(page: Page, stack: Stack, api: Api):
    page.goto(f"{stack.web}/")
    # on this machine a name and a workspace name are enough (no email field at all)
    new_workspace(page)
    page.get_by_test_id("onb-name").fill("Ada Moreno")
    page.get_by_test_id("onb-workspace").fill("Moreno Plumbing")
    expect(page.get_by_test_id("onb-email")).to_have_count(0)
    page.get_by_test_id("onb-next").click()

    # no second screen: after the name the person is in the workspace, on Home
    expect(page.get_by_test_id("home")).to_be_visible()
    tid = tenant_id(stack)
    assert eventually(lambda: stack.db.value("SELECT onboarded_at FROM tenants WHERE id = %s", tid))
    for gone in ("onb-start", "onb-enter", "onb-device", "start-model", "start-work"):
        expect(page.get_by_test_id(gone)).to_have_count(0)

    # no model yet: one row on Home says so and opens the same connection as Settings;
    # nothing to press until there is something to save
    model = page.get_by_test_id("home-model")
    expect(model).to_contain_text("Not connected")
    model.get_by_test_id("way-key").click()
    expect(model.get_by_test_id("llm-key")).to_be_visible()
    expect(model.get_by_test_id("llm-save")).to_have_count(0)
    model.get_by_test_id("row-title").first.click()

    # drop: one surface, nothing to choose; everything dropped or pasted shows in one list
    expect(page.get_by_test_id("drop-zone")).to_be_visible()
    page.get_by_test_id("drop-input").set_input_files(str(SAMPLE))
    items = page.get_by_test_id("drop-item")
    expect(items.filter(has_text="sample.mp4")).to_have_attribute("data-kind", "file")
    page.get_by_test_id("drop-input").set_input_files([
        {"name": "jobs.csv", "mimeType": "text/csv", "buffer": JOBS},
        {"name": "calls.txt", "mimeType": "text/plain", "buffer": CALLS},
    ])  # fmt: skip
    expect(items.filter(has_text="jobs.csv")).to_be_visible()
    # pasted anywhere on the screen: each address its own source (a web page's address
    # trimmed); one that cannot be reached says so on its row and holds nothing up
    paste(page, "https://127.0.0.1:9/team/site/tree/main, https://127.0.0.1:9/team/api")
    sources = page.get_by_test_id("drop-source")
    expect(sources).to_have_count(2)
    expect(sources.first.get_by_test_id("drop-name")).to_have_text("site")
    expect(sources.first).to_have_attribute("data-state", "failed", timeout=30_000)
    expect(sources.first.get_by_test_id("drop-line")).to_have_text("Can't reach it")
    for _ in range(2):
        sources.first.get_by_test_id("drop-remove").click()
    expect(sources).to_have_count(0)

    # what was brought is read behind and lands on Home
    assert eventually(lambda: stack.db.value(
        "SELECT onboarding->'answers'->'read'->>'status' FROM tenants WHERE id = %s", tid) == "ready")
    assert not stack.db.one("SELECT 1 FROM proposals WHERE tenant_id = %s AND kind = 'plan'", tid)

    # Home: what was read lands as guesses to take up or ignore, each citing their files
    brought = page.get_by_test_id("brought")
    wants = brought.get_by_test_id("onb-want")
    expect(wants.first).to_be_visible()
    assert 2 <= wants.count() <= 5
    first = wants.filter(has_text="Fill in Paid on the 5 open rows")
    expect(first.get_by_test_id("onb-want-limit")).to_have_count(0)  # one title per row until opened
    first.get_by_test_id("onb-want-pick").click()
    expect(first).to_contain_text("Paid is empty on 5 of 20 rows")
    expect(first.get_by_test_id("onb-want-limit")).to_be_visible()
    # the rows behind it are closed until asked for, then shown as plain lines
    expect(page.get_by_test_id("onb-peek")).to_have_count(0)
    first.get_by_test_id("onb-want-show").click()
    expect(first.get_by_test_id("onb-peek")).to_contain_text("(empty)")
    expect(brought.locator("table")).to_have_count(0)
    # internal names never reach the screen
    for internal in ("E1", "H1", "hands_over", "delegate.review"):
        expect(page.get_by_text(internal, exact=True)).to_have_count(0)

    # start it: only that asks for a plan (a proposal in Needs you); nothing runs
    first.get_by_test_id("onb-want-start").click()
    plan = card(page, "plan", "Plan: Fill in Paid on the 5 open rows")
    expect(plan).to_be_visible()
    expect(wants.filter(has_text="Fill in Paid on the 5 open rows")).to_have_count(0)
    assert not stack.db.one("SELECT 1 FROM tasks WHERE tenant_id = %s", tid)
    # dismissed before anything ran: nothing runs, nothing is left waiting
    unfold(plan)
    plan.get_by_test_id("reject").click()
    expect(plan).to_have_count(0)
    assert eventually(lambda: stack.db.value(
        "SELECT status FROM proposals WHERE tenant_id = %s AND kind = 'plan'", tid) == "rejected")
    assert not stack.db.one("SELECT 1 FROM tasks WHERE tenant_id = %s", tid)

    # correct what they do: read again with their words (behind); what rested on the old
    # reading is dropped, and said so
    who = page.get_by_test_id("onb-who")
    who.get_by_test_id("onb-who-text").click()
    who.get_by_test_id("onb-who-edit").fill("Plumbing repairs and water heaters, 3 vans")
    who.get_by_test_id("onb-who-edit").press("Enter")
    expect(page.get_by_test_id("onb-dropped")).to_contain_text("It rested on the earlier reading")
    expect(page.get_by_test_id("onb-who-text")).to_have_text("Plumbing repairs and water heaters, 3 vans")
    page.get_by_test_id("onb-who-yes").click()
    expect(page.get_by_test_id("onb-who")).to_have_attribute("data-confirmed", "true")
    row = stack.db.one(
        "SELECT ff.trust, ff.confirmed_value FROM facet_fields ff JOIN facets f ON f.id = ff.facet_id"
        " WHERE ff.tenant_id = %s AND f.key = 'identity' AND ff.field = 'what_you_do'", tid,
    )  # fmt: skip
    assert row["trust"] == "derived" and row["confirmed_value"] is None  # still only a guess on record
    # put away: Home is clear for the tests below
    page.get_by_test_id("brought-hide").click()
    expect(brought).to_have_count(0)

    # more work can be brought from Home at any time
    # (an empty workspace shows the drop surface already open, with no Add that would do nothing)
    expect(page.get_by_test_id("drop-zone")).to_be_visible()
    expect(page.get_by_test_id("home-add")).to_have_count(0)

    # the pack the dropped clip points at is a suggestion, reachable on Packs; adding it is a click
    page.goto(f"{stack.web}/packs")
    media = page.get_by_test_id("pack-media")
    expect(media.get_by_test_id("pack-suggested")).to_contain_text("1 video")
    assert not stack.db.one("SELECT 1 FROM packs_installed WHERE tenant_id = %s", tid)
    media.get_by_test_id("pack-install").click()
    assert eventually(
        lambda: stack.db.value("SELECT pack_key FROM packs_installed WHERE tenant_id = %s", tid)
    ) == "media"
    assert stack.db.value("SELECT settings->'llm' FROM tenants WHERE id = %s", tid) in (None, {})


# --- a2. who you are: your colour and the workspace's, shown where you are ----------------

def _ring_png(n: int = 64) -> bytes:
    """A made-up logo: an amber ring on nothing, as a PNG."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b""
    for y in range(n):
        rows += b"\x00"
        for x in range(n):
            r = ((x - n / 2 + 0.5) ** 2 + (y - n / 2 + 0.5) ** 2) ** 0.5
            rows += bytes((224, 160, 32, 255)) if n * 0.22 < r < n * 0.45 else bytes(4)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))  # fmt: skip


def test_your_colour_and_the_workspaces_show_in_the_sidebar(page: Page, stack: Stack, api: Api):
    page.goto(f"{stack.web}/settings/people")
    head = page.get_by_test_id("settings-people")
    expect(head.get_by_test_id("me-name")).to_have_text("Ada Moreno")
    expect(head.get_by_test_id("ws-name")).to_have_text("Moreno Plumbing")
    chip = page.get_by_test_id("user-menu")
    you, ws = chip.locator("svg[data-icon=person]"), chip.locator("[data-testid=org-mark]")
    # no logo: no mark at all for the workspace, anywhere (its name alone)
    expect(page.get_by_test_id("org-mark")).to_have_count(0)
    expect(chip).to_contain_text("Moreno Plumbing")
    # a colour is one choice in your row, opened; the mark in the sidebar takes it at once (coral: hue 20)
    head.get_by_test_id("id-you").get_by_test_id("row-title").click()
    head.get_by_test_id("me-colour").select_option("coral")
    expect(head.get_by_test_id("me-colour")).to_have_value("coral")
    expect(you).to_have_attribute("style", re.compile(r"--gh:\s*20\b"))
    tid = tenant_id(stack)
    assert eventually(lambda: stack.db.value(
        "SELECT color FROM users WHERE tenant_id = %s", tid) == "coral")
    assert eventually(lambda: [r["status"] for r in stack.db.all(
        "SELECT status FROM tool_call_log WHERE tenant_id = %s AND tool = 'identity.set_own'", tid)] == ["ok"])
    # kept: after a reload, in the sidebar and on the person's own row in People
    page.reload()
    expect(you).to_have_attribute("style", re.compile(r"--gh:\s*20\b"))

    # the workspace's logo: given in its row, opened, it becomes its glass mark wherever the workspace shows
    card = head.get_by_test_id("id-workspace")
    card.get_by_test_id("row-title").click()
    expect(card.get_by_test_id("logo-change")).to_have_text("Add logo")
    card.get_by_test_id("logo-change").set_input_files(
        {"name": "ring.png", "mimeType": "image/png", "buffer": _ring_png()})
    expect(ws).to_be_visible()
    expect(card.get_by_test_id("org-mark").first).to_be_visible()
    # its tint is the logo's own colour (amber), by the hue tone every mark uses
    expect(ws.locator("svg")).to_have_attribute("data-tone", "hue")
    assert eventually(lambda: stack.db.value(
        "SELECT count(*) FROM workspace_logos WHERE tenant_id = %s", tid) == 1)
    assert eventually(lambda: [r["status"] for r in stack.db.all(
        "SELECT status FROM tool_call_log WHERE tenant_id = %s AND tool = 'identity.set_logo'", tid)] == ["ok"])
    card.get_by_test_id("logo-remove").click()
    expect(page.get_by_test_id("org-mark")).to_have_count(0)
    assert eventually(lambda: stack.db.value(
        "SELECT count(*) FROM workspace_logos WHERE tenant_id = %s", tid) == 0)


# --- b. project → plan → real ffmpeg run → review → question ---------------------


def test_video_project_runs_end_to_end(page: Page, stack: Stack, api: Api):
    proj = create_project_ui(page, stack, "Launch Clip", GOAL)

    # The plan parks in NEEDS YOU; edit the transcode height 1080 → 720 and Accept.
    home(page, stack)
    plan = card(page, "plan", "Plan: Launch Clip")
    expect(plan).to_be_visible()
    unfold(plan)
    expect(open_step(plan, "Transcode").get_by_test_id("arg-height")).to_have_value("1080")
    plan_row = accept_plan_with_height(page, stack, "Launch Clip", 720)
    assert plan_row["status"] == "accepted" and plan_row["edited"] is True

    # Tasks spawn under milestones on the project page; IN FLIGHT shows them queued.
    tasks = stack.db.all("SELECT * FROM tasks WHERE project_id = %s ORDER BY seq", proj["id"])
    assert len(tasks) == 5 and all(t["status"] == "queued" for t in tasks)
    assert all(t["milestone_id"] is not None for t in tasks)
    tc = task_by_title(stack, proj["id"], "Transcode%")
    assert tc["spec"]["args"]["height"] == 720
    home(page, stack)
    expect(page.get_by_test_id("in-flight").locator(f"[data-task-id='{tc['id']}']")).to_be_visible()
    page.goto(f"{stack.web}/p/{proj['id']}")
    expect(page.get_by_test_id("in-flight").locator(f"[data-task-id='{tc['id']}']")).to_contain_text("Deliverables")

    # Run everything once (deterministic: the API has no inline worker). The steps of
    # the plan run one after another, each once the one before it is done.
    api.tick_until_idle()
    steps = stack.db.all(
        "SELECT t.*, p.key || '-' || t.seq AS ref FROM tasks t JOIN projects p ON p.id = t.project_id"
        " WHERE t.project_id = %s ORDER BY t.seq", proj["id"])  # fmt: skip
    starts = [stack.db.value("SELECT min(created_at) FROM runs WHERE task_id = %s", t["id"])
              for t in steps]  # fmt: skip
    assert starts == sorted(starts)
    assert [t["status"] for t in steps] == ["done"] * 4 + ["waiting"]

    # media.transcode ran real ffmpeg: the file exists and is 720 lines high.
    art = stack.db.one("SELECT * FROM artifacts WHERE task_id = %s AND kind = 'file'", tc["id"])
    out = stack.data_dir / tenant_id(stack) / art["path"]
    assert out.is_file() and out.stat().st_size == art["bytes"] > 0
    assert ffprobe_height(out) == 720
    kinds = [
        r["kind"]
        for r in stack.db.all(
            "SELECT kind FROM checkpoints WHERE task_id = %s ORDER BY seq", tc["id"]
        )
    ]
    assert "progress" in kinds  # ffmpeg heartbeats ("encoding 42%") landed as it ran
    kinds = [k for k in kinds if k != "progress"]
    # an earlier step of the plan: its result goes on to the next step, it asks nobody
    assert kinds[:4] == ["started", "tool", "artifact", "finished"]
    assert kinds.count("tool") == 1  # one factual line per tool run
    assert not stack.db.one("SELECT 1 FROM proposals WHERE task_id = %s", tc["id"])

    # Asked for by address, the task is where it sits on its project's page (finished work
    # unfolds for it) and plays what it made from its url; the project's journal says what ran.
    page.goto(f"{stack.web}/p/{proj['id']}?task={tc['id']}")
    opened = page.get_by_test_id("done").locator(f"[data-task-id='{tc['id']}']")
    expect(opened).to_have_attribute("data-open", "true")
    video = opened.get_by_test_id("result-video")
    expect(video).to_have_attribute("src", f"/api/artifacts/{art['id']}/download")
    r = page.request.get(f"{stack.web}/api/artifacts/{art['id']}/download")
    assert r.ok and r.headers["content-type"].startswith("video/mp4")
    journal = page.get_by_test_id("journal")
    if journal.get_by_test_id("journal-more").count():
        journal.get_by_test_id("journal-more").get_by_test_id("row-title").click()
    expect(
        journal.get_by_test_id("checkpoint").filter(has_text="ffmpeg: 1280x720 → 1280x720")
    ).to_be_visible()

    # The plan's outcome parks in NEEDS YOU once, one line until pressed, then shown as itself; the steps
    # before it are one row under it that opens to each with what it returned. One tap on
    # "Accept" → done. Nothing slides in from the side.
    home(page, stack)
    last = steps[-1]
    reviews = [p for p in api.pending(project_id=str(proj["id"])) if p["verb"] == "Review"]
    assert [p["task"]["id"] for p in reviews] == [str(last["id"])]
    review = unfold(page.locator(f"[data-proposal-id='{reviews[0]['id']}']"))
    expect(review.get_by_test_id("result-body")).to_be_visible()
    expect(review.get_by_test_id("step")).to_have_count(0)
    review.get_by_test_id("steps-toggle").get_by_test_id("row-title").click()
    expect(review.get_by_test_id("step")).to_have_count(4)
    shown = review.get_by_test_id("step").filter(has_text=tc["title"])
    expect(shown.get_by_test_id("step-result")).to_contain_text("1280×720")
    expect(review.get_by_test_id("verb")).to_have_text("Accept")
    review.get_by_test_id("verb").click()
    expect(review).to_have_count(0)
    assert eventually(
        lambda: stack.db.value("SELECT status FROM tasks WHERE id = %s", last["id"]) == "done"
    )
    done = page.get_by_test_id("done-today").locator(f"[data-task-id='{last['id']}']")
    expect(done).to_be_visible()
    unfold(done)
    expect(done.get_by_test_id("auto-tag")).to_have_count(0)  # a person accepted it
    expect(page.get_by_test_id("in-flight").locator(f"[data-task-id='{tc['id']}']")).to_have_count(0)
    expect(page.get_by_test_id("task-drawer")).to_have_count(0)

    # The planner raised a question (the goal says "or"): vote, add an option, answer.
    q = stack.db.one(
        "SELECT * FROM proposals WHERE project_id = %s AND kind = 'question'", proj["id"]
    )
    if q is None:  # planner did not raise one: ask through the API
        api.post("/proposals", {"kind": "question", "title": "Which format first?",
                                "project_id": str(proj["id"]),
                                "options": [{"label": "mp4"}, {"label": "webm"}]})  # fmt: skip
        q = stack.db.one(
            "SELECT * FROM proposals WHERE project_id = %s AND kind = 'question'", proj["id"]
        )
    # a vote (a leaning, not a decision) is cast where the project's questions are kept
    page.goto(f"{stack.web}/p/{proj['id']}")
    pcard = unfold(page.locator(f"[data-proposal-id='{q['id']}']"))
    pcard.get_by_test_id("vote-A").click()
    expect(pcard.get_by_test_id("votes-A")).to_have_text("Ada Moreno")
    votes = eventually(lambda: stack.db.value("SELECT votes FROM proposals WHERE id = %s", q["id"]))
    assert [(v["option"], v["name"]) for v in votes] == [("A", "Ada Moreno")]
    # on Home it answers in one press, or with the person's own words (never the leaning)
    home(page, stack)
    qcard = unfold(page.locator(f"[data-proposal-id='{q['id']}']"))
    expect(qcard.get_by_test_id("option-A")).to_be_visible()
    qcard.get_by_test_id("option-add-input").fill("Both, mp4 first")
    qcard.get_by_test_id("option-add-input").press("Enter")
    expect(qcard).to_have_count(0)
    row = eventually(
        lambda: stack.db.one(
            "SELECT status, answer, options FROM proposals WHERE id = %s AND status <> 'pending'",
            q["id"],
        )
    )
    assert row["status"] == "answered" and row["answer"] == "C"
    assert row["options"][-1]["added_by"] == "Ada Moreno"
    assert row["options"][-1]["label"] == "Both, mp4 first"


# --- d. keyboard -----------------------------------------------------------------------


def test_keyboard_a_accepts_focused_item(page: Page, stack: Stack, api: Api):
    # the plan above asked for one review only, and it is accepted: something to decide
    api.post("/proposals", {"kind": "risk", "title": "The venue may move the screening"})
    home(page, stack)
    first = page.get_by_test_id("needs-you").locator("[data-proposal-id]").first
    expect(first).to_have_attribute("data-focus", "true")
    pid = first.get_attribute("data-proposal-id")
    item = page.locator(f"[data-proposal-id='{pid}']")
    page.keyboard.press("a")  # one key: a result to review is already on screen
    expect(item).to_have_count(0)
    assert eventually(
        lambda: stack.db.value("SELECT status FROM proposals WHERE id = %s", pid) != "pending"
    )
    assert stack.db.value("SELECT status FROM proposals WHERE id = %s", pid) in (
        "accepted",
        "answered",
    )


# --- c. priors change the next run -------------------------------------------------------


def _resolve_reviews(api: Api, project_id) -> int:
    n = 0
    for p in api.pending(project_id=str(project_id)):
        if p["verb"] == "Review":
            api.post(f"/proposals/{p['id']}/resolve", {"decision": "accept"})
            n += 1
    return n


def _new_ops_task(api: Api, project_id, title: str) -> dict:
    return api.post("/tasks", {"project_id": str(project_id), "title": title, "kind": "ops",
                               "spec": {"tool": "media.probe", "args": {"input": "sample"}}})  # fmt: skip


NOTES_MD = b"# Launch week 2\nThe clip goes live Thursday at 9am.\nCaptions are burned in.\n"


def test_finished_work_is_in_front_of_you_one_tap_accepts_and_words_go_back(
    page: Page, stack: Stack, api: Api
):
    proj = project_by_name(stack, "Launch Clip")
    for p in api.pending():  # earlier results out of the way: the ones made here are what waits
        if p["verb"] == "Review":
            api.post(f"/proposals/{p['id']}/resolve", {"decision": "accept"})
    # the person's notes, dropped in Files; the task names no file
    up = page.request.post(f"{stack.web}/api/files/upload", multipart={"files": {
        "name": "launch-week2-notes.md", "mimeType": "text/markdown", "buffer": NOTES_MD}})  # fmt: skip
    assert up.ok, up.text()
    t = api.post("/tasks", {"project_id": str(proj["id"]), "title": "Draft this week's launch post",
                            "kind": "build",
                            "spec": {"instructions": "Draft this week's launch post.\nTwo short lines."}})  # fmt: skip
    api.tick_until_idle()
    home(page, stack)
    item = unfold(card(page, "change", "Draft this week's launch post"))
    # the work itself, one press away, as a page (a heading, its lines), and the file it rests on
    body = item.get_by_test_id("result-body")
    expect(body).to_be_visible()
    expect(body).to_contain_text("The clip goes live Thursday at 9am.")
    expect(body.locator("h1")).to_have_text("Draft this week's launch post")
    for narration in ("First pass", "Using:", "Drafted:"):
        expect(item).not_to_contain_text(narration)
    expect(item.get_by_test_id("result-used")).to_have_text("launch-week2-notes.md")
    expect(item.get_by_test_id("verb")).to_have_text("Accept")
    expect(item.get_by_test_id("reject")).to_have_count(0)  # no blind dismiss
    gate = stack.db.one("SELECT * FROM proposals WHERE task_id = %s AND status = 'pending'", t["id"])
    assert gate is not None and gate["payload"]["used"] == "From launch-week2-notes.md"

    # sent back with the person's words, from the line right under the work
    item.get_by_test_id("send-back-note").fill("Name the date in the first line")
    item.get_by_test_id("send-back").click()
    expect(item).to_have_count(0)
    row = eventually(lambda: stack.db.one(
        "SELECT status, decision_note FROM proposals WHERE id = %s AND status <> 'pending'", gate["id"]))
    assert row == {"status": "rejected", "decision_note": "Name the date in the first line"}
    spec = stack.db.value("SELECT spec FROM tasks WHERE id = %s", t["id"])
    assert spec["answers"][-1]["feedback"] == "Name the date in the first line"

    # the next attempt is given the words; a second result waits beside it
    other = api.post("/tasks", {"project_id": str(proj["id"]), "title": "Name three logo colours",
                                "kind": "build", "spec": {"instructions": "Name three logo colours."}})  # fmt: skip
    api.tick_until_idle()
    again = stack.db.one("SELECT * FROM proposals WHERE task_id = %s AND status = 'pending'", t["id"])
    assert again["id"] != gate["id"] and "Feedback" not in again["body"]  # the words went to the model
    home(page, stack)
    first = page.locator(f"[data-proposal-id='{again['id']}']")
    second = card(page, "change", "Name three logo colours")
    # each is one press away and shows as itself, with its line under it
    unfold(first)
    expect(first.get_by_test_id("result-body")).to_be_visible()
    unfold(second)
    expect(second.get_by_test_id("result-body")).to_be_visible()
    expect(second.get_by_test_id("send-back-note")).to_have_count(1)
    # one tap accepts each
    second.get_by_test_id("verb").click()
    expect(second).to_have_count(0)
    unfold(first).get_by_test_id("verb").click()
    expect(first).to_have_count(0)
    assert eventually(lambda: stack.db.value(
        "SELECT count(*) FROM tasks WHERE id IN (%s, %s) AND status = 'done'", t["id"], other["id"]) == 2)


def test_ops_review_prior_auto_passes_only_once_confirmed(page: Page, stack: Stack, api: Api):
    proj = project_by_name(stack, "Launch Clip")
    # three single ops tasks, each result accepted unchanged (a plan's steps ask once, at its end)
    for title in ("Probe the master", "Probe the proxy", "Probe the stems"):
        _new_ops_task(api, proj["id"], title)
    api.tick_until_idle()
    _resolve_reviews(api, proj["id"])
    accepted_ops = stack.db.value(
        "SELECT count(*) FROM proposals WHERE project_id = %s AND signature = 'gate:review:ops'"
        " AND status = 'accepted' AND edited IS NOT TRUE",
        proj["id"],
    )
    assert accepted_ops >= 3

    # A derived prior appears on the priors page…
    priors_page(page, stack)
    prior = page.get_by_test_id("prior-row").filter(has_text="Skip the review gate for ops tasks")
    expect(prior).to_have_attribute("data-trust", "derived")
    field = stack.db.one(
        "SELECT * FROM facet_fields WHERE field = 'auto_pass.review.ops' AND scope_ref = %s",
        f"project:{proj['id']}",
    )
    assert field["trust"] == "derived" and field["confirmed_value"] is None

    # …but while it is only derived, the next ops review still asks a person.
    t1 = _new_ops_task(api, proj["id"], "Probe the delivery copy")
    api.tick_until_idle()
    assert stack.db.value("SELECT status FROM tasks WHERE id = %s", t1["id"]) == "waiting"
    assert not stack.db.one(
        "SELECT 1 FROM checkpoints WHERE task_id = %s AND kind = 'auto_approved'", t1["id"]
    )
    home(page, stack)
    expect(card(page, "change", t1["title"])).to_be_visible()
    _resolve_reviews(api, proj["id"])

    # Confirm on the priors page → the NEXT run auto-passes with a receipt.
    priors_page(page, stack)
    prior.get_by_test_id("prior-confirm").click()
    expect(prior).to_have_attribute("data-trust", "confirmed")
    assert eventually(
        lambda: (
            stack.db.value("SELECT trust FROM facet_fields WHERE id = %s", field["id"])
            == "confirmed"
        )
    )

    t2 = _new_ops_task(api, proj["id"], "Probe the archive copy")
    api.tick_until_idle()
    assert stack.db.value("SELECT status FROM tasks WHERE id = %s", t2["id"]) == "done"
    receipt = stack.db.one(
        "SELECT * FROM checkpoints WHERE task_id = %s AND kind = 'auto_approved'", t2["id"]
    )
    assert (
        receipt["data"]["field_id"] == str(field["id"]) and receipt["data"]["trust"] == "confirmed"
    )
    assert not [p for p in api.pending() if p["task"] and p["task"]["id"] == t2["id"]]
    home(page, stack)
    expect(card(page, "change", t2["title"])).to_have_count(0)
    done = unfold(page.get_by_test_id("done-today").locator(f"[data-task-id='{t2['id']}']"))
    expect(done.get_by_test_id("auto-tag")).to_contain_text("Skip the review gate for ops tasks")


def priors_page(page: Page, stack: Stack) -> None:
    """Settings → What it learned, with the settings picked up from decisions unfolded
    (they sit under a fold beneath what was learned from sessions)."""
    page.goto(f"{stack.web}/priors")


PRIOR_COLS = (
    "SELECT derived_value, derived_support, derived_total, derived_evidence, derived_reason,"
    " compiled_at, confirmed_value, confirmed_by_user_id, confirmed_at, trust, forgotten_at"
    " FROM facet_fields WHERE id = %s"
)


def test_a_press_is_taken_back_and_the_gate_asks_again(page: Page, stack: Stack, api: Api):
    proj = project_by_name(stack, "Launch Clip")
    field = stack.db.one(
        "SELECT id FROM facet_fields WHERE field = 'auto_pass.review.ops' AND scope_ref = %s",
        f"project:{proj['id']}",
    )
    was = stack.db.one(PRIOR_COLS, field["id"])
    assert was["trust"] == "confirmed"
    priors_page(page, stack)
    prior = page.get_by_test_id("prior-row").filter(has_text="Skip the review gate for ops tasks")

    # Forget, then the toast's Undo: the row is back exactly as it was.
    prior.get_by_test_id("prior-forget").click()
    expect(prior).to_have_count(0)
    page.get_by_test_id("toast").filter(has_text="Forgot").get_by_role("button", name="Undo").click()
    expect(prior).to_have_attribute("data-trust", "confirmed")
    assert eventually(lambda: stack.db.one(PRIOR_COLS, field["id"]) == was)

    # Later, from the open row: Unconfirm → the next ops review asks a person again.
    prior.get_by_test_id("row-title").click()  # it opens in place
    prior.get_by_test_id("prior-unconfirm").click()
    expect(prior).to_have_attribute("data-trust", "derived")
    assert eventually(
        lambda: stack.db.value("SELECT trust FROM facet_fields WHERE id = %s", field["id"])
        == "derived"
    )
    t = _new_ops_task(api, proj["id"], "Probe the festival copy")
    api.tick_until_idle()
    assert stack.db.value("SELECT status FROM tasks WHERE id = %s", t["id"]) == "waiting"
    assert not stack.db.one(
        "SELECT 1 FROM checkpoints WHERE task_id = %s AND kind = 'auto_approved'", t["id"]
    )
    _resolve_reviews(api, proj["id"])


def test_height_edits_become_the_next_plans_default(page: Page, stack: Stack, api: Api):
    # Two more plans, each with the transcode height edited to 720 (three in all).
    for name in ("Teaser Cut", "Trailer Cut"):
        create_project_ui(page, stack, name, "Transcode the trailer video for the site")
        row = accept_plan_with_height(page, stack, name, 720)
        assert row["status"] == "accepted"

    field = stack.db.one("SELECT * FROM facet_fields WHERE field = 'transcode.height'")
    assert field["derived_value"] == 720 and field["trust"] == "derived"

    # The next plan proposes 720 and says why: the prior is listed under "Why this?".
    proj = create_project_ui(page, stack, "Promo Cut", "Transcode the promo video for the site")
    plan = api.pending(project_id=str(proj["id"]), kind="plan")[0]
    tc = next(
        t for m in plan["payload"]["milestones"] for t in m["tasks"]
        if t["spec"].get("tool") == "media.transcode"
    )  # fmt: skip
    assert tc["spec"]["args"]["height"] == 720 and tc["title"] == "Transcode the clip to 720p mp4"
    # (what onboarding learned is context for the plan too, so it is listed beside it)
    assert str(field["id"]) in [c["field_id"] for c in plan["priors_used"]]

    home(page, stack)
    pcard = unfold(card(page, "plan", "Plan: Promo Cut"))
    expect(open_step(pcard, "Transcode").get_by_test_id("arg-height")).to_have_value("720")
    # what it learned is confirmed where what it learned is kept (Home holds no "Why this?")
    page.goto(f"{stack.web}/p/{proj['id']}")
    ccard = unfold(page.locator(f"[data-proposal-id='{plan['id']}']"))
    ccard.get_by_test_id("why-this").get_by_test_id("row-title").first.click()
    chip = ccard.get_by_test_id("why-list").get_by_test_id("prior").filter(has_text="Transcode height")
    expect(chip).to_contain_text("720")
    chip.get_by_test_id("prior-chip-confirm").click()
    expect(chip.get_by_test_id("prior-chip-confirm")).to_have_count(0)
    assert eventually(
        lambda: (
            stack.db.value("SELECT trust FROM facet_fields WHERE id = %s", field["id"])
            == "confirmed"
        )
    )
    assert (
        stack.db.value("SELECT confirmed_value FROM facet_fields WHERE id = %s", field["id"]) == 720
    )


# --- talk to the queue -----------------------------------------------------------


def say(page: Page, text: str) -> None:
    """One stretch of speech, final, as the microphone hands it over (the hooks exist only
    under APP_ENV=test); resolves once it is placed."""
    page.wait_for_function("() => typeof window.__sn_test_heard === 'function'")
    page.evaluate("(t) => window.__sn_test_heard(t)", text)


def test_spoken_remark_commits_after_the_undo_window(page: Page, stack: Stack, api: Api):
    title = "Drone footage arrives after the edit lock"
    q = api.post("/proposals", {"kind": "risk", "title": title})
    home(page, stack)
    assert api.get("/voice/config")["test_hooks"] is True
    item = page.locator(f"[data-proposal-id='{q['id']}']")
    status = lambda: stack.db.value("SELECT status FROM proposals WHERE id = %s", q["id"])  # noqa: E731
    expect(item).to_be_visible()  # on screen before it is spoken about

    # heard → the words go to the item, which says what they did and runs the undo window;
    # undo there takes it back and nothing is written. Nothing is left in the dictation
    # object (it decided something), and the New bar is untouched.
    say(page, "dismiss the drone footage risk, the pilot already delivered")
    expect(item).to_have_attribute("data-voice", "committing")
    expect(item.get_by_test_id("voice-undo")).to_contain_text("Dismissed")
    expect(page.get_by_test_id("dictation")).to_have_count(0)
    expect(page.get_by_test_id("new-input")).to_have_value("")
    item.get_by_test_id("voice-undo").click()
    expect(item).not_to_have_attribute("data-voice", "committing")
    page.wait_for_timeout(4000)  # past the window: an undone remark never commits
    assert status() == "pending"

    # said again and left alone: it commits as a spoken decision, with the reason as said
    say(page, "dismiss the drone footage risk, the pilot already delivered")
    expect(item).to_have_attribute("data-voice", "committing")
    expect(item).to_have_count(0, timeout=10_000)
    row = eventually(
        lambda: stack.db.one(
            "SELECT status, decided_via, decision_note FROM proposals"
            " WHERE id = %s AND status <> 'pending'", q["id"],
        )
    )  # fmt: skip
    assert row["status"] == "rejected" and row["decided_via"] == "voice"
    receipt = page.get_by_test_id("voice-receipt").filter(has_text=title)
    expect(receipt).to_be_visible()

    # a typed ">" is a remark too; "later" parks the item without deciding it
    q2 = api.post("/proposals", {"kind": "risk", "title": "Voiceover booth double-booked"})
    home(page, stack)
    item2 = page.locator(f"[data-proposal-id='{q2['id']}']")
    expect(item2).to_be_visible()
    page.get_by_test_id("new-input").fill("> park the voiceover booth one for later")
    page.get_by_test_id("new-input").press("Enter")
    expect(item2).to_have_attribute("data-voice", "committing")
    expect(item2).to_have_count(0, timeout=10_000)
    expect(page.get_by_test_id("later")).to_be_visible()
    parked = eventually(
        lambda: stack.db.one(
            "SELECT status, snoozed_until FROM proposals WHERE id = %s AND snoozed_until IS NOT NULL",
            q2["id"],
        )
    )
    assert parked["status"] == "pending"


# --- d2. a folder on another computer ------------------------------------------------------

def test_a_linked_folder_stays_in_step_both_ways(page: Page, stack: Stack, tmp_path):
    """Files → Add source, a folder's name. The two lines it shows once are run exactly as shown,
    through the web server's address (fetch the client from the app, start it inside
    the folder): the folder's file comes in as a linked file of the project, and the
    result accepted in review earlier goes back into its results folder."""
    proj = project_by_name(stack, "Launch Clip")
    page.goto(f"{stack.web}/files")
    page.get_by_test_id("files-add").click()  # the smart drop; a folder elsewhere is linked from it
    expect(page.get_by_test_id("drop-zone")).to_be_visible()
    page.get_by_test_id("folder-link-another").click()
    page.get_by_test_id("folder-link-name").fill("Edit bay")
    page.get_by_test_id("folder-link-project").select_option(label="Launch Clip")
    page.get_by_test_id("folder-link-create").click()
    once = page.get_by_test_id("folder-link-once")
    fetch_line = once.get_by_test_id("folder-link-fetch").inner_text()
    start_line = once.get_by_test_id("folder-link-start").inner_text()
    assert fetch_line.startswith(f"curl -fsSL {stack.web}/api/folder-links/client.py -o ")
    assert start_line.startswith("python3 ") and start_line.endswith(" .")
    page.get_by_test_id("folder-link-os-windows").click()
    assert once.get_by_test_id("folder-link-start").inner_text().startswith("py ")
    page.screenshot(path=str(tmp_path / "files-link.png"))

    # the other computer: a work folder; both lines run inside it, as written
    folder = tmp_path / "Edit bay"
    folder.mkdir()
    (folder / "notes.md").write_text("Use take 3 for the intro.\n")
    subprocess.run(fetch_line, shell=True, cwd=folder, check=True, timeout=30)
    # the client keeps its state in that computer's own place for it (here: a temporary one)
    env = {**os.environ, "LINK_STATE_DIR": str(tmp_path / "link-state")}
    run = subprocess.run(shlex.split(start_line) + ["--once"], cwd=folder, capture_output=True,
                         text=True, timeout=60, env=env)  # fmt: skip
    assert run.returncode == 0, run.stdout + run.stderr
    assert "sent notes.md" in run.stdout

    # in: an ordinary file of the project, origin linked
    row = stack.db.one(
        "SELECT * FROM artifacts WHERE origin = 'linked' AND project_id = %s", proj["id"]
    )
    assert row["path"].endswith("/sources/Edit bay/notes.md")
    assert (stack.data_dir / tenant_id(stack) / row["path"]).read_text() == "Use take 3 for the intro.\n"
    # back: the transcode a person accepted in review, byte for byte
    result = stack.db.one(
        "SELECT a.* FROM artifacts a JOIN tasks t ON t.id = a.task_id "
        "WHERE a.project_id = %s AND a.origin = 'produced' AND t.title LIKE 'Transcode%%'",
        proj["id"],
    )
    name = result["path"].rsplit("/", 1)[-1]
    back = folder / "second-self results" / name
    assert f"got second-self results/{name}" in run.stdout
    assert back.read_bytes() == (stack.data_dir / tenant_id(stack) / result["path"]).read_bytes()

    page.goto(f"{stack.web}/files")
    linked = page.get_by_test_id("folder-link").filter(has_text="Edit bay")
    expect(linked.get_by_test_id("folder-link-state")).to_contain_text("In step")
    expect(linked.get_by_test_id("folder-link-device")).not_to_be_empty()
    # what was made comes before what was brought, so the linked file may sit under "more"
    brought = page.locator("[data-testid=file-row][data-origin=linked]")
    expect(page.get_by_test_id("file-row").first).to_be_visible()
    for _ in range(6):
        more = page.get_by_test_id("files-more")
        if brought.count() or not more.count():
            break
        more.first.get_by_test_id("row-title").click()
        page.wait_for_timeout(600)
    expect(brought).to_have_count(1)
    page.screenshot(path=str(tmp_path / "files-linked.png"))
    linked.get_by_test_id("folder-link-unlink").click()
    expect(page.get_by_test_id("folder-link")).to_have_count(0)
    gone = subprocess.run(shlex.split(start_line) + ["--once"], cwd=folder, capture_output=True,
                          text=True, timeout=60, env=env)  # fmt: skip
    assert gone.returncode == 2 and "no longer linked" in gone.stdout


# --- e. onboarding from earlier requests alone ---------------------------------------------

def export_zip() -> bytes:
    """The export as it is downloaded: a zip with conversations.json in a folder, beside other files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("export/conversations.json", EXPORT.read_bytes())
        z.writestr("export/chat.html", "<html></html>")
    return buf.getvalue()


def test_onboarding_from_a_chat_export_alone(browser, stack: Stack):
    """A second signup brings no files: a chat export is a way in equal to files.
    Its requests become the evidence the guesses on Home cite; starting one asks
    for a plan, and nothing runs."""
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce",
                              color_scheme="dark")  # fmt: skip
    ctx.set_default_timeout(15_000)
    pg = ctx.new_page()
    try:
        pg.goto(f"{stack.web}/")
        new_workspace(pg)
        pg.get_by_test_id("onb-name").fill("Bo Lind")
        pg.get_by_test_id("onb-workspace").fill("Lind Quotes")
        pg.get_by_test_id("onb-next").click()
        expect(pg.get_by_test_id("home")).to_be_visible()  # in at once, on Home
        # dropped on Home's one surface: recognised as a chat export and read, never stored. No
        # model is connected, so nothing leaves and the row has no line about where it goes
        pg.get_by_test_id("drop-input").set_input_files(str(EXPORT))
        chat = pg.get_by_test_id("drop-chat")
        expect(chat.get_by_test_id("drop-much")).to_have_text("5 conversations")
        expect(chat.get_by_test_id("drop-line")).to_have_count(0)
        # the zip it came in is the same export (read again, replacing it)
        pg.get_by_test_id("drop-input").set_input_files(
            {"name": "export-2025.zip", "mimeType": "application/zip", "buffer": export_zip()})
        expect(chat.get_by_test_id("drop-name")).to_have_text("export-2025.zip")
        expect(chat.get_by_test_id("drop-much")).to_have_text("5 conversations")
        expect(pg.get_by_test_id("drop-item")).to_have_count(0)  # nothing came in as a plain file
        # at phone width nothing runs off the side
        assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        first = pg.get_by_test_id("brought").get_by_test_id("onb-want").first
        expect(first).to_contain_text("“quote email”")
        first.get_by_test_id("onb-want-pick").click()
        first.get_by_test_id("onb-want-show").click()
        expect(first.get_by_test_id("onb-peek")).to_contain_text("Write a quote email")
        assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        first.get_by_test_id("onb-want-start").click()
        expect(pg.locator("[data-testid=proposal-plan]")).to_have_count(1)
        tid = str(stack.db.value("SELECT tenant_id FROM users WHERE name = 'Bo Lind'"))
        assert not stack.db.one("SELECT 1 FROM artifacts WHERE tenant_id = %s", tid)  # export not kept
        assert not stack.db.one("SELECT 1 FROM tasks WHERE tenant_id = %s", tid)  # a proposal: nothing runs
    finally:
        ctx.close()


def test_another_device_asks_in_and_lands_on_home(browser, stack: Stack):
    """A second device (not this machine, no mail) opens the address with no link: the
    way in is a link, asking a signed-in screen the quiet fallback: it shows a number, the
    first picks that number among three, and it lands on Home in the same workspace, with
    what is already there.
    /join while signed in shows no sign-in."""
    first = browser.new_context(viewport={"width": 1280, "height": 860}, reduced_motion="reduce")
    # the dev proxy passes who really asked: this one is on the network, not this machine
    other = browser.new_context(viewport={"width": 1280, "height": 860}, reduced_motion="reduce",
                                extra_http_headers={"X-Forwarded-For": "192.168.1.20"})  # fmt: skip
    for c in (first, other):
        c.set_default_timeout(15_000)
    try:
        pa = first.new_page()
        pa.goto(f"{stack.web}/")
        new_workspace(pa)
        pa.get_by_test_id("onb-name").fill("Cy Okafor")
        pa.get_by_test_id("onb-workspace").fill("Okafor Tiling")
        pa.get_by_test_id("onb-next").click()
        expect(pa.get_by_test_id("home")).to_be_visible()
        pa.get_by_test_id("drop-input").set_input_files([{"name": "jobs.csv", "mimeType": "text/csv", "buffer": JOBS}])
        expect(pa.get_by_test_id("drop-item").filter(has_text="jobs.csv")).to_be_visible()

        pb = other.new_page()
        pb.goto(f"{stack.web}/")
        # with no link the way in is a link; asking a signed-in screen is the quiet fallback
        expect(pb.get_by_test_id("onb-link-first")).to_contain_text("Open the link you were sent")
        expect(pb.get_by_test_id("device-ask")).to_have_count(0)
        pb.get_by_test_id("onb-ask").click()
        expect(pb.get_by_test_id("device-ask")).to_have_attribute("data-state", "asking")
        expect(pb.get_by_test_id("onb-name")).to_have_count(0)  # no form to start a new workspace
        accept = pa.get_by_test_id("ask-cards").get_by_test_id("ask-accept")
        expect(accept).to_be_enabled()
        accept.click()
        expect(pb.get_by_test_id("home")).to_be_visible(timeout=20_000)
        expect(pb.get_by_test_id("brought").get_by_test_id("onb-want").first).to_be_visible(timeout=20_000)
        # signed in already: /join has nothing to sign in
        pb.goto(f"{stack.web}/join")
        expect(pb.get_by_test_id("code-signin")).to_have_count(0)
        expect(pb.get_by_test_id("device-ask")).to_have_count(0)
    finally:
        first.close()
        other.close()


def test_the_app_has_its_own_menu_on_a_row_and_in_a_field(browser, stack: Stack):
    """In the desktop app's window (its web view's own object is there) a right click shows
    the app's own menu: on a task row the row's verbs, in a text field the clipboard's,
    and on empty space nothing at all (the web view's Back, Reload, Inspect never show).
    The keyboard opens it too, and Escape gives the focus back."""
    ctx = browser.new_context(viewport={"width": 1280, "height": 860}, reduced_motion="reduce")
    ctx.add_init_script("window.__TAURI_INTERNALS__ = {};"
                        " window.__menus = []; window.addEventListener('contextmenu', e => window.__menus.push(e.defaultPrevented))")
    ctx.set_default_timeout(15_000)
    pg = ctx.new_page()
    pg.bring_to_front()  # the focus is part of what is checked
    menu = pg.get_by_test_id("context-menu")
    try:
        pg.goto(f"{stack.web}/")
        new_workspace(pg)
        pg.get_by_test_id("onb-name").fill("Di Park")
        pg.get_by_test_id("onb-workspace").fill("Park Repairs")
        pg.get_by_test_id("onb-next").click()
        expect(pg.get_by_test_id("home")).to_be_visible()
        assert "in-app" in pg.evaluate("document.documentElement.className")
        box = pg.get_by_test_id("new-input")
        box.fill("Book the van service")
        box.press("Enter")
        row = pg.get_by_test_id("in-flight").get_by_test_id("task-row").filter(has_text="Book the van service")
        expect(row).to_be_visible()

        # a row: its own verbs, nothing else
        row.click(button="right")
        expect(menu).to_be_visible()
        # a queued task with no model has nothing beyond its row: it does not open, and its
        # day and Cancel are in its menu (a day is on or off: a checkbox item)
        expect(menu.locator("[role^=menuitem]")).to_have_text(["Urgent", "Today", "Tomorrow", "Cancel"])
        expect(menu.get_by_role("menuitemcheckbox")).to_have_text(["Today", "Tomorrow"])
        assert pg.evaluate("window.__menus.at(-1)") is True
        pg.keyboard.press("Escape")
        expect(menu).to_have_count(0)
        title = row.get_by_test_id("row-title")
        title.click()
        expect(row).not_to_have_attribute("data-open", "true")
        expect(row.get_by_test_id("task-day")).to_have_count(0)
        # a day from its menu: the row says it
        row.click(button="right")
        menu.get_by_test_id("menu-day-today").click()
        expect(row).to_contain_text("today")
        # from the keyboard, on the row that has the focus; Enter takes the first verb
        title.focus()
        pg.keyboard.press("Shift+F10")
        expect(menu.get_by_role("menuitem").first).to_be_focused()
        pg.keyboard.press("Escape")
        expect(title).to_be_focused()
        pg.keyboard.press("Shift+F10")
        pg.keyboard.press("Enter")
        expect(row).to_contain_text("urgent")
        expect(pg.get_by_test_id("task-drawer")).to_have_count(0)

        # empty space: no menu, and not the web view's either
        pg.mouse.click(1270, 850, button="right")
        expect(menu).to_have_count(0)
        assert pg.evaluate("window.__menus.at(-1)") is True

        # a text field: cut and paste through the menu, the field keeping the focus
        box.fill("Call the van service")
        box.evaluate("el => el.setSelectionRange(5, 9)")
        pg.keyboard.press("Shift+F10")
        expect(menu.get_by_role("menuitem")).to_have_text([re.compile(r"^Cut"), re.compile(r"^Copy"), re.compile(r"^Paste"), re.compile(r"^Select all")])
        expect(box).to_be_focused()
        pg.keyboard.press("Enter")  # Cut
        expect(box).to_have_value("Call van service")
        box.evaluate("el => el.setSelectionRange(5, 5)")
        pg.keyboard.press("Shift+F10")
        expect(menu.get_by_test_id("menu-cut")).to_have_attribute("aria-disabled", "true")
        menu.get_by_test_id("menu-paste").click()
        expect(box).to_have_value("Call the van service")
    finally:
        ctx.close()


def test_dictated_new_work_gathers_into_a_draft_sent_once(page: Page, stack: Stack, api: Api):
    """Dictation has its own surface, apart from the New bar. Words that match nothing waiting
    gather there as one draft across pauses (never in the bar, never sent on their own);
    stopping keeps what was still being heard; a press puts the caret in the draft to correct
    it; Enter sends it through the same door as a typed task. Discarding can be undone."""
    def described(text):
        return stack.db.value("SELECT count(*) FROM tasks WHERE description = %s", text)

    home(page, stack)
    page.wait_for_function("() => typeof window.__sn_test_listen === 'function'")
    page.evaluate("() => window.__sn_test_listen()")
    surface = page.get_by_test_id("dictation")
    expect(surface).to_have_attribute("data-listening", "true")
    page.evaluate("(t) => window.__sn_test_interim(t)", "find the three")
    expect(page.get_by_test_id("dictation-live")).to_have_text("find the three")
    say(page, "find the three slowest pages")  # a pause
    page.evaluate("(t) => window.__sn_test_interim(t)", "on the site")
    page.evaluate("() => window.__sn_test_stop()")  # stopping mid-breath keeps those words too
    draft = page.get_by_test_id("dictation-draft")
    expect(draft).to_have_text("Find the three slowest pages on the site")
    expect(surface).to_have_attribute("data-listening", "false")
    expect(page.get_by_test_id("new-input")).to_have_value("")
    assert described("Find the three slowest pages on the site") == 0  # nothing until it is sent

    box = draft.bounding_box()  # pressed just after its last word: the caret lands there
    page.mouse.click(box["x"] + box["width"] - 1, box["y"] + box["height"] / 2)
    edit = page.get_by_test_id("dictation-draft-edit")
    expect(edit).to_be_focused()
    assert edit.evaluate("el => el.selectionStart") == len("Find the three slowest pages on the site")
    edit.type(" this week")
    edit.press("Enter")
    expect(page.get_by_test_id("dictation")).to_have_count(0)
    # the overlay holds what matters most (no model is connected here); the task is where it sits
    expect(page.get_by_test_id("hud-top")).to_have_text("Connect a model")
    page.get_by_test_id("flight-more").click()
    expect(page.get_by_test_id("in-flight").locator("[data-task-id]").filter(has_text="Find the three slowest pages")).to_be_visible()
    expect(page.get_by_test_id("task-drawer")).to_have_count(0)
    assert eventually(lambda: described("Find the three slowest pages on the site this week") == 1)

    say(page, "order more cable ties")
    expect(draft).to_have_text("Order more cable ties")
    page.get_by_test_id("dictation-discard").click()
    expect(page.get_by_test_id("dictation")).to_have_count(0)
    page.get_by_test_id("toast").filter(has_text="Discarded").get_by_role("button", name="Undo").click()
    expect(draft).to_have_text("Order more cable ties")
    page.get_by_test_id("dictation-discard").click()
    assert described("Order more cable ties") == 0


WIN_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def test_a_link_brings_the_app_to_another_computer(browser, stack: Stack):
    """Another device → a link. Opened on a Windows PC (signed out, on the network), it offers
    the Windows app; Download gets it with the tie in its file's name, and nothing is done on
    the computer that made it: that one is only told, with Remove. The PC's browser stays
    signed out; the link then says it was already used. A link for someone else brings in a
    new member by the name they give; Remove signs them out."""
    from urllib.parse import unquote, urlsplit

    from backend import desktop_app

    builds = stack.data_dir / "apps" / "windows"
    builds.mkdir(parents=True, exist_ok=True)
    (builds / "second-self-setup.exe").write_bytes(b"MZ the same signed bytes")
    me = browser.new_context(viewport={"width": 1400, "height": 900}, reduced_motion="reduce",
                             permissions=["clipboard-read", "clipboard-write"])  # fmt: skip
    me.set_default_timeout(15_000)

    def copied(row) -> str:
        """The link a row gives: the one press, then what was copied."""
        row.get_by_test_id("device-link-copy").click()
        return pa.evaluate("navigator.clipboard.readText()")

    # this server as one with a network address (PUBLIC_URL_ADDRESS)
    me.route("**/api/auth/address", lambda r: r.fulfill(json={
        "address": "http://192.168.1.20:5173", "place": "network",
        "open_at": "http://192.168.1.20:5173", "can_change": False}))  # fmt: skip
    api_call = lambda url: urlsplit(url).path.startswith("/api/")  # noqa: E731 (never the page's own modules)

    def computer(address: str, **kw):
        """A computer on the network: its calls reach the server with its own address (the dev
        proxy names the browser's own peer, so they go straight to the API)."""
        ctx = browser.new_context(viewport={"width": 1400, "height": 900}, reduced_motion="reduce",
                                  user_agent=WIN_UA, accept_downloads=True, **kw)  # fmt: skip
        ctx.set_default_timeout(15_000)

        def via(route):
            headers = {**route.request.headers, "x-forwarded-for": address}
            route.fulfill(response=route.fetch(url=f"{stack.api}{urlsplit(route.request.url).path}", headers=headers))

        ctx.route(api_call, via)
        return ctx

    opened: list = []
    try:
        pa = me.new_page()
        pa.goto(f"{stack.web}/")
        new_workspace(pa)
        pa.get_by_test_id("onb-name").fill("Dee Park")
        pa.get_by_test_id("onb-workspace").fill("Park Joinery")
        pa.get_by_test_id("onb-next").click()
        expect(pa.get_by_test_id("home")).to_be_visible()
        # Settings → Another device: opened, the link (no code to type, nothing to accept here)
        pa.goto(f"{stack.web}/settings")
        pa.get_by_test_id("join-device").get_by_test_id("row-title").click()
        link = copied(pa.get_by_test_id("join-device"))
        assert re.fullmatch(r"http://192\.168\.1\.20:5173/get#[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}", link), link
        tid = stack.db.value("SELECT tenant_id FROM users WHERE name = 'Dee Park'")
        code = link.split("#")[1]

        pc = computer("192.168.1.30")
        opened.append(pc)
        pb = pc.new_page()
        pb.goto(f"{stack.web}/get#{code}")
        expect(pb.get_by_test_id("get-choose")).to_contain_text("The app for this Windows")
        expect(pb.get_by_test_id("get")).to_contain_text("Park Joinery")
        with pb.expect_download(timeout=20_000) as got:
            pb.get_by_test_id("get-download").click()  # the one press, and nothing on the other computer
        name = got.value.suggested_filename
        blob = re.search(r"\[([a-z2-7]+)\]", unquote(name))
        assert blob and name.endswith(".exe"), name
        secret, _ = desktop_app.read_blob(blob.group(1))
        tie = stack.db.one("SELECT * FROM app_ties WHERE tenant_id = %s", tid)
        assert tie["kind"] == "windows" and str(tie["address"]) == "192.168.1.30" and tie["used_at"] is None
        assert secret not in str(tie)
        expect(pb.get_by_test_id("get-done")).to_have_attribute("data-state", "done")
        expect(pb.get_by_test_id("get-windows")).to_be_visible()  # the one thing left to do, on Windows
        assert not [c for c in pc.cookies() if c["name"] == "sn_session"]  # the browser never signed in
        # the maker is told, as a fact with Remove, in the one overlay (the panel is still open)
        expect(pa.get_by_text("Your Windows PC has the app")).to_be_visible(timeout=20_000)
        # used once: opened again elsewhere it says so
        again = computer("192.168.1.31")
        opened.append(again)
        po = again.new_page()
        po.goto(f"{stack.web}/get#{code}")
        expect(po.get_by_test_id("get-gone")).to_have_text("This link was already used")

        # someone else: a new member, by the name they give
        pa.get_by_test_id("set-tab-people").click()
        pa.get_by_test_id("invite").get_by_test_id("row-title").click()
        invite = pa.get_by_test_id("invite")
        expect(invite.get_by_test_id("device-link-life")).to_have_text("Once, within 7 days")
        code2 = copied(invite).split("#")[1]
        guest = computer("192.168.1.33")
        opened.append(guest)
        pg = guest.new_page()
        pg.goto(f"{stack.web}/get#{code2}")
        expect(pg.get_by_test_id("get-choose")).to_contain_text("Join")
        expect(pg.get_by_test_id("get")).to_contain_text("Park Joinery")
        expect(pg.get_by_test_id("get-continue")).to_be_disabled()  # the name, first
        pg.get_by_test_id("get-name").fill("Sam Reyes")
        pg.get_by_test_id("get-continue").click()
        expect(pg.get_by_test_id("home")).to_be_visible(timeout=20_000)
        new = stack.db.one("SELECT id, role FROM users WHERE name = 'Sam Reyes'")
        assert new["role"] == "member"
        expect(pa.get_by_text("Sam Reyes joined")).to_be_visible(timeout=20_000)
        pa.get_by_role("button", name="Remove").click()
        expect(pa.get_by_text("Sam Reyes can’t get in now")).to_be_visible()
        assert stack.db.value("SELECT count(*) FROM app_ties WHERE user_id = %s AND expires_at > now()", new["id"]) == 0
    finally:
        me.close()
        for c in opened:
            c.close()


def test_where_it_runs_says_who_can_open_it_and_offers_the_network_where_it_can(browser, stack: Stack):
    """Settings → Devices leads with where it runs, as who can open it: here (the dev stack:
    the API on loopback behind the web server) only this computer, with no switch it cannot
    make, and no path, version or address. Where the server can switch (``make start``), the
    owner at this computer gets This computer / This network right there, with what the
    chosen one means; Another device still opens to its link and says it opens only here."""
    ctx = browser.new_context(viewport={"width": 1280, "height": 860}, reduced_motion="reduce")
    ctx.set_default_timeout(15_000)
    try:
        pa = ctx.new_page()
        pa.goto(f"{stack.web}/")
        new_workspace(pa)
        pa.get_by_test_id("onb-name").fill("Ivo Brandt")
        pa.get_by_test_id("onb-workspace").fill("Brandt Frames")
        pa.get_by_test_id("onb-next").click()
        expect(pa.get_by_test_id("home")).to_be_visible()
        pa.goto(f"{stack.web}/settings")
        where = pa.get_by_test_id("set-devices").get_by_test_id("where-it-runs")
        expect(where.get_by_test_id("reach-said")).to_have_text("Only this computer can open it")
        expect(pa.get_by_test_id("reach-network")).to_have_count(0)
        main = pa.get_by_test_id("settings-main")
        for technical in ("/", "localhost", "127.0.0.1", ":8000", "http"):
            expect(main).not_to_contain_text(technical)
        # the tabs lead to the rest of Settings and back
        pa.get_by_test_id("set-tab-packs").click()
        expect(pa.get_by_test_id("packs-page")).to_be_visible()
        pa.get_by_test_id("set-tab-").click()
        # a server that can switch: the lead offers the choice (the answers stand in)
        place = {"now": "computer"}

        def answer(r):
            if r.request.method == "POST":
                place["now"] = r.request.post_data_json["place"]
            net = place["now"] == "network"
            at = "http://studio.local:8000" if net else None
            r.fulfill(json={"address": at or "http://localhost:8000", "place": place["now"], "open_at": at, "can_change": True})

        pa.route("**/api/auth/address", answer)
        pa.route("**/api/auth/reach", answer)
        pa.reload()
        device = pa.get_by_test_id("join-device")
        expect(device).to_have_count(0)  # no link while no other device could use one
        expect(where.get_by_test_id("reach-said")).to_have_text("Runs on")
        pa.get_by_test_id("reach-network").click()
        device.get_by_test_id("row-title").click()
        expect(device.get_by_test_id("device-link")).to_be_visible()
    finally:
        ctx.close()
