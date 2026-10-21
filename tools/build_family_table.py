#!/usr/bin/env python3
"""Head-to-head: facility-served open-weight models vs commercial API models.

COMPARABLE BY CONSTRUCTION. The `_ho` arms use prompts that are byte-identical to the held-out
subset the open-weight models saw (verified 88/88 on all three arms), the same judge, and the
same rubric r34. So the two blocks can be read against each other directly.

ONE MODEL GRADES ITSELF. `gpt56sol` is the judge for every grading in this project and also
appears as an answering model in the commercial set. It scores 5-6 points above the mean of
the other five commercial models on every rung. That is consistent with self-preference and
also with it simply being strong; this data cannot separate the two. It is marked, excluded
from the family means, and must not be quoted as the best commercial model.

Usage:
    python tools/build_family_table.py
"""
from __future__ import annotations
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
JUDGE_AS_MODEL = "gpt56sol"
OPEN = {"inkling-bf16": "Inkling-BF16", "nemotron-3-ultra": "Nemotron-3-Ultra",
        "gemma-4-31b": "Gemma-4-31B", "gpt-oss-120b": "GPT-OSS-120B",
        "llama-3.1-8b": "Llama-3.1-8B"}
COMM = {"claudeopus48": "Claude Opus 4.8", "claudesonnet5": "Claude Sonnet 5", "gpt56luna": "GPT-5.6 Luna",
        "gemini35flash": "Gemini 3.5 Flash", "claudehaiku45": "Claude Haiku 4.5",
        "gemini31flashlite": "Gemini 3.1 Flash Lite", "gpt56sol": "GPT-5.6 Sol"}

dev = set(json.loads((ROOT / "paper/paperv4/FREEZE.json").read_text())["split"]["dev"])
key = lambda r: (r["model"], r["subtask"], r["app"], r["system"])
ok = lambda r: (not r["fatal_error"]) and min(r["correctness"], r["completeness"],
                                              r["usability"]) >= 2


def grades(arm, ho):
    p = TRIN / f"grades_v10{arm}{'_ho' if ho else ''}__gpt56sol__r34__SKILLMODE__run1.jsonl"
    return {key(r): ok(r) for r in map(json.loads, p.open())
            if ho or f"{r['app']}@{r['system']}" not in dev}


def repair(ho):
    d = defaultdict(list)
    p = TRIN / f"repair_v10rich{'_ho' if ho else ''}__critique__gpt56sol__r34.jsonl"
    for r in map(json.loads, p.open()):
        d[key(r)].append(r)
    return d


G = {(a, ho): grades(a, ho) for a in ("bare", "cat", "rich") for ho in (False, True)}
R = {ho: repair(ho) for ho in (False, True)}


def rates(m, ho):
    out = []
    for a in ("bare", "cat", "rich"):
        ks = [k for k in G[(a, ho)] if k[0] == m]
        out.append(100 * sum(G[(a, ho)][k] for k in ks) / len(ks))
    ks = [k for k in G[("rich", ho)] if k[0] == m]
    out.append(100 * sum(1 for k in ks if G[("rich", ho)][k]
                         or any(x["passed"] for x in R[ho].get(k, []))) / len(ks))
    return out, len(ks)


COLS = ["bare", "+catalog", "+example", "+repair"]
rows = []
for fam, fams, ho in (("Open-weight, facility-served", OPEN, False),
                      ("Commercial, API", COMM, True)):
    body = [(lab, *rates(m, ho), m) for m, lab in fams.items()]
    body.sort(key=lambda t: -t[1][2])
    pool = [m for m in fams if m != JUDGE_AS_MODEL]
    mean = []
    for a in ("bare", "cat", "rich"):
        ks = [k for k in G[(a, ho)] if k[0] in pool]
        mean.append(100 * sum(G[(a, ho)][k] for k in ks) / len(ks))
    ks = [k for k in G[("rich", ho)] if k[0] in pool]
    mean.append(100 * sum(1 for k in ks if G[("rich", ho)][k]
                          or any(x["passed"] for x in R[ho].get(k, []))) / len(ks))
    rows.append((fam, body, mean, len(ks)))

print(f"{'model':<24}" + "".join(f"{c:>11}" for c in COLS) + f"{'n':>6}")
L = [r"\begin{table}[t]", r"\centering",
     r"\caption{Pass rate (\%) by model family across the augmentation ladder and after "
     r"iterative repair, held-out anchors. Both families answer byte-identical prompts and are "
     r"graded by the same judge under rubric r34. Best in each column within each family is "
     r"bold. $^{\dagger}$GPT-5.6 Sol is also the judge for every grading in this paper; it "
     r"scores 5--6 points above the mean of the other commercial models on every rung, which "
     r"this data cannot distinguish from self-preference. It is excluded from the family mean "
     r"and should not be read as the strongest commercial model. Family means therefore cover "
     r"five models each.}",
     r"\label{tab:families}", r"\footnotesize", r"\setlength{\tabcolsep}{5pt}",
     r"\begin{tabular}{lcccc r}", r"\toprule",
     r"Model & bare & +catalog & +example & +repair & $n$ \\"]
for fam, body, mean, n in rows:
    L += [r"\midrule", r"\multicolumn{6}{l}{\emph{" + fam + r"}}\\"]
    print(f"-- {fam}")
    best = [max(v[i] for lab, v, _, m in body if m != JUDGE_AS_MODEL) for i in range(4)]
    for lab, v, nn, m in body:
        dag = r"$^{\dagger}$" if m == JUDGE_AS_MODEL else ""
        cs = [(f"\\textbf{{{x:.0f}}}" if m != JUDGE_AS_MODEL and abs(x - best[i]) < .5
               else f"{x:.0f}") for i, x in enumerate(v)]
        L.append(f"{lab}{dag} & " + " & ".join(cs) + f" & {nn}" + r" \\")
        print(f"  {lab + ('*' if m == JUDGE_AS_MODEL else ''):<22}"
              + "".join(f"{x:>11.0f}" for x in v) + f"{nn:>6}")
    L.append(r"\cmidrule(l){1-6}")
    L.append(r"\emph{Family mean} & " + " & ".join(f"\\emph{{{x:.0f}}}" for x in mean)
             + f" & {n}" + r" \\")
    print(f"  {'Family mean (excl. judge)':<22}" + "".join(f"{x:>11.0f}" for x in mean) + f"{n:>6}")
L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
(ROOT / "paper/paperv4/table_families.tex").write_text("\n".join(L) + "\n")
print("\n-> paper/paperv4/table_families.tex")
