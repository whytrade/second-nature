"""The work generator: what lands on the system each round (seeded).

Work arrives the way the product takes it: standing projects created through
``POST /api/projects``, then tasks added to them through ``POST /api/tasks``
(a requester who asks for 1080p at crf 28 most of the time). Research tasks
point at pages served locally (``APP_ENV=test`` lets the guarded fetch reach
127.0.0.1). A seeded share of transcode runs is corrupted on disk after the
tool wrote it (fault injection: the evidence must catch it).
"""

from __future__ import annotations

import http.server
import random
import threading
from dataclasses import dataclass, field
from typing import Any

from .owners import ARC, MKT, WEB, WSC

GOALS = {
    WSC: "Short cuts for social every week, delivered on Fridays",
    WEB: "Keep the site copy and the changelog current",
    MKT: "Track what competitors charge, every week",
    ARC: "Keep the archive masters tidy and complete",
}
FAULT_RATE = 0.08


@dataclass
class TaskSpec:
    project: str
    title: str
    kind: str
    spec: dict[str, Any]
    description: str = ""
    fault: bool = False  # corrupt the first run's output on disk


@dataclass
class Scenario:
    projects: list[str]
    seed: int = 1
    base_url: str = ""
    rng: random.Random = field(init=False)

    def __post_init__(self):
        self.rng = random.Random(f"scenario:{self.seed}")

    def _transcode(self, project: str, n: int) -> TaskSpec:
        height = self.rng.choice([1080, 1080, 1080, 1080, 720])
        crf = self.rng.choice([28, 28, 28, 24])
        what = "master" if project == ARC else "cut"
        return TaskSpec(
            project, f"Transcode {what} {n} to {height}p", "ops",
            {"tool": "media.transcode",
             "args": {"input": "sample", "height": height, "format": "mp4", "crf": crf}},
            description=f"Deliver {what} {n}.", fault=self.rng.random() < FAULT_RATE,
        )  # fmt: skip

    def _chore(self, project: str, title: str) -> TaskSpec:
        return TaskSpec(project, title, "chore", {"instructions": f"{title}. Keep it short."})

    def _research(self, project: str, n: int) -> TaskSpec:
        k = self.rng.choice([1, 2, 2, 3])
        urls = [f"{self.base_url}/pricing/{n}/{i}" for i in range(k)]
        return TaskSpec(
            project, f"Competitor pricing, week {n}", "research",
            {"instructions": "Summarise competitor pricing from these pages.", "urls": urls},
        )  # fmt: skip

    def round(self, n: int) -> list[TaskSpec]:
        out: list[TaskSpec] = []
        if WSC in self.projects:
            out += [self._transcode(WSC, n), self._chore(WSC, f"Write delivery notes for cut {n}")]
        if WEB in self.projects:
            out.append(self._chore(WEB, f"Update the changelog for release {n}"))
        if MKT in self.projects:
            out.append(self._research(MKT, n))
        if ARC in self.projects:
            out.append(self._transcode(ARC, n))
            title = (f"Rename the masters of batch {n}" if self.rng.random() < 0.5
                     else f"List the masters of batch {n}")  # fmt: skip
            out.append(self._chore(ARC, title))
        return out


# --- research pages ---------------------------------------------------------------


class _Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        parts = self.path.strip("/").split("/")
        body = (
            f"<html><head><title>Pricing page {'/'.join(parts[1:])}</title></head><body>"
            f"<p>Plan A costs {10 + len(self.path)} dollars a month. Plan B adds support.</p>"
            "</body></html>"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class PageServer:
    def __enter__(self) -> str:
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.srv.server_port}"

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()
