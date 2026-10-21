#!/usr/bin/env python3
"""The pass-rate-by-model-and-subtask table, open-weight and commercial together.

PAIRED CELLS, which is what the hand-written version of this table already did and what the
ladder reading requires. A model is scored only on cells it answered in ALL THREE arms, so a
rung-to-rung difference is the augmentation and not a change in which cells are present.
Verified against the published numbers: under this rule every open-weight figure reproduces
exactly, including Inkling-BF16's 50/50/50 on Input preparation, which per-arm denominators
would render 31/56/50 off three different sample sizes.

Open-weight models are read from the full published arms and filtered to the held-out
anchors; the commercial models were run on the held-out split directly, under the same judge
and rubric. gpt56sol is INCLUDED but marked: it is the grading judge, so its row is self-graded and
carries a self-preference risk no other row does.

Usage:
    python tools/build_pass_by_model.py
    python tools/build_pass_by_model.py --commercial claudehaiku45,claudesonnet5
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / "v10"

ARMS = [("bare", r"\emph{bare}: task specification only"),
        ("cat", r"\emph{catalog}: {}+{} facility facts"),
        ("rich", r"\emph{rich}: {}+{} worked example")]
SUB = ["Software selection", "Input preparation", "Resource selection", "Batch job creation"]

# Open-weight first, then commercial; each block alphabetical by display name, so the order
# carries no implied ranking and a reader can find a model without scanning.
OPEN = [("gemma-4-31b", "Gemma-4-31B"), ("gpt-oss-120b", "GPT-OSS-120B"),
        ("inkling-bf16", "Inkling-BF16"), ("llama-3.1-8b", "Llama-3.1-8B"),
        ("nemotron-3-ultra", "Nemotron-3-Ultra")]
COMM = [("claudehaiku45", "Claude Haiku 4.5"), ("claudeopus48", "Claude Opus 4.8"),
              ("claudesonnet5", "Claude Sonnet 5"),
        ("gemini31flashlite", "Gemini 3.1 Flash Lite"), ("gemini35flash", "Gemini 3.5 Flash"),
        ("gpt56luna", "GPT-5.6 Luna"), ("gpt56sol", "GPT-5.6 Sol")]


def passed(g: dict) -> bool:
    from benchmark.repair import passed as _p
    return _p(g)


def grades(arm: str, suffix: str, test: set) -> list[dict]:
    p = TRIN / f"grades_v10{arm}{suffix}__gpt56sol__r34__SKILLMODE__run1.jsonl"
    return [g for g in (json.loads(l) for l in p.open() if l.strip())
            if f'{g["app"]}@{g["system"]}' in test]


def rows_for(models, suffix, test):
    cell = lambda g: (g["subtask"], g["app"], g["system"])
    G = {a: grades(a, suffix, test) for a, _ in ARMS}
    out, pool = {}, {a: [] for a, _ in ARMS}
    for m, label in models:
        sets = [{cell(g) for g in G[a] if g["model"] == m} for a, _ in ARMS]
        paired = set.intersection(*sets)          # answered in every arm
        for a, _ in ARMS:
            rs = [g for g in G[a] if g["model"] == m and cell(g) in paired]
            out[(m, a)] = rs
            pool[a] += rs
    return out, pool


def cells(rs: list[dict]) -> list[int | None]:
    """Per-subtask pass percentages, then the overall. None where nothing was answered."""
    vals = []
    for s in SUB:
        r = [g for g in rs if g["subtask"] == s]
        vals.append(round(100 * sum(map(passed, r)) / len(r)) if r else None)
    vals.append(round(100 * sum(map(passed, rs)) / len(rs)) if rs else None)
    return vals


def emit(group, got: dict, arm: str, L: list) -> None:
    """Render one group, bolding the best model in each column.

    Bolding is WITHIN the group. Unlike the latency table -- where the two groups were timed
    under different concurrency and a shared mark would be meaningless -- these rates ARE
    directly comparable, so a cross-group mark would be defensible too. Within-group is
    chosen for consistency with the latency table and because it answers the more useful
    question: which is the best model of its kind for this subtask. Higher is better.
    """
    best = []
    for i in range(len(SUB) + 1):
        col = [got[m][i] for m, _ in group if got[m][i] is not None]
        best.append(max(col) if col else None)
    for m, label in group:
        out = []
        for i, v in enumerate(got[m]):
            if v is None:
                out.append("--")
            elif v == best[i]:
                out.append(rf"\textbf{{{v}}}")
            else:
                out.append(str(v))
        L.append(f"{label:<17}& " + " & ".join(out) + r" \\")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--commercial", default=",".join(m for m, _ in COMM))
    ap.add_argument("--out", default="paper/paperv4/table_pass_by_model.tex")
    a = ap.parse_args()
    want = a.commercial.split(",")
    comm = [(m, l) for m, l in COMM if m in want]

    test = set(json.loads((ROOT / "paper/paperv4/FREEZE.json").read_text())["split"]["test"])
    ow, _ = rows_for(OPEN, "", test)
    cm, _ = rows_for(comm, "_ho", test)

    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Pass rate (\%), by model and subtask, across the augmentation ladder "
         r"(held-out anchors). Each model is scored on the cells it answered in all three "
         r"arms, so a rung-to-rung difference reflects the augmentation and not a change in "
         r"which cells are present. Note that GPT-5.6 Sol is also the grading judge, so its "
         r"row is self-graded and carries a self-preference risk the others do not. "
         r"\\textbf{Bold} marks the best model in each column, within its own group.}",
         r"\label{tab:pass-by-model}", r"\footnotesize",
         r"\setlength{\tabcolsep}{4pt}",
         r"\begin{tabular}{@{}lccccc@{}}", r"\toprule",
         r"Model & Soft. & Input & Res. & Batch & All \\"]
    for i, (arm, title) in enumerate(ARMS):
        L.append(r"\midrule")
        L.append(rf"\multicolumn{{6}}{{@{{}}l}}{{{title}}}\\")
        emit(OPEN, {m: cells(ow[(m, arm)]) for m, _ in OPEN}, arm, L)
        # No rule between the open-weight and commercial blocks: the groups read as one
        # ranked list per arm, and a divider would imply the split is the finding. It is not
        # -- Inkling-BF16 outscores four of the six commercial models on the rich arm.
        emit(comm, {m: cells(cm[(m, arm)]) for m, _ in comm}, arm, L)
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    (ROOT / a.out).write_text("\n".join(L) + "\n")
    print(f"-> {a.out}")
    for m, label in OPEN + comm:
        n = len({(g["subtask"], g["app"], g["system"])
                 for g in (ow if (m, "rich") in ow else cm)[(m, "rich")]})
        print(f"   {label:<22} paired cells: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
