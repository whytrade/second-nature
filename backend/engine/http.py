"""Shared bits for the engine's routers: error mapping → ``{detail}``."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from fastapi import HTTPException

from .. import tools
from .proposals import Conflict


@contextmanager
def errors() -> Iterator[None]:
    """Translate engine exceptions into HTTP errors with a string detail."""
    try:
        yield
    except HTTPException:
        raise
    except tools.ToolNotFound as e:
        raise HTTPException(status_code=503, detail=f"tool not available: {e.args[0]}") from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e) or "not found") from e
    except Conflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except tools.ToolValidationError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except tools.ToolError as e:
        orig = e.original
        if isinstance(orig, LookupError):
            raise HTTPException(status_code=404, detail=str(orig)) from e
        if isinstance(orig, ValueError):
            raise HTTPException(status_code=409, detail=str(orig)) from e
        raise HTTPException(status_code=500, detail=str(e)) from e
    except tools.GateDenied as e:
        raise HTTPException(status_code=403, detail=e.reason) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


def parse_uuid(value: str | None, what: str = "id") -> UUID | None:
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=f"{what} not found") from e
