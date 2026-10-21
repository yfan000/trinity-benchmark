#!/usr/bin/env python3
"""Requirement-level failure analysis: what each rung of the ladder fixes, and what survives.

PAIRED CELLS, AND COUNTS READ AS A DIAGNOSTIC ONLY. `judge/skills/knowledge_dependence.yaml`
warns that violation counts understate the unaugmented arm, because some checks return
not_evaluated when the fact they need is absent, so one bad queue can cost one violation
rather than three. Pass/fail stays the paper's endpoint; these counts are for saying WHICH
defects move, not HOW MUCH the arm improved. (For the four rules discussed in the text all 125
paired cells are evaluated in all three arms, so their movement is not a censoring artefact --
verify this before quoting any other rule's delta.)

Usage:
    python tools/build_failure_patterns.py
"""
from __future__ import annotations
import json, yaml
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
ARMS = ("bare", "cat", "rich")


def main() -> int:
    dev = set(json.loads((ROOT / "paper/paperv4/FREEZE.json").read_text())["split"]["dev"])
    kd = yaml.safe_load((ROOT / "judge/skills/knowledge_dependence.yaml").read_text())["rules"]
    cls = lambda i: kd.get(i, {}).get("class", "unclassified")
    key = lambda r: (r["model"], r["subtask"], r["app"], r["system"])

    V, E = {}, {}
    for a in ARMS:
        p = TRIN / f"grades_v10{a}__gpt56sol__r34__SKILLMODE__run1.jsonl"
        V[a] = {key(r): {i: d["verdict"] for i, d in (r["requirements"] or {}).items()}
                for r in map(json.loads, p.open())
                if f"{r['app']}@{r['system']}" not in dev}
    P = set(V["bare"]) & set(V["cat"]) & set(V["rich"])

    stat = {}
    for i in {i for a in ARMS for k in P for i in V[a][k]}:
        ev = [sum(1 for k in P if i in V[a][k]) for a in ARMS]
        vi = [sum(1 for k in P if V[a][k].get(i) == "violated") for a in ARMS]
        if max(ev):
            stat[i] = {"ev": ev, "v": vi, "cat_fix": vi[0] - vi[1], "ex_fix": vi[1] - vi[2],
                       "cls": cls(i), "full_ev": len(set(ev)) == 1}

    cat_fixed = sorted((i for i, s in stat.items() if s["cat_fix"] >= 10),
                       key=lambda i: -stat[i]["cat_fix"])
    ex_fixed = sorted((i for i, s in stat.items()
                       if s["ex_fix"] >= 4 and s["ex_fix"] >= s["cat_fix"]),
                      key=lambda i: -stat[i]["ex_fix"])
    residual = sorted((i for i, s in stat.items() if s["v"][2] >= 9),
                      key=lambda i: -stat[i]["v"][2])
    induced = sorted((i for i, s in stat.items() if s["v"][2] > s["v"][0] or s["v"][1] > s["v"][0] + 3),
                     key=lambda i: -(max(stat[i]["v"][1], stat[i]["v"][2]) - stat[i]["v"][0]))

    for title, group, k in (("FIXED BY THE CATALOGUE", cat_fixed, "cat_fix"),
                            ("FIXED BY THE WORKED EXAMPLE", ex_fixed, "ex_fix"),
                            ("SURVIVES BOTH", residual, None),
                            ("INDUCED BY AUGMENTATION", induced, None)):
        print(f"\n== {title} ==")
        print(f"{'requirement':<48}{'class':<14}{'b/c/r':>14}{'Δ':>6}")
        for i in group:
            s = stat[i]
            d = s[k] if k else s["v"][2]
            flag = "" if s["full_ev"] else "  *partial-eval"
            print(f"{i:<48}{s['cls']:<14}{'/'.join(map(str,s['v'])):>14}{d:>6}{flag}")

    agg = defaultdict(lambda: [0, 0, 0])
    for ai, a in enumerate(ARMS):
        for k2 in P:
            for i, v in V[a][k2].items():
                if v == "violated":
                    agg[cls(i)][ai] += 1
    print(f"\n== BY KNOWLEDGE CLASS ==\n{'class':<16}{'bare':>7}{'cat':>7}{'rich':>7}")
    for c, v in sorted(agg.items(), key=lambda x: -x[1][0]):
        print(f"{c:<16}{v[0]:>7}{v[1]:>7}{v[2]:>7}")
    bysub = Counter()
    for k2 in P:
        bysub[k2[1]] += sum(1 for v in V["rich"][k2].values() if v == "violated")
    print(f"\n== RESIDUAL VIOLATIONS BY SUBTASK ==")
    for s_, n in bysub.most_common():
        print(f"{s_:<24}{n:>5}")
    print(f"\npaired cells {len(P)}; residual violations {sum(bysub.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
