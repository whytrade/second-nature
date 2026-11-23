"""The desktop app's pure parts on the server side, and the numbers the app keeps
in step with the server's reader (backend/intake_ai/history.py stays the single
source of truth for where agent sessions are and how much of each is read)."""

from __future__ import annotations

import re
from pathlib import Path

from backend import desktop_app
from backend.intake_ai import history

RUST = Path(__file__).resolve().parents[2] / "desktop" / "src-tauri" / "src"


def _const(name: str) -> str:
    m = re.search(rf"pub const {name}: [^=]+= ([^;]+);", (RUST / "sessions.rs").read_text())
    assert m, name
    return m.group(1).strip()


def test_the_app_looks_where_the_servers_reader_looks_and_sends_as_much():
    dirs = re.findall(r'"([a-z]+)"', _const("SESSION_DIRS"))
    assert tuple(dirs) == history.SESSION_DIRS
    assert int(_const("SESSION_DEPTH")) == history.SESSION_DEPTH
    assert int(_const("MAX_FILES")) == history.MAX_FILES
    assert eval(_const("HEAD_BYTES")) == history.HEAD_BYTES  # noqa: S307 - a constant expression
    from backend.routers.onboarding import SESSIONS_MAX_BYTES

    assert eval(_const("MAX_BODY")) < SESSIONS_MAX_BYTES  # noqa: S307


def test_the_tie_blob_round_trips_and_is_what_the_app_reads():
    secret = bytes(range(1, 13))
    blob = desktop_app.tie_blob(secret, "http://192.168.1.20:5173")
    assert re.fullmatch(r"[a-z2-7]+", blob)
    text, origin = desktop_app.read_blob(blob)
    assert origin == "http://192.168.1.20:5173" and desktop_app.is_secret(text)
    assert desktop_app.read_blob(blob.upper())[0] == text
    assert desktop_app.read_blob("not-a-blob") is None
    assert desktop_app.read_blob(desktop_app._b32(b"\x02" + secret)) is None  # another version
    # the same fixed vector the app's own tests decode (desktop/src-tauri/src/tie.rs)
    assert desktop_app._b32(b"hello") == "nbswy3dp"


def test_the_file_name_carries_the_tie_only_where_the_name_reaches_the_app():
    exe, dmg = Path("second-self_0.1.0_x64-setup.exe"), Path("second-self_0.1.0_aarch64.dmg")
    assert desktop_app.file_name("windows", exe, "abc") == "second-self_0.1.0_x64-setup [abc].exe"
    assert desktop_app.file_name("windows", exe, "") == exe.name
    assert desktop_app.file_name("mac", dmg, "abc") == dmg.name
    app_image = Path("second-self_0.1.0_amd64.AppImage")
    assert desktop_app.file_name("linux", app_image, "abc") == "second-self_0.1.0_amd64 [abc].AppImage"


def test_the_kind_of_computer_a_browser_says():
    assert desktop_app.kind_from_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64)") == "windows"
    assert desktop_app.kind_from_agent("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)") == "mac"
    assert desktop_app.kind_from_agent("Mozilla/5.0 (X11; Linux x86_64)") == "linux"
    assert desktop_app.kind_from_agent("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)") == ""
    assert desktop_app.kind_from_agent("Mozilla/5.0 (Linux; Android 14)") == ""


def test_a_computers_name_is_one_plain_line():
    assert desktop_app.clean_name("  Zoë’s\tPC\r\n") == "Zoë’s PC"
    assert desktop_app.clean_name("a‮b​c") == "a b c"
    assert len(desktop_app.clean_name("x" * 200)) == desktop_app.NAME_CHARS
