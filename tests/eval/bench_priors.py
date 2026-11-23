"""Priors bench: does a compiled prior help, hurt, and what does it cost?

Three numbers, the baseline every later change is measured against:

* **lift** — ``lift`` cases that FAIL without priors and PASS with them.
* **harm** — ``clean`` cases (the prior is irrelevant to them) that PASS without
  priors and FAIL with them.
* **token overhead** — mean estimated tokens of the rendered prior block.

Each case gets a fresh tenant; its history is replayed through the real feed
(``priors.record_resolution`` on real proposals), compiled by ``priors_ai`` and
then used the way the planner uses priors: the soft block is rendered into the
system prompt (``render_soft``) and hard priors are applied to the tool args in
code (``resolve``).

Model:
* default — a deterministic stand-in that reads the rendered block (fake
  provider, app ``priors_bench``), or a recorded response from
  ``samples/priors_recorded.json`` when one exists for the exact prompt;
* ``RUN_EVALS=1`` — a real OpenAI-compatible endpoint from ``EVAL_LLM_BASE_URL``
  / ``EVAL_LLM_API_KEY`` / ``EVAL_LLM_MODEL`` (falls back to ``LLM_*``); billable.
  ``RECORD_EVALS=1`` additionally saves the responses for later replay.

Run: ``uv run pytest -m eval tests/eval -s``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path

import pytest

from backend import db, engine, priors
from backend.llm import FakeProvider, FakeRequest, estimate_tokens, parse_json, register_fake
from backend.priors_ai import agent

pytestmark = pytest.mark.eval

HERE = Path(__file__).parent
CASES = json.loads((HERE / "samples" / "priors_cases.json").read_text())["cases"]
RECORDED = HERE / "samples" / "priors_recorded.json"
APP = "priors_bench"
FACETS = ["media", "style", "research", "notes"]

SYSTEM = (
    "Turn the request into exactly one tool call. Tools: media.transcode(input, height, "
    "format, crf), research.fetch(url), notes.create(title, body, tone). Defaults: height "
    "1080, format mp4, tone neutral, url https://example.org. "
    'Reply with JSON only: {"tool": "...", "args": {...}}.'
)


# --- the stand-in model ---------------------------------------------------------


def stand_in(req: FakeRequest) -> dict:
    """Deterministic: picks a tool by keyword, uses defaults, and follows the
    rendered prior block (learned values and correction diffs) when present."""
    user, system = req.last_user.lower(), req.system
    if any(w in user for w in ("video", "clip", "footage")):
        args = {"input": "clip.mp4", "height": 1080, "format": "mp4"}
        for arg in ("height", "format", "crf"):
            m = re.search(rf"transcode\.{arg}: \S+ → (\S+) \(", system)
            if m:
                args[arg] = int(m.group(1)) if m.group(1).isdigit() else m.group(1)
        return {"tool": "media.transcode", "args": args}
    if "research" in user or "look up" in user:
        return {"tool": "research.fetch", "args": {"url": "https://example.org"}}
    tone = "neutral"
    m = re.search(r"Writing tone: (\w+)", system)
    if m:
        tone = m.group(1)
    return {"tool": "notes.create", "args": {"title": req.last_user[:40], "tone": tone}}


register_fake(APP, stand_in)


class Model:
    def __init__(self):
        self.real = os.environ.get("RUN_EVALS") == "1"
        self.record = self.real and os.environ.get("RECORD_EVALS") == "1"
        self.recorded = json.loads(RECORDED.read_text()) if RECORDED.exists() else {}
        self.source = "real" if self.real else "fake"
        if self.real:
            from backend.llm import OpenAICompatProvider  # noqa: PLC0415

            env = os.environ.get
            self.provider = OpenAICompatProvider(
                APP,
                model=env("EVAL_LLM_MODEL") or env("LLM_MODEL", ""),
                base_url=env("EVAL_LLM_BASE_URL") or env("LLM_BASE_URL", ""),
                api_key=env("EVAL_LLM_API_KEY") or env("LLM_API_KEY", ""),
            )
        else:
            self.provider = FakeProvider(APP)

    def __call__(self, system: str, user: str) -> dict:
        key = hashlib.sha256(f"{system}\n---\n{user}".encode()).hexdigest()[:24]
        if not self.real and key in self.recorded:
            self.source = "recorded"
            return parse_json(self.recorded[key]) or {}
        result = self.provider.complete(system, user, json_schema={"type": "object"}, max_tokens=300)
        if self.record:
            self.recorded[key] = result.text
            RECORDED.write_text(json.dumps(self.recorded, indent=2, sort_keys=True))
        return result.data if isinstance(result.data, dict) else (parse_json(result.text) or {})


# --- replaying history through the real feed --------------------------------------


def seed(session, case) -> None:
    for h in case.get("history", []):
        for _ in range(h["times"]):
            with db.tenant_conn(session) as conn:
                task = {
                    "title": "Process clip",
                    "kind": "ops",
                    "spec": {"tool": h["tool"], "args": {"input": "clip.mp4", h["arg"]: h["from"]}},
                }
                final = json.loads(json.dumps(task))
                final["spec"]["args"][h["arg"]] = h["to"]
                p = engine.create_proposal(
                    conn,
                    kind="plan",
                    title="Plan",
                    payload={"milestones": [{"name": "M", "tasks": [task]}]},
                )
                priors.record_resolution(
                    conn,
                    proposal=p,
                    decision="accept",
                    final_payload={"milestones": [{"name": "M", "tasks": [final]}]},
                    session=session,
                )
    with db.tenant_conn(session) as conn:
        if case.get("onboarding"):
            db.execute(
                conn,
                "UPDATE tenants SET onboarding = %s",
                ({"answers": {"identity": {"what_you_do": case["onboarding"]}}},),
            )
        agent.compile(conn, session, reason="manual")


def apply_hard(conn, call: dict) -> dict:
    """What the planner does in code: hard priors override tool args."""
    tool, args = call.get("tool"), dict(call.get("args") or {})
    if isinstance(tool, str) and "." in tool:
        pack, name = tool.split(".", 1)
        for r in priors.resolve_all(conn, pack):
            if r.mode == "hard" and r.field.startswith(f"{name}."):
                args[r.field.split(".", 1)[1]] = r.value
    return {"tool": tool, "args": args}


def passes(call: dict, expect: dict) -> bool:
    if call.get("tool") != expect["tool"]:
        return False
    args = call.get("args") or {}
    return all(args.get(k) == v for k, v in expect["args"].items())


def run_case(session, case, model: Model) -> dict:
    seed(session, case)
    with db.tenant_conn(session) as conn:
        block, used = priors.render_soft(conn, FACETS, token_budget=400)
        baseline = model(SYSTEM, case["request"])
        system = f"{SYSTEM}\n\n{block}" if block else SYSTEM
        primed = apply_hard(conn, model(system, case["request"]))
    return {
        "id": case["id"],
        "kind": case["kind"],
        "base": passes(baseline, case["expect"]),
        "prior": passes(primed, case["expect"]),
        "tokens": estimate_tokens(block) if block else 0,
        "used": len(used),
    }


def test_priors_bench(clean_db, make_tenant, capsys):
    model = Model()
    results = [run_case(make_tenant(f"Bench {uuid.uuid4().hex[:8]}"), c, model) for c in CASES]
    lift_cases = [r for r in results if r["kind"] == "lift"]
    clean_cases = [r for r in results if r["kind"] == "clean"]
    lift = sum(1 for r in lift_cases if not r["base"] and r["prior"])
    harm = sum(1 for r in clean_cases if r["base"] and not r["prior"])
    overhead = sum(r["tokens"] for r in results) / len(results)

    with capsys.disabled():
        print(f"\npriors bench ({model.source} model, {len(results)} cases)")
        print(f"{'case':<28}{'kind':<7}{'base':<6}{'prior':<7}{'tokens':>6}")
        for r in results:
            print(
                f"{r['id']:<28}{r['kind']:<7}{'PASS' if r['base'] else 'FAIL':<6}"
                f"{'PASS' if r['prior'] else 'FAIL':<7}{r['tokens']:>6}"
            )
        print(f"{'metric':<20}{'value':>10}")
        print(f"{'lift':<20}{f'{lift}/{len(lift_cases)}':>10}")
        print(f"{'harm':<20}{f'{harm}/{len(clean_cases)}':>10}")
        print(f"{'token overhead':<20}{overhead:>10.1f}")

    if model.source != "real":
        # The deterministic stand-in pins the pipeline: every lift case flips,
        # no clean case degrades, and the block stays well inside its budget.
        assert lift == len(lift_cases)
        assert harm == 0
        assert 0 < overhead <= 400
