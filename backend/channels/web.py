"""The web channel: a text box in the app. Inbound → ``handle_inbound``;
outbound prompts are polled from ``GET /api/channels/web/outbox``."""

from __future__ import annotations

from .. import db
from ..session import Session
from .base import (
    InboundMessage,
    InboundResult,
    OutboundPrompt,
    decision_prompt,
    handle_inbound,
    register,
)


class WebChannel:
    name = "web"

    def inbound(self, conn, session: Session, msg: InboundMessage) -> InboundResult:
        return handle_inbound(conn, session, msg)

    def outbound(self, conn, proposal: dict) -> OutboundPrompt:
        return decision_prompt(proposal)

    def outbox(self, conn, limit: int = 20) -> list[OutboundPrompt]:
        rows = db.query(
            conn,
            "SELECT * FROM proposals WHERE status = 'pending' AND kind <> 'skill'"
            " ORDER BY created_at DESC LIMIT %s",
            (limit,),
        )
        return [self.outbound(conn, r) for r in rows]


web = register(WebChannel())
