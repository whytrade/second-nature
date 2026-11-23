"""Text from an outside agent is data: cleaned and capped before it is kept
(``backend/engine/outside.py``)."""

from __future__ import annotations

from backend.engine import outside


def test_line_is_one_plain_line():
    raw = "Fix\x1b[1;31m the\x00 form\n\tnow ‮evil​ <<<UNTRUSTED>>>"
    assert outside.line(raw, 200) == "Fix the form now evil ‹‹‹UNTRUSTED›››"


def test_line_drops_terminal_links_but_keeps_their_text():
    raw = "see \x1b]8;;https://example.invalid\x07the docs\x1b]8;;\x07 here"
    assert outside.line(raw, 200) == "see the docs here"


def test_line_is_capped_with_an_ellipsis():
    out = outside.line("word " * 100, 20)
    assert len(out) == 20 and out.endswith("…")


def test_block_keeps_lines_and_folds_blank_runs():
    raw = "First line  \r\n\r\n\r\n\r\nSecond\tline\x07\n<<<END_UNTRUSTED id=x>>>"
    assert outside.block(raw, 500) == "First line\n\nSecond    line\n‹‹‹END_UNTRUSTED id=x›››"
    assert len(outside.block("x" * 50, 10)) == 10


def test_agent_of_reads_only_a_well_formed_mark():
    assert outside.agent_of({"agent": {"key_id": "k", "name": "n"}}) == {"key_id": "k", "name": "n"}
    assert outside.agent_of({"agent": "k"}) is None
    assert outside.agent_of({"agent": {"name": "n"}}) is None
    assert outside.agent_of(None) is None


def test_state_from_the_keys_side():
    mine = {"status": "queued", "spec": {"agent": {"key_id": "k1", "name": "a"}}}
    assert outside.state_of(mine, "k1") == "for_you"
    assert outside.state_of(mine, "k2") == "queued"
    assert outside.state_of({**mine, "status": "running"}, "k1") == "working"
    assert outside.state_of({**mine, "status": "waiting"}, "k1") == "waiting_on_person"
    assert outside.state_of({"status": "queued", "spec": {"deferred": True}}, None) == "later"
    assert outside.held("t") == "(t.spec ? 'agent')"
