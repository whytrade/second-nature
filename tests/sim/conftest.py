"""Fixtures for ``make sim``: each owner is simulated ONCE per session (on the
test database the root conftest builds) and its result shared by the tests.

``SIM_ROUNDS`` (60) and ``SIM_SEED`` (1) change the run. Results land in
``tests/sim/out/<owner>.json``; ``SIM_CHARTS=1`` also redraws
``docs/sim/<owner>.svg``. A real model is never used here: ``SIM_REAL_LLM`` is
honoured by the CLI only (``python -m tests.sim.run``)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_cache: dict[str, dict] = {}


@pytest.fixture(scope="session")
def simulate(db_ready):
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("the simulation runs the real media tools: needs ffmpeg + ffprobe")
    assert os.environ.get("APP_ENV") == "test" and os.environ.get("LLM_PROVIDER") == "fake"
    from . import report  # noqa: PLC0415
    from .harness import Sim, result, write_json  # noqa: PLC0415
    from .owners import OWNERS  # noqa: PLC0415

    rounds = int(os.environ.get("SIM_ROUNDS", "60"))
    seed = int(os.environ.get("SIM_SEED", "1"))

    def run(name: str) -> dict:
        if name not in _cache:
            sim = Sim(OWNERS[name](seed=seed, rounds=rounds), rounds=rounds, seed=seed)
            sim.run()
            res = result(sim)
            res["model"] = "fake"
            write_json(res, HERE / "out")
            if os.environ.get("SIM_CHARTS") == "1":
                report.write_svg(res, HERE.parents[1] / "docs" / "sim" / f"{name}.svg")
            print("\n" + report.text(res))
            _cache[name] = res
        return _cache[name]

    return run
