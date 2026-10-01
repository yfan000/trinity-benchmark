#!/usr/bin/env python3
"""Repair-efficiency metrics: Solve@k, conditional recovery, turns-to-correct, cost-to-correct.

READ THE CURVE WITH TWO CAUTIONS BUILT IN HERE, not added afterwards.

1. TURNS-TO-CORRECT IS CENSORED. Items unsolved at the cap have no first-correct round; averaging
   over only the solved ones reports the mean of a biased subsample and makes a model that fixes
   two easy cells look better than one that fixes thirty hard ones. The median is reported over
   ALL attempted items with unsolved counted as beyond the cap, and the censored count is printed
   beside it every time.

2. A RISING CURVE IS NOT REPAIR UNTIL IT BEATS RESAMPLE. The models answer at temperature > 0, so
   drawing again changes the answer with no feedback at all. `critique` is compared against
   `resample` at equal k by exact McNemar on the paired solved/unsolved outcome, reusing
   `audit/ab.py:mcnemar`. The checklist asks for exactly this separation.

A third caution the data forces: llama-3.1-8b is 75 of the 161 failing cells, so a pooled curve is
largely one model's curve. Everything is reported per model as well as pooled, and the pooled line
is labelled as dominated where one model exceeds 40% of the items.

Usage:
    python -m audit.repair_curve --arm rich --judge gpt56sol --rubric r33 --k 3
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from audit.ab import mcnemar                                          # noqa: E402

_CV = __import__("os").environ.get("TRINITY_CORPUS", "v10")
TRIN = ROOT / "data" / "corpus" / _CV
ITEM = ("model", "subtask", "app", "system")


def load(arm: str, condition: str, judge: str, rubric: str) -> dict[tuple, list[dict]]:
    p = TRIN / f"repair_{_CV}{arm}__{condition}__{judge}__{rubric}.jsonl"
    if not p.exists():
        return {}
    by: dict[tuple, list[dict]] = defaultdict(list)
    for r in map(json.loads, p.open()):
        by[tuple(r[k] for k in ITEM)].append(r)
    for v in by.values():
        v.sort(key=lambda r: r["turn"])
    return by


def first_correct(rounds: list[dict]) -> int | None:
    for r in rounds:
        if r.get("passed"):
            return r["turn"]
    return None


def curve(by: dict[tuple, list[dict]], k: int) -> dict:
    n = len(by)
    fc = {it: first_correct(rs) for it, rs in by.items()}
    solved = {it: t for it, t in fc.items() if t is not None}
    # Solve@t counts an item once it is solved at or before round t. Round 0 is the original
    # answer, which for every item in this file is a FAILURE by construction -- these are the
    # cells that did not pass. So Solve@0 = 0 and the curve starts from the floor.
    cum = [0] + [sum(1 for t in solved.values() if t <= r) for r in range(1, k + 1)]
    calls = sum(len(rs) for rs in by.values())
    secs = sum(r.get("latency_s") or 0 for rs in by.values() for r in rs)
    return {"n": n, "cum": cum, "solved": len(solved), "unsolved": n - len(solved),
            "turns": sorted(solved.values()), "calls": calls, "secs": secs,
            "fc": fc}


def fmt(c: dict, k: int, label: str) -> str:
    n = c["n"] or 1
    cells = " ".join(f"{c['cum'][r]:>3}/{c['n']:<3}{100*c['cum'][r]/n:>4.0f}%"
                     for r in range(1, k + 1))
    # median over ALL items, unsolved treated as beyond the cap
    allv = c["turns"] + [k + 1] * c["unsolved"]
    med = statistics.median(allv) if allv else float("nan")
    med_s = f">{k}" if med > k else f"{med:g}"
    rec = 100 * c["solved"] / n
    cps = (c["calls"] / c["solved"]) if c["solved"] else float("inf")
    return (f"  {label:<20}{cells}   rec {rec:>4.0f}%  med {med_s:>3} "
            f"(cens {c['unsolved']:>3})  {c['calls']:>4} calls  "
            f"{cps:>5.1f}/solve  {c['secs']/60:>5.1f}min")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="rich")
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r33")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--conditions", default="critique,resample")
    a = ap.parse_args()
    conds = a.conditions.split(",")
    data = {c: load(a.arm, c, a.judge, a.rubric) for c in conds}
    data = {c: v for c, v in data.items() if v}
    if not data:
        print("no repair files found"); return 1

    hdr = " ".join(f"Solve@{r}".rjust(11) for r in range(1, a.k + 1))
    for cond, by in data.items():
        print(f"\n=== {cond}  (arm {a.arm}, judge {a.judge}, rubric {a.rubric}, k={a.k}) ===")
        print(f"  {'':<20}{hdr}   recov   median turns      cost")
        print(fmt(curve(by, a.k), a.k, "ALL"))
        per = defaultdict(dict)
        for it, rs in by.items():
            per[it[0]][it] = rs
        for m, sub in sorted(per.items()):
            share = 100 * len(sub) / len(by)
            tag = f"{m} ({share:.0f}%)" if share >= 40 else m
            print(fmt(curve(sub, a.k), a.k, tag))
        if max(len(s) for s in per.values()) / len(by) >= 0.40:
            dom = max(per, key=lambda m: len(per[m]))
            print(f"  NOTE pooled line is dominated by {dom} "
                  f"({len(per[dom])}/{len(by)} items)")
        paths = defaultdict(int)
        for rs in by.values():
            for r in rs:
                paths[r.get("critique_path", "?")] += 1
        if cond != "resample":
            tot = sum(paths.values()) or 1
            print("  feedback path: " + ", ".join(
                f"{k2} {v} ({100*v/tot:.0f}%)" for k2, v in sorted(paths.items())))
            if paths.get("rule_only", 0) / tot > 0.25:
                print("  WARNING >25% fell back to rule_only — this is partly a rule-only arm")

    if "critique" in data and "resample" in data:
        shared = set(data["critique"]) & set(data["resample"])
        b = c_ = 0
        for it in shared:
            x = first_correct(data["critique"][it]) is not None
            y = first_correct(data["resample"][it]) is not None
            b += (x and not y); c_ += (y and not x)
        p = mcnemar(b, c_)
        print(f"\n=== critique vs resample, paired on {len(shared)} items, exact McNemar ===")
        print(f"  critique solved & resample did not : {b}")
        print(f"  resample solved & critique did not : {c_}")
        print(f"  p = {p:.4f}" + ("  (significant at .05)" if p < .05 else "  (not significant)"))
        if b + c_ < 6:
            print("  UNDERPOWERED: exact McNemar needs >=6 one-directional flips to reach p<.05")
    return 0


if __name__ == "__main__":
    sys.exit(main())
