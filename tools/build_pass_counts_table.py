#!/usr/bin/env python3
"""Instances passed, by model and subtask, for each rung of the augmentation ladder.

PAIRED CELLS ONLY. A model that returned no answer on an arm has no cell there, and the three
arms do not lose the same cells (inkling-bf16: 88 bare, 84 +catalog, 83 +example). Counting
each arm over whatever it happens to have makes the rungs non-comparable and silently changes
the denominator between blocks of the same table. This restricts to cells present in all three
arms, which is the same basis the paired McNemar tests use.

Usage:
    python tools/build_pass_counts_table.py                # held-out (matches the ablation tables)
    python tools/build_pass_counts_table.py --all-anchors
"""
from __future__ import annotations
import argparse, json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
ARMS = [("bare", "Unaugmented prompts"), ("cat", "Augmented: catalog facts"),
        ("rich", "Augmented: catalog facts + worked example")]
SUB = [("Software selection", "Soft."), ("Input preparation", "Input"),
       ("Resource selection", "Res."), ("Batch job creation", "Batch")]
LABEL = {"nemotron-3-ultra": "Nemotron-3-Ultra", "gemma-4-31b": "Gemma-4-31B",
         "gpt-oss-120b": "GPT-OSS-120B", "llama-3.1-8b": "Llama-3.1-8B",
         "inkling-bf16": "Inkling-BF16"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all-anchors", action="store_true")
    ap.add_argument("--percent", action="store_true",
                    help="render pass RATES instead of instance counts")
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r34")
    ap.add_argument("--out", default="paper/paperv4/table_pass_counts.tex")
    a = ap.parse_args()

    dev = set(json.loads((ROOT / "paper/paperv4/FREEZE.json").read_text())["split"]["dev"])
    key = lambda r: (r["model"], r["subtask"], r["app"], r["system"])
    ok = lambda r: (not r["fatal_error"]) and min(r["correctness"], r["completeness"],
                                                  r["usability"]) >= 2
    G = {}
    for arm, _ in ARMS:
        p = TRIN / f"grades_v10{arm}__{a.judge}__{a.rubric}__SKILLMODE__run1.jsonl"
        G[arm] = {key(r): ok(r) for r in map(json.loads, p.open())
                  if a.all_anchors or f"{r['app']}@{r['system']}" not in dev}
    paired = set(G["bare"]) & set(G["cat"]) & set(G["rich"])
    dropped = {arm: len(G[arm]) - len(paired) for arm, _ in ARMS}

    # Rank models once, by the top rung, so rows line up across blocks.
    models = sorted({k[0] for k in paired},
                    key=lambda m: -sum(G["rich"][k] for k in paired if k[0] == m))
    den = {m: [sum(1 for k in paired if k[0] == m and k[1] == s) for s, _ in SUB]
           for m in models}
    n_model = {m: sum(den[m]) for m in models}
    scope = "all anchors" if a.all_anchors else "held-out anchors"

    print(f"-- {scope}, rubric {a.rubric}; paired cells only "
          f"(dropped per arm: {dropped}) --")
    print(f"{'model':<18}" + "".join(f"{lab:>7}" for _, lab in SUB) + f"{'total':>9}")
    for m in models:   # denominators differ by model; print them rather than assume one row
        print(f"{'  cells '+LABEL[m]:<18}" + "".join(f"{x:>7}" for x in den[m])
              + f"{n_model[m]:>9}")
    for arm, title in ARMS:
        print(f"-- {title}")
        for m in models:
            c = [sum(1 for k in paired if G[arm][k] and k[0] == m and k[1] == s) for s, _ in SUB]
            if a.percent:
                print(f"  {LABEL[m]:<16}" + "".join(f"{100*x/d:>6.0f}%" for x, d in zip(c, den[m]))
                      + f"{100*sum(c)/n_model[m]:>8.0f}%")
            else:
                print(f"  {LABEL[m]:<16}" + "".join(f"{x:>7}" for x in c)
                      + f"{sum(c):>6}/{n_model[m]:<3}")
        c = [sum(1 for k in paired if G[arm][k] and k[1] == s) for s, _ in SUB]
        dn = [sum(1 for k in paired if k[1] == sb) for sb, _ in SUB]
        if a.percent:
            print(f"  {'All models':<16}" + "".join(f"{100*x/d:>6.0f}%" for x, d in zip(c, dn))
                  + f"{100*sum(c)/len(paired):>8.0f}%")
        else:
            print(f"  {'All models':<16}" + "".join(f"{x:>7}" for x in c)
                  + f"{sum(c):>6}/{len(paired):<3}")

    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{" + ("Pass rate (\\%)" if a.percent else "Instances passed") + r", by model and subtask, across the augmentation ladder ("
         + scope + r"). A pass requires no fatal requirement and correctness, completeness and "
         r"usability all at least 2. Cells are paired across the three arms: a prompt counts "
         r"only where all three arms produced an answer, so each block has the same "
         r"denominator and the rungs are directly comparable. Per-subtask cell counts are "
         r"given in the header row; Inkling-BF16 has fewer input-preparation cells because it "
         r"returned no answer on some of those prompts. Models are ordered by their "
         r"top-rung total.}",
         r"\label{tab:pass-by-model}", r"\footnotesize",
         r"\setlength{\tabcolsep}{4pt}", r"\begin{tabular}{lccccr}", r"\toprule",
         r"Model & " + " & ".join(lab for _, lab in SUB) + r" & " + ("All" if a.percent else "Total") + r" \\",
         r"\midrule",
         r"\emph{Cells per model} & " + " & ".join(
             str(den[models[0]][i]) if len({den[m][i] for m in models}) == 1
             else "/".join(str(x) for x in sorted({den[m][i] for m in models}, reverse=True))
             for i in range(4)) + r" & " + "/".join(
             str(x) for x in sorted({n_model[m] for m in models}, reverse=True)) + r" \\",
         r"\midrule"]
    for i, (arm, title) in enumerate(ARMS):
        if i:
            L.append(r"\midrule")
        L.append(r"\multicolumn{6}{l}{\emph{" + title + r"}}\\")
        for m in models:
            c = [sum(1 for k in paired if G[arm][k] and k[0] == m and k[1] == s) for s, _ in SUB]
            if a.percent:
                L.append(f"{LABEL[m]:<16} & " + " & ".join(
                    f"{100*x/d:.0f}" for x, d in zip(c, den[m]))
                    + f" & \\textbf{{{100*sum(c)/n_model[m]:.0f}}}" + r" \\")
            else:
                L.append(f"{LABEL[m]:<16} & " + " & ".join(str(x) for x in c)
                         + f" & {sum(c)}/{n_model[m]}" + r" \\")
        L.append(r"\cmidrule(l){1-6}")
        c = [sum(1 for k in paired if G[arm][k] and k[1] == s) for s, _ in SUB]
        dn = [sum(1 for k in paired if k[1] == sb) for sb, _ in SUB]
        if a.percent:
            L.append(f"{'All models':<16} & " + " & ".join(
                f"\\textbf{{{100*x/d:.0f}}}" for x, d in zip(c, dn))
                + f" & \\textbf{{{100*sum(c)/len(paired):.0f}}}" + r" \\")
        else:
            L.append(f"{'All models':<16} & " + " & ".join(str(x) for x in c)
                     + f" & {sum(c)}/{len(paired)}" + r" \\")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    (ROOT / a.out).write_text("\n".join(L) + "\n")
    print(f"\n-> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
