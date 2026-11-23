"""Render the sign-in link preview card (1200×630 PNG) once, with the
Chromium the e2e suite already uses. Link previewers want a raster image
(most refuse SVG), and the server has no image library, so the card is
pre-rendered and committed: ``backend/static/link-preview.png``.

    uv run python scripts/render_link_preview.py

The card names no account, workspace or token: it is the same image for every
link, valid or not.
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from tests.e2e.stack import chromium_path  # noqa: E402

OUT = REPO / "backend" / "static" / "link-preview.png"

HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
html,body{margin:0;width:1200px;height:630px;background:#1c1c1e;
  font-family:-apple-system,"Segoe UI",system-ui,Roboto,"Helvetica Neue",Arial,sans-serif}
.card{position:absolute;inset:56px;border-radius:18px;background:#242426;
  box-shadow:0 0 0 1px rgba(255,255,255,.07);padding:72px 80px;box-sizing:border-box}
.logo{width:88px;height:88px}
h1{color:#ececee;font-size:68px;font-weight:650;letter-spacing:-1.5px;margin:44px 0 18px}
p{color:#9c9ca3;font-size:32px;margin:0;line-height:1.35}
.btn{position:absolute;right:80px;bottom:72px;background:#5560f2;color:#fff;font-size:30px;
  font-weight:600;padding:22px 44px;border-radius:12px}
</style></head><body><div class="card">
<svg class="logo" viewBox="0 0 24 24"><rect x="3" y="4.5" width="13.5" height="6" rx="3"
 fill="#ffbe4d"/><rect x="7.5" y="13.5" width="13.5" height="6" rx="3" fill="#7581ff"/></svg>
<h1>Your sign-in link</h1>
<p>Open it on this device and press Sign in.<br>It works once and expires in minutes.</p>
<div class="btn">Sign in</div></div></body></html>"""


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chromium_path())
        page = browser.new_page(viewport={"width": 1200, "height": 630})
        page.set_content(HTML)
        OUT.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(OUT))
        browser.close()
    print(f"wrote {OUT.relative_to(REPO)} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
