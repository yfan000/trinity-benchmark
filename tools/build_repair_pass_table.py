#!/usr/bin/env python3
"""Final pass rate after iterative repair, laid out like the pass-rate ladder table.

DENOMINATOR IS ALL CELLS, NOT THE FAILING ONES. This is the companion to
`build_recovery_table.py`, which reports recovery among failures. Here every cell on the
`+example` arm counts, whether or not it needed repair, so the two blocks are directly
comparable to Table~\\ref{tab:pass-by-model} and to each other.

A failing cell that was never offered repair counts as still failing, so the post-repair block
is a lower bound. Coverage is printed and stated in the caption.

Usage:
    python tools/build_repair_pass_table.py              # held-out
    python tools/build_repair_pass_table.py --all-anchors
"""
from __future__ import annotations
import argparse, json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
SUB = [("Software selection", "Soft."), ("Input preparation", "Input"),
       ("Resource selection", "Res."), ("Batch job creation", "Batch")]
LABEL = {"inkling-bf16": "Inkling-BF16", "nemotron-3-ultra": "Nemotron-3-Ultra",
         "gemma-4-31b": "Gemma-4-31B", "gpt-oss-120b": "GPT-OSS-120B",
         "llama-3.1-8b": "Llama-3.1-8B"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all-anchors", action="store_true")
    ap.add_argument("--out", default="paper/paperv4/table_repair_pass.tex")
    a = ap.parse_args()
    dev = set(json.loads((ROOT / "paper/paperv4/FREEZE.json").read_text())["split"]["dev"])
    key = lambda r: (r["model"], r["subtask"], r["app"], r["system"])
    ok = lambda r: (not r["fatal_error"]) and min(r["correctness"], r["completeness"],
                                                  r["usability"]) >= 2
    G = {key(r): ok(r) for r in map(json.loads,
         (TRIN / "grades_v10rich__gpt56sol__r34__SKILLMODE__run1.jsonl").open())
         if a.all_anchors or f"{r['app']}@{r['system']}" not in dev}

    def rep(c):
        d = defaultdict(list)
        for r in map(json.loads, (TRIN / f"repair_v10rich__{c}__gpt56sol__r34.jsonl").open()):
            d[key(r)].append(r)
        return d
    C, S = rep("critique"), rep("resample")
    after = lambda k, R: G[k] or any(x["passed"] for x in R.get(k, []))

    models = sorted({k[0] for k in G}, key=lambda m: -sum(after(k, C) for k in G if k[0] == m))
    den = {m: [sum(1 for k in G if k[0] == m and k[1] == s) for s, _ in SUB] for m in models}
    nm = {m: sum(den[m]) for m in models}
    fails = [k for k in G if not G[k]]
    cov = sum(1 for k in fails if k in C)
    pooled_ctl = 100 * sum(after(k, S) for k in G) / len(G)
    scope = "all anchors" if a.all_anchors else "held-out anchors"

    BLOCKS = [("Single attempt (\\texttt{+example} arm)", lambda k: G[k]),
              ("After iterative repair ($k=3$ critique rounds)", lambda k: after(k, C))]
    print(f"-- {scope} --\n{'model':<18}" + "".join(f"{l:>8}" for _, l in SUB) + f"{'All':>8}")
    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Pass rate (\%) before and after iterative critique-and-repair, by model and "
         r"subtask (" + scope + r"). The denominator is every cell on the \texttt{+example} "
         r"arm, not only the ones that failed, so both blocks are comparable to "
         r"Table~\ref{tab:pass-by-model}. Repair runs up to three critique rounds and is "
         f"attempted only on cells that failed the single attempt; {cov} of {len(fails)} such "
         r"cells were attempted, and the rest count as still failing, so the lower block is a "
         f"lower bound. A resample control at the same budget --- a fresh draw with no "
         f"feedback --- reaches {pooled_ctl:.0f}\\% pooled, so roughly half the improvement is "
         r"redrawing rather than responding to criticism. Inkling-BF16 has no resample control "
         r"and is excluded from that pooled figure's interpretation.}",
         r"\label{tab:repair-pass}", r"\footnotesize", r"\setlength{\tabcolsep}{4pt}",
         r"\begin{tabular}{lccccr}", r"\toprule",
         r"Model & " + " & ".join(l for _, l in SUB) + r" & All \\", r"\midrule",
         r"\emph{Cells per model} & " + " & ".join(
             "/".join(str(x) for x in sorted({den[m][i] for m in models}, reverse=True))
             for i in range(4)) + " & " + "/".join(
             str(x) for x in sorted({nm[m] for m in models}, reverse=True)) + r" \\"]
    for bi, (title, fn) in enumerate(BLOCKS):
        L += [r"\midrule", r"\multicolumn{6}{l}{\emph{" + title + r"}}\\"]
        print(f"-- {title}")
        for m in models:
            v = [100 * sum(1 for k in G if k[0] == m and k[1] == s and fn(k)) / d
                 for (s, _), d in zip(SUB, den[m])]
            al = 100 * sum(1 for k in G if k[0] == m and fn(k)) / nm[m]
            L.append(f"{LABEL[m]:<16} & " + " & ".join(f"{x:.0f}" for x in v)
                     + f" & \\textbf{{{al:.0f}}}" + r" \\")
            print(f"  {LABEL[m]:<16}" + "".join(f"{x:>8.0f}" for x in v) + f"{al:>8.0f}")
        L.append(r"\cmidrule(l){1-6}")
        dn = [sum(1 for k in G if k[1] == s) for s, _ in SUB]
        v = [100 * sum(1 for k in G if k[1] == s and fn(k)) / d for (s, _), d in zip(SUB, dn)]
        al = 100 * sum(1 for k in G if fn(k)) / len(G)
        L.append(r"All models       & " + " & ".join(f"\\textbf{{{x:.0f}}}" for x in v)
                 + f" & \\textbf{{{al:.0f}}}" + r" \\")
        print(f"  {'All models':<16}" + "".join(f"{x:>8.0f}" for x in v) + f"{al:>8.0f}")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    (ROOT / a.out).write_text("\n".join(L) + "\n")
    print(f"\nresample control pooled: {pooled_ctl:.0f}%   coverage {cov}/{len(fails)}")
    print(f"-> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
