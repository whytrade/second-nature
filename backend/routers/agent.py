"""The agent door: a person's own outside agent using this workspace's tools.

* ``/api/access-keys`` — a signed-in person makes, lists and revokes their own
  named keys (cookie session; a key cannot manage keys).
* ``/api/agent/tools`` (GET) and ``/api/agent/tools/call`` (POST) — list and
  call tools with a key as ``Authorization: Bearer``.
* ``/api/mcp`` — the same two things as a Model Context Protocol server
  (JSON-RPC 2.0 over HTTP POST, plain JSON answers, stateless, no streaming).

What a key may do is decided in ``backend/access_keys.py`` (``verdict``); every
run goes through ``tools.call``. Protocol tool names: MCP clients do not all
accept dots, so ``storage.move`` is listed as ``storage__move`` (each ``.`` →
``__``, the mapping the model layer already uses, ``tools.llm_tools``). No
tool name contains ``__``, so it reverses exactly; a call may use either form.
"""

from __future__ import annotations

import json
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .. import access_keys, tools
from ..auth import current_session
from ..config import settings
from ..session import Session

router = APIRouter(tags=["agent"])

SERVER_NAME = "second-self"  # the name on screen
MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 4 * 1024 * 1024  # one call's body (a saved file's text included)


def _too_big(request: Request) -> bool:
    try:
        return int(request.headers.get("content-length") or 0) > MAX_BODY
    except ValueError:
        return True


def small_body(request: Request) -> None:
    """FastAPI dependency: a call's body is at most ``MAX_BODY``."""
    if _too_big(request):
        raise HTTPException(status_code=413, detail=f"a call is at most {MAX_BODY // 1048576} MB")


# --- keys (a person, signed in) -------------------------------------------------------


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scope: Literal["read", "read_write"] = "read"


def _address() -> str:
    return f"{settings.public_url.rstrip('/')}/api/mcp"


@router.get("/access-keys")
def list_keys(session: Session = Depends(current_session)) -> dict:
    return {"keys": access_keys.list_for(session), "address": _address()}


@router.post("/access-keys")
def create_key(body: KeyIn, session: Session = Depends(current_session)) -> dict:
    """The one response that carries the secret."""
    try:
        row, secret = access_keys.create(session, name=body.name, scope=body.scope)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return {"key": row, "secret": secret, "address": _address()}


@router.post("/access-keys/{key_id}/revoke")
def revoke_key(key_id: UUID, session: Session = Depends(current_session)) -> dict:
    if not access_keys.revoke(session, key_id):
        raise HTTPException(status_code=404, detail="no such key")
    return {"keys": access_keys.list_for(session)}


# --- the key as a bearer ----------------------------------------------------------------


def _bearer(request: Request) -> tuple[Session, access_keys.Key] | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    return access_keys.resolve(header[7:].strip())


def current_key(request: Request) -> tuple[Session, access_keys.Key]:
    """FastAPI dependency: the key's session, or 401. Only a key opens this
    door — a browser cookie or a sign-in token does not."""
    found = _bearer(request)
    if found is None:
        raise HTTPException(
            status_code=401,
            detail="send an access key as 'Authorization: Bearer <key>'",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return found


def _spec(reg: tools.RegisteredTool, mode: str) -> dict[str, Any]:
    return {
        "name": reg.name,
        "description": reg.description,
        "effect": reg.effect,
        "pack": reg.pack,
        "needs_person": mode == access_keys.ASK,
        "input_schema": reg.input_model.model_json_schema(),
    }


def _run(session: Session, key: access_keys.Key, name: str, payload: dict) -> tuple[int, dict]:
    """(HTTP status, body) for one call; every failure as a plain message."""
    try:
        return 200, access_keys.call(session, key, name, payload)
    except access_keys.Refused as e:
        return e.status, {"status": "refused", "tool": name, "message": str(e)}
    except tools.ToolValidationError as e:
        errors = json.loads(json.dumps(e.errors, default=str))  # may hold exception objects
        return 422, {"status": "invalid", "tool": name, "message": str(e), "errors": errors}
    except tools.GateDenied as e:
        return 403, {"status": "refused", "tool": name, "message": e.reason}
    except tools.ToolError as e:
        return 400, {"status": "failed", "tool": name, "message": str(e.original)}
    except Exception as e:  # noqa: BLE001 — e.g. a tool's statement timeout
        return 500, {"status": "failed", "tool": name, "message": type(e).__name__}


class CallIn(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    input: dict[str, Any] = Field(default_factory=dict)


@router.get("/agent/tools")
def agent_tools(found: tuple[Session, access_keys.Key] = Depends(current_key)) -> dict:
    session, key = found
    return {
        "key": {"name": key.name, "scope": key.scope},
        "tools": [_spec(reg, mode) for reg, mode in access_keys.tools_for(session, key)],
    }


@router.post("/agent/tools/call", dependencies=[Depends(small_body)])
def agent_call(
    body: CallIn, found: tuple[Session, access_keys.Key] = Depends(current_key)
) -> JSONResponse:
    session, key = found
    status, out = _run(session, key, body.tool, body.input)
    if out.get("status") == "needs_person":
        status = 202  # accepted for a person to decide; nothing ran
    return JSONResponse(out, status_code=status)


# --- Model Context Protocol -------------------------------------------------------------


def protocol_name(name: str) -> str:
    return name.replace(".", "__")


def _mcp_tool(reg: tools.RegisteredTool, mode: str) -> dict[str, Any]:
    read = reg.effect == "read"
    description = reg.description
    if mode == access_keys.ASK:
        description += (
            f" Effect {reg.effect}: a call is not run; it asks a person in the app to decide."
        )
    return {
        "name": protocol_name(reg.name),
        "title": reg.name,
        "description": description,
        "inputSchema": reg.input_model.model_json_schema(),
        "annotations": {
            "title": reg.name,
            "readOnlyHint": read,
            "destructiveHint": reg.effect in tools.GATED_EFFECTS,
            "openWorldHint": reg.effect in ("send", "spend", "publish"),
        },
    }


def _rpc_error(rid: Any, code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}},
        status_code=status,
    )


def _text(obj: Any) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)


def _mcp_call(session: Session, key: access_keys.Key, params: dict) -> dict[str, Any] | None:
    """The ``tools/call`` result, or None for an unknown tool name."""
    listed = {protocol_name(reg.name): reg.name for reg, _ in access_keys.tools_for(session, key)}
    asked = params.get("name")
    name = listed.get(asked) or (asked if asked in listed.values() else None)
    if name is None:
        return None
    args = params.get("arguments")
    status, out = _run(session, key, name, args if isinstance(args, dict) else {})
    if out["status"] == "ok":
        return {
            "content": [{"type": "text", "text": _text(out["output"])}],
            "structuredContent": out["output"],
            "isError": False,
        }
    if out["status"] == "needs_person":
        return {
            "content": [{"type": "text", "text": out["message"]}],
            "structuredContent": out,
            "isError": False,
        }
    return {"content": [{"type": "text", "text": out["message"]}], "isError": True}


def _mcp_handle(authorization: str, raw: bytes) -> Response:
    found = access_keys.resolve(authorization[7:].strip()) if authorization else None
    if found is None:
        return _rpc_error(None, -32001, "send an access key as 'Authorization: Bearer <key>'", 401)
    session, key = found
    try:
        msg = json.loads(raw)
    except ValueError:
        return _rpc_error(None, -32700, "parse error", 400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "one JSON-RPC 2.0 message per request", 400)
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params")
    params = params if isinstance(params, dict) else {}
    if "id" not in msg or not isinstance(method, str):
        # a notification (or a client's response): acknowledged, nothing to answer
        return Response(status_code=202)

    if method == "initialize":
        asked = params.get("protocolVersion")
        can = "read and write" if key.scope == "read_write" else "read only"
        result: dict[str, Any] = {
            "protocolVersion": asked if asked in MCP_VERSIONS else MCP_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": "1"},
            "instructions": (
                f"Tools of one workspace, acting as {session.name or 'its owner'} "
                f"with the key {key.name!r} ({can}). "
                "Tools that send, spend, delete or publish are never run from here: "
                "a call asks a person in the app. "
                "Report work you do: work__tasks lists what waits for you; work__start, "
                "work__note and work__finish say what you are doing and hand in the result, "
                "which the person accepts or sends back with words (read them with work__task)."
            ),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [_mcp_tool(r, m) for r, m in access_keys.tools_for(session, key)]}
    elif method == "tools/call":
        called = _mcp_call(session, key, params)
        if called is None:
            return _rpc_error(rid, -32602, f"unknown tool: {params.get('name')}")
        result = called
    else:
        return _rpc_error(rid, -32601, f"method not found: {method}")
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


@router.post("/mcp")
async def mcp(request: Request) -> Response:
    """One JSON-RPC message in, one JSON answer out. The work is synchronous
    (database, tool body), so it runs off the event loop."""
    header = request.headers.get("authorization", "")
    if _too_big(request):
        return _rpc_error(None, -32600, "message too large", 413)
    body = bytearray()
    async for chunk in request.stream():  # counted as it comes: a chunked body declares no length
        body += chunk
        if len(body) > MAX_BODY:
            return _rpc_error(None, -32600, "message too large", 413)
    raw = bytes(body)
    bearer = header if header.lower().startswith("bearer ") else ""
    return await run_in_threadpool(_mcp_handle, bearer, raw)


@router.get("/mcp")
def mcp_no_stream() -> Response:
    """No server-initiated stream: this server only answers POSTs."""
    return Response(status_code=405, headers={"Allow": "POST"})
