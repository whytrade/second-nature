"""Run the learning simulation from the command line.

    uv run python -m tests.sim.run --owner strict --rounds 60 --seed 1
    uv run python -m tests.sim.run --owner all --rounds 60 --chart

Writes ``tests/sim/out/<owner>.json`` (gitignored); ``--chart`` also writes
``docs/sim/<owner>.svg``. Uses its own database ``<test db>_sim`` on the
test cluster (``TEST_DATABASE_URL``), rebuilt on every run.

``SIM_REAL_LLM=1`` routes ONLY the reviewer (``delegate_ai``) to a real
OpenAI-compatible endpoint (``EVAL_LLM_BASE_URL`` / ``EVAL_LLM_API_KEY`` /
``EVAL_LLM_MODEL``, falling back to ``LLM_*``). Billable: it prints the
estimated number of calls first and refuses above ``SIM_MAX_CALLS`` (200).
Never the default; never under pytest.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .stack import configure_env, rebuild

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
# reviewer calls per round, upper bound: 4 gates per round, a shadow
# prediction each, plus a re-review after a send-back
CALLS_PER_ROUND = 6


def real_llm_guard(owners: list[str], rounds: int) -> None:
    est = CALLS_PER_ROUND * rounds * len(owners)
    cap = int(os.environ.get("SIM_MAX_CALLS", "200"))
    print(f"SIM_REAL_LLM=1: about {est} reviewer calls (cap SIM_MAX_CALLS={cap}).")
    if est > cap:
        sys.exit(f"refusing: {est} estimated calls > SIM_MAX_CALLS={cap}")
    if not (os.environ.get("EVAL_LLM_BASE_URL") or os.environ.get("LLM_BASE_URL")):
        sys.exit("SIM_REAL_LLM=1 needs EVAL_LLM_BASE_URL (or LLM_BASE_URL) and a key")


def route_reviewer_to_real_model() -> None:
    """Only the reviewer is real; every other app keeps its fake. Bypasses the
    APP_ENV=test fake guard on purpose, for this opt-in run only."""
    from backend import llm  # noqa: PLC0415

    base = os.environ.get("EVAL_LLM_BASE_URL") or os.environ.get("LLM_BASE_URL", "")
    key = os.environ.get("EVAL_LLM_API_KEY") or os.environ.get("LLM_API_KEY", "")
    model = os.environ.get("EVAL_LLM_MODEL") or os.environ.get("LLM_MODEL", "")
    original = llm.get_llm

    def get_llm(app, conn=None):
        if app == "delegate_ai":
            return llm.OpenAICompatProvider(app, model=model, base_url=base, api_key=key)
        return original(app, conn)

    llm.get_llm = get_llm
    import backend.delegate_ai.agent as reviewer  # noqa: PLC0415

    reviewer.get_llm = get_llm


def main(argv: list[str] | None = None) -> int:
    from .owners import OWNERS  # noqa: PLC0415

    ap = argparse.ArgumentParser(prog="python -m tests.sim.run")
    ap.add_argument("--owner", default="all", help=f"one of {', '.join(OWNERS)} or all")
    ap.add_argument("--rounds", type=int, default=60)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--chart", action="store_true", help="also write docs/sim/<owner>.svg")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args(argv)
    names = list(OWNERS) if args.owner == "all" else args.owner.split(",")
    for n in names:
        if n not in OWNERS:
            ap.error(f"unknown owner {n!r}")
    real = os.environ.get("SIM_REAL_LLM") == "1"
    if real:
        real_llm_guard(names, args.rounds)

    url = configure_env()
    rebuild(url)
    from backend import db  # noqa: PLC0415

    from . import report  # noqa: PLC0415
    from .harness import Sim, result, write_json  # noqa: PLC0415

    if real:
        route_reviewer_to_real_model()
    db.init_pool()
    results = []
    try:
        for n in names:
            print(f"simulating {n}: {args.rounds} rounds, seed {args.seed}", flush=True)
            sim = Sim(OWNERS[n](seed=args.seed, rounds=args.rounds), rounds=args.rounds,
                      seed=args.seed, verbose=args.verbose)  # fmt: skip
            sim.run()
            res = result(sim)
            res["model"] = "real reviewer" if real else "fake"
            write_json(res, HERE / "out")
            if args.chart:
                report.write_svg(res, REPO / "docs" / "sim" / f"{n}.svg")
            results.append(res)
            print(report.text(res), flush=True)
    finally:
        db.close_pool()
    print(report.table(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
