#!/usr/bin/env python3
"""Compare current Python checks with frozen GPT-5.6 Sol requirement verdicts.

The comparison is diagnostic, not an accuracy score: an LLM disagreement is a case for
human adjudication, not proof that the Python check is wrong.  By default this uses exactly
the twelve models and held-out cells reported in the paper across bare, catalog, and rich.

Usage:
    python tools/audit_python_checks.py
    python tools/audit_python_checks.py --requirement BATCH.common.invokes_application
    python tools/audit_python_checks.py --out tmp/python_check_disagreements.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from judge.checks import evaluate  # noqa: E402

TRIN = ROOT / "data" / "corpus" / "v10"
FREEZE = ROOT / "paper" / "paperv4" / "FREEZE.json"
ARMS = ("bare", "cat", "rich")
OPEN = {"gemma-4-31b", "gpt-oss-120b", "inkling-bf16", "llama-3.1-8b",
        "nemotron-3-ultra"}
COMMERCIAL = {"claudehaiku45", "claudeopus5", "claudesonnet5",
              "gemini31flashlite", "gemini35flash", "gpt56luna", "gpt56sol"}
MODELS = OPEN | COMMERCIAL
DECIDED = {"satisfied", "violated", "not_applicable"}


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open() if line.strip()]


def key(row: dict) -> tuple[str, str, str, str]:
    return row["model"], row["subtask"], row["app"], row["system"]


def source_rows(arm: str, held_out: set[str]) -> tuple[list[dict], list[dict]]:
    answers, grades = [], []
    for suffix, models in (("", OPEN), ("_ho", COMMERCIAL)):
        ap = TRIN / f"answers_v10{arm}{suffix}.jsonl"
        gp = TRIN / f"grades_v10{arm}{suffix}__gpt56sol__r34__SKILLMODE__run1.jsonl"
        answers.extend(r for r in read_jsonl(ap)
                       if r.get("model") in models
                       and f'{r["app"]}@{r["system"]}' in held_out)
        grades.extend(r for r in read_jsonl(gp)
                      if r.get("model") in models
                      and f'{r["app"]}@{r["system"]}' in held_out)
    return answers, grades


def audit(requirement: str | None = None) -> tuple[list[dict], Counter, dict]:
    held_out = set(json.loads(FREEZE.read_text())["split"]["test"])
    rows: list[dict] = []
    totals = Counter()
    groups: dict[tuple[str, str], Counter] = defaultdict(Counter)

    for arm in ARMS:
        answers, grades = source_rows(arm, held_out)
        answer_by_key = {key(r): r for r in answers if r.get("answer")}
        grade_by_key = {key(r): r for r in grades}
        totals["answers"] += len(answer_by_key)
        totals["grades"] += len(grade_by_key)

        for cell in sorted(answer_by_key.keys() & grade_by_key.keys()):
            ans, grade = answer_by_key[cell], grade_by_key[cell]
            checks = evaluate(ans["subtask"], ans["app"], ans["system"], ans["answer"])
            for rid, llm in grade.get("requirements", {}).items():
                if requirement and rid != requirement:
                    continue
                totals["llm_verdicts"] += 1
                py = checks.get(rid)
                if not py or py.get("verdict") not in DECIDED:
                    totals["python_abstained"] += 1
                    groups[(ans["subtask"], rid)]["abstained"] += 1
                    continue
                pver, lver = py["verdict"], llm.get("verdict")
                totals["python_decided"] += 1
                groups[(ans["subtask"], rid)]["decided"] += 1
                agree = pver == lver
                totals["agree" if agree else "disagree"] += 1
                groups[(ans["subtask"], rid)]["agree" if agree else "disagree"] += 1
                if not agree:
                    totals[f"{lver}->{pver}"] += 1
                    rows.append({
                        "arm": arm, "model": ans["model"], "subtask": ans["subtask"],
                        "app": ans["app"], "system": ans["system"], "requirement": rid,
                        "llm_verdict": lver, "llm_evidence": llm.get("evidence", ""),
                        "python_verdict": pver, "python_evidence": py.get("evidence", ""),
                        "answer": ans["answer"],
                    })
    return rows, totals, groups


def pct(n: int, d: int) -> str:
    return f"{100*n/d:.1f}%" if d else "--"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requirement")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--top", type=int, default=20)
    args = ap.parse_args()

    disagreements, totals, groups = audit(args.requirement)
    print(f"{totals['answers']} answered cells matched to {totals['grades']} grades")
    print(f"Python coverage: {totals['python_decided']}/{totals['llm_verdicts']} "
          f"({pct(totals['python_decided'], totals['llm_verdicts'])})")
    print(f"Agreement where Python decided: {totals['agree']}/{totals['python_decided']} "
          f"({pct(totals['agree'], totals['python_decided'])})")
    print(f"Disagreements: {totals['disagree']}")
    for direction, n in sorted(((k, v) for k, v in totals.items() if "->" in k),
                               key=lambda kv: -kv[1]):
        print(f"  {direction:<34}{n:>5}")

    print("\nHighest-disagreement checks:")
    print(f"{'subtask':<22}{'requirement':<44}{'dec':>6}{'diff':>7}{'agree':>8}")
    ordered = sorted(groups.items(), key=lambda kv: (-kv[1]["disagree"], kv[0]))
    for (subtask, rid), c in ordered[:args.top]:
        print(f"{subtask:<22}{rid:<44}{c['decided']:>6}{c['disagree']:>7}"
              f"{pct(c['agree'], c['decided']):>8}")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w") as f:
            for row in disagreements:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"\nWrote {len(disagreements)} disagreements to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
