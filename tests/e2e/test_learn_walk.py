"""The owner's walk through learning a chore from one of his own sessions, in a
real browser on the real stack (fake model): read a session, press Learn from
this, see his result beside each time the agent tried it again, send it back
with his own words and see the next version follow them, accept (and take it
back with the toast's Undo), then see a task that used it say so."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("playwright")

from playwright.sync_api import Page, expect  # noqa: E402

from .stack import Api, Stack, eventually  # noqa: E402

pytestmark = pytest.mark.e2e

REQUEST = (
    "Write the release notes for 2.4 from the changelog below. People read these in the app, so keep it short.\n\n"
    "- New: Export invoices as CSV from the invoice list\n- Fixed: Totals rounded twice on multi-currency invoices\n"
    "- Upgrade: Run the database migration before starting 2.4\n- Internal: Bumped the test runner"
)
RESULT = (
    "# What's new in 2.4\n\n## New\n- Export invoices as CSV straight from the invoice list.\n\n"
    "## Fixed\n- Totals on multi-currency invoices are no longer rounded twice.\n\n"
    "## Before you upgrade\n- Run the database migration before starting 2.4."
)
WORDS = "Put the Before you upgrade part first, people skip the bottom."


def _session() -> str:
    said = [("user", REQUEST), ("assistant", "# 2.4\n- CSV export\n- Totals fix\n- Migration\n- Test runner"),
            ("user", "Leave out internal changes, nobody using the app cares."), ("assistant", RESULT)]  # fmt: skip
    return "\n".join(json.dumps({
        "type": role, "sessionId": "e2e-release", "cwd": "/Users/mara/work/releases",
        "timestamp": f"2026-11-20T09:0{i}:00Z",
        "message": {"role": role, "content": text if role == "user" else [{"type": "text", "text": text}]},
    }) for i, (role, text) in enumerate(said))  # fmt: skip


def test_learn_from_a_session_compare_send_back_accept_and_see_it_used(page: Page, stack: Stack, api: Api):
    assert page.request.post(f"{stack.web}/api/auth/signup",
                             data={"name": "Mara", "email": "mara@learn.test", "org_name": "Learn"}).ok  # fmt: skip
    api.post("/onboarding/reveal")
    api.post("/files/agent-sessions", {"files": [_session()]})

    # Read the session; one press learns from it.
    page.goto(f"{stack.web}/files")
    project = page.get_by_test_id("session-project-open").filter(has_text="releases")
    expect(project).to_be_visible()
    if project.get_attribute("aria-expanded") != "true":  # a computer's only project opens by itself
        project.click()
    page.get_by_test_id("brought-session").first.click()
    page.get_by_test_id("learn-from").click()
    expect(page.get_by_test_id("learn-from-open")).to_be_visible()
    api.tick_until_idle(60)

    # It opens in place where what was learned is kept: each try shown as itself, his own
    # result one press away, and the decision.
    page.get_by_test_id("learn-from-open").click()
    sheet = page.locator("[data-testid=learn-item][data-open]")
    lid = sheet.get_attribute("data-learn-id")
    expect(sheet).to_have_attribute("data-status", "waiting")
    expect(sheet.get_by_test_id("learn-try").first).to_contain_text("Before you upgrade")
    expect(sheet.get_by_test_id("learn-verdict").first).to_have_text("Same as yours")
    yours = sheet.get_by_test_id("learn-yours")
    yours.get_by_test_id("row-title").click()
    expect(yours).to_contain_text("straight from the invoice list")
    versions = sheet.locator("[data-testid^=learn-version-]")
    expect(versions).to_have_count(2)
    versions.first.click()  # the first version's tries differed: said where
    expect(sheet.get_by_test_id("learn-divergence").first).to_contain_text("Before you upgrade")
    body = sheet.inner_text().lower()
    for word in ("distill", "teacher", "student", "trial", "verdict", "on-policy"):
        assert word not in body, word

    # Send back with his own words: the next version follows them.
    sheet.get_by_test_id("learn-words").fill(WORDS)
    sheet.get_by_test_id("learn-send").click()
    assert eventually(lambda: stack.db.one("SELECT 1 FROM distillations WHERE status = 'working'"))
    api.tick_until_idle(60)
    expect(versions).to_have_count(3)
    expect(sheet.get_by_test_id("learn-change")).to_contain_text(WORDS)
    out = sheet.get_by_test_id("learn-try").first
    expect(out).to_contain_text("Before you upgrade")
    text = out.inner_text()
    assert text.index("Before you upgrade") < text.index("New")

    # Accept; the toast takes it back; accept again.
    sheet.get_by_test_id("learn-accept").last.click()
    expect(sheet).to_have_attribute("data-status", "accepted")
    page.get_by_test_id("toast").filter(has_text="Accepted").get_by_role("button", name="Undo").click()
    expect(sheet).to_have_attribute("data-status", "waiting")
    sheet.get_by_test_id("learn-accept").last.click()
    expect(sheet).to_have_attribute("data-status", "accepted")
    card = page.locator(f"[data-learn-id='{lid}']")
    card.get_by_test_id("row-title").first.click()  # put it away
    expect(card).not_to_have_attribute("data-open", "true")
    card.get_by_test_id("row-title").first.click()  # what it produces, opened again
    expect(card.get_by_test_id("learn-try").first).to_contain_text("Before you upgrade")

    # Matching work gets it, and the task says so.
    inbox = stack.db.one("SELECT id FROM projects WHERE is_inbox AND tenant_id = (SELECT tenant_id FROM users WHERE email = 'mara@learn.test')")
    t = api.post("/tasks", {"project_id": str(inbox["id"]), "title": "Release notes for 2.5", "kind": "chore",
                            "spec": {"instructions": "Release notes for 2.5:\n- New: Dark mode\n- Fixed: Slow search"}})  # fmt: skip
    api.tick_until_idle()
    assert eventually(lambda: stack.db.one("SELECT 1 FROM checkpoints WHERE task_id = %s AND summary LIKE 'Used: %%'", t["id"]))
    page.reload()
    expect(card).to_contain_text("Used on")
