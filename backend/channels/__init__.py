"""Channels: doors into the same system (web implemented, Telegram optional).

See ``base.py`` for the adapter interface and ``docs/channels.md``.
"""

from .base import (
    Answer,
    Channel,
    InboundMessage,
    InboundResult,
    OutboundPrompt,
    decision_prompt,
    get,
    handle_inbound,
    register,
    registered,
)
from .web import WebChannel

__all__ = [
    "Answer",
    "Channel",
    "InboundMessage",
    "InboundResult",
    "OutboundPrompt",
    "WebChannel",
    "decision_prompt",
    "get",
    "handle_inbound",
    "register",
    "registered",
]
