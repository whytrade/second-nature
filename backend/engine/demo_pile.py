"""The pile: what a workspace's files look like before anyone tidies them.

Each demo gets a large, messy body of DROPPED material in the texture of a
real downloads folder: clips saved from feeds under a handle and a long id,
"Sequence 02" exports, "- Trim" copies beside their originals, "(1)"
duplicates, auto-named images with a date and time, animatic revisions, the
odd voice memo, archive, scan and half-finished download. Most of it sits
unsorted in the inbox under the day it was dropped; part has been filed into
projects as sources. Every name is invented: no real handle, person, brand,
product or show.

Every file is real and its recorded size is its size. Video, stills and audio
are made with ffmpeg's own generators (fractals, cellular automata, gradients,
test cards, tones) at different lengths, frame sizes and qualities, so they
differ in look and in bytes; nothing depicts anything. Without ffmpeg only the
documents are seeded, and the seed says so.

Idempotent: a workspace that already has pile files is left alone.
"""

from __future__ import annotations

import io
import logging
import random
import shutil
import subprocess
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .. import db, storage
from .demo import _dated, _file, _have_ffmpeg

log = logging.getLogger(__name__)

MARK = {"pile": True}


@dataclass
class Drop:
    name: str
    make: tuple  # ("v", size class) | ("i", ext) | ("a", seconds) | ("pdf", title) | ("zip",)
    #              | ("part", kb) | ("txt", text) | ("dup",)  — a dup reuses ``of``'s bytes
    days: float  # dropped this long ago
    to: str | None = None  # "<PROJECT KEY>/<subfolder>" once filed; None = still in the inbox
    of: str | None = None  # the original a trim or duplicate came from


# --- generators ---------------------------------------------------------------

_FRAMES = [(640, 360), (854, 480), (960, 540), (1280, 720), (720, 1280), (1080, 1080)]


def _video(rng: random.Random, size: str) -> list[str]:
    """ffmpeg arguments (input … codec) for one invented clip of a size class."""
    n = rng.randrange(1, 10_000)
    hue = f"hue=h={rng.randrange(360)}:s={rng.choice([0.4, 0.8, 1, 1.4])}"
    if size == "tiny":  # tens of KB: smooth pictures compress to almost nothing
        w, h = rng.choice(_FRAMES[:3])
        src = rng.choice([
            f"gradients=s={w}x{h}:r=24:seed={n}:nb_colors={rng.randrange(2, 7)}:speed=0.04",
            f"zoneplate=s={w}x{h}:r=24:kt={rng.randrange(1, 9)}",
            f"colorspectrum=s={w}x{h}:r=24",
            f"smptehdbars=s={w}x{h}:r=24",
        ])  # fmt: skip
        t, crf = rng.uniform(1.5, 9), rng.randrange(26, 36)
    elif size == "small":  # a few hundred KB
        w, h = rng.choice(_FRAMES[:5])
        src = rng.choice([
            f"cellauto=s={w}x{h}:r=24:rule={rng.choice([18, 30, 45, 73, 90, 110, 150])}",
            f"sierpinski=s={w}x{h}:r=24:seed={n}:type={rng.choice(['carpet', 'triangle'])}",
            f"rgbtestsrc=s={w}x{h}:r=24,noise=alls=4:allf=t",
        ])  # fmt: skip
        t, crf = rng.uniform(1.5, 5), rng.randrange(28, 36)
    elif size == "medium":  # around a MB or two
        w, h = rng.choice(_FRAMES[1:5])
        src = rng.choice([
            f"life=s={w}x{h}:r=24:seed={n}:mold=12:ratio=0.12:death_color=#18202c:"
            f"life_color=#e8e2d0",
            f"mandelbrot=s=640x360:r=24:start_scale={rng.uniform(2, 3.2):.2f}",
        ])  # fmt: skip
        t, crf = rng.uniform(0.7, 1.8), rng.randrange(29, 35)
    else:  # "large": several MB
        w, h = rng.choice(_FRAMES[3:])
        src = f"testsrc2=s={w}x{h}:r=24"
        t, crf = rng.uniform(2, 3.5), rng.randrange(28, 33)
    return ["-f", "lavfi", "-i", f"{src},{hue}", "-t", f"{t:.2f}", "-c:v", "libx264",
            "-preset", "ultrafast", "-crf", str(crf), "-pix_fmt", "yuv420p"]  # fmt: skip


def _image(rng: random.Random, ext: str) -> list[str]:
    n = rng.randrange(1, 10_000)
    w, h = rng.choice([(960, 540), (1280, 720), (1080, 1350), (800, 600), (1024, 1024)])
    src = rng.choice([
        f"mandelbrot=s={w}x{h}:start_scale={rng.uniform(0.5, 3):.2f}:"
        f"start_x={rng.uniform(-0.75, -0.72):.4f}",
        f"gradients=s={w}x{h}:seed={n}:nb_colors={rng.randrange(2, 8)}",
        f"cellauto=s={w}x{h}:rule={rng.choice([30, 90, 110, 150])}:seed={n}",
        f"life=s={w}x{h}:seed={n}:mold=20:ratio=0.2:death_color=#203040:life_color=#f0e0c0",
        f"testsrc2=s={w}x{h}",
    ])  # fmt: skip
    skip = ["-ss", f"{rng.uniform(0.2, 2):.2f}"] if src.startswith(("cellauto", "life", "testsrc2")) else []
    quality = ["-q:v", str(rng.randrange(2, 12))] if ext == "jpg" else []
    return ["-f", "lavfi", "-i", f"{src},hue=h={rng.randrange(360)}", *skip, "-frames:v", "1",
            *quality]  # fmt: skip


def _audio(rng: random.Random, seconds: float, ext: str) -> list[str]:
    tone = f"sine=f={rng.randrange(110, 660)}:d={seconds:.1f}"
    hiss = f"anoisesrc=d={seconds:.1f}:c=pink:a=0.05:seed={rng.randrange(1, 9999)}"
    codec = {"m4a": ["-c:a", "aac", "-b:a", "64k"], "mp3": ["-c:a", "libmp3lame", "-q:a", "6"],
             "wav": ["-c:a", "pcm_s16le", "-ar", "22050"]}[ext]  # fmt: skip
    return ["-f", "lavfi", "-i", tone, "-f", "lavfi", "-i", hiss, "-filter_complex",
            "amix=inputs=2:duration=first", "-ac", "1", *codec]  # fmt: skip


def _pdf(title: str, lines: list[str], scan: tuple[bytes, int, int] | None = None) -> bytes:
    """A small, valid one-page PDF: text, or a "scan" (a JPEG filling the page)."""
    esc = lambda s: s.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")  # noqa: E731
    text = f"BT /F1 16 Tf 56 780 Td ({esc(title)}) Tj /F1 11 Tf"
    for line in lines:
        text += f" 0 -18 Td ({esc(line)}) Tj"
    text += " ET"
    objs: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    ]
    if scan:
        jpeg, w, h = scan
        content = b"q 595 0 0 842 0 0 cm /Im1 Do Q"
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
                    b" /Resources << /XObject << /Im1 5 0 R >> >> >>")  # fmt: skip
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
        objs.append(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace"
                    b" /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length %d >>\nstream\n"
                    % (w, h, len(jpeg)) + jpeg + b"\nendstream")  # fmt: skip
    else:
        content = text.encode("latin-1", "replace")
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
                    b" /Resources << /Font << /F1 5 0 R >> >> >>")  # fmt: skip
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
        objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
              % (len(objs) + 1, xref))  # fmt: skip
    return out.getvalue()


def _zip(rng: random.Random, names: list[str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            z.writestr(name, rng.randbytes(rng.randrange(8_000, 90_000)))
    return out.getvalue()


# --- the driver ---------------------------------------------------------------


def _render(jobs: list[tuple[list[str], Path]]) -> set[Path]:
    """Run each ffmpeg job (arguments, output); a few at a time. Returns what was made."""

    def one(job) -> Path | None:
        args, out = job
        try:
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args,
                 str(out)],
                check=True, timeout=120, capture_output=True,
            )  # fmt: skip
            return out
        except (subprocess.SubprocessError, OSError) as e:
            log.warning("demo pile: ffmpeg could not make %s (%s)", out.name, e)
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        return {p for p in pool.map(one, jobs) if p is not None}


def _inbox(conn, name: str, body, at: datetime, source: dict | None) -> dict:
    """An unsorted drop: ``inbox/<the day it was dropped>/<name>``, through the
    store (hashed while written) and recorded the way ``store_file`` records."""
    from ..intake_ai.profile import kind_of  # noqa: PLC0415
    from ..packs.artifacts import guess_mime, insert_artifact, store_for  # noqa: PLC0415

    store = store_for(conn)
    key = storage.source_key(None, name, day=at.date())
    if isinstance(body, Path):
        st = storage.place(store, key, path=body)
    else:
        st = storage.place(store, key, src=io.BytesIO(body))
    final = st.key.rsplit("/", 1)[-1]
    try:
        row = insert_artifact(
            conn, kind="file", title=final, path=st.key, mime=guess_mime(final),
            nbytes=st.bytes, meta={"kind": kind_of(final), **MARK}, sha256=st.sha256,
            origin="dropped", derived_from=source["id"] if source else None,
        )  # fmt: skip
    except BaseException:
        store.delete(st.key)
        raise
    return _dated(conn, row, at)


def seeded(conn) -> bool:
    return bool(db.query_one(conn, "SELECT 1 AS x FROM artifacts WHERE meta ? 'pile' LIMIT 1"))


def drop_pile(conn, drops: list[Drop], *, seed: str) -> int:
    """Make and store ``drops`` in order. Returns how many files were stored."""
    rng = random.Random(seed)
    ffmpeg = _have_ffmpeg()
    scratch = Path(tempfile.mkdtemp(prefix="sn-pile-"))
    try:
        jobs, made = [], {}
        for i, d in enumerate(drops):
            kind = d.make[0]
            ext = d.name.rsplit(".", 1)[-1].lower()
            if kind == "v":
                args = _video(rng, d.make[1])
            elif kind == "i":
                args = _image(rng, ext)
            elif kind == "a":
                args = _audio(rng, d.make[1], ext)
            elif kind == "scan":
                args = _image(rng, "jpg")[:-2] + ["-vf", "scale=620:876,hue=s=0", "-q:v", "9"]
                ext = "jpg"
            else:
                continue
            made[i] = scratch / f"{i}.{ext}"
            jobs.append((args, made[i]))
        ok = _render(jobs) if ffmpeg else set()

        projects = {r["key"]: r for r in db.query(conn, "SELECT id, key FROM projects")}
        now = datetime.now(UTC)
        stored: dict[str, tuple[dict, bytes | None]] = {}
        count = 0
        for i, d in enumerate(drops):
            kind = d.make[0]
            body: bytes | Path | None
            if i in made:
                if made[i] not in ok:
                    continue  # no ffmpeg, or this one failed: skip it
                body = made[i]
                if kind == "scan":
                    body = _pdf(d.name, [], (made[i].read_bytes(), 620, 876))
            elif kind == "pdf":
                body = _pdf(d.make[1], list(d.make[2]))
            elif kind == "zip":
                body = _zip(rng, list(d.make[1]))
            elif kind == "part":
                body = rng.randbytes(d.make[1] * 1024)
            elif kind == "txt":
                body = d.make[1].strip("\n").encode() + b"\n"
            elif kind == "dup":
                if d.of not in stored:
                    continue
                body = stored[d.of][1]
            else:
                raise ValueError(d.make)
            keep = body.read_bytes() if isinstance(body, Path) and _has_copy(drops, d) else (
                body if isinstance(body, bytes) else None)  # fmt: skip
            at = now - timedelta(days=d.days)
            source = stored[d.of][0] if d.of in stored else None
            if d.to:
                key, _, sub = d.to.partition("/")
                row = _file(conn, projects[key], f"{sub}/{d.name}" if sub else d.name, body,
                            at=at, source=source, meta=MARK)  # fmt: skip
            else:
                row = _inbox(conn, d.name, body, at, source)
            stored[d.name] = (row, keep)
            count += 1
        return count
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _has_copy(drops: list[Drop], d: Drop) -> bool:
    return any(x.make[0] == "dup" and x.of == d.name for x in drops)


# --- shared naming helpers ------------------------------------------------------


def stamp(days: float, fmt: str) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime(fmt)


def spread(rng: random.Random, clumps: list[float], n: int) -> list[float]:
    """``n`` drop times over the clump days: busy days get many, others none."""
    weights = [rng.choice([1, 1, 2, 3, 6, 9]) for _ in clumps]
    return sorted((rng.choices(clumps, weights)[0] + rng.uniform(0, 0.3) for _ in range(n)),
                  reverse=True)  # fmt: skip


def size_class(rng: random.Random) -> str:
    return rng.choices(["tiny", "small", "medium", "large"], [44, 40, 13, 3])[0]


# --- Demo Studio ----------------------------------------------------------------

_STUDIO_HANDLES = ["harrowfield.cuts", "oddlantern77", "pikel_edits", "tamsinrooke",
                   "grainhaus__", "mossmortar.tv", "lowtide.frames", "nib.and.reel"]  # fmt: skip


def studio_pile(conn, session) -> None:
    """Two months of what a small studio saves, exports and forgets to sort."""
    if seeded(conn):
        return
    rng = random.Random("studio pile")
    days = spread(rng, [57, 56, 51, 44, 43, 36, 35, 29, 23, 22, 21, 15, 14, 9, 8, 3, 2, 1], 80)
    drops: list[Drop] = []

    def add(name, make, to=None, of=None, at=None):
        drops.append(Drop(name, make, at if at is not None else days[len(drops) % len(days)],
                          to, of))  # fmt: skip

    for _ in range(26):  # clips saved from feeds: a handle and a long id
        add(f"{rng.choice(_STUDIO_HANDLES)}_{rng.randrange(10**18, 10**19)}.mp4",
            ("v", size_class(rng)))  # fmt: skip
    first = drops[3].name
    add(first.replace(".mp4", " (1).mp4"), ("dup",), of=first)
    add(first.replace(".mp4", " - Trim.mp4"), ("v", "tiny"), of=first)
    for d in (44.2, 43.1, 22.4, 21.2, 8.3):
        add(f"Screen Recording {stamp(d, '%Y-%m-%d')} at {stamp(d, '%H.%M.%S')}.mov",
            ("v", rng.choice(["small", "medium"])), at=d)  # fmt: skip
    for d in (36.1, 36.1, 35.2, 29.3, 15.4, 14.1, 9.2, 2.2):
        add(f"image_{stamp(d, '%Y-%m-%d_%H-%M-%S')}.png", ("i",), at=d)
    for n, d in ((4411, 23.1), (4412, 23.1), (9027, 3.3)):
        add(f"render_{stamp(d, '%Y%m%d-%H%M%S')}_seed{n}.png", ("i",), at=d)
    for n in (4821, 4822, 4823, 4827, 4831, 4832, 4840):
        add(f"IMG_{n}.jpg", ("i",))
    add("IMG_4821 (1).jpg", ("dup",), of="IMG_4821.jpg")
    for n in (4412, 4413, 4419, 4420):
        add(f"DSC0{n}.jpg", ("i",))
    add("#bts #handmade #slowmade.mp4", ("v", "small"))
    add("#studiotour #smallstudio #benchlife (2).mp4", ("v", "tiny"))
    add("export_FINAL_v2.mp4", ("v", "medium"))
    add("export_FINAL_v2_actual.mp4", ("v", "large"))
    add("New Recording 14.m4a", ("a", 41.0))
    add("New Recording 15.m4a", ("a", 9.5))
    add("room tone 30s.wav", ("a", 30.0))
    add("client selects.zip", ("zip", ["selects/A001.mov", "selects/A004.mov", "notes.txt"]))
    add("fonts-and-logos.zip", ("zip", ["logo-black.svg", "logo-white.svg", "serif.otf"]))
    add("stock_pack_vol3.zip.part", ("part", 640))
    add("call sheet day 2.pdf", ("pdf", "Call sheet: day 2", [
        "Call 07:30 at the studio. Wrap 16:00.", "Scenes: kitchen 01, kitchen 02, product 01.",
        "Bring: turntable, two soft boxes, spare cards."]))  # fmt: skip
    add("location release - signed.pdf", ("scan",))
    add("invoice_0412.pdf", ("scan",))
    add("Untitled.txt", ("txt", "ask Theo about the music\npick up cards\nreturn the turntable"))
    add("notes (3).txt", ("txt", "v3: open on the kitchen wide\nhold product hero\nlogo last"))

    # filed into projects since: where each thing went once it was used
    for rev, d in ((2, 10.5), (4, 9.4), (5, 9.3), (7, 6.2)):
        add(f"spring_animatic_r0{rev}.mp4", ("v", "small"), to="SLF/animatic", at=d)
    add("spring_animatic_r07 - Trim.mp4", ("v", "tiny"), to="SLF/animatic",
        of="spring_animatic_r07.mp4", at=6.1)  # fmt: skip
    for name, size, d in (("Sequence 01.mp4", "medium", 10.2), ("Sequence 02.mp4", "medium", 8.4),
                          ("Sequence 02_1.mp4", "small", 8.3), ("Sequence 04.mp4", "large", 5.2)):
        add(name, ("v", size), to="SLF/edits", at=d)
    add("Sequence 04 - Trim.mp4", ("v", "small"), to="SLF/edits", of="Sequence 04.mp4", at=5.1)
    add("score idea v3.mp3", ("a", 22.0), to="SLF/audio", at=7.3)
    add("vo scratch take 2.wav", ("a", 12.0), to="SLF/audio", at=7.2)
    for _ in range(5):
        add(f"{rng.choice(_STUDIO_HANDLES)}_{rng.randrange(10**18, 10**19)}.mp4",
            ("v", rng.choice(["tiny", "small"])), to="WEB/references",
            at=rng.uniform(1.5, 8))  # fmt: skip
    for n, d in ((4902, 7.6), (4903, 7.6), (4911, 4.2)):
        add(f"IMG_{n}.jpg", ("i",), to="WEB/images/from phone", at=d)
    n = drop_pile(conn, drops, seed="studio pile")
    print(f"dropped {n} of {len(drops)} pile files")


# --- Demo Plumbing Co. ----------------------------------------------------------


def plumbing_pile(conn, session) -> None:
    """A trade's pile: phone photos, scans of quotes and invoices, supplier
    price lists, voice memos, the same thing saved twice."""
    if seeded(conn):
        return
    rng = random.Random("plumbing pile")
    days = spread(rng, [58, 52, 51, 45, 38, 37, 30, 24, 23, 17, 16, 10, 9, 4, 3, 2, 1], 50)
    drops: list[Drop] = []

    def add(name, make, to=None, of=None, at=None):
        drops.append(Drop(name, make, at if at is not None else days[len(drops) % len(days)],
                          to, of))  # fmt: skip

    def photo(d: float) -> str:
        return f"IMG_{stamp(d, '%Y%m%d_%H%M%S')}.jpg"

    for i in range(24):  # phone photos nobody has sorted
        d = days[i % len(days)] + i * 0.003
        add(photo(d), ("i",), at=d)
    first = drops[2].name
    add(first.replace(".jpg", " (1).jpg"), ("dup",), of=first)
    for i, d in enumerate((37.2, 23.4, 9.1, 3.2)):
        add(f"VID_{stamp(d, '%Y%m%d_%H%M%S')}.mp4", ("v", ["small", "medium", "tiny", "small"][i]),
            at=d)  # fmt: skip
    for n in (7, 8, 9, 12, 13):
        add(f"Scan_{n:04d}.pdf", ("scan",))
    add("Scan_0009 (1).pdf", ("dup",), of="Scan_0009.pdf")
    add("quote 3 park view - signed.pdf", ("scan",))
    add("van 2 service receipt.pdf", ("scan",))
    add("insurance schedule.pdf", ("pdf", "Business insurance: schedule", [
        "Staff covered: 3. Vehicles: 2.", "Period: 12 months.", "Excess: $500 per claim."]))  # fmt: skip
    for n in (11, 12, 14, 15):
        add(f"Voice {n:03d}.m4a", ("a", rng.uniform(8, 50)))
    add("parts order thurs.txt", ("txt", "6 x 15mm elbow\n2 x flexi hose 300\nPTFE\n"
                                         "ask about tempering valve lead time"))  # fmt: skip
    add("pricelist.csv", ("txt", "part,price\n15 mm elbow,1.10\nflexi hose 300 mm,6.80"))
    add("pricelist (1).csv", ("dup",), of="pricelist.csv")
    add("job photos mill lane.zip", ("zip", ["before-1.jpg", "before-2.jpg", "lead-pipe.jpg"]))

    # filed since: photos into their job's folder, scans and price lists where they are used
    for job, when in (("14 Mill Lane", (10.4, 10.4, 3.1, 3.1, 1.2)),
                      ("22 Harbour Street", (4.1, 4.1, 3.9)),
                      ("Unit 5 Dock Road", (6.2, 6.2, 6.1)), ("9 Orchard Close", (11.1, 7.2))):
        for j, d in enumerate(when):
            add(photo(d + j * 0.002), ("i",), to=f"JOB/{job}/photos", at=d)
    add("VID_mill_lane_walkthrough.mp4", ("v", "medium"), to="JOB/14 Mill Lane", at=10.3)
    add("VID_mill_lane_walkthrough - Trim.mp4", ("v", "small"), to="JOB/14 Mill Lane",
        of="VID_mill_lane_walkthrough.mp4", at=10.2)  # fmt: skip
    add("quote 14 mill lane - signed.pdf", ("scan",), to="JOB/14 Mill Lane", at=5.8)
    add("quote dock road - signed.pdf", ("scan",), to="JOB/Unit 5 Dock Road", at=3.8)
    for n, d in ((1038, 20.2), (1042, 17.3), (1051, 12.1), (1066, 6.4)):
        add(f"INV-{n}.pdf", ("scan",), to="QIN/scans", at=d)
    add("supplier statement last month.pdf", ("scan",), to="QIN/scans", at=4.4)
    add("Voice 009.m4a", ("a", 34.0), to="COS/voice memos", at=1.3)
    add("Voice 010.m4a", ("a", 17.0), to="COS/voice memos", at=1.2)
    add("canal street pricelist.csv", ("txt", "part,price\n15 mm copper 3 m,21.40\n"
        "15 mm elbow,1.10\nflexi hose 300 mm,6.80\npressure relief valve,52.00"),
        to="STK/price lists", at=0.1)  # fmt: skip
    add("northside trade prices.csv", ("txt", "part,price\n15 mm copper 3 m,22.10\n"
        "15 mm elbow,1.25\nflexi hose 300 mm,7.20\npressure relief valve,48.00"),
        to="STK/price lists", at=0.1)  # fmt: skip
    add("dockside_price_list.csv", ("txt", "part,price\n15 mm copper 3 m,23.00\n"
        "15 mm elbow,1.05\nflexi hose 300 mm,6.50\npressure relief valve,55.00"),
        to="STK/price lists", at=0.09)  # fmt: skip
    n = drop_pile(conn, drops, seed="plumbing pile")
    print(f"dropped {n} of {len(drops)} pile files")
