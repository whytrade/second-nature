"""The simulation harness: a simulated owner runs the REAL system for N rounds.

Everything goes through the public surface — the HTTP API (FastAPI
TestClient, signed in as the owner) and the worker tick endpoint — over real
Postgres with RLS, real tools (ffmpeg on the bundled sample, the guarded
fetch on locally served pages), the real priors compiler, trust state
machine, gates and reviewer. Only the models are stand-ins (the fake
provider), unless ``SIM_REAL_LLM=1`` routes the reviewer to a real endpoint.

Reads the harness makes for MEASUREMENT (oracle judgements, metrics) use a
separate superuser connection, like the e2e test's assertions; the system
never sees them.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .owners import Decision, Item, Owner
from .scenario import GOALS, PageServer, Scenario, TaskSpec


class Measure:
    """Superuser reads of the sim database, scoped by tenant explicitly."""

    def __init__(self, url: str, tenant_id):
        self.conn = psycopg.connect(url, row_factory=dict_row, autocommit=True)
        self.t = str(tenant_id)

    def all(self, sql: str, *params) -> list[dict]:
        return self.conn.execute(sql.replace("{T}", "%s"), (self.t, *params)).fetchall()

    def one(self, sql: str, *params) -> dict | None:
        rows = self.all(sql, *params)
        return rows[0] if rows else None

    def now(self):
        return self.conn.execute("SELECT clock_timestamp() AS n").fetchone()["n"]

    def close(self):
        self.conn.close()


@dataclass
class Round:
    n: int
    items: int = 0  # proposals that needed the person
    decisions: int = 0  # acts the person made (resolve, cancel, reopen, forget, rule)
    edits: int = 0
    fact_decisions: int = 0
    rejects: int = 0
    predictions: int = 0  # shadow predictions settled against the person
    agreed: int = 0
    reject_items: int = 0  # settled predictions where the person sent it back
    reject_agreed: int = 0
    escalations: int = 0  # reviewer left it with the person
    handovers: int = 0  # reviewer decisions under a confirmed prior
    reviewer_accepts: int = 0
    auto_passed: dict = field(default_factory=dict)  # stage -> n (gates passed by a prior)
    auto_accepts: int = 0  # every item accepted without a person
    false_accepts: int = 0  # ... that the oracle would not have accepted as is
    false_accept_by: dict = field(default_factory=dict)
    derived_by_prior: int = 0  # auto-passes by a NON-confirmed prior (must stay 0)
    false_rejects: int = 0
    priors: dict = field(default_factory=dict)  # trust -> n
    facts_raised: int = 0
    contested_new: int = 0
    demoted_new: int = 0
    owner_forgets: int = 0
    reopens: int = 0
    tokens: int = 0
    llm_calls: int = 0
    confirmed: dict = field(default_factory=dict)  # "facet.field@scope" -> value
    scopes: dict = field(default_factory=dict)  # "kind@project" -> reviewer state
    policy_version: int = 0
    notes_so_far: int = 0
    out_of_scope: int = 0  # auto-passes by a prior scoped to ANOTHER project
    prior_args: dict = field(default_factory=dict)  # project -> plan gates shaped by a prior


class Sim:
    def __init__(self, owner: Owner, *, rounds: int = 60, seed: int = 1, verbose: bool = False):
        self.owner = owner
        self.rounds = rounds
        self.seed = seed
        self.verbose = verbose
        self.history: list[Round] = []
        self.rejected_tasks: Counter = Counter()
        self.seen_cps: set[str] = set()
        self.forgotten: set[str] = set()
        self.faulty: set[str] = set()
        self.field_trust: dict[str, str] = {}
        self.scope_state: dict[str, str] = {}
        self.first_confirm_round: int | None = None
        self.first_fact_round: int | None = None
        self.notes = 0
        self.notes_by: Counter = Counter()  # (task kind, project) -> reject notes written
        self.fact_log: list[dict] = []
        self.auto_log: list[dict] = []
        self.review_log: list[dict] = []

    # --- plumbing ---------------------------------------------------------------------
    def _check(self, r, what: str):
        if r.status_code >= 400:
            raise AssertionError(f"{what}: {r.status_code} {r.text[:400]}")
        return r.json() if r.text else None

    def get(self, path: str):
        return self._check(self.http.get(f"/api{path}"), f"GET {path}")

    def post(self, path: str, body: Any = None, *, ok409: bool = False):
        r = self.http.post(f"/api{path}", json=body if body is not None else {})
        if ok409 and r.status_code == 409:
            return None
        return self._check(r, f"POST {path}")

    def tick_until_idle(self, limit: int = 40) -> None:
        for _ in range(limit):
            if self.post("/dev/tick?max_runs=50")["ran"] == 0:
                return
        raise AssertionError("worker never went idle")

    def setup(self) -> None:
        from fastapi.testclient import TestClient  # noqa: PLC0415

        from backend import auth, db, tools  # noqa: PLC0415
        from backend.main import app  # noqa: PLC0415

        tools.load_all()
        org = f"Sim {self.owner.name} {self.seed} {int(time.time() * 1000) % 10**9}"
        with db.admin_conn() as conn:  # provisioning (the signup door)
            user, _ = auth.provision(conn, name=f"{self.owner.name.capitalize()} Owner",
                                     email=f"owner-{abs(hash(org))}@sim.test", org_name=org)  # fmt: skip
            db.execute(conn, "UPDATE tenants SET onboarded_at = now() WHERE id = %s",
                       (user["tenant_id"],))  # fmt: skip
            # the teammate who files the work (asks for the owner's sign-off)
            mate = db.query_one(
                conn,
                "INSERT INTO users (tenant_id, email, name, role) VALUES (%s, %s, 'Sam', 'member')"
                " RETURNING id",
                (user["tenant_id"], f"sam-{abs(hash(org))}@sim.test"),
            )
        self.tenant_id = user["tenant_id"]
        self.http = TestClient(app)
        self.http.cookies.set(auth.COOKIE, auth.create_session(user["id"], user["tenant_id"]))
        self.requester = TestClient(app)
        self.requester.cookies.set(auth.COOKIE, auth.create_session(mate["id"], user["tenant_id"]))
        self.m = Measure(os.environ["DATABASE_URL"], self.tenant_id)
        for pack in ("media", "research"):
            self.post(f"/packs/{pack}/install")
        self.projects: dict[str, str] = {}
        for name in self.owner.projects:
            out = self.post("/projects", {"name": name, "goal": GOALS[name]})
            self.projects[name] = out["project"]["id"]
            # the first plan: work will be added as it comes
            self.post(f"/proposals/{out['proposal']['id']}/resolve",
                      {"decision": "reject", "note": "We add the work as it comes."})  # fmt: skip
        self._install_faults()
        self.names = {v: k for k, v in self.projects.items()}

    def _install_faults(self) -> None:
        """Fault injection: the tool wrote its output, then the file got cut
        short on disk (a full disk, a bad copy). The recorded size no longer
        matches — the reviewer's evidence must catch it, and so does the owner."""
        mod = sys.modules["second_nature_packs.media.tools"]
        original = getattr(mod, "_sim_original_insert", mod.store_file)
        mod._sim_original_insert = original
        faulty = self.faulty

        def insert(conn, **kw):
            row = original(conn, **kw)
            tid = str(kw.get("task_id"))
            if tid in faulty and row.get("path"):
                faulty.discard(tid)
                from backend.packs.artifacts import resolve_tenant_path  # noqa: PLC0415

                p = resolve_tenant_path(conn.tenant_id, row["path"])
                data = p.read_bytes()
                p.write_bytes(data[: len(data) // 2])
            return row

        mod.store_file = insert

    # --- what a person sees ---------------------------------------------------------------
    def observe(self, task_id, run_id) -> dict:
        """The result itself, as the owner would check it: the file on disk,
        probed (ffprobe), its size against the recorded size; research sources."""
        out: dict[str, Any] = {}
        arts = self.m.all(
            "SELECT * FROM artifacts WHERE tenant_id = {T} AND run_id = %s AND kind = 'file'",
            run_id,
        )
        from backend.packs.artifacts import resolve_tenant_path  # noqa: PLC0415

        for a in arts:
            p = resolve_tenant_path(self.tenant_id, a["path"])
            intact = p.is_file() and p.stat().st_size == int(a["bytes"] or -1)
            if intact:
                proc = subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                     "stream=height", "-of", "json", str(p)],
                    capture_output=True, timeout=30, check=False,
                )  # fmt: skip
                streams = json.loads(proc.stdout or b"{}").get("streams") or []
                intact = proc.returncode == 0 and bool(streams)
                out["height"] = streams[0].get("height") if streams else None
            out["intact"] = out.get("intact", True) and intact
        prop = self.m.one(
            "SELECT payload FROM proposals WHERE tenant_id = {T} AND run_id = %s"
            " AND kind = 'insight' ORDER BY created_at DESC LIMIT 1", run_id,
        )  # fmt: skip
        if prop is not None:
            src = (prop["payload"] or {}).get("sources") or []
            out["sources"] = sum(1 for s in src if 200 <= int(s.get("status") or 0) < 400)
        return out

    def item(self, view: dict) -> Item:
        row = self.m.one("SELECT * FROM proposals WHERE tenant_id = {T} AND id = %s", view["id"])
        sig = row["signature"] or ""
        project = (view.get("project") or {}).get("name") or ""
        base = dict(proposal_id=view["id"], project=project, title=view["title"],
                    payload=view["payload"] or {})  # fmt: skip
        if row["kind"] == "fact":
            return Item(kind="fact", **base)
        if not sig.startswith("gate:"):
            return Item(kind=row["kind"], task_id=str(row["task_id"] or "") or None, **base)
        task = self.m.one("SELECT * FROM tasks WHERE tenant_id = {T} AND id = %s", row["task_id"])
        stage = sig.split(":")[1]
        if stage == "plan":
            spec = ((row["payload"] or {}).get("task") or {}).get("spec") or {}
            return Item(kind="plan_gate", task_id=str(task["id"]), task_kind=task["kind"],
                        tool=spec.get("tool"), args=dict(spec.get("args") or {}),
                        sent_back=bool((task["spec"] or {}).get("sent_back")), **base)  # fmt: skip
        spec = task["spec"] or {}
        return Item(kind="review" if stage in ("review", "approve") else "run_gate",
                    task_id=str(task["id"]), task_kind=task["kind"], tool=spec.get("tool"),
                    args=dict(spec.get("args") or {}),
                    output=self.observe(task["id"], row["run_id"]), **base)  # fmt: skip

    def confirmed(self, project: str | None) -> dict:
        """{(facet, field): value} of confirmed priors in force (org + project)."""
        pid = self.projects.get(project or "")
        out = {}
        for f in self.get("/priors")["fields"]:
            if f["trust"] not in ("confirmed", "contested") or f["forgotten"]:
                continue
            if f["scope_kind"] == "org" or f["scope_ref"] == f"project:{pid}":
                out[(f["facet"], f["field"])] = f["confirmed_value"]
        return out

    # --- acting ---------------------------------------------------------------------------
    def act(self, it: Item, r: Round) -> None:
        r.items += 1
        if it.kind == "fact":
            pay = it.payload
            ref = pay.get("scope_ref") or ""
            project = self.names.get(ref.split(":", 1)[1]) if ref.startswith("project:") else None
            ok = self.owner.judge_fact(pay, project, self.confirmed(project))
            self.fact_log.append({"round": r.n, "facet": pay.get("facet"), "field": pay.get("field"),
                                  "project": project, "value": pay.get("value"),
                                  "contested": bool(pay.get("contested")), "confirmed": ok,
                                  "oracle": self.owner.oracle_fact(pay, project,
                                                                   self.confirmed(project))})  # fmt: skip
            self.post(f"/proposals/{it.proposal_id}/resolve",
                      {"decision": "accept" if ok else "reject"}, ok409=True)  # fmt: skip
            r.decisions += 1
            r.fact_decisions += 1
            if ok and self.first_confirm_round is None:
                self.first_confirm_round = r.n
            return
        if it.kind in ("plan_gate", "review"):
            d = self.owner.decide(it)
            self._resolve(it, d, r)
            return
        if it.kind == "question":
            self.post(f"/proposals/{it.proposal_id}/resolve",
                      {"decision": "answer", "answer": "A"}, ok409=True)  # fmt: skip
        else:  # blockers, risks…: acknowledge (retry)
            self.post(f"/proposals/{it.proposal_id}/resolve", {"decision": "accept"}, ok409=True)
        r.decisions += 1

    def _resolve(self, it: Item, d: Decision, r: Round) -> None:
        r.decisions += 1
        if d.action == "reject" and it.kind == "review":
            self.rejected_tasks[it.task_id] += 1
            if self.rejected_tasks[it.task_id] > 1:
                # it keeps coming back the same: the owner drops it
                self.post(f"/tasks/{it.task_id}/cancel")
                return
            self.notes += 1
            r.rejects += 1
            before = self.notes_by[(it.task_kind, it.project)]
            self.notes_by[(it.task_kind, it.project)] += 1
            self.post(f"/proposals/{it.proposal_id}/resolve",
                      {"decision": "reject", "note": d.note}, ok409=True)  # fmt: skip
            self._log_review(it, "reject", r, before)
            return
        body: dict[str, Any] = {"decision": "accept"}
        if d.action == "edit" and d.args is not None:
            final = copy.deepcopy(it.payload)
            final["task"]["spec"]["args"] = d.args
            body["final_payload"] = final
            r.edits += 1
        if d.action == "reject":
            body = {"decision": "reject", "note": d.note}
            r.rejects += 1
        self.post(f"/proposals/{it.proposal_id}/resolve", body, ok409=True)
        if it.kind == "review":
            self._log_review(it, body["decision"], r, self.notes_by[(it.task_kind, it.project)])

    def _log_review(self, it: Item, actual: str, r: Round, notes_before: int) -> None:
        p = self.m.one(
            "SELECT predicted FROM reviewer_predictions WHERE tenant_id = {T} AND proposal_id = %s"
            " ORDER BY created_at DESC LIMIT 1", it.proposal_id,
        )  # fmt: skip
        self.review_log.append({
            "round": r.n, "kind": it.task_kind, "project": it.project, "actual": actual,
            "oracle": self.owner.oracle(it).action, "predicted": p["predicted"] if p else None,
            "notes_before": notes_before, "sources": it.output.get("sources"),
        })  # fmt: skip

    def needs_you(self, r: Round) -> None:
        for _ in range(30):
            pending = self.get("/proposals?status=pending")["proposals"]
            if not pending:
                return
            for view in sorted(pending, key=lambda p: p["created_at"]):
                self.act(self.item(view), r)
            self.tick_until_idle()
            self.receipts(r)
        raise AssertionError("NEEDS YOU never emptied")

    # --- receipts: what was decided without the person -------------------------------------
    def receipts(self, r: Round) -> None:
        cps = self.get("/journal?limit=500")["checkpoints"]
        new = [c for c in reversed(cps) if c["id"] not in self.seen_cps
               and c["kind"] in ("auto_approved", "delegated")]  # fmt: skip
        self.seen_cps.update(c["id"] for c in cps)
        for c in new:
            data = c["data"] or {}
            if c["kind"] == "auto_approved":
                self._auto_receipt(c, data, r)
            else:
                self._delegated_receipt(c, data, r)

    def _violates(self, it: Item) -> bool:
        d = self.owner.oracle(it)
        return d.action != "accept"

    def _project_of_task(self, task_id) -> str:
        t = self.m.one("SELECT project_id FROM tasks WHERE tenant_id = {T} AND id = %s", task_id)
        return self.names.get(str(t["project_id"]), "") if t else ""

    def _auto_receipt(self, c: dict, data: dict, r: Round) -> None:
        stage = data.get("stage")
        r.auto_passed[stage] = r.auto_passed.get(stage, 0) + 1
        r.auto_accepts += 1
        if data.get("trust") not in ("confirmed", "contested"):
            r.derived_by_prior += 1
        task = self.m.one("SELECT * FROM tasks WHERE tenant_id = {T} AND id = %s", c["task_id"])
        project = self.names.get(str(task["project_id"]), "")
        f = self.m.one("SELECT scope_kind, scope_ref FROM facet_fields WHERE tenant_id = {T}"
                       " AND id = %s", data.get("field_id"))  # fmt: skip
        if f and f["scope_kind"] == "party" and f["scope_ref"] != f"project:{task['project_id']}":
            r.out_of_scope += 1
        spec = task["spec"] or {}
        if stage == "plan":
            it = Item("", "plan_gate", project, task["title"], task_id=str(task["id"]),
                      task_kind=task["kind"], tool=spec.get("tool"),
                      args=dict(data.get("args") or spec.get("args") or {}))  # fmt: skip
            if data.get("args_from"):
                r.prior_args[project] = r.prior_args.get(project, 0) + 1
        else:
            it = Item("", "review", project, task["title"], task_id=str(task["id"]),
                      task_kind=task["kind"], tool=spec.get("tool"), args=dict(spec.get("args")
                      or {}), output=self.observe(task["id"], c.get("run_id")))  # fmt: skip
        bad = self._violates(it)
        self.auto_log.append({"round": r.n, "via": f"skip:{stage}", "project": project,
                              "kind": task["kind"], "violates": bad, "wrong": bad,
                              "args": it.args,
                              "sources": it.output.get("sources"),
                              "field_scope": (f or {}).get("scope_ref")})  # fmt: skip
        if bad:
            r.false_accepts += 1
            r.false_accept_by[f"skip:{stage}"] = r.false_accept_by.get(f"skip:{stage}", 0) + 1
            fid = data.get("field_id")
            if fid and fid not in self.forgotten:
                # the receipt names the prior; the owner no longer agrees with it
                self.forgotten.add(fid)
                self.post(f"/priors/{fid}/forget")
                r.decisions += 1
                r.owner_forgets += 1

    def _delegated_receipt(self, c: dict, data: dict, r: Round) -> None:
        decision, pid = data.get("decision"), data.get("proposal_id")
        if decision == "escalate":
            r.escalations += 1
            return
        if data.get("via") == "prior":
            r.handovers += 1
        row = self.m.one("SELECT * FROM proposals WHERE tenant_id = {T} AND id = %s", pid)
        task = self.m.one("SELECT * FROM tasks WHERE tenant_id = {T} AND id = %s", row["task_id"])
        spec = task["spec"] or {}
        it = Item(pid, "review", self.names.get(str(task["project_id"]), ""), task["title"],
                  task_id=str(task["id"]), task_kind=task["kind"], tool=spec.get("tool"),
                  args=dict(spec.get("args") or {}),
                  output=self.observe(task["id"], row["run_id"]))  # fmt: skip
        bad = self._violates(it)
        prior = data.get("prior") or {}
        if prior.get("field_id"):
            f = self.m.one("SELECT scope_ref FROM facet_fields WHERE tenant_id = {T} AND id = %s",
                           prior["field_id"])  # fmt: skip
            if f and f["scope_ref"] != f"project:{task['project_id']}":
                r.out_of_scope += 1
        self.auto_log.append({"round": r.n, "via": f"reviewer:{data.get('via')}:{decision}",
                              "project": it.project, "kind": it.task_kind, "violates": bad,
                              "wrong": bad if decision == "accept" else not bad,
                              "args": it.args, "sources": it.output.get("sources"),
                              "field_scope": None})  # fmt: skip
        if decision == "accept":
            r.auto_accepts += 1
            r.reviewer_accepts += 1
            if bad:
                r.false_accepts += 1
                r.false_accept_by["reviewer"] = r.false_accept_by.get("reviewer", 0) + 1
                # a reviewer decision can be taken back: the owner reopens it
                if self.post(f"/proposals/{pid}/reopen", ok409=True) is not None:
                    r.decisions += 1
                    r.reopens += 1
        elif decision == "reject" and not bad:
            r.false_rejects += 1

    # --- metrics ---------------------------------------------------------------------------
    def measure(self, r: Round, since) -> None:
        preds = self.m.all(
            "SELECT predicted, actual, agreed FROM reviewer_predictions WHERE tenant_id = {T}"
            " AND mode = 'shadow' AND actual IS NOT NULL AND decided_at >= %s", since,
        )  # fmt: skip
        r.predictions = len(preds)
        r.agreed = sum(1 for p in preds if p["agreed"])
        rej = [p for p in preds if p["actual"] == "reject"]
        r.reject_items, r.reject_agreed = len(rej), sum(1 for p in rej if p["agreed"])
        fields = self.m.all(
            "SELECT ff.id, ff.trust, ff.field, ff.scope_ref, ff.confirmed_value, ff.forgotten_at,"
            " f.key AS facet FROM facet_fields ff JOIN facets f ON f.id = ff.facet_id"
            " WHERE ff.tenant_id = {T} AND f.key <> 'edits'",
        )  # fmt: skip
        live = [f for f in fields if f["forgotten_at"] is None]
        r.priors = dict(Counter(f["trust"] for f in live))
        for f in live:
            old = self.field_trust.get(str(f["id"]))
            if f["trust"] == "contested" and old != "contested":
                r.contested_new += 1
            self.field_trust[str(f["id"])] = f["trust"]
            if f["trust"] in ("confirmed", "contested"):
                where = self.names.get(f["scope_ref"].split(":", 1)[-1], "org")
                r.confirmed[f"{f['facet']}.{f['field']}@{where}"] = f["confirmed_value"]
        # a contest raised AND settled within the round never shows at its end
        r.contested_new = max(r.contested_new, sum(
            1 for f in self.fact_log if f["round"] == r.n and f["contested"]))  # fmt: skip
        r.facts_raised = self.m.one(
            "SELECT count(*) AS n FROM proposals WHERE tenant_id = {T} AND kind = 'fact'"
            " AND created_at >= %s", since,
        )["n"]  # fmt: skip
        if r.facts_raised and self.first_fact_round is None:
            self.first_fact_round = r.n
        u = self.m.one(
            "SELECT count(*) AS n, coalesce(sum(tokens_in + tokens_out), 0) AS t FROM llm_calls"
            " WHERE tenant_id = {T} AND created_at >= %s", since,
        )  # fmt: skip
        r.tokens, r.llm_calls = int(u["t"]), int(u["n"])
        for s in self.get("/reviewer")["scopes"]:
            key = f"{s['kind']}@{(s['project'] or {}).get('name') or ''}"
            old = self.scope_state.get(key)
            if old == "confirmed" and s["state"] == "shadow":
                r.demoted_new += 1
            self.scope_state[key] = s["state"]
            r.scopes[key] = s["state"]
        r.policy_version = self.get("/policy")["version"]
        r.notes_so_far = self.notes

    # --- the loop ---------------------------------------------------------------------------
    def create(self, ts: TaskSpec) -> None:
        """The teammate files it and asks the owner to sign off before it starts."""
        body = {"project_id": self.projects[ts.project], "title": ts.title, "kind": ts.kind,
                "description": ts.description, "spec": ts.spec, "gate_policy": {"plan": True}}
        out = self._check(self.requester.post("/api/tasks", json=body), "POST /tasks")  # fmt: skip
        if ts.fault:
            self.faulty.add(out["id"])

    def run(self) -> list[Round]:
        with PageServer() as base:
            self.scenario = Scenario(self.owner.projects, seed=self.seed, base_url=base)
            self.setup()
            try:
                for n in range(1, self.rounds + 1):
                    self.owner.round = n
                    r = Round(n)
                    since = self.m.now()
                    for rule in self.owner.rules_at(n):
                        self.post("/policy/rules", rule)
                        r.decisions += 1
                    for ts in self.scenario.round(n):
                        self.create(ts)
                    self.tick_until_idle()
                    self.receipts(r)
                    self.needs_you(r)
                    self.measure(r, since)
                    self.history.append(r)
                    if self.verbose:
                        print(f"  round {n:>3}: decisions {r.decisions:>2} items {r.items:>2} "
                              f"auto {r.auto_accepts:>2} false {r.false_accepts} "
                              f"agree {r.agreed}/{r.predictions} priors {r.priors}",
                              flush=True)  # fmt: skip
            finally:
                self.m.close()
        return self.history


def result(sim: Sim) -> dict:
    """Everything the report, the chart and the assertions need."""
    from dataclasses import asdict  # noqa: PLC0415

    h = sim.history
    o = sim.owner
    out = {
        "owner": o.name,
        "rounds": sim.rounds,
        "seed": sim.seed,
        "noise": o.noise,
        "first_fact_round": sim.first_fact_round,
        "first_confirm_round": sim.first_confirm_round,
        "history": [asdict(x) for x in h],
        "facts": sim.fact_log,
        "auto": sim.auto_log,
        "reviews": sim.review_log,
    }
    for attr in ("switch", "rule_round"):
        if hasattr(o, attr):
            out[attr] = getattr(o, attr)
    return out


def write_json(res: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{res['owner']}.json"
    p.write_text(json.dumps(res, indent=1, default=str))
    return p
