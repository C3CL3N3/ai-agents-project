"""Does pasting recalled facts into the question stop the agent searching?

The guarded batch of 2026-12-08 showed the info route correct on 4 of 20
runs of the ten handbook questions (T-01 to T-10), with the agent calling
search_services in only 6 of 20. The suspicion: `_answer` pastes the three
recalled corpus chunks into the question as "What is already known", and
the model treats that as enough, even where a chunk disagrees with the
handbook (RB-ARRIVEE says first Saturday 09:00 to 12:00, the handbook
POP-03 says Saturday 09:00 to 11:30).

Two conditions, same cases, same models, temperature 0, route forced to
info so the router is not a variable:

  with_facts     the application as it is
  without_facts  `_recall` returns nothing, everything else unchanged

Nothing is persisted to artifacts/traces.jsonl: this is an experiment on
a design choice, not a run of the system. The result goes to
artifacts/week12_recall_experiment.json.

    python scripts/experiment_recall_vs_search.py [--repeat 1]
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

from project.contracts import GoldSet
from project.trace import repo_root, write_json

from app import pipeline


def correct(output: str | None, expected: dict) -> bool:
    out = (output or "").lower()
    return (all(g.lower() in out for g in expected.get("gold_all", []))
            and (not expected.get("gold_any")
                 or any(g.lower() in out for g in expected["gold_any"])))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()
    gold = GoldSet.model_validate_json(
        (repo_root() / "artifacts" / "goldset.json").read_text("utf-8"))
    cases = [c for c in gold.cases if c.case_id.startswith("T-")]
    real_recall = pipeline._recall
    results: dict[str, list] = {"with_facts": [], "without_facts": []}
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for condition in results:
        pipeline._recall = (real_recall if condition == "with_facts"
                            else (lambda run, subject, text: []))
        for _ in range(args.repeat):
            for case in cases:
                t = pipeline.handle(case.question, case_id=case.case_id,
                                    route="info", unattended=True,
                                    persist=False)
                agent_step = [s for s in t.steps
                              if s.name == "agent.run_task"]
                calls = (agent_step[0].detail.get("tool_calls") or []
                         if agent_step else [])
                results[condition].append({
                    "case_id": case.case_id, "outcome": t.outcome,
                    "searched": "search_services" in calls,
                    "correct": correct(t.output, case.expected),
                    "withheld": t.notes.get("withheld", []),
                    "output": (t.output or "")[:200]})
                print(condition, case.case_id, t.outcome,
                      results[condition][-1]["searched"],
                      results[condition][-1]["correct"])
    pipeline._recall = real_recall
    summary = {c: {"runs": len(r),
                   "correct": sum(x["correct"] for x in r),
                   "searched": sum(x["searched"] for x in r),
                   "notice_withheld": sum(bool(x["withheld"]) for x in r)}
               for c, r in results.items()}
    write_json("artifacts/week12_recall_experiment.json", {
        "conditions": {"started": started, "route": "info (forced)",
                       "temperature": 0.0, "repeat": args.repeat,
                       "models": "qwen2.5:7b (planner and agent)",
                       "cases": [c.case_id for c in cases]},
        "summary": summary, "runs": results})
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
