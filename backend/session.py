"""Session context — who is making this request.

Resolved server-side from authenticated state (the ``sn_session`` cookie, see
``backend/auth.py``). Tools, AI apps and the tenant-scoped DB layer read
``tenant_id`` from the Session, never from caller-supplied arguments.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class Role(StrEnum):
    OWNER = "owner"
    MEMBER = "member"
    # Not a users.role value: the worker acts as SYSTEM on behalf of a tenant.
    SYSTEM = "system"


@dataclass(frozen=True)
class Session:
    tenant_id: UUID
    user_id: UUID | None
    role: Role
    name: str = ""
    email: str = ""
    # Set when the request came in on a named access key (an outside agent
    # acting as this user, ``backend/access_keys.py``); None for a person.
    key_id: UUID | None = None
    key_name: str | None = None
    # Set when the request came in on a linked folder's token (its client on
    # another computer, ``backend/folder_links.py``): acts as the person who
    # linked it, and only the ``folder_links.*`` tools accept it.
    link_id: UUID | None = None
    link_name: str | None = None

    @classmethod
    def system(cls, tenant_id: UUID) -> Session:
        """A non-human session for background work (worker, compiler).
        ``user_id`` is None so audit rows never point at a fake user."""
        return cls(tenant_id=tenant_id, user_id=None, role=Role.SYSTEM, name="system")

    @property
    def is_system(self) -> bool:
        return self.role == Role.SYSTEM

    @property
    def is_agent(self) -> bool:
        """An outside agent holding one of this user's access keys."""
        return self.key_id is not None
