"""A workspace's logo: the picture its glass mark is made from.

The screen draws whatever the owner picked (PNG, JPG, SVG…) as a picture in a
canvas (an SVG there is an image: nothing in it runs), trims it and sends one
PNG. Here that PNG is checked by its bytes, never by a name or a type it
claims: the signature, every chunk's length and checksum, a header within
``MAX_SIDE``, an end, nothing after it, at most ``MAX_BYTES``. It is stored
per workspace (``workspace_logos``, RLS) and served back only as ``image/png``:
to that workspace's signed-in people, and to the signed-out page of one of its
own live links (join, get the app).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import struct
import zlib
from typing import Any
from uuid import UUID

from . import db

MAX_BYTES = 200_000
MAX_SIDE = 512
SIGNATURE = b"\x89PNG\r\n\x1a\n"
# What a canvas writes, and nothing that can carry anything else.
CHUNKS = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"sRGB", b"gAMA", b"cHRM",
                    b"iCCP", b"pHYs", b"sBIT", b"bKGD"})  # fmt: skip


class NotAPicture(ValueError):
    """Not a PNG this screen made (or too big)."""


def check_png(raw: bytes) -> tuple[int, int]:
    """``(width, height)`` of a well-formed PNG within the limits, else NotAPicture."""
    if len(raw) > MAX_BYTES:
        raise NotAPicture(f"over {MAX_BYTES // 1000} KB")
    if not raw.startswith(SIGNATURE):
        raise NotAPicture("not a PNG")
    pos, size, seen_end = len(SIGNATURE), None, False
    while pos < len(raw):
        if pos + 12 > len(raw):
            raise NotAPicture("cut short")
        (length,) = struct.unpack(">I", raw[pos : pos + 4])
        kind = raw[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(raw):
            raise NotAPicture("cut short")
        data = raw[pos + 8 : pos + 8 + length]
        (crc,) = struct.unpack(">I", raw[pos + 8 + length : end])
        if zlib.crc32(kind + data) & 0xFFFFFFFF != crc:
            raise NotAPicture("damaged")
        if size is None:
            if kind != b"IHDR" or length != 13:
                raise NotAPicture("not a PNG")
            w, h, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", data)
            if not (0 < w <= MAX_SIDE and 0 < h <= MAX_SIDE):
                raise NotAPicture(f"over {MAX_SIDE} px")
            if depth not in (1, 2, 4, 8, 16) or colour not in (0, 2, 3, 4, 6) or interlace > 1:
                raise NotAPicture("not a PNG")
            size = (w, h)
        elif kind not in CHUNKS:
            raise NotAPicture("not a plain picture")
        pos = end
        if kind == b"IEND":
            seen_end = True
            break
    if size is None or not seen_end or pos != len(raw):
        raise NotAPicture("not a PNG")
    return size


def decode(b64: str) -> bytes:
    try:
        return base64.b64decode(b64.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError):
        raise NotAPicture("not a picture") from None


def save(conn, raw: bytes, user_id: UUID | None) -> str:
    """Store this workspace's logo (replacing one). Returns its sha256."""
    w, h = check_png(raw)
    sha = hashlib.sha256(raw).hexdigest()
    db.execute(
        conn,
        """
        INSERT INTO workspace_logos (tenant_id, png, sha256, width, height, set_by_user_id)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id) DO UPDATE SET png = EXCLUDED.png, sha256 = EXCLUDED.sha256,
            width = EXCLUDED.width, height = EXCLUDED.height, set_by_user_id = EXCLUDED.set_by_user_id
        """,
        (conn.tenant_id, raw, sha, w, h, user_id),
    )
    return sha


def remove(conn) -> bool:
    row = db.query_one(conn, "DELETE FROM workspace_logos WHERE tenant_id = %s RETURNING id",
                       (conn.tenant_id,))  # fmt: skip
    return row is not None


def read(conn) -> dict[str, Any] | None:
    """``{png, sha256}`` of this workspace's logo, or None."""
    return db.query_one(conn, "SELECT png, sha256 FROM workspace_logos LIMIT 1")


def version(conn) -> str | None:
    """A short stamp of the logo in use (it changes with the picture), or None."""
    row = db.query_one(conn, "SELECT sha256 FROM workspace_logos LIMIT 1")
    return row["sha256"][:16] if row else None


def mark_of(tenant_id: UUID) -> dict[str, Any]:
    """What a signed-out page of one of this workspace's own links draws its mark
    from: ``{name, color, logo}`` (``logo``: a data URL of the PNG, or None)."""
    from .session import Session  # noqa: PLC0415

    with db.tenant_conn(Session.system(tenant_id)) as conn:
        t = db.query_one(conn, "SELECT id, name, color FROM tenants WHERE id = %s", (tenant_id,))
        logo = read(conn)
    if t is None:
        return {"id": None, "name": "", "color": None, "logo": None}
    data = (
        "data:image/png;base64," + base64.b64encode(bytes(logo["png"])).decode() if logo else None
    )
    return {"id": str(t["id"]), "name": t["name"], "color": t["color"], "logo": data}
