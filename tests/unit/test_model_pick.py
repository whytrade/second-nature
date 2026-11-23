"""A pasted key's rules (backend/model_pick.py over the provider list's data):
whose a key is by its shape, which model is recommended from a live list (with
entries that are not chat models skipped), and the plain cause of a failure.
The sample lists below are fixtures written for these tests, in each list's
own answer shape; nothing here calls out."""

from __future__ import annotations

import pytest

from backend import model_pick
from backend.routers.connections import MODEL_SKIP, PROVIDERS, key_tiles

TILES = {p["key"]: p for p in PROVIDERS}
HEX64 = "0123456789abcdef" * 4

OPENAI_LIST = {"object": "list", "data": [
    {"id": "gpt-5.5", "object": "model", "created": 1772000000, "owned_by": "system"},
    {"id": "gpt-5.5-2026-02-10", "created": 1772000000},
    {"id": "gpt-5.4-mini", "created": 1769000000},
    {"id": "gpt-5", "created": 1754500000},
    {"id": "gpt-5-mini", "created": 1754500000},
    {"id": "gpt-5-nano", "created": 1754500000},
    {"id": "gpt-4.1", "created": 1744000000},
    {"id": "gpt-4o", "created": 1715000000},
    {"id": "o3", "created": 1744700000},
    # not chat models, or not over chat completions: never offered
    {"id": "gpt-5-pro"}, {"id": "text-embedding-3-large"}, {"id": "whisper-1"},
    {"id": "tts-1-hd"}, {"id": "dall-e-3"}, {"id": "gpt-image-1"},
    {"id": "omni-moderation-latest"}, {"id": "gpt-4o-realtime-preview"},
    {"id": "gpt-4o-mini-transcribe"}, {"id": "ft:gpt-4o-mini-2024-07-18:acme::abc123"},
    {"id": "gpt-3.5-turbo-instruct"}, {"id": "davinci-002"}, {"id": "gpt-5-codex"},
    {"id": "gpt-4o-search-preview"}, {"id": "gpt-audio"},
]}  # fmt: skip
OPENAI_JUNK = {"gpt-5-pro", "text-embedding-3-large", "whisper-1", "tts-1-hd", "dall-e-3",
               "gpt-image-1", "omni-moderation-latest", "gpt-4o-realtime-preview",
               "gpt-4o-mini-transcribe", "ft:gpt-4o-mini-2024-07-18:acme::abc123",
               "gpt-3.5-turbo-instruct", "davinci-002", "gpt-5-codex", "gpt-4o-search-preview",
               "gpt-audio"}  # fmt: skip

ANTHROPIC_LIST = {"data": [
    {"type": "model", "id": "claude-3-opus-20240229", "display_name": "Claude Opus 3",
     "created_at": "2024-02-29T00:00:00Z"},
    {"type": "model", "id": "claude-opus-4-20250514", "display_name": "Claude Opus 4",
     "created_at": "2025-05-22T00:00:00Z"},
    {"type": "model", "id": "claude-opus-4-1-20250805", "display_name": "Claude Opus 4.1",
     "created_at": "2025-08-05T00:00:00Z"},
    {"type": "model", "id": "claude-3-7-sonnet-20250219", "display_name": "Claude Sonnet 3.7",
     "created_at": "2025-02-24T00:00:00Z"},
    {"type": "model", "id": "claude-sonnet-4-5-20250929", "display_name": "Claude Sonnet 4.5",
     "created_at": "2025-09-29T00:00:00Z"},
    {"type": "model", "id": "claude-3-5-haiku-20241022", "display_name": "Claude Haiku 3.5",
     "created_at": "2024-10-22T00:00:00Z"},
    {"type": "model", "id": "claude-haiku-4-5-20251001", "display_name": "Claude Haiku 4.5",
     "created_at": "2025-10-15T00:00:00Z"},
], "has_more": False, "first_id": "claude-3-opus-20240229", "last_id": "claude-haiku-4-5-20251001"}  # fmt: skip

GOOGLE_LIST = {"object": "list", "data": [
    {"id": "models/gemini-2.0-flash-001", "object": "model", "owned_by": "google"},
    {"id": "models/gemini-2.5-pro", "object": "model", "owned_by": "google"},
    {"id": "models/gemini-3-pro-preview", "object": "model", "owned_by": "google"},
    {"id": "models/gemini-2.5-flash", "object": "model", "owned_by": "google"},
    {"id": "models/gemini-flash-latest", "object": "model", "owned_by": "google"},
    {"id": "models/gemini-2.5-flash-lite", "object": "model", "owned_by": "google"},
    {"id": "models/gemma-3-27b-it", "object": "model", "owned_by": "google"},
    {"id": "models/gemini-embedding-001"}, {"id": "models/text-embedding-004"},
    {"id": "models/imagen-4.0-generate-001"}, {"id": "models/veo-3.0-generate-preview"},
    {"id": "models/gemini-2.5-flash-preview-tts"}, {"id": "models/gemini-2.5-flash-image"},
    {"id": "models/gemini-live-2.5-flash-preview"}, {"id": "models/aqa"},
]}  # fmt: skip

TEXT = {"modality": "text->text", "output_modalities": ["text"]}
OPENROUTER_LIST = {"data": [
    {"id": "meta-llama/llama-3.3-70b-instruct", "name": "Meta: Llama 3.3 70B Instruct",
     "created": 1733500000, "architecture": TEXT},
    {"id": "anthropic/claude-opus-4.1", "name": "Anthropic: Claude Opus 4.1", "created": 1754400000,
     "architecture": TEXT},
    {"id": "~anthropic/claude-opus-latest", "name": "Anthropic: Claude Opus Latest",
     "created": 1770000000, "architecture": TEXT},
    {"id": "anthropic/claude-sonnet-4.5", "name": "Anthropic: Claude Sonnet 4.5",
     "created": 1759100000, "architecture": TEXT},
    {"id": "google/gemini-2.5-pro", "name": "Google: Gemini 2.5 Pro", "created": 1750100000,
     "architecture": TEXT},
    {"id": "google/gemini-2.5-flash", "name": "Google: Gemini 2.5 Flash", "created": 1750100000,
     "architecture": TEXT},
    {"id": "openai/gpt-5", "name": "OpenAI: GPT-5", "created": 1754600000, "architecture": TEXT},
    {"id": "openai/gpt-5-mini", "name": "OpenAI: GPT-5 Mini", "created": 1754600000,
     "architecture": TEXT},
    {"id": "deepseek/deepseek-chat-v3:free", "name": "DeepSeek: V3 (free)", "created": 1740000000,
     "architecture": TEXT},
    {"id": "anthropic/claude-opus-4.1:thinking", "created": 1754400000, "architecture": TEXT},
    # not chat models: never offered
    {"id": "google/gemini-2.5-flash-image-preview",
     "architecture": {"output_modalities": ["image", "text"]}},
    {"id": "acme/painter-2", "architecture": {"modality": "text->image",
                                              "output_modalities": ["image"]}},
    {"id": "openai/text-embedding-3-small", "architecture": TEXT},
]}  # fmt: skip


def _ranked(key: str, data: dict) -> dict:
    tile = TILES[key]
    return model_pick.rank(tile, model_pick.rows_of(tile, data, MODEL_SKIP))


def test_each_lab_recommends_its_strongest_from_the_live_list():
    got = _ranked("openai", OPENAI_LIST)
    assert got["recommended"] == "gpt-5.5"  # the highest flagship; its dated snapshot is not it
    assert got["choices"] == ["gpt-5.5", "gpt-5.4-mini", "o3", "gpt-4o", "gpt-5-nano"]
    ids = [m["id"] for m in got["models"]]
    assert not OPENAI_JUNK & set(ids)
    assert {"gpt-5.5-2026-02-10", "gpt-5", "gpt-4.1"} <= set(ids)

    got = _ranked("anthropic", ANTHROPIC_LIST)
    assert got["recommended"] == "claude-opus-4-1-20250805"
    assert got["choices"] == ["claude-opus-4-1-20250805", "claude-sonnet-4-5-20250929",
                              "claude-haiku-4-5-20251001"]  # fmt: skip
    assert got["models"][0] == {"id": "claude-opus-4-1-20250805", "name": "Claude Opus 4.1"}

    got = _ranked("google", GOOGLE_LIST)
    # stable before preview; the provider's own "latest" alias first in its family
    assert got["recommended"] == "gemini-2.5-pro"
    assert got["choices"] == ["gemini-2.5-pro", "gemini-flash-latest", "gemini-2.5-flash-lite"]
    ids = [m["id"] for m in got["models"]]
    assert all(not i.startswith("models/") for i in ids)  # calls take the bare id
    assert "gemma-3-27b-it" in ids  # a chat model outside the families: still in "all"
    for junk in ("embedding", "imagen", "veo", "tts", "image", "live", "aqa"):
        assert not any(junk in i for i in ids), junk


def test_the_aggregator_takes_its_own_latest_alias_and_skips_variants():
    got = _ranked("openrouter", OPENROUTER_LIST)
    assert got["recommended"] == "~anthropic/claude-opus-latest"
    assert got["choices"] == ["~anthropic/claude-opus-latest", "google/gemini-2.5-pro",
                              "openai/gpt-5", "anthropic/claude-sonnet-4.5",
                              "google/gemini-2.5-flash"]  # fmt: skip
    ids = [m["id"] for m in got["models"]]
    assert "anthropic/claude-opus-4.1:thinking" in ids  # in "all", never recommended
    assert "deepseek/deepseek-chat-v3:free" in ids
    for junk in ("google/gemini-2.5-flash-image-preview", "acme/painter-2",
                 "openai/text-embedding-3-small"):  # fmt: skip
        assert junk not in ids
    # the rest after the families, by name
    rest = [m for m in got["models"] if m["id"] not in got["choices"]]
    names = [(m.get("name") or m["id"]).lower() for m in rest[-3:]]
    assert names == sorted(names)


def test_no_list_offers_no_names():
    out = model_pick.answer(TILES["openai"], "shape", "wrong_key", [])
    assert out["listed"] is False and out["problem"] == "wrong_key"
    assert out["recommended"] == "" and out["models"] == []  # nothing written in the app


def test_no_model_name_is_written_into_the_provider_list():
    from backend import llm_cli
    from backend.routers.connections import PROVIDERS

    assert all(p.get("models") == [] for p in PROVIDERS)
    assert all("prefer" not in (p.get("sign_in") or {}) for p in PROVIDERS)
    # a plan client may name only the vendor's own moving aliases: nothing with a version
    for a in llm_cli.ADAPTERS.values():
        assert not any(ch.isdigit() for m in a.models for ch in m)


def test_nothing_listed_and_unreachable():
    none = model_pick.answer(TILES["openrouter"], None, "unreachable", [])
    assert none["recommended"] == "" and none["models"] == []  # then a typed id


def test_no_family_present_takes_the_newest():
    tile = {"key": "t", "base_url": "https://x.example/v1", "pick": {"families": [r"^big-"]}}
    got = model_pick.rank(tile, [{"id": "b-old", "created": 1}, {"id": "a-new", "created": 9}])
    assert got["recommended"] == "a-new" and got["choices"] == []


@pytest.mark.parametrize(("key", "how", "whose"), [
    ("sk-ant-api03-" + "A" * 80 + "-AAAA", "shape", ["anthropic"]),
    ("sk-or-v1-" + HEX64, "shape", ["openrouter"]),
    ("sk-proj-" + "a1B2" * 40, "shape", ["openai"]),
    ("sk-svcacct-" + "Zz9_" * 30, "shape", ["openai"]),
    ("AIza" + "SyD-fake_key_0123456789abcdefghijkl", "shape", ["google"]),
    # an older key of one provider looks like other services' keys: asked, not assumed
    ("sk-" + "T3BlbkFJ" * 6, "tried", ["openai"]),
    # a shape nobody's: a secret of unknown origin is sent to no one
    ("xk-unknown-format-0123456789abcdef", "tried", []),
])  # fmt: skip
def test_whose_key_by_shape(key, how, whose):
    got_how, tiles = model_pick.candidates(key, key_tiles())
    assert (got_how, [t["key"] for t in tiles]) == (how, whose)


def test_a_hint_goes_first_when_the_shape_does_not_settle_it():
    # a shape nobody's goes only to the provider the person named
    _, tiles = model_pick.candidates("xk-unknown-format-0123456789abcdef", key_tiles(), "google")
    assert [t["key"] for t in tiles] == ["google"]
    # a sure shape wins over the hint
    _, tiles = model_pick.candidates("sk-ant-api03-" + "A" * 40, key_tiles(), "google")
    assert [t["key"] for t in tiles] == ["anthropic"]


def test_not_a_key_is_never_sent():
    for text in ("short", "two words here and more", "sk-ant-api03-abc\ndef0123456"):
        assert model_pick.recognise(text, key_tiles(), offline=True)["problem"] == "not_a_key"


@pytest.mark.parametrize(("status", "message", "why"), [
    (None, "", "unreachable"),
    (401, "Incorrect API key provided", "wrong_key"),
    (400, "API key not valid. Please pass a valid API key.", "wrong_key"),
    (403, "invalid x-api-key", "wrong_key"),
    (403, "Project does not have access to model gpt-x", "no_model"),
    (402, "Insufficient credits", "no_credit"),
    (400, "Your credit balance is too low to access the API.", "no_credit"),
    (429, "You exceeded your current quota, please check your plan and billing details.",
     "no_credit"),
    (429, "Rate limit reached for requests", "busy"),
    (404, "The model `gpt-x` does not exist", "no_model"),
    (503, "overloaded", "down"),
    (418, "teapot", "other"),
])  # fmt: skip
def test_plain_reasons(status, message, why):
    assert model_pick.reason(status, message) == why
