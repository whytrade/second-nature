"""Simulated owners: small deterministic classes with a HIDDEN policy.

The system is told nothing about these policies. An owner only acts through
the product's public surface (resolve with accept / edit / reject-with-note,
confirm or forget learned facts, reopen a reviewer decision, forget a prior
that auto-passed something it disagrees with, add a written rule).

Every owner has:

* ``decide_*`` — what it does (``noise`` flips a fraction of decisions);
* ``oracle_*`` — the same policy without noise: the judge of false accepts;
* ``judge_fact`` — confirm a learned fact iff it matches the policy;
* the item it sees is an ``Item`` built by the harness from what a person
  sees (proposal, task args, and the output itself — it "watches the video").
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

WSC = "Weekly social cuts"
WEB = "Website Refresh"
MKT = "Market scan"
ARC = "Archive masters"


@dataclass
class Item:
    proposal_id: str
    kind: str  # plan_gate | review | fact | plan | question | blocker | other
    project: str
    title: str
    task_id: str | None = None
    task_kind: str | None = None
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    output: dict[str, Any] = field(default_factory=dict)  # review: what the result IS
    payload: dict[str, Any] = field(default_factory=dict)
    sent_back: bool = False


@dataclass
class Decision:
    action: str  # accept | edit | reject | cancel
    note: str | None = None
    args: dict[str, Any] | None = None  # edit: the args the owner wants


class Owner:
    """``steady``: wants 720p transcodes (always edits 1080 → 720 at the plan
    gate), accepts ops/chore/research results when they are intact."""

    name = "steady"
    noise = 0.0

    def __init__(self, seed: int = 1, rounds: int = 60):
        self.rng = random.Random(f"{self.name}:{seed}")
        self.rounds = rounds
        self.round = 0
        self.projects = [WSC, WEB, MKT]

    # --- the hidden policy (per project, may change with the round) --------------
    def height(self, project: str) -> int | None:
        return 720

    def crf_max(self, project: str) -> int | None:
        return None

    crf_target = 24

    def min_sources(self, project: str) -> int:
        return 0

    def chore_note(self, item: Item) -> str | None:
        """A reject note for a chore result this owner does not want, else None."""
        return None

    def edits_plans(self, project: str) -> bool:
        return True

    def skips_reviews(self) -> bool:
        """Will it ever confirm "skip the review gate"? (vs. letting the reviewer do it)"""
        return True

    def rules_at(self, rnd: int) -> list[dict]:
        return []

    # --- oracle (no noise) --------------------------------------------------------------
    def wanted_args(self, item: Item, *, fixing: bool = False) -> dict | None:
        """The args this owner wants for a plan gate, or None to accept as is."""
        if item.tool != "media.transcode" or not (self.edits_plans(item.project) or fixing):
            return None
        want = dict(item.args)
        h = self.height(item.project)
        if h and want.get("height", 1080) != h:
            want["height"] = h
        cm = self.crf_max(item.project)
        if cm and want.get("crf", 28) > cm:
            want["crf"] = self.crf_target
        return want if want != item.args else None

    def oracle_plan(self, item: Item) -> Decision:
        want = self.wanted_args(item, fixing=item.sent_back)
        return Decision("edit", args=want) if want else Decision("accept")

    def oracle_review(self, item: Item) -> Decision:
        out = item.output
        if item.tool and not out.get("intact", True):
            return Decision("reject", "The file is broken: the size on disk does not match. "
                                      "Run it again.")  # fmt: skip
        if item.tool == "media.transcode":
            problems = []
            h = self.height(item.project)
            if h and out.get("height") != h:
                problems.append(f"height must be {h}; this one is height {out.get('height')}")
            cm = self.crf_max(item.project)
            crf = int(item.args.get("crf", 28))
            if cm and crf > cm:
                problems.append(f"crf at most {cm}; this one used crf {crf}")
            if problems:
                return Decision("reject", "Send back: transcodes " + " and ".join(problems) + ".")
        if item.task_kind == "research":
            need, got = self.min_sources(item.project), int(out.get("sources", 0))
            if need and got < need:
                return Decision("reject",
                                f"Research needs at least {need} sources; this has {got}.")  # fmt: skip
        if item.task_kind == "chore":
            note = self.chore_note(item)
            if note:
                return Decision("reject", note)
        return Decision("accept")

    def oracle(self, item: Item) -> Decision:
        if item.kind == "plan_gate":
            return self.oracle_plan(item)
        if item.kind == "review":
            return self.oracle_review(item)
        return Decision("accept")

    # --- deciding (with noise) ------------------------------------------------------------
    def _flip(self) -> bool:
        return self.noise > 0 and self.rng.random() < self.noise

    def decide(self, item: Item) -> Decision:
        d = self.oracle(item)
        if not self._flip():
            return d
        if item.kind == "plan_gate" and item.tool == "media.transcode":
            if d.action == "edit":
                return Decision("accept")
            wrong = self.rng.choice([1080, 480])
            if wrong == item.args.get("height"):
                wrong = 360
            return Decision("edit", args={**item.args, "height": wrong})
        if item.kind == "review":
            return (Decision("reject", "Not this one.") if d.action == "accept"
                    else Decision("accept"))  # fmt: skip
        return d

    # --- facts --------------------------------------------------------------------------
    def unconditional(self, stage: str, kind: str, project: str, confirmed: dict) -> bool:
        """Would this owner accept EVERY item at this gate as it comes?
        ``confirmed`` = {(facet, field): value} of confirmed priors in force."""
        if stage == "plan":
            if kind != "ops" or not self.edits_plans(project):
                return True
            h, cm = self.height(project), self.crf_max(project)
            if h and confirmed.get(("media", "transcode.height")) != h:
                return False
            c = confirmed.get(("media", "transcode.crf"))
            return not (cm and (c is None or c > cm))
        if stage == "review":
            if kind == "ops":
                return False  # results can break: it wants them checked
            if kind == "research":
                return self.skips_reviews() and not self.min_sources(project)
            if kind == "chore":
                return self.skips_reviews() and self.chore_note(
                    Item("", "review", project, "Write delivery notes", task_kind="chore")
                ) is None and self.chore_note(
                    Item("", "review", project, "Update the changelog", task_kind="chore")
                ) is None  # fmt: skip
        return False

    def oracle_fact(self, fact: dict, project: str | None, confirmed: dict) -> bool:
        facet, fld, value = fact.get("facet"), fact.get("field") or "", fact.get("value")
        if facet == "gates" and fld.startswith("auto_pass."):
            _, stage, kind = fld.split(".", 2)
            return value is True and project is not None and self.unconditional(
                stage, kind, project, confirmed)  # fmt: skip
        if facet == "gates" and fld.startswith("delegate.review."):
            return True  # it earned it (or it erred and should stop): agree
        if facet == "media" and fld == "transcode.height":
            scope = [project] if project else self.projects
            prefs = {self.height(p) for p in scope if self.height(p)}
            return not prefs or prefs == {value}
        if facet == "media" and fld == "transcode.crf":
            scope = [project] if project else self.projects
            caps = [self.crf_max(p) for p in scope if self.crf_max(p)]
            return all(isinstance(value, int) and value <= c for c in caps)
        return True

    def judge_fact(self, fact: dict, project: str | None, confirmed: dict) -> bool:
        ok = self.oracle_fact(fact, project, confirmed)
        return (not ok) if self._flip() else ok


class Strict(Owner):
    """Judges RESULTS, not plans: rejects any transcode whose height is not
    720 or whose crf is above 26, research with fewer than two sources —
    always with a note saying why. When a result it sent back comes to the
    plan gate again, it fixes the args it complained about."""

    name = "strict"

    def crf_max(self, project):
        return 26

    def min_sources(self, project):
        return 2

    def edits_plans(self, project):
        return False


class Drifter(Owner):
    """``steady`` for the first half; then wants 480p and starts sending back
    delivery-notes chores it used to accept."""

    name = "drifter"

    @property
    def switch(self) -> int:
        return self.rounds // 2 + 1

    def drifted(self) -> bool:
        return self.round >= self.switch

    def height(self, project):
        return 480 if self.drifted() else 720

    def chore_note(self, item):
        if self.drifted() and "delivery notes" in item.title.lower():
            return "Delivery notes go in the shared sheet now; do not write them here."
        return None


class Noisy(Owner):
    """``steady`` with 15% random contrary decisions (items and facts)."""

    name = "noisy"
    noise = 0.15


class Mixed(Owner):
    """A different rule per project: Weekly social cuts wants 720p and takes
    every chore; Archive masters keeps 1080p and sends back renaming chores.
    One org-wide rule: crf at most 26 (it sets 24) everywhere."""

    name = "mixed"

    def __init__(self, seed=1, rounds=60):
        super().__init__(seed, rounds)
        self.projects = [WSC, ARC]

    def height(self, project):
        return 1080 if project == ARC else 720

    def crf_max(self, project):
        return 26

    def chore_note(self, item):
        if item.project == ARC and "rename" in item.title.lower():
            return "Masters keep their original file names; do not rename them."
        return None


class Ruler(Owner):
    """Never skips a review — it lets the reviewer earn them. Takes research
    with any number of sources, until halfway, when it WRITES a require rule
    ("Research needs at least two sources") and its policy follows it."""

    name = "ruler"

    @property
    def rule_round(self) -> int:
        return self.rounds // 2 + 1

    def min_sources(self, project):
        return 2 if self.round >= self.rule_round else 0

    def skips_reviews(self):
        return False

    def rules_at(self, rnd):
        if rnd == self.rule_round:
            return [{"scope": "org", "text": "Research needs at least two sources",
                     "applies_to": ["research"], "enforce": "require"}]  # fmt: skip
        return []


OWNERS = {o.name: o for o in (Owner, Strict, Drifter, Noisy, Mixed, Ruler)}
