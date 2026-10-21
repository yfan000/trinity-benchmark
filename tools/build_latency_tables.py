#!/usr/bin/env python3
"""Build the latency tables from the stratified sampling run.

MEDIAN AND MAX, NEVER p95. The sample is 5 calls per (model, subtask, arm) -- 20 per model per
arm, 593 in all. At n=20 the 95th percentile interpolates between the top two observations, so
a "p95" here would just be the maximum wearing a percentile's name. `tables_v10.tex` does quote
p95, but that comes from the 132-call-per-model instrumentation on the `+catalog` arm, which is
a different and much larger sample; the two must not be pooled or compared.

ANSWERS ARE DISCARDED. This run measures wall-clock only -- it does not re-grade, and nothing
here feeds a pass rate.

Usage:
    python tools/build_latency_tables.py
"""
from __future__ import annotations
import json, statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAT = ROOT / "data" / "latency"
TRIN = ROOT / "data" / "corpus" / "v10"
# Ladder order first, then the arms measured against it, then mcp -- same order as the other
# tables in the paper so a reader can scan across them.
ARMS = [("bare", "bare"), ("cat", "+catalog"), ("rich", "+example"),
        ("base", "base"), ("closedworld", "closed-world"), ("mcp", "mcp")]
MODELS = [("gemma-4-31b", "Gemma-4-31B"), ("gpt-oss-120b", "GPT-OSS-120B"),
          ("inkling-bf16", "Inkling-BF16"), ("llama-3.1-8b", "Llama-3.1-8B"),
          ("nemotron-3-ultra", "Nemotron-3-Ultra")]
SUB = [("Software selection", "Software"), ("Input preparation", "Input prep."),
       ("Resource selection", "Resource"), ("Batch job creation", "Batch")]

D = {a: json.loads((LAT / f"lat_v10{a}.json").read_text()) for a, _ in ARMS}
PL = {a: st.mean(len(json.loads(l)["prompt"])
                 for l in (TRIN / f"samples_v10{a}.jsonl").open()) for a, _ in ARMS}


def med(vals):
    return st.median(vals) if vals else float("nan")


def arm_table() -> str:
    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Median end-to-end call latency in seconds, by model and arm. "
         r"Five calls per (model, subtask, arm) stratum, 20 per cell; the bracketed figure is "
         r"the slowest call observed in that cell. Answers were discarded and not graded. "
         r"Prompt length does not predict latency: across the five arms between 2.1k and 5.0k "
         r"characters the pooled median moves only between 6.1 and 7.4\,s and not monotonically, "
         r"while output length does -- see Table~\ref{tab:latency-subtask}.}",
         r"\label{tab:latency}", r"\begin{tabular}{l" + "r" * len(ARMS) + "}", r"\toprule",
         r"\textbf{Model} & " + " & ".join(f"\\textbf{{{lab}}}" for _, lab in ARMS) + r" \\",
         r"\midrule"]
    for m, lab in MODELS:
        cs = [f"{med(D[a][f'{m}|ALL']):.1f} {{\\scriptsize[{max(D[a][f'{m}|ALL']):.0f}]}}"
              for a, _ in ARMS]
        L.append(f"{lab} & " + " & ".join(cs) + r" \\")
    L.append(r"\midrule")
    cs = [f"\\textbf{{{med([x for m, _ in MODELS for x in D[a][f'{m}|ALL']]):.1f}}}"
          for a, _ in ARMS]
    L.append(r"\textbf{Pooled median} & " + " & ".join(cs) + r" \\")
    L.append(r"Mean prompt (chars) & " +
             " & ".join(f"{PL[a]:,.0f}".replace(",", "\\,") for a, _ in ARMS) + r" \\")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(L)


def sub_table() -> str:
    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Median call latency in seconds by model and subtask, pooled across all six "
         r"arms (30 calls per cell). The spread across subtasks is far wider than the spread "
         r"across arms in Table~\ref{tab:latency}, which places the cost in how much the model "
         r"writes rather than in how much it is given.}",
         r"\label{tab:latency-subtask}", r"\begin{tabular}{l" + "r" * (len(SUB) + 1) + "}",
         r"\toprule",
         r"\textbf{Model} & " + " & ".join(f"\\textbf{{{lab}}}" for _, lab in SUB) +
         r" & \textbf{Ratio} \\", r"\midrule"]
    for m, lab in MODELS:
        vs = [med([x for a, _ in ARMS for x in D[a].get(f"{m}|{s}", [])]) for s, _ in SUB]
        L.append(f"{lab} & " + " & ".join(f"{v:.1f}" for v in vs) +
                 f" & {max(vs)/min(vs):.0f}$\\times$" + r" \\")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(L)


out = ROOT / "paper" / "paperv4" / "tables_latency.tex"
out.write_text(arm_table() + "\n\n" + sub_table() + "\n")
n = sum(len(v) for a, _ in ARMS for k, v in D[a].items() if k.endswith("|ALL"))
print(f"{n} latency samples -> {out}")
