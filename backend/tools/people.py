"""People write tools (core): adding a person goes through the audited door."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, Field

from .. import db
from ..db import TenantConn
from .registry import tool


class AddPersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=200)


class AddPersonOut(BaseModel):
    person_id: UUID
    created: bool


@tool(
    name="people.add",
    description="Add a person (a teammate or contact) by name; an existing name is kept.",
    effect="write",
    pack="core",
)
def add_person(inp: AddPersonIn, *, conn: TenantConn) -> AddPersonOut:
    name = inp.name.strip()
    if not name:
        raise ValueError("name is required")
    existing = db.query_one(
        conn, "SELECT id FROM people WHERE lower(btrim(name)) = lower(%s) LIMIT 1", (name,)
    )
    if existing:
        return AddPersonOut(person_id=existing["id"], created=False)
    row = db.query_one(
        conn,
        "INSERT INTO people (tenant_id, name, title, kind) VALUES (%s, %s, %s, 'human')"
        " RETURNING id",
        (conn.tenant_id, name, (inp.title or "").strip() or None),
    )
    return AddPersonOut(person_id=row["id"], created=True)
