"""Media pack: the real local ffmpeg/ffprobe.

Every subprocess gets a list of args (never a shell), a timeout, and only
local paths the tenant's store handed out for a key (or the bundled sample).
Outputs are written to a scratch path, then filed as ``<project>/results/
<source stem>-<what it is>.<ext>`` with ``origin = produced`` and
``derived_from`` pointing at the input when the input is a stored file.
Inputs are confined to the local file protocol and self-contained containers
(``INPUT_GUARD``), and the probe refuses playlist/manifest formats, so an input
cannot make ffmpeg read files outside the tenant's folder.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from backend import db
from backend.packs import require_enabled
from backend.packs.artifacts import (
    artifact_at,
    checkpoint,
    human_bytes,
    store_file,
    store_for,
)
from backend.storage import PREVIEWS, clean_key
from backend.tools import ToolContext, tool

PACK = "media"
SAMPLE = Path(__file__).resolve().parent / "samples" / "sample.mp4"
PROBE_TIMEOUT = 30
ENCODE_TIMEOUT = 600

# Input confinement (input options: they must precede ``-i``). Only the local
# file protocol, and only self-contained containers — playlist/manifest
# demuxers (hls, concat, dash…) would otherwise read files or URLs named
# INSIDE the input, i.e. outside the tenant's folder.
INPUT_FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,wav,mp3,ogg,flac,image2,png_pipe,mjpeg"
)
INPUT_GUARD = ["-protocol_whitelist", "file", "-format_whitelist", INPUT_FORMATS]
REFUSED_FORMATS = frozenset(
    {"hls", "applehttp", "concat", "ffconcat", "dash", "webm_dash_manifest", "tedcaptions",
     "sdp", "rtsp", "rtp", "ffmetadata", "image2pipe", "lavfi"}
)  # fmt: skip


class UnsupportedInput(ValueError):
    pass


class MissingDependency(RuntimeError):
    pass


def _bin(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise MissingDependency(
            f"system dependency {name!r} is not installed (the media pack needs ffmpeg and "
            "ffprobe on PATH)"
        )
    return path


@contextmanager
def _input(conn, raw: str) -> Iterator[tuple[Path, str, object]]:
    """``(local path, source stem, source artifact id)`` for an input: the
    bundled sample, or a key in this workspace's files."""
    if raw == "sample":
        yield SAMPLE, SAMPLE.stem, None
        return
    key = clean_key(raw)
    store = store_for(conn)
    if not store.exists(key):
        raise FileNotFoundError(f"input {raw!r} not found in this workspace's files")
    with store.local_path(key) as path:
        yield path, Path(key).stem, artifact_at(conn, key)


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as e:
        raise TimeoutError(f"{Path(args[0]).name} timed out after {timeout}s") from e
    if proc.returncode != 0:
        tail = proc.stderr.decode(errors="replace").strip().splitlines()[-3:]
        raise RuntimeError(f"{Path(args[0]).name} failed: {' | '.join(tail)}")
    return proc


def _run_with_progress(args: list[str], timeout: int, duration_s: float, ctx) -> None:
    """Run ffmpeg with ``-progress pipe:1`` and turn its key=value progress
    stream into rate-limited heartbeat lines ("encoding 42%"). Same contract
    as ``_run``: list args, no shell, a hard timeout, stderr tail on failure."""
    import tempfile  # noqa: PLC0415
    import time  # noqa: PLC0415

    argv = [args[0], "-progress", "pipe:1", "-nostats", *args[1:]]
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=err)  # noqa: S603
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                if time.monotonic() > deadline:
                    raise subprocess.TimeoutExpired(argv, timeout)
                key, _, value = raw.decode(errors="replace").strip().partition("=")
                if key in ("out_time_us", "out_time_ms") and duration_s > 0 and ctx is not None:
                    try:
                        done_s = int(value) / 1_000_000  # both keys are microseconds
                    except ValueError:
                        continue
                    pct = max(0, min(99, int(done_s * 100 / duration_s)))
                    ctx.heartbeat(f"encoding {pct}%", {"percent": pct})
            proc.wait(timeout=max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as e:
            proc.kill()
            proc.wait()
            raise TimeoutError(f"{Path(args[0]).name} timed out after {timeout}s") from e
        if proc.returncode != 0:
            err.seek(0)
            tail = err.read().decode(errors="replace").strip().splitlines()[-3:]
            raise RuntimeError(f"{Path(args[0]).name} failed: {' | '.join(tail)}")


def _grab_frame(ffmpeg: str, src: Path, at: float, out: Path) -> int:
    """One frame of ``src`` at ``at`` seconds → JPEG ``out``; returns its size."""
    _run(
        [ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", f"{at:.3f}", *INPUT_GUARD, "-i", str(src)]
        + ["-frames:v", "1", "-q:v", "3", str(out)],
        PROBE_TIMEOUT * 2,
    )
    if not out.is_file() or out.stat().st_size == 0:
        raise RuntimeError("ffmpeg produced no frame")
    return out.stat().st_size


def _probe(path: Path) -> dict:
    try:
        proc = _run(
            [_bin("ffprobe"), "-v", "error", *INPUT_GUARD, "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            PROBE_TIMEOUT,
        )  # fmt: skip
    except RuntimeError as e:
        if "not on whitelist" in str(e):
            raise UnsupportedInput(
                "unsupported input: only self-contained audio/video/image files are accepted "
                "(playlists and manifests that reference other files are refused)"
            ) from e
        raise
    info = json.loads(proc.stdout or b"{}")
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    fmt = info.get("format", {})
    names = set(str(fmt.get("format_name") or "").split(","))
    if names & REFUSED_FORMATS:
        raise UnsupportedInput(
            f"unsupported input container {fmt.get('format_name')!r}: playlists and "
            "manifests that reference other files are refused"
        )
    duration = float(fmt.get("duration") or video.get("duration") or 0.0)
    return {
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "duration_s": round(duration, 3),
        "codec": video.get("codec_name") or "",
        "bytes": int(fmt.get("size") or path.stat().st_size),
    }


# --- media.probe ------------------------------------------------------------


class ProbeIn(BaseModel):
    input: str = Field(
        description='"sample" for the bundled clip, or a path inside this workspace\'s files'
    )


class ProbeOut(BaseModel):
    width: int
    height: int
    duration_s: float
    codec: str
    bytes: int


@tool(
    name="media.probe",
    description="Read a video's width, height, duration, codec and size (ffprobe).",
    timeout_seconds=PROBE_TIMEOUT,
    effect="read",
    pack=PACK,
)
def probe(inp: ProbeIn, *, conn: db.TenantConn) -> ProbeOut:
    require_enabled(conn, PACK, "media.probe")
    with _input(conn, inp.input) as (src, _, _):
        return ProbeOut(**_probe(src))


# --- media.videos -----------------------------------------------------------


class VideosIn(BaseModel):
    limit: int = Field(default=60, ge=1, le=200)


class Video(BaseModel):
    name: str
    project: str = Field(title="Project")
    height: str = Field(title="Height", description='e.g. "1080p"; empty when not probed')
    length: str = Field(title="Length", description='e.g. "3.0s"; empty when not probed')
    frame: str = Field(title="Frame", description='e.g. "1920×1080"')
    size: str = Field(title="Size")
    codec: str = Field(title="Codec")
    made: str = Field(title="From", description='"Made here" or "Yours"')
    path: str = Field(title="Path", description="its key in this workspace's files")
    url: str = Field(description="where the app plays it")


class VideosOut(BaseModel):
    items: list[Video]


@tool(
    name="media.videos",
    description=(
        "List this workspace's videos, newest first: project, frame size, length, size, "
        "and the path media.transcode and media.thumbnail take as input."
    ),
    effect="read",
    pack=PACK,
)
def videos(inp: VideosIn, *, conn: db.TenantConn) -> VideosOut:
    require_enabled(conn, PACK, "media.videos")
    rows = db.query(
        conn,
        """
        SELECT a.id, a.title, a.path, a.bytes, a.meta, a.origin, p.name AS project
        FROM artifacts a LEFT JOIN projects p ON p.id = a.project_id
        WHERE a.kind = 'file' AND a.path IS NOT NULL AND a.mime LIKE 'video/%%'
          AND NOT coalesce(a.meta ? 'withdrawn', false)
          AND coalesce(a.meta ->> 'gone_at', '') = ''
        ORDER BY a.created_at DESC, a.id LIMIT %s
        """,
        (inp.limit,),
    )
    out = []
    for r in rows:
        meta = r["meta"] or {}
        probe = meta.get("probe") if isinstance(meta.get("probe"), dict) else {}
        w, h = int(probe.get("width") or 0), int(probe.get("height") or 0)
        secs = float(probe.get("duration_s") or 0)
        out.append(
            Video(
                name=r["path"].rsplit("/", 1)[-1],
                project=r["project"] or "",
                height=f"{h}p" if h else "",
                length=f"{secs:.1f}s" if secs else "",
                frame=f"{w}×{h}" if w and h else "",
                size=human_bytes(int(r["bytes"])) if r["bytes"] else "",
                codec=str(probe.get("codec") or ""),
                made="Made here" if r["origin"] == "produced" else "Yours",
                path=r["path"],
                url=f"/api/artifacts/{r['id']}/download",
            )
        )
    return VideosOut(items=out)


# --- media.pictures ---------------------------------------------------------


class PicturesIn(BaseModel):
    limit: int = Field(default=60, ge=1, le=200)


class Picture(BaseModel):
    name: str
    project: str = Field(title="Project")
    kind: str = Field(title="Kind", description='e.g. "PNG"')
    size: str = Field(title="Size")
    made: str = Field(title="From", description='"Made here" or "Yours"')
    path: str = Field(title="Path", description="its key in this workspace's files")
    url: str = Field(description="where the app shows it")


class PicturesOut(BaseModel):
    items: list[Picture]


@tool(
    name="media.pictures",
    description="List this workspace's image files, newest first: project, kind and size.",
    effect="read",
    pack=PACK,
)
def pictures(inp: PicturesIn, *, conn: db.TenantConn) -> PicturesOut:
    require_enabled(conn, PACK, "media.pictures")
    rows = db.query(
        conn,
        """
        SELECT a.id, a.path, a.bytes, a.mime, a.origin, p.name AS project
        FROM artifacts a LEFT JOIN projects p ON p.id = a.project_id
        WHERE a.kind = 'file' AND a.path IS NOT NULL AND a.mime LIKE 'image/%%'
          AND NOT coalesce(a.meta ? 'withdrawn', false)
          AND coalesce(a.meta ->> 'gone_at', '') = ''
        ORDER BY a.created_at DESC, a.id LIMIT %s
        """,
        (inp.limit,),
    )
    return PicturesOut(
        items=[
            Picture(
                name=r["path"].rsplit("/", 1)[-1],
                project=r["project"] or "",
                kind=str(r["mime"] or "").split("/", 1)[-1].split("+", 1)[0].upper(),
                size=human_bytes(int(r["bytes"])) if r["bytes"] else "",
                made="Made here" if r["origin"] == "produced" else "Yours",
                path=r["path"],
                url=f"/api/artifacts/{r['id']}/download",
            )
            for r in rows
        ]
    )


# --- media.transcode --------------------------------------------------------


class TranscodeIn(BaseModel):
    input: str = Field(
        description='"sample" for the bundled clip, or a path inside this workspace\'s files'
    )
    height: int = Field(default=1080, ge=72, le=4320, description="Output height in pixels")
    format: Literal["mp4", "webm"] = "mp4"
    crf: int = Field(default=28, ge=0, le=51, description="Quality: lower is better/larger")


class TranscodeOut(BaseModel):
    output_path: str
    artifact_id: str
    width: int
    height: int
    duration_s: float
    bytes: int


@tool(
    name="media.transcode",
    description="Transcode a video to a target height and format (mp4/h264 or webm/vp9).",
    timeout_seconds=ENCODE_TIMEOUT,
    effect="write",
    pack=PACK,
    heartbeat=True,
)
def transcode(inp: TranscodeIn, *, conn: db.TenantConn, ctx: ToolContext) -> TranscodeOut:
    require_enabled(conn, PACK, "media.transcode")
    ffmpeg = _bin("ffmpeg")
    store = store_for(conn)
    height = inp.height - (inp.height % 2)
    if inp.format == "mp4":
        codec_args = [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(inp.crf),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
        ]  # fmt: skip
        vcodec = "h264"
    else:
        codec_args = [
            "-c:v", "libvpx-vp9", "-crf", str(inp.crf), "-b:v", "0", "-deadline", "realtime",
            "-cpu-used", "8", "-c:a", "libopus", "-b:a", "64k",
        ]  # fmt: skip
        vcodec = "vp9"
    with (
        _input(conn, inp.input) as (src, stem, source_id),
        store.temp_path(f".{inp.format}") as out,
        store.temp_path(".jpg") as poster,
    ):
        before = _probe(src)
        _run_with_progress(
            [ffmpeg, "-hide_banner", "-nostdin", "-y", *INPUT_GUARD, "-i", str(src)]
            + ["-vf", f"scale=-2:{height}"]
            + codec_args
            + [str(out)],
            ENCODE_TIMEOUT,
            float(before["duration_s"] or 0.0),
            ctx,
        )
        after = _probe(out)
        # A poster frame for previews (Home results), from the OUTPUT so it shows
        # what was delivered. A poster failure never fails the encode. It is kept
        # in the hidden previews area: it is not a file of the workspace.
        poster_key: str | None = None
        try:
            _grab_frame(ffmpeg, out, min(0.5, max(after["duration_s"] - 0.05, 0.0)), poster)
            poster_key = store.put_path(f"{PREVIEWS}/{uuid4().hex}.jpg", poster).key
        except (RuntimeError, TimeoutError, OSError):
            poster_key = None
        try:
            row = store_file(
                conn,
                name=f"{stem[:60]}-{height}p.{inp.format}",
                origin="produced",
                path=out,
                derived_from=source_id,
                mime="video/mp4" if inp.format == "mp4" else "video/webm",
                meta={"source": "media.transcode", "input": inp.input, "probe": after,
                      "crf": inp.crf, "requested": {"height": inp.height, "format": inp.format},
                      **({"poster": poster_key} if poster_key else {})},  # fmt: skip
                task_id=ctx.task_id,
                run_id=ctx.run_id,
            )
        except BaseException:
            if poster_key:
                store.delete(poster_key)
            raise
    rel, name = row["path"], row["path"].rsplit("/", 1)[-1]
    summary = (
        f"ffmpeg: {before['width']}x{before['height']} → {after['width']}x{after['height']} "
        f"{vcodec}, {after['duration_s']:.1f}s, {human_bytes(after['bytes'])}"
    )
    checkpoint(ctx, "tool", summary, {"input": inp.input, "output_path": rel, **after})
    checkpoint(
        ctx,
        "artifact",
        f"Saved {name} ({human_bytes(after['bytes'])})",
        {"artifact_id": str(row["id"]), "path": rel},
    )
    return TranscodeOut(
        output_path=rel,
        artifact_id=str(row["id"]),
        width=after["width"],
        height=after["height"],
        duration_s=after["duration_s"],
        bytes=after["bytes"],
    )


# --- media.thumbnail --------------------------------------------------------


class ThumbnailIn(BaseModel):
    input: str = Field(
        description='"sample" for the bundled clip, or a path inside this workspace\'s files'
    )
    at_seconds: float = Field(default=0.5, ge=0, le=86_400)


class ThumbnailOut(BaseModel):
    output_path: str
    artifact_id: str


@tool(
    name="media.thumbnail",
    description="Grab one frame of a video as a JPEG thumbnail.",
    timeout_seconds=PROBE_TIMEOUT * 2,
    effect="write",
    pack=PACK,
)
def thumbnail(inp: ThumbnailIn, *, conn: db.TenantConn, ctx: ToolContext) -> ThumbnailOut:
    require_enabled(conn, PACK, "media.thumbnail")
    ffmpeg = _bin("ffmpeg")
    store = store_for(conn)
    with _input(conn, inp.input) as (src, stem, source_id), store.temp_path(".jpg") as out:
        info = _probe(src)
        at = min(inp.at_seconds, max(info["duration_s"] - 0.05, 0.0))
        size = _grab_frame(ffmpeg, src, at, out)
        row = store_file(
            conn,
            name=f"{stem[:60]}-thumb.jpg",
            origin="produced",
            path=out,
            derived_from=source_id,
            mime="image/jpeg",
            meta={"source": "media.thumbnail", "input": inp.input, "at_seconds": at},
            task_id=ctx.task_id,
            run_id=ctx.run_id,
        )
    rel, name = row["path"], row["path"].rsplit("/", 1)[-1]
    checkpoint(
        ctx,
        "tool",
        f"ffmpeg: frame at {at:.1f}s of {info['width']}x{info['height']} → jpg, {human_bytes(size)}",
        {"input": inp.input, "output_path": rel},
    )
    checkpoint(
        ctx,
        "artifact",
        f"Saved {name} ({human_bytes(size)})",
        {"artifact_id": str(row["id"]), "path": rel},
    )
    return ThumbnailOut(output_path=rel, artifact_id=str(row["id"]))
