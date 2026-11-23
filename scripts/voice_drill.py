"""Drill the voice router against a local model: scripted remarks → which item, which act, how fast.

    PYTHONPATH=. uv run python scripts/voice_drill.py --base-url http://127.0.0.1:8090/v1 --model local

Runs the router's own prompt, schema and validation (``backend/copilot_ai``) over the demo
workspace's pending items, and the deterministic matcher beside it for comparison. Reads the
dev database; writes nothing (no usage rows, no decisions).
"""

from __future__ import annotations

import argparse
import statistics
import time

from backend import db
from backend.copilot_ai import agent, lexical
from backend.engine import views
from backend.llm import OpenAICompatProvider, extract_json
from backend.session import Session

# (remark, [(words in the item's title, act)]) — an empty list means "decides nothing".
DRILLS: list[tuple[str, list[tuple[str, str]]]] = [
    ("the music licence risk is fine, it's the client's own track", [("Music licence may not", "accept")]),
    ("accept the podcast plan", [("Plan: Podcast", "accept")]),
    ("we're not doing the director's commentary", [("Director's commentary", "reject")]),
    ("park the localised cutdowns for later", [("Localised cutdowns", "later")]),
    ("the transcode looks good", [("Transcode master", "accept")]),
    ("dismiss the b-roll idea, we don't have the rights", [("Reuse b-roll", "reject")]),
    ("the viewers dropping off thing is useful, keep it", [("Viewers drop off", "accept")]),
    ("hmm the audio mix, push that to tomorrow", [("Mix final audio", "later")]),
    ("the bumper is fine and the case study template looks right",
     [("6-second bumper", "accept"), ("case-study page", "accept")]),
    ("what's for lunch", []),
    ("hang on, someone's at the door", []),
]  # fmt: skip


def expected(items: list[lexical.Item], want: list[tuple[str, str]]) -> set[tuple[str, str]] | None:
    out = set()
    for words, act in want:
        hit = next((it for it in items if words.lower() in it.title.lower()), None)
        if hit is None:
            return None  # that item is not in the queue any more: skip the drill
        out.add((hit.id, act))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:8090/v1")
    ap.add_argument("--model", default="local")
    ap.add_argument("--email", default="demo@example.com")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()

    db.init_pool()
    with db.admin_conn() as conn:
        row = db.query_one(conn, "SELECT tenant_id FROM users WHERE email = %s", (args.email,))
    if not row:
        raise SystemExit(f"no user {args.email}: run the seed first")
    session = Session.system(row["tenant_id"])
    llm = OpenAICompatProvider(agent.APP, model=args.model, base_url=args.base_url,
                               api_key="local", timeout=args.timeout)  # fmt: skip

    with db.tenant_conn(session) as conn:
        ids = [n["proposal"]["id"] for n in views.home(conn)["needs_you"] if n["type"] == "proposal"]
        items, _rows = agent.load_items(conn, ids)
    print(f"{len(items)} pending items · {args.model} @ {args.base_url}\n")

    title = {it.id: it.title[:34] for it in items}

    def show(s: set[tuple[str, str]]) -> str:
        return ", ".join(f"{a} “{title[i]}”" for i, a in sorted(s, key=str)) or "nothing"

    ms_all, ok_model, ok_lex, ran = [], 0, 0, 0
    for remark, want in DRILLS:
        exp = expected(items, want)
        if exp is None:
            print(f"skip  {remark!r} (item gone)")
            continue
        ran += 1
        lex = lexical.match(remark, items, focus=None, history=[])
        shown = agent.prompt_items(items, {x["id"] for x in lex})
        got_lex = {(o["item"].id, o["action"]) for o in agent.validate(lex, items, remark, by_short=False)}
        t0 = time.monotonic()
        try:
            res = llm.complete(agent.SYSTEM, agent.build_message(shown, remark, focus=None, history=[]),
                               json_schema=agent.SCHEMA, max_tokens=320)  # fmt: skip
            data = res.data if isinstance(res.data, dict) else extract_json(res.text or "")
            raw = data.get("intents") if isinstance(data, dict) else None
            got = None if not isinstance(raw, list) else {
                (o["item"].id, o["action"]) for o in agent.validate(raw, shown, remark, by_short=True)}  # fmt: skip
            note = f"{res.tokens_in}+{res.tokens_out} tok"
        except Exception as e:  # noqa: BLE001 — a drill reports the failure and moves on
            got, note = None, f"{type(e).__name__}: {e}"[:80]
        ms = int((time.monotonic() - t0) * 1000)
        ms_all.append(ms)
        ok_model += got == exp
        ok_lex += got_lex == exp
        print(f"{'ok  ' if got == exp else 'MISS'}  {ms:>6} ms  {remark!r}")
        if got != exp:
            print(f"        wanted {show(exp)}\n        model  {'unreadable answer' if got is None else show(got)}  ({note})")
        if got_lex != exp:
            print(f"        (matcher alone: {show(got_lex)})")

    if ran:
        print(f"\nmodel {ok_model}/{ran} · matcher alone {ok_lex}/{ran} · "
              f"median {int(statistics.median(ms_all))} ms · slowest {max(ms_all)} ms")  # fmt: skip


if __name__ == "__main__":
    main()
