"""Request bodies read within a limit, whatever the client declared.

``Content-Length`` is the client's own word and a chunked body has none, so a
limit checked only against it lets any size through to the form parser, which
spools every file part to a temporary file. Here the bytes themselves are
counted as they arrive and reading stops at the limit.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import HTTPException, Request
from starlette.datastructures import FormData
from starlette.formparsers import MultiPartException, MultiPartParser


def declared(request: Request) -> int:
    """The length the client declared (0 when none or unreadable): only ever a
    reason to refuse early, never to accept."""
    try:
        return int(request.headers.get("content-length") or 0)
    except ValueError:
        return 0


async def within(request: Request, limit: int, too_large: HTTPException) -> AsyncIterator[bytes]:
    """The request body, chunk by chunk; ``too_large`` once more than ``limit`` bytes came."""
    n = 0
    async for chunk in request.stream():
        n += len(chunk)
        if n > limit:
            raise too_large
        yield chunk


async def multipart(
    request: Request, limit: int, too_large: HTTPException, *, max_files: int, max_fields: int
) -> FormData:
    """A multipart form read within ``limit`` bytes in all. Raises
    ``too_large`` past it, and ``MultiPartException`` for a form the parser
    refuses (too many files or fields, no boundary, malformed)."""
    if declared(request) > limit:
        raise too_large
    parser = MultiPartParser(request.headers, within(request, limit, too_large),
                             max_files=max_files, max_fields=max_fields)  # fmt: skip
    try:
        return await parser.parse()
    except (HTTPException, MultiPartException):
        for f in getattr(parser, "_files_to_close_on_error", ()):  # spooled so far: gone now
            f.close()
        raise
