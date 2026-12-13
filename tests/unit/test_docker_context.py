"""The image build sends the repo to Docker as its context. The desktop app's
installed packages and Rust build output are large and never go into the image,
so .dockerignore keeps them (and any other node_modules) out of the context."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]


def _patterns() -> list[str]:
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    return [x.strip().rstrip("/") for x in lines if x.strip() and not x.startswith("#")]


def _left_out(path: str) -> bool:
    """Docker's rule, enough for these patterns: a path is left out when it,
    or a folder it sits in, matches; ``**/`` also matches at the top."""
    p = PurePosixPath(path)
    places = [str(p), *(str(a) for a in p.parents if str(a) != ".")]
    for pat in _patterns():
        if pat.startswith("!"):
            continue
        tries = [pat, pat[3:]] if pat.startswith("**/") else [pat]
        if any(fnmatchcase(place, t) for place in places for t in tries):
            return True
    return False


def test_heavy_build_folders_stay_out_of_the_image_context():
    for heavy in ("desktop/node_modules/vite/package.json",
                  "desktop/src-tauri/target/release/second-nature",
                  "web/node_modules/react/index.js",
                  "node_modules/left-pad/index.js",
                  "desktop/ui/node_modules/x/index.js"):  # fmt: skip
        assert _left_out(heavy), heavy


def test_what_the_image_copies_is_still_sent():
    for kept in ("backend/main.py", "web/src/main.tsx", "web/package.json", "packs",
                 "alembic/env.py", "scripts/link.py", "pyproject.toml", "uv.lock"):  # fmt: skip
        assert not _left_out(kept), kept
