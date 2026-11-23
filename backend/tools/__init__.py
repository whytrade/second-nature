"""Tool layer — the only surface through which data is written on behalf of
a model (propose-then-apply: a human approves, then ``call`` writes).

Public surface:

* ``@tool(name=, description=, timeout_seconds=, effect=, pack=)`` — register.
* ``call(name, payload, *, conn, session, run_id=None, proposal_id=None)`` —
  validate, run in a savepoint, audit in ``tool_call_log``.
* ``get(name)``, ``list_tools()``, ``schema()``, ``llm_tools()`` — introspection.
* ``load_all()`` — import every tool module (``backend/tools/*`` and every
  pack's ``tools.py``). Called by ``backend.main`` and whenever tools or views
  are listed; a pack whose files changed is loaded again, nothing else is.

Tenant scoping is decorator-injected; ``tenant_id`` is not in any tool's input
model and cannot be passed from outside. If you find yourself wanting to add
it, the answer is no.
"""

from __future__ import annotations

import importlib
import pkgutil

from .registry import (
    EFFECTS,
    GATED_EFFECTS,
    GateDenied,
    Provider,
    RegisteredTool,
    Status,
    ToolContext,
    ToolError,
    ToolNotFound,
    ToolValidationError,
    call,
    from_llm_name,
    get,
    list_tools,
    llm_tools,
    log_refusal,
    register_provider,
    schema,
    tenant_tools,
    tool,
)

__all__ = [
    "EFFECTS",
    "GATED_EFFECTS",
    "GateDenied",
    "RegisteredTool",
    "Status",
    "ToolContext",
    "ToolError",
    "ToolNotFound",
    "ToolValidationError",
    "call",
    "from_llm_name",
    "get",
    "list_tools",
    "llm_tools",
    "load_all",
    "Provider",
    "log_refusal",
    "register_provider",
    "tenant_tools",
    "schema",
    "tool",
]


def load_all() -> None:
    """Import every module in this package (except ``registry`` and
    ``_``-prefixed test fixtures), then every pack's tools. Importing a module
    registers its ``@tool`` functions; Python's module cache makes this
    idempotent, and ``packs.load_tools`` loads a pack again only when one of
    its files changed."""
    for mod in pkgutil.iter_modules(__path__):
        if mod.name == "registry" or mod.name.startswith("_"):
            continue
        importlib.import_module(f"{__name__}.{mod.name}")
    from .. import linked_tools, packs  # noqa: PLC0415

    packs.load_tools()
    linked_tools.register()
