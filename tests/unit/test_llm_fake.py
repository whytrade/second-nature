"""Fake provider: deterministic dispatch on app name; no network, no DB."""

from __future__ import annotations

import pytest

from backend import llm


@pytest.fixture(autouse=True)
def _restore_handlers():
    saved = dict(llm._fake_handlers)
    yield
    llm._fake_handlers.clear()
    llm._fake_handlers.update(saved)


def test_get_llm_is_fake_in_tests():
    p = llm.get_llm("anything_ai")
    assert isinstance(p, llm.FakeProvider) and p.app == "anything_ai"


def test_dispatches_on_app_and_sees_request():
    seen = {}

    def handler(req: llm.FakeRequest):
        seen["req"] = req
        return f"hello {req.last_user}"

    llm.register_fake("greeter_ai", handler)
    r = llm.get_llm("greeter_ai").complete("be nice", "world")
    assert r.text == "hello world" and r.data is None
    req = seen["req"]
    assert req.app == "greeter_ai" and req.system == "be nice"
    assert req.messages == [llm.LLMMessage(role="user", content="world")]
    assert req.json_schema is None and req.tools is None


def test_dict_result_becomes_data_with_json_schema():
    llm.register_fake(
        "planner_x", lambda req: {"milestones": [], "saw_schema": req.json_schema is not None}
    )
    r = llm.get_llm("planner_x").complete(
        "s", [{"role": "user", "content": "plan"}], json_schema={"type": "object"}
    )
    assert r.data == {"milestones": [], "saw_schema": True}
    assert r.text.startswith("{")


def test_string_json_parsed_when_schema_given():
    llm.register_fake("j", lambda req: '```json\n{"a": 1}\n```')
    assert llm.get_llm("j").complete("s", "u", json_schema={"type": "object"}).data == {"a": 1}


def test_unknown_app_gets_harmless_default():
    p = llm.get_llm("unregistered_ai")
    assert p.complete("s", "hi").text == "[fake:unregistered_ai] hi"
    assert p.complete("s", "hi", json_schema={"type": "object"}).data == {}
    r = p.complete_with_tools("s", "hi", [llm.LLMTool("t", "d", {"type": "object"})])
    assert r.tool_calls == []


def test_tool_calls():
    llm.register_fake(
        "agent_ai",
        lambda req: {
            "text": "calling",
            "tool_calls": [{"name": req.tools[0].name, "arguments": {"x": 1}}],
        },
    )
    tool = llm.LLMTool("media__probe", "probe", {"type": "object"})
    r = llm.get_llm("agent_ai").complete_with_tools("s", "go", [tool])
    assert r.text == "calling"
    assert r.tool_calls == [llm.LLMToolCall(id="call_0", name="media__probe", arguments={"x": 1})]


def test_token_estimates_and_cost():
    llm.register_fake("c", lambda req: "x" * 400)
    p = llm.FakeProvider("c", model="m1", prices={"m1": {"in": 1.0, "out": 2.0}})
    r = p.complete("s" * 40, "u" * 360)
    assert (r.tokens_in, r.tokens_out) == (100, 100)
    assert r.cost_micros == 100 * 1 + 100 * 2
    assert r.model == "m1"


def test_fake_model_defaults():
    assert llm.FakeProvider("a").model == "fake"
