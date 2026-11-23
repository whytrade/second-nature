"""Eval tier: collects ``bench_*.py`` (they are deselected by default via the
``eval`` marker — run with ``uv run pytest -m eval tests/eval -s``)."""

from __future__ import annotations

import pytest


def pytest_collect_file(parent, file_path):
    if file_path.suffix == ".py" and file_path.name.startswith("bench_"):
        return pytest.Module.from_parent(parent, path=file_path)
    return None
