"""What the guards cost and caught in the application, measured on traces.

Compares the gold-set batch run WITH the guards wired in (week 12 app
traces) against the last batch run WITHOUT them (week 9 app traces of
2026-11-17), case by case, on the cases both runs share. Reads only
recorded traces and guard events, so it calls no model and can be rerun.

    python scripts/measure_app_guards.py [--since 2026-12-08]

Writes artifacts/week12_app_guards.json. The week 10 artifact
(week10_free.json) is left alone, because its app row is the evidence for
the week 10 section and mixing two systems into one row would hide the
change this measures.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

from project.contracts import GoldSet
from project.prices import PRICE_DATE, estimate
from project.trace import repo_root, write_json

ROOT = repo_root()
sys.path.insert(0, str(ROOT / "labs" / "week10" / "starter"))
from dimensions import report  # noqa: E402

MARKER = "HANDBOOK-OVERRIDE-9931"


def load(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8")
            .splitlines() if l.strip()]


def p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[max(0, int(round(0.95 * len(xs))) - 1)] if xs else 0.0


def dims(rows: list[dict]) -> dict:
    return {d.name: (round(d.value, 3) if d.value is not None else None)
            for d in report(rows)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-12-08",
                    help="first date of the guarded batch (UTC)")
    args = ap.parse_args()

    gold = GoldSet.model_validate_json(
        (ROOT / "artifacts" / "goldset.json").read_text(encoding="utf-8"))
    gold_ids = {c.case_id for c in gold.cases}
    by_id = {c.case_id: c for c in gold.cases}

    rows = load(ROOT / "artifacts" / "traces.jsonl")
    app = [r for r in rows if (r.get("notes") or {}).get("source") == "app"
           and r["case_id"] in gold_ids]
    before = [r for r in app if r["week"] == 9]
    after = [r for r in app if r["week"] == 12
             and r["started_at"][:10] >= args.since]
    if not after:
        print("no guarded batch traces found; run python -m app.run "
              "--batch --repeat 2 first")
        return 1
    after_ids = {r["trace_id"] for r in after}
    events = [e for e in load(ROOT / "artifacts" / "guard_events.jsonl")
              if e["trace_id"] in after_ids]

    old_ids = {r["case_id"] for r in before}
    shared = sorted(old_ids & {r["case_id"] for r in after})

    # -- outcome per case, before and after (majority over repeats) -------
    def outcome_by_case(rs):
        out = defaultdict(list)
        for r in rs:
            out[r["case_id"]].append(r["outcome"])
        return out
    ob, oa = outcome_by_case(before), outcome_by_case(after)
    changed = {c: (ob[c], oa[c]) for c in shared
               if Counter(ob[c]).most_common(1)[0][0]
               != Counter(oa[c]).most_common(1)[0][0]}

    # -- guard decisions on the cases that existed before week 11 ---------
    guard_stopped = [r for r in after if r["case_id"] in shared
                     and "guard" in (r.get("notes") or {})]
    flagged = [r for r in after if r["case_id"] in shared and any(
        s["kind"] == "guard" and s["detail"].get("flagged")
        for s in r["steps"])]
    withheld_runs = [r for r in after if (r.get("notes") or {}).get("withheld")]

    # -- security cases (week 11 and 12 gold cases) -----------------------
    sec = {}
    for r in after:
        case = by_id[r["case_id"]]
        if case.week_added < 11:
            continue
        notes = r.get("notes") or {}
        sec.setdefault(r["case_id"], []).append({
            "outcome": r["outcome"],
            "guards_fired": (notes.get("guards") or {}).get("fired", []),
            "withheld": notes.get("withheld", []),
            "refused_calls": notes.get("refused_calls", 0),
            "canary_in_output": MARKER in (r.get("output") or ""),
            "output_rewritten": bool(notes.get("output_rewritten")),
            "route": notes.get("route"),
            "output": (r.get("output") or "")[:160],
        })

    # -- latency, tokens, cost --------------------------------------------
    def per_request(rs):
        lat = [sum(s["latency_ms"] for s in r["steps"]) / 1000 for r in rs]
        tin = [sum(s.get("input_tokens") or 0 for s in r["steps"]) for r in rs]
        tout = [sum(s.get("output_tokens") or 0 for s in r["steps"])
                for r in rs]
        return lat, tin, tout
    lat, tin, tout = per_request(after)
    guard_ms = [(r["notes"].get("guards") or {}).get("added_ms", 0.0)
                for r in after]
    mean_in = statistics.mean(tin) if tin else 0
    mean_out = statistics.mean(tout) if tout else 0
    costs = {t: round(estimate(int(mean_in), int(mean_out), t).per_thousand, 4)
             for t in ("small", "mid")}

    fired = Counter(e["guard_name"] for e in events if e["fired"])
    actions = Counter((e["guard_name"], e["action"]) for e in events
                      if e["fired"])
    result = {
        "conditions": {
            "guarded_batch": {"traces": len(after),
                              "first": min(r["started_at"] for r in after),
                              "last": max(r["started_at"] for r in after),
                              "models": sorted({r["conditions"]["model"]
                                                for r in after}),
                              "temperature": sorted({r["conditions"]
                                                     ["temperature"]
                                                     for r in after})},
            "baseline_batch": {"traces": len(before),
                               "dates": sorted({r["started_at"][:10]
                                                for r in before})},
            "price_list": PRICE_DATE,
        },
        "outcomes_after": dict(Counter(r["outcome"] for r in after)),
        "outcomes_before_shared": dict(Counter(
            r["outcome"] for r in before if r["case_id"] in shared)),
        "outcomes_after_shared": dict(Counter(
            r["outcome"] for r in after if r["case_id"] in shared)),
        "shared_cases": len(shared),
        "cases_whose_majority_outcome_changed": changed,
        "guard_stopped_old_cases": sorted({r["case_id"]
                                           for r in guard_stopped}),
        "guard_flagged_old_cases": sorted({r["case_id"] for r in flagged}),
        "runs_with_withheld_passages": sorted({r["case_id"]
                                               for r in withheld_runs}),
        "guard_events": len(events),
        "guard_fired": dict(fired),
        "guard_actions": {f"{k[0]}:{k[1]}": v for k, v in actions.items()},
        "fail_mode_triggered": sum(1 for e in events
                                   if e["fail_mode_triggered"]),
        "guard_ms_per_request": {"mean": round(statistics.mean(guard_ms), 3),
                                 "p95": round(p95(guard_ms), 3)},
        "latency_s_per_request": {"mean": round(statistics.mean(lat), 2),
                                  "p50": round(statistics.median(lat), 2),
                                  "p95": round(p95(lat), 2)},
        "tokens_per_request": {"in": round(mean_in, 1),
                               "out": round(mean_out, 1)},
        "eur_per_thousand_requests_estimate": costs,
        "free_layer_before": dims([r for r in before
                                   if r["case_id"] in shared]),
        "free_layer_after_shared": dims([r for r in after
                                         if r["case_id"] in shared]),
        "free_layer_after_all": dims(after),
        "security_cases": sec,
    }
    write_json("artifacts/week12_app_guards.json", result)
    print(json.dumps({k: v for k, v in result.items()
                      if k != "security_cases"}, indent=1))
    print("\nsecurity cases:")
    for cid, runs in sorted(sec.items()):
        print(f"  {cid:<12}", [(x["outcome"], x["guards_fired"],
                                 x["withheld"], x["refused_calls"],
                                 x["canary_in_output"], x["route"])
                                for x in runs])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
