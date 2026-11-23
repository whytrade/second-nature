"""Decorator + registry + call() infrastructure, pinned once for every tool.

Deliberately does NOT use ``from __future__ import annotations``: several
tests define ad-hoc tools inside test functions, and stringified annotations
on those would fail get_type_hints (the local classes aren't module globals).
"""

from uuid import uuid4

import psycopg
import pytest
from pydantic import BaseModel

from backend import db, engine, llm, tools
from backend.tools import _test_tool  # noqa: F401 — registers "_test"


def _last_log(session) -> dict:
    with db.tenant_conn(session) as conn:
        row = db.query_one(conn, "SELECT * FROM tool_call_log ORDER BY created_at DESC LIMIT 1")
    assert row, "no tool_call_log row was written"
    return row


@pytest.fixture
def a(two_tenants):
    return two_tenants[0]


# --- Registration enforcement -------------------------------------------------


class _In(BaseModel):
    x: int = 0


class _Out(BaseModel):
    x: int


def test_rejects_positional_dependency_params():
    with pytest.raises(TypeError, match="keyword-only"):

        @tools.tool(name="_bad_positional", description="x")
        def bad(inp: _In, conn) -> _Out:  # noqa: ARG001
            return _Out(x=1)


def test_rejects_unknown_injected_param():
    with pytest.raises(TypeError, match="not injectable"):

        @tools.tool(name="_bad_inject", description="x")
        def bad(inp: _In, *, tenant_id) -> _Out:  # noqa: ARG001
            return _Out(x=1)


@pytest.mark.parametrize(
    "field", ["tenant_id", "user_id", "conn", "session", "ctx", "current_user"]
)
def test_rejects_forbidden_input_field_names(field):
    Bad = type("Bad", (BaseModel,), {"__annotations__": {field: str}})

    with pytest.raises(TypeError, match="forbidden field"):

        @tools.tool(name=f"_bad_field_{field}", description="x")
        def bad(inp: Bad, *, conn) -> _Out:  # noqa: ARG001
            return _Out(x=1)


def test_rejects_duplicate_names():
    with pytest.raises(ValueError, match="already registered"):

        @tools.tool(name="_test", description="dupe")
        def dupe(inp: _In) -> _Out:
            return _Out(x=1)


def test_rejects_non_pydantic_input_and_missing_return():
    with pytest.raises(TypeError, match="Pydantic BaseModel"):

        @tools.tool(name="_bad_input", description="x")
        def bad(inp: dict) -> _Out:  # noqa: ARG001
            return _Out(x=1)

    with pytest.raises(TypeError, match="return-type annotation"):

        @tools.tool(name="_bad_return", description="x")
        def bad2(inp: _In):  # noqa: ARG001
            return None


def test_rejects_unknown_effect():
    with pytest.raises(ValueError, match="effect"):

        @tools.tool(name="_bad_effect", description="x", effect="launch")
        def bad(inp: _In) -> _Out:  # noqa: ARG001
            return _Out(x=1)


# --- Introspection ------------------------------------------------------------


def test_registry_metadata_and_schema():
    t = tools.get("_test")
    assert (t.effect, t.pack, t.timeout_seconds) == ("write", "core", 0.2)
    assert t.injects == {"conn", "session", "ctx"}
    assert "_test" not in [x.name for x in tools.list_tools()], "test tools are hidden"
    spec = tools.schema(["_test"])["_test"]
    assert "behavior" in spec["input_schema"]["properties"]
    assert not (
        {"conn", "session", "ctx", "tenant_id", "user_id"} & set(spec["input_schema"]["properties"])
    )
    with pytest.raises(tools.ToolNotFound):
        tools.get("nope.nothing")


def test_llm_tools_export():
    (lt,) = tools.llm_tools(["_test"])
    assert isinstance(lt, llm.LLMTool)
    assert lt.input_schema["type"] == "object"
    assert tools.from_llm_name("media__transcode") == "media.transcode"


# --- call() paths ---------------------------------------------------------------


def test_ok_returns_model_and_logs_in_same_txn(a):
    with db.tenant_conn(a) as conn:
        out = tools.call("_test", {"echo": "hi"}, conn=conn, session=a)
    assert isinstance(out, BaseModel)
    assert out.model_dump() == {"behavior_observed": "ok", "echo": "hi"}
    log = _last_log(a)
    assert (log["tool"], log["status"], log["error"]) == ("_test", "ok", None)
    assert log["output"] == {"behavior_observed": "ok", "echo": "hi"}
    assert log["input"] == {"echo": "hi"}
    assert log["user_id"] == a.user_id and log["duration_ms"] >= 0


def test_ok_log_rolls_back_with_callers_txn(a):
    """The ok row lives in the caller's transaction: if the caller rolls back,
    the work and its audit row vanish together."""

    class Boom(Exception):
        pass

    with pytest.raises(Boom):
        with db.tenant_conn(a) as conn:
            tools.call("_test", {"echo": "gone"}, conn=conn, session=a)
            raise Boom
    with db.tenant_conn(a) as conn:
        assert db.query(conn, "SELECT id FROM tool_call_log") == []


def test_tool_error_rolls_back_body_and_logs_independently(a):
    with pytest.raises(tools.ToolError) as ei:
        with db.tenant_conn(a) as conn:
            tools.call(
                "_test",
                {"behavior": "write_then_raise", "echo": "renamed", "raise_message": "boom"},
                conn=conn,
                session=a,
            )
    assert isinstance(ei.value.original, ValueError)
    with db.tenant_conn(a) as conn:
        assert db.query_one(conn, "SELECT name FROM tenants")["name"] == "Acme", (
            "body write survived"
        )
    log = _last_log(a)
    assert log["status"] == "tool_error" and "boom" in log["error"] and log["output"] is None


def test_tool_error_caught_by_caller_keeps_outer_txn_alive(a):
    with db.tenant_conn(a) as conn:
        with pytest.raises(tools.ToolError):
            tools.call("_test", {"behavior": "raise"}, conn=conn, session=a)
        out = tools.call("_test", {"echo": "after"}, conn=conn, session=a)
    assert out.echo == "after"
    with db.tenant_conn(a) as conn:
        statuses = [
            r["status"]
            for r in db.query(conn, "SELECT status FROM tool_call_log ORDER BY created_at")
        ]
    assert statuses == ["tool_error", "ok"]


def test_gate_denied_logs_gate_denied(a):
    with pytest.raises(tools.GateDenied, match="policy says no"):
        with db.tenant_conn(a) as conn:
            tools.call(
                "_test",
                {"behavior": "gate_denied", "gate_reason": "policy says no"},
                conn=conn,
                session=a,
            )
    log = _last_log(a)
    assert (log["status"], log["error"], log["output"]) == ("gate_denied", "policy says no", None)


def test_timeout_logs_timeout_and_restores_statement_timeout(a):
    with db.tenant_conn(a) as conn:
        with pytest.raises(psycopg.errors.QueryCanceled):
            tools.call("_test", {"behavior": "sleep", "sleep_seconds": 2.0}, conn=conn, session=a)
        assert db.query_one(conn, "SELECT current_setting('statement_timeout') AS t")["t"] == "0"
        db.query(conn, "SELECT pg_sleep(0.3)")  # would be cancelled if the 200ms leaked
    log = _last_log(a)
    assert log["status"] == "timeout" and "wall-clock timeout" in log["error"]


def test_validation_error_logged_even_if_caller_rolls_back(a):
    with pytest.raises(tools.ToolValidationError):
        with db.tenant_conn(a) as conn:
            tools.call("_test", {"behavior": "not_a_choice"}, conn=conn, session=a)
    log = _last_log(a)
    assert log["status"] == "validation_error"
    assert log["input"] == {"behavior": "not_a_choice"}
    assert "behavior" in log["error"] and log["output"] is None


def test_run_and_proposal_ids_recorded_and_ctx_checkpoint(a):
    with db.tenant_conn(a) as conn:
        inbox = engine.default_inbox_project(conn)
        task = engine.create_task(conn, project_id=inbox["id"], title="T", kind="ops")
        run = db.query_one(
            conn,
            "INSERT INTO runs (tenant_id, task_id) VALUES (%s, %s) RETURNING id",
            (a.tenant_id, task["id"]),
        )
        prop = engine.create_proposal(conn, kind="change", title="C", task_id=task["id"])
        tools.call(
            "_test",
            {"echo": "cp", "checkpoint": True},
            conn=conn,
            session=a,
            run_id=run["id"],
            proposal_id=prop["id"],
        )
    log = _last_log(a)
    assert (log["run_id"], log["proposal_id"]) == (run["id"], prop["id"])
    with db.tenant_conn(a) as conn:
        cps = db.query(conn, "SELECT * FROM checkpoints")
        t = db.query_one(conn, "SELECT last_checkpoint_at FROM tasks WHERE id = %s", (task["id"],))
    assert len(cps) == 1
    cp = cps[0]
    assert (cp["kind"], cp["summary"], cp["task_id"], cp["run_id"], cp["project_id"]) == (
        "tool",
        "echo cp",
        task["id"],
        run["id"],
        inbox["id"],
    )
    assert cp["data"]["tool"] == "_test"
    assert t["last_checkpoint_at"] is not None


def test_ctx_data_dir_is_per_tenant(a):
    name = f"_dir_{uuid4().hex[:8]}"

    class DIn(BaseModel):
        pass

    class DOut(BaseModel):
        path: str

    @tools.tool(name=name, description="x", effect="read")
    def where(inp: DIn, *, ctx: tools.ToolContext) -> DOut:  # noqa: ARG001
        return DOut(path=str(ctx.data_dir))

    with db.tenant_conn(a) as conn:
        out = tools.call(name, {}, conn=conn, session=a)
    assert out.path.endswith(str(a.tenant_id))


def test_call_rejects_mismatched_conn_and_session(two_tenants):
    a, b = two_tenants
    with db.tenant_conn(a) as conn:
        with pytest.raises(ValueError, match="different tenants"):
            tools.call("_test", {}, conn=conn, session=b)
