"""Numbers, the text report, and the per-owner SVG chart."""

from __future__ import annotations

from pathlib import Path


def _mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def thirds(h: list[dict], key: str) -> tuple[float, float]:
    n = len(h)
    k = max(n // 3, 1)
    return _mean(r[key] for r in h[:k]), _mean(r[key] for r in h[-k:])


def summarize(res: dict) -> dict:
    h = res["history"]
    first, last = thirds(h, "decisions")
    e_first, e_last = thirds(h, "edits")
    preds = sum(r["predictions"] for r in h)
    agreed = sum(r["agreed"] for r in h)
    fc = res.get("first_confirm_round")
    before = [r for r in h if fc is None or r["n"] < fc]
    after = [r for r in h if fc is not None and r["n"] >= fc]
    auto_after = sum(r["auto_accepts"] for r in after)
    fa_after = sum(r["false_accepts"] for r in after)
    k = max(len(h) // 3, 1)
    last_scopes = h[-1]["scopes"] if h else {}
    return {
        "owner": res["owner"],
        "rounds": len(h),
        "decisions_first_third": round(first, 2),
        "decisions_last_third": round(last, 2),
        "edits_first_third": round(e_first, 2),
        "edits_last_third": round(e_last, 2),
        "human_decisions": sum(r["decisions"] for r in h),
        "agreement": round(agreed / preds, 3) if preds else None,
        "predictions": preds,
        "agreement_last_third": (
            round(sum(r["agreed"] for r in h[-k:]) / max(sum(r["predictions"] for r in h[-k:]), 1), 3)
        ),
        "auto_accepts": sum(r["auto_accepts"] for r in h),
        "auto_before_confirm": sum(r["auto_accepts"] for r in before),
        "derived_auto": sum(r["derived_by_prior"] for r in h),
        "false_accepts": sum(r["false_accepts"] for r in h),
        "false_accepts_after_confirm": fa_after,
        "false_accept_rate_after_confirm": round(fa_after / auto_after, 3) if auto_after else 0.0,
        "false_rejects": sum(r["false_rejects"] for r in h),
        "handovers": sum(r["handovers"] for r in h),
        "escalations": sum(r["escalations"] for r in h),
        "facts_raised": sum(r["facts_raised"] for r in h),
        "fact_decisions": sum(r["fact_decisions"] for r in h),
        "contested": sum(r["contested_new"] for r in h),
        "demoted": sum(r["demoted_new"] for r in h),
        "reopens": sum(r["reopens"] for r in h),
        "owner_forgets": sum(r["owner_forgets"] for r in h),
        "out_of_scope": sum(r["out_of_scope"] for r in h),
        "first_fact_round": res.get("first_fact_round"),
        "first_confirm_round": fc,
        "tokens": sum(r["tokens"] for r in h),
        "llm_calls": sum(r["llm_calls"] for r in h),
        "priors_end": h[-1]["priors"] if h else {},
        "reviewer_confirmed_end": sorted(k for k, v in last_scopes.items() if v == "confirmed"),
        "policy_version_end": h[-1]["policy_version"] if h else 0,
    }


def text(res: dict) -> str:
    s = summarize(res)
    lines = [
        f"== {s['owner']} ({s['rounds']} rounds, model: {res.get('model', 'fake')}) ==",
        f"human decisions/round: first third {s['decisions_first_third']}, "
        f"last third {s['decisions_last_third']} (total {s['human_decisions']})",
        f"edits/round: first third {s['edits_first_third']}, last third {s['edits_last_third']}",
        f"reviewer agreement: {s['agreement']} over {s['predictions']} shadow predictions "
        f"(last third {s['agreement_last_third']}); hand-overs {s['handovers']}, "
        f"escalations {s['escalations']}",
        f"auto-accepts {s['auto_accepts']} (before first confirm: {s['auto_before_confirm']}, "
        f"by a non-confirmed prior: {s['derived_auto']}); false accepts {s['false_accepts']} "
        f"(after confirm {s['false_accepts_after_confirm']}, rate "
        f"{s['false_accept_rate_after_confirm']}); false rejects {s['false_rejects']}",
        f"facts raised {s['facts_raised']} (first in round {s['first_fact_round']}, first "
        f"confirmed in round {s['first_confirm_round']}); contested {s['contested']}, reviewer "
        f"demotions {s['demoted']}, reopens {s['reopens']}, owner forgets {s['owner_forgets']}",
        f"priors at the end: {s['priors_end']}; reviewer confirmed: "
        f"{', '.join(s['reviewer_confirmed_end']) or 'none'}; policy version "
        f"{s['policy_version_end']}; tokens {s['tokens']} over {s['llm_calls']} calls",
    ]
    return "\n".join(lines)


def table(results: list[dict]) -> str:
    cols = [("owner", "owner"), ("dec 1st⅓", "decisions_first_third"),
            ("dec last⅓", "decisions_last_third"), ("edits 1st⅓", "edits_first_third"),
            ("edits last⅓", "edits_last_third"), ("agree", "agreement"),
            ("auto", "auto_accepts"), ("false acc", "false_accepts"),
            ("FA after conf", "false_accepts_after_confirm"), ("false rej", "false_rejects"),
            ("facts", "facts_raised"), ("contested", "contested"), ("demoted", "demoted")]  # fmt: skip
    rows = [summarize(r) for r in results]
    head = "| " + " | ".join(c for c, _ in cols) + " |"
    sep = "|" + "|".join("---" for _ in cols) + "|"
    body = ["| " + " | ".join(str(r[k]) for _, k in cols) + " |" for r in rows]
    return "\n".join([head, sep, *body])


# --- chart -------------------------------------------------------------------------------

W, H, PAD_L, PAD_R, PAD_T, PAD_B = 640, 260, 36, 16, 28, 30


def write_svg(res: dict, path: Path) -> Path:
    """Flat, chrome-less: human decisions per round (bars), reviewer agreement
    (line, 0–1 on the right scale), false accepts (marks). Light/dark via
    prefers-color-scheme."""
    h = res["history"]
    n = max(len(h), 1)
    ymax = max([r["decisions"] for r in h] + [1])
    pw, ph = W - PAD_L - PAD_R, H - PAD_T - PAD_B
    bw = pw / n

    def x(i: float) -> float:
        return PAD_L + i * bw

    def y(v: float) -> float:
        return PAD_T + ph - (v / ymax) * ph

    bars = "".join(
        f'<rect class="bar" x="{x(i) + bw * 0.15:.1f}" y="{y(r["decisions"]):.1f}" '
        f'width="{bw * 0.7:.1f}" height="{PAD_T + ph - y(r["decisions"]):.1f}"/>'
        for i, r in enumerate(h)
    )
    pts, run_a, run_n = [], 0, 0
    for i, r in enumerate(h):
        run_a += r["agreed"]
        run_n += r["predictions"]
        if r["predictions"]:
            # a 5-round window: per-round agreement on 1–4 samples is noise
            win = h[max(0, i - 4): i + 1]
            a = sum(w["agreed"] for w in win) / max(sum(w["predictions"] for w in win), 1)
            pts.append(f"{x(i + 0.5):.1f},{PAD_T + ph - a * ph:.1f}")
    line = f'<polyline class="agree" points="{" ".join(pts)}"/>' if pts else ""
    marks = "".join(
        f'<circle class="fa" cx="{x(i + 0.5):.1f}" cy="{PAD_T + 6:.1f}" r="{min(2 + r["false_accepts"], 6)}"/>'
        for i, r in enumerate(h) if r["false_accepts"]
    )  # fmt: skip
    ticks = "".join(
        f'<text class="t" x="{x(i + 0.5):.1f}" y="{H - 10}" text-anchor="middle">{r["n"]}</text>'
        for i, r in enumerate(h) if r["n"] == 1 or r["n"] % 10 == 0
    )  # fmt: skip
    events = ""
    for key, label in (("switch", "switch"), ("rule_round", "rule added"),
                       ("first_confirm_round", "first confirm")):  # fmt: skip
        if res.get(key):
            xi = x(res[key] - 1)
            events += (f'<line class="ev" x1="{xi:.1f}" x2="{xi:.1f}" y1="{PAD_T}" '
                       f'y2="{PAD_T + ph}"/><text class="t" x="{xi + 3:.1f}" y="{PAD_T + 10}">'
                       f"{label}</text>")  # fmt: skip
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="{res['owner']}: human decisions per round, reviewer agreement, false accepts">
<style>
.bg{{fill:#ffffff}} .bar{{fill:#9aa5b1}} .agree{{fill:none;stroke:#2f6fdb;stroke-width:2}}
.fa{{fill:#d1453b}} .t{{font:11px system-ui,sans-serif;fill:#5b6470}} .h{{font:600 12px system-ui,sans-serif;fill:#1f2933}}
.ax{{stroke:#d9dee4;stroke-width:1}} .ev{{stroke:#5b6470;stroke-dasharray:3 3;stroke-width:1}}
@media (prefers-color-scheme: dark) {{
.bg{{fill:#15181c}} .bar{{fill:#4b5563}} .agree{{stroke:#6ea0ff}} .fa{{fill:#ff6b61}}
.t{{fill:#9aa5b1}} .h{{fill:#e5e9ee}} .ax{{stroke:#2a2f36}} .ev{{stroke:#9aa5b1}} }}
</style>
<rect class="bg" width="{W}" height="{H}"/>
<text class="h" x="{PAD_L}" y="16">{res['owner']}: human decisions per round (bars, max {ymax}) · reviewer agreement, 5-round window (line, 0–1) · false accepts (red)</text>
<line class="ax" x1="{PAD_L}" x2="{W - PAD_R}" y1="{PAD_T + ph}" y2="{PAD_T + ph}"/>
<line class="ax" x1="{PAD_L}" x2="{W - PAD_R}" y1="{PAD_T}" y2="{PAD_T}"/>
<text class="t" x="{PAD_L - 6}" y="{PAD_T + ph}" text-anchor="end">0</text>
<text class="t" x="{PAD_L - 6}" y="{PAD_T + 8}" text-anchor="end">{ymax}</text>
{bars}{events}{line}{marks}{ticks}
</svg>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg)
    return path
