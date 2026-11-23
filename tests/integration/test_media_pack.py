"""media pack: real ffmpeg/ffprobe on the bundled sample."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from backend import db, engine, packs, tools
from backend.packs.artifacts import tenant_dir

pytestmark = pytest.mark.skipif(
    not (packs.shutil.which("ffmpeg") and packs.shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe not installed",
)


@pytest.fixture
def media(make_tenant):
    tools.load_all()
    s = make_tenant("Reelhouse")
    with db.tenant_conn(s) as conn:
        packs.install(conn, s, "media")
    return s


def _task(conn):
    inbox = engine.default_inbox_project(conn)
    return engine.create_task(conn, project_id=inbox["id"], title="Make 720p", kind="ops")


def test_sample_is_small_and_valid():
    sample = Path(packs.PACKS_DIR / "media" / "samples" / "sample.mp4")
    assert sample.is_file() and sample.stat().st_size < 150_000


def test_probe_sample(media):
    with db.tenant_conn(media) as conn:
        out = tools.call("media.probe", {"input": "sample"}, conn=conn, session=media)
    assert (out.width, out.height, out.codec) == (1280, 720, "h264")
    assert 2.5 <= out.duration_s <= 3.5 and out.bytes > 0


def test_transcode_sample(media):
    with db.tenant_conn(media) as conn:
        task = _task(conn)
        out = tools.call(
            "media.transcode",
            {"input": "sample", "height": 360, "crf": 32},
            conn=conn,
            session=media,
            task_id=task["id"],
        )
        art = db.query_one(conn, "SELECT * FROM artifacts WHERE id = %s", (out.artifact_id,))
        log = db.query(conn, "SELECT * FROM tool_call_log WHERE tool = 'media.transcode'")
        cps = db.query(
            conn,
            "SELECT kind, summary FROM checkpoints WHERE task_id = %s ORDER BY seq",
            (task["id"],),
        )
    assert out.height == 360 and out.width == 640
    # a task of the Inbox project: inbox/results/<source stem>-<what it is>.<ext>
    assert out.output_path == "inbox/results/sample-360p.mp4"
    assert art["path"] == out.output_path and art["title"] == "sample-360p.mp4"
    assert art["origin"] == "produced" and art["derived_from"] is None  # bundled sample
    assert art["meta"]["poster"].startswith(".previews/")
    assert (tenant_dir(media.tenant_id) / out.output_path).is_file()
    assert art["kind"] == "file" and art["mime"] == "video/mp4" and art["bytes"] == out.bytes
    stored = tenant_dir(media.tenant_id) / out.output_path
    assert art["sha256"] == hashlib.sha256(stored.read_bytes()).hexdigest()
    assert art["task_id"] == task["id"] and art["project_id"] == task["project_id"]
    assert art["meta"]["probe"]["height"] == 360
    assert len(log) == 1 and log[0]["status"] == "ok" and log[0]["output"]["height"] == 360
    kinds = [c["kind"] for c in cps]
    assert kinds == ["tool", "artifact"]
    assert cps[0]["summary"].startswith("ffmpeg: 1280x720 → 640x360 h264, 3.0s,")


def test_transcode_webm_and_chain_from_output(media):
    with db.tenant_conn(media) as conn:
        first = tools.call(
            "media.transcode", {"input": "sample", "height": 240, "format": "webm"},
            conn=conn, session=media,
        )  # fmt: skip
        probed = tools.call("media.probe", {"input": first.output_path}, conn=conn, session=media)
        again = tools.call(
            "media.transcode", {"input": "sample", "height": 240, "format": "webm"},
            conn=conn, session=media,
        )  # fmt: skip
        thumb = tools.call("media.thumbnail", {"input": first.output_path}, conn=conn,
                           session=media)  # fmt: skip
        derived = db.query_one(
            conn, "SELECT derived_from, origin, path FROM artifacts WHERE id = %s",
            (thumb.artifact_id,),
        )  # fmt: skip
    assert first.output_path == "inbox/results/sample-240p.webm"
    assert again.output_path == "inbox/results/sample-240p-2.webm"  # a taken name is numbered
    assert probed.codec == "vp9" and probed.height == 240
    # a result made from a stored file points at it
    assert str(derived["derived_from"]) == first.artifact_id and derived["origin"] == "produced"
    assert derived["path"] == "inbox/results/sample-240p-thumb.jpg"


def test_thumbnail(media):
    with db.tenant_conn(media) as conn:
        out = tools.call("media.thumbnail", {"input": "sample", "at_seconds": 1.0}, conn=conn,
                         session=media)  # fmt: skip
        art = db.query_one(conn, "SELECT * FROM artifacts WHERE id = %s", (out.artifact_id,))
    path = tenant_dir(media.tenant_id) / out.output_path
    assert path.read_bytes()[:3] == b"\xff\xd8\xff"  # JPEG
    assert art["mime"] == "image/jpeg" and art["bytes"] == path.stat().st_size


@pytest.mark.parametrize(
    "bad", ["../../etc/passwd", "/etc/passwd", "media/../../x.mp4", "../other-tenant/a.mp4"]
)
def test_path_traversal_rejected(media, bad):
    with db.tenant_conn(media) as conn:
        with pytest.raises(tools.ToolError) as ei:
            tools.call("media.probe", {"input": bad}, conn=conn, session=media)
    assert "outside this workspace" in str(ei.value)
    with db.tenant_conn(media) as conn:
        row = db.query_one(
            conn, "SELECT status FROM tool_call_log ORDER BY created_at DESC LIMIT 1"
        )
    assert row["status"] == "tool_error"


def test_other_tenant_files_unreachable(media, make_tenant):
    other = make_tenant("Other")
    with db.tenant_conn(media) as conn:
        out = tools.call("media.thumbnail", {"input": "sample"}, conn=conn, session=media)
    with db.tenant_conn(other) as conn:
        packs.install(conn, other, "media")
    absolute = str(tenant_dir(media.tenant_id) / out.output_path)
    with db.tenant_conn(other) as conn:
        with pytest.raises(tools.ToolError):
            tools.call("media.probe", {"input": absolute}, conn=conn, session=other)


def test_missing_dependency_is_named(media, monkeypatch):
    import shutil as _shutil

    real = _shutil.which
    monkeypatch.setattr(_shutil, "which", lambda n: None if n == "ffmpeg" else real(n))
    with db.tenant_conn(media) as conn:
        with pytest.raises(tools.ToolError) as ei:
            tools.call("media.transcode", {"input": "sample", "height": 240}, conn=conn,
                       session=media)  # fmt: skip
    assert "ffmpeg" in str(ei.value) and "not installed" in str(ei.value)


def test_not_installed_is_gate_denied(make_tenant):
    tools.load_all()
    s = make_tenant("NoMedia")
    with db.tenant_conn(s) as conn:
        assert "media.probe" not in packs.tools_for(conn)
        with pytest.raises(tools.GateDenied):
            tools.call("media.probe", {"input": "sample"}, conn=conn, session=s)
    with db.tenant_conn(s) as conn:
        row = db.query_one(conn, "SELECT status FROM tool_call_log")
    assert row["status"] == "gate_denied"


@pytest.mark.parametrize(
    "name,body",
    [
        ("clip.m3u8", "#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\nfile://{outside}\n#EXT-X-ENDLIST\n"),
        ("list.ffconcat", "ffconcat version 1.0\nfile '{outside}'\n"),
    ],
)  # fmt: skip
def test_playlist_cannot_read_outside_tenant_folder(media, make_tenant, tmp_path, name, body):
    """Review probe: an HLS playlist saved via files.save pointed ffmpeg at
    another tenant's file. Probe/transcode/thumbnail must refuse it and write nothing."""
    victim = make_tenant("Victim")
    with db.tenant_conn(victim) as conn:
        packs.install(conn, victim, "media")
        out = tools.call("media.transcode", {"input": "sample", "height": 144}, conn=conn,
                         session=victim)  # fmt: skip
    outside = tenant_dir(victim.tenant_id) / out.output_path
    assert outside.is_file()
    with db.tenant_conn(media) as conn:
        f = tools.call("files.save", {"name": name, "content": body.format(outside=outside)},
                       conn=conn, session=media)  # fmt: skip
    def stored() -> set:
        return {p for p in tenant_dir(media.tenant_id).rglob("*") if p.is_file()}

    before = stored()
    for tool_name, args in [
        ("media.probe", {"input": f.path}),
        ("media.transcode", {"input": f.path, "height": 144}),
        ("media.thumbnail", {"input": f.path}),
    ]:
        with db.tenant_conn(media) as conn:
            with pytest.raises(tools.ToolError) as ei:
                tools.call(tool_name, args, conn=conn, session=media)
        assert "playlists" in str(ei.value), str(ei.value)
    assert stored() == before


def test_probe_refuses_playlist_format_even_if_whitelisted(media, monkeypatch):
    import importlib

    media_tools = importlib.import_module("second_nature_packs.media.tools")
    monkeypatch.setattr(media_tools, "INPUT_GUARD", ["-protocol_whitelist", "file"])
    real_run = media_tools._run

    def fake_run(args, timeout):
        proc = real_run(args, timeout)
        proc.stdout = proc.stdout.replace(b'"mov,mp4,m4a,3gp,3g2,mj2"', b'"hls"')
        return proc

    monkeypatch.setattr(media_tools, "_run", fake_run)
    with db.tenant_conn(media) as conn:
        with pytest.raises(tools.ToolError) as ei:
            tools.call("media.probe", {"input": "sample"}, conn=conn, session=media)
    assert "'hls'" in str(ei.value)
