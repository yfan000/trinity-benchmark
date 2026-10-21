#!/usr/bin/env python3
"""Median latency by model and subtask, open-weight and commercial in one table.

TWO MEASUREMENT REGIMES, AND THEY ARE NOT COMPARABLE ROW TO ROW. This is the whole caveat of
this table and it is stated in the caption, not just here:

  open-weight  tools/measure_latency.py, a stratified sample of 5 prompts per subtask at
               THREE concurrent workers, answers discarded, drawn from all anchors.
  commercial   every cell of the answer run, n=88 per arm, at FIVE concurrent workers,
               held-out anchors only.

Latency moves with both concurrency and sample size. The commercial rows are inflated by
contention relative to the open-weight rows, and the two groups are drawn from different
anchor sets. Within a group the rows compare cleanly; across groups they do not. Re-running
measure_latency.py for the commercial models at --workers 3 would remove the caveat; it was
not done, so the caption carries it.

Usage:
    python tools/build_latency_by_model.py
"""
from __future__ import annotations
import argparse
import json
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / "v10"
LAT = ROOT / "data" / "latency"

ARMS = [("bare", r"\emph{bare}: task specification only"),
        ("cat", r"\emph{catalog}: {}+{} facility facts"),
        ("rich", r"\emph{rich}: {}+{} worked example")]
SUB = ["Software selection", "Input preparation", "Resource selection", "Batch job creation"]

OPEN = [("gemma-4-31b", "Gemma-4-31B"), ("gpt-oss-120b", "GPT-OSS-120B"),
        ("inkling-bf16", "Inkling-BF16"), ("llama-3.1-8b", "Llama-3.1-8B"),
        ("nemotron-3-ultra", "Nemotron-3-Ultra")]
COMM = [("claudehaiku45", "Claude Haiku 4.5"), ("claudeopus48", "Claude Opus 4.8"),
              ("claudesonnet5", "Claude Sonnet 5"),
        ("gemini31flashlite", "Gemini 3.1 Flash Lite"), ("gemini35flash", "Gemini 3.5 Flash"),
        ("gpt56luna", "GPT-5.6 Luna"), ("gpt56sol", "GPT-5.6 Sol")]


def open_row(model: str, arm: str) -> list[float | None]:
    """Medians from the stratified sampling run, keyed 'model|subtask'."""
    p = LAT / f"lat_v10{arm}.json"
    d = json.loads(p.read_text()) if p.exists() else {}
    return [st.median(v) if (v := d.get(f"{model}|{s}")) else None for s in SUB + ["ALL"]]


def comm_row(model: str, arm: str) -> list[float | None]:
    """Medians from the answer run's own per-call timings."""
    p = TRIN / f"answers_v10{arm}_ho.jsonl"
    rows = [r for r in (json.loads(l) for l in p.open() if l.strip())
            if r["model"] == model and r.get("latency_s") is not None]
    out = []
    for s in SUB:
        v = [r["latency_s"] for r in rows if r["subtask"] == s]
        out.append(st.median(v) if v else None)
    allv = [r["latency_s"] for r in rows]
    out.append(st.median(allv) if allv else None)
    return out


def emit(group: list[tuple[str, str]], vals: dict, L: list) -> None:
    """Render one group, bolding the fastest model in each column.

    Bolding is WITHIN the group, because the two groups were timed under different
    concurrency -- a single bold across all eleven rows would assert a comparison the caption
    spends four lines denying. Lower is better, so the mark goes to the minimum.
    """
    best = []
    for i in range(len(SUB) + 1):
        col = [vals[m][i] for m, _ in group if vals[m][i] is not None]
        best.append(min(col) if col else None)
    for m, label in group:
        cells = []
        for i, v in enumerate(vals[m]):
            if v is None:
                cells.append("--")
            elif best[i] is not None and abs(v - best[i]) < 1e-9:
                cells.append(rf"\textbf{{{v:.1f}}}")
            else:
                cells.append(f"{v:.1f}")
        L.append(f"{label:<17}& " + " & ".join(cells) + r" \\")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="paper/paperv4/table_latency_by_subtask.tex")
    a = ap.parse_args()

    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Median latency in seconds, by model and subtask, across the augmentation "
         r"ladder. \textbf{The two groups were measured differently and should not be "
         r"compared row to row}: open-weight timings come from a stratified sample of five "
         r"prompts per subtask at three concurrent workers, while the commercial timings are "
         r"every held-out cell of the answer run at five concurrent workers. Contention "
         r"inflates the commercial rows relative to the open-weight ones; within each group "
         r"the comparison is clean. \\textbf{Bold} marks the fastest model in each column, "
         r"within its own group.}",
         r"\label{tab:latency-by-subtask}", r"\footnotesize",
         r"\setlength{\tabcolsep}{4pt}",
         r"\begin{tabular}{@{}lccccc@{}}", r"\toprule",
         r"Model & Soft. & Input & Res. & Batch & All \\"]
    for arm, title in ARMS:
        L.append(r"\midrule")
        L.append(rf"\multicolumn{{6}}{{@{{}}l}}{{{title}}}\\")
        emit(OPEN, {m: open_row(m, arm) for m, _ in OPEN}, L)
        emit(COMM, {m: comm_row(m, arm) for m, _ in COMM}, L)
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    (ROOT / a.out).write_text("\n".join(L) + "\n")
    print(f"-> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
