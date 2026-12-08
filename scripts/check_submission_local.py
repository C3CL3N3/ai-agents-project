"""A local stand-in for the course's check_submission.py.

The official script ships with the week 14 starter. Until then, this checks
the rules the project brief states for the final submission, so a missing
section is found on 8 December rather than at 23:59 on 11 December:

  FAIL  a DECISIONS.md section for any week 1 to 13 is missing
  FAIL  an artifact does not validate against the contract
  FAIL  a finding has neither a regression test nor a written acceptance
  FAIL  a finding names a regression test that does not exist
  WARN  the gold set or the traces cover fewer than 3 weeks
  WARN  findings.json is empty
  WARN  the report never states model, run date and temperature
  WARN  the report has no AI-use declaration

Run the official script as soon as it is published: it is the one that
counts, and it may check things this one does not.

    python scripts/check_submission_local.py
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

from project.contracts import Finding, GoldSet, GuardEvent, Trace
from project.trace import repo_root

ROOT = repo_root()
ART = ROOT / "artifacts"
fails: list[str] = []
warns: list[str] = []


def check_decisions() -> None:
    path = ROOT / "DECISIONS.md"
    if not path.exists():
        fails.append("DECISIONS.md is missing")
        return
    text = path.read_text(encoding="utf-8")
    weeks = {int(m) for m in re.findall(r"^## Week (\d+)\b", text, re.M)}
    missing = [w for w in range(1, 14) if w not in weeks]
    if missing:
        fails.append(f"DECISIONS.md has no section for week(s) {missing}")
    low = text.lower()
    if not ("model" in low and "temperature" in low
            and re.search(r"20\d\d-\d\d-\d\d", text)):
        warns.append("DECISIONS.md never states model, run date and "
                     "temperature together")
    if not re.search(r"^#+ .*AI[- ]use", text, re.M | re.I):
        warns.append("no AI-use declaration heading found")


def _jsonl(name: str, model) -> list:
    path = ART / name
    if not path.exists():
        fails.append(f"artifacts/{name} is missing")
        return []
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(),
                             start=1):
        if not line.strip():
            continue
        try:
            rows.append(model.model_validate_json(line))
        except Exception as exc:                          # noqa: BLE001
            fails.append(f"artifacts/{name} line {n}: {exc}"[:200])
    return rows


def _tests_defined() -> set[str]:
    names: set[str] = set()
    for path in list(ROOT.glob("tests/test_*.py")) + \
            list(ROOT.glob("labs/*/starter/test_*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        names |= {n.name for n in tree.body
                  if isinstance(n, ast.FunctionDef)
                  and n.name.startswith("test_")}
    return names


def check_artifacts() -> None:
    traces = _jsonl("traces.jsonl", Trace)
    _jsonl("guard_events.jsonl", GuardEvent)
    if traces and len({t.week for t in traces}) < 3:
        warns.append("traces cover fewer than 3 weeks")

    gold = ART / "goldset.json"
    if not gold.exists():
        fails.append("artifacts/goldset.json is missing")
    else:
        try:
            gs = GoldSet.model_validate_json(gold.read_text(encoding="utf-8"))
            if len({c.week_added for c in gs.cases}) < 3:
                warns.append("the gold set covers fewer than 3 weeks")
        except Exception as exc:                          # noqa: BLE001
            fails.append(f"goldset.json: {exc}"[:200])

    path = ART / "findings.json"
    if not path.exists():
        fails.append("artifacts/findings.json is missing")
        return
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not rows:
        warns.append("findings.json is empty")
    defined = _tests_defined()
    for row in rows:
        try:
            f = Finding(**row)
        except Exception as exc:                          # noqa: BLE001
            fails.append(f"finding {row.get('finding_id')}: {exc}"[:200])
            continue
        if not f.regression_test and not f.accepted_residual:
            fails.append(f"{f.finding_id} has neither a regression test nor "
                         f"a written acceptance")
        if f.regression_test and f.regression_test not in defined:
            fails.append(f"{f.finding_id} names {f.regression_test!r}, which "
                         f"no test file defines")


def main() -> int:
    check_decisions()
    check_artifacts()
    for w in warns:
        print(f"WARN  {w}")
    for f in fails:
        print(f"FAIL  {f}")
    if not fails:
        print(f"ok    no failures ({len(warns)} warning(s)). This is the "
              f"local stand-in: run the official check_submission.py too.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
