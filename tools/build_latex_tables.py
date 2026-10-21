#!/usr/bin/env python3
"""Emit the paper's result tables as LaTeX, generated from the frozen grade files.

EXPERIMENT_CHECKLIST section 1: "Generate every reported table automatically from the frozen
results." The registry records why that line exists -- a published v8 table treated one rule
as minor while the YAML said major, so the headline could not be reproduced by any shipped
tool. These tables are therefore derived, never transcribed.

Matches paper/paperv4/main.tex conventions: booktabs, \\textbf headers, [t] float, caption above.

Usage:
    python tools/build_latex_tables.py --judge gpt56sol --rubric r34 > paper/paperv4/tables.tex
"""
from __future__ import annotations
import argparse, json, os, statistics as st, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.task_spec import SUBSET                                 # noqa: E402
from audit.ab import mcnemar                                           # noqa: E402

_CV = os.environ.get("TRINITY_CORPUS", "v10")
TRIN = ROOT / "data" / "corpus" / _CV
DEV = {(a, s) for _, a, s in SUBSET} | {("qmcpack", "perlmutter")}
SUB = ["Software selection", "Input preparation", "Resource selection", "Batch job creation"]
SHORT = {"Software selection": "Software selection", "Input preparation": "Input preparation",
         "Resource selection": "Resource selection", "Batch job creation": "Batch-job creation"}
MODELS = ["gemma-4-31b", "gpt-oss-120b", "inkling-bf16", "llama-3.1-8b", "nemotron-3-ultra"]
TEX = {"gemma-4-31b": "Gemma-4-31B", "gpt-oss-120b": "GPT-OSS-120B", "inkling-bf16": "Inkling-BF16",
       "llama-3.1-8b": "Llama-3.1-8B", "nemotron-3-ultra": "Nemotron-3-Ultra"}


def ok(r):
    return (not r.get("fatal_error")) and min(r.get("correctness", 0), r.get("completeness", 0),
                                              r.get("usability", 0)) >= 2


def load(arm, judge, rubric):
    p = TRIN / f"grades_{_CV}{arm}__{judge}__{rubric}__SKILLMODE__run1.jsonl"
    return {(r["model"], r["subtask"], r["app"], r["system"]): ok(r)
            for r in map(json.loads, p.open())} if p.exists() else {}


def sci(p):
    if p >= 1e-3:
        return f"{p:.3f}"
    m, e = f"{p:.0e}".split("e")
    return f"$\\mathbf{{{m}\\times 10^{{{int(e)}}}}}$" if p < .05 else f"${m}\\times 10^{{{int(e)}}}$"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r34")
    ap.add_argument("--testonly", action="store_true", default=True)
    a = ap.parse_args()
    G = {arm: load(arm, a.judge, a.rubric) for arm in ("bare", "cat", "rich")}
    keep = lambda k: (k[2], k[3]) not in DEV
    out = []
    W = out.append

    # ---- Table 1: pass rate by subtask and arm
    W(r"\begin{table}[t]")
    W(r"\centering")
    W(r"\caption{Pass rate by subtask across the augmentation ladder. A cell passes when no "
      r"fatal requirement fires and correctness, completeness and usability all reach~2. "
      r"Held-out anchors only ($n$ cells per arm; denominators differ where a model returned "
      r"no answer).}")
    W(r"\label{tab:ladder}")
    W(r"\begin{tabular}{lrrrrr}")
    W(r"\toprule")
    W(r"\textbf{Subtask} & \textbf{bare} & \textbf{+catalog} & \textbf{+example} & "
      r"$\Delta_{\text{cat}}$ & $\Delta_{\text{ex}}$ \\")
    W(r"\midrule")
    for s in SUB + ["ALL"]:
        cells = []
        for arm in ("bare", "cat", "rich"):
            v = [x for k, x in G[arm].items() if keep(k) and (s == "ALL" or k[1] == s)]
            cells.append((sum(v), len(v)))
        p = [100 * x / y if y else 0 for x, y in cells]
        lab = r"\midrule" + "\n" + r"\textbf{All}" if s == "ALL" else SHORT[s]
        row = " & ".join(f"{q:.0f}\\%" for q in p)
        W(f"{lab} & {row} & {p[1]-p[0]:+.0f} & {p[2]-p[1]:+.0f} \\\\")
    W(r"\bottomrule")
    W(r"\end{tabular}")
    W(r"\end{table}")
    W("")

    # ---- Table 2: paired McNemar per rung
    W(r"\begin{table}[t]")
    W(r"\centering")
    W(r"\caption{Paired comparison of adjacent ladder rungs, exact McNemar test on held-out "
      r"anchors. \emph{Gained} and \emph{lost} count cells whose pass/fail status changes in "
      r"each direction; the test needs at least six one-directional flips to reach $p<0.05$.}")
    W(r"\label{tab:mcnemar}")
    W(r"\begin{tabular}{llrrrr}")
    W(r"\toprule")
    W(r"\textbf{Comparison} & \textbf{Subtask} & \textbf{$n$} & \textbf{Gained} & "
      r"\textbf{Lost} & \textbf{$p$} \\")
    W(r"\midrule")
    for lo, hi, name in (("bare", "cat", "Catalog facts"), ("cat", "rich", "Worked example")):
        for i, s in enumerate([None] + SUB):
            ks = [k for k in G[lo] if k in G[hi] and keep(k) and (s is None or k[1] == s)]
            x = sum(1 for k in ks if G[hi][k] and not G[lo][k])
            y = sum(1 for k in ks if G[lo][k] and not G[hi][k])
            c0 = f"\\textbf{{{name}}}" if i == 0 else ""
            lab = r"\emph{All}" if s is None else SHORT[s]
            W(f"{c0} & {lab} & {len(ks)} & {x} & {y} & {sci(mcnemar(x,y))} \\\\")
        if lo == "bare":
            W(r"\midrule")
    W(r"\bottomrule")
    W(r"\end{tabular}")
    W(r"\end{table}")
    W("")

    # ---- Table 3: per model
    W(r"\begin{table}[t]")
    W(r"\centering")
    W(r"\caption{Pass rate per model across the ladder, held-out anchors. Every model gains "
      r"substantially from catalog facts; the worked example adds comparatively little.}")
    W(r"\label{tab:models}")
    W(r"\begin{tabular}{lrrrr}")
    W(r"\toprule")
    W(r"\textbf{Model} & \textbf{bare} & \textbf{+catalog} & \textbf{+example} & "
      r"$\Delta_{\text{total}}$ \\")
    W(r"\midrule")
    for m in MODELS:
        p = []
        for arm in ("bare", "cat", "rich"):
            v = [x for k, x in G[arm].items() if keep(k) and k[0] == m]
            p.append(100 * sum(v) / len(v) if v else 0)
        W(f"{TEX[m]} & {p[0]:.0f}\\% & {p[1]:.0f}\\% & {p[2]:.0f}\\% & {p[2]-p[0]:+.0f} \\\\")
    W(r"\bottomrule")
    W(r"\end{tabular}")
    W(r"\end{table}")
    W("")

    # ---- Table 4: cost, instrumented arm only
    ap_ = TRIN / f"answers_{_CV}cat.jsonl"
    rows = [r for r in map(json.loads, ap_.open()) if r.get("finish_reason") is not None]
    solved = {k for k, v in G["cat"].items() if v}
    W(r"\begin{table}[t]")
    W(r"\centering")
    W(r"\caption{Systems measurements on the \texttt{+catalog} arm, the only arm collected "
      r"with per-call instrumentation. Tokens per solved item divide total tokens over "
      r"\emph{all} attempts by the number solved, so a model that answers cheaply but rarely "
      r"correctly is not flattered. Output tokens for reasoning models exclude any "
      r"chain-of-thought not returned in the answer.}")
    W(r"\label{tab:cost}")
    W(r"\begin{tabular}{lrrrrrr}")
    W(r"\toprule")
    W(r"\textbf{Model} & \textbf{Tok.\ in} & \textbf{Tok.\ out} & \textbf{Med.\ s} & "
      r"\textbf{p95 s} & \textbf{Solved} & \textbf{Tok./solve} \\")
    W(r"\midrule")
    for m in MODELS:
        g = [r for r in rows if r["model"] == m]
        if not g:
            continue
        lat = sorted(r.get("latency_s") or 0 for r in g)
        ti = sum(r.get("prompt_tokens") or 0 for r in g)
        to = sum(r.get("output_tokens") or 0 for r in g)
        ns = sum(1 for r in g if (r["model"], r["subtask"], r["app"], r["system"]) in solved)
        W(f"{TEX[m]} & {ti//len(g)} & {to//len(g):,} & {st.median(lat):.0f} & "
          f"{lat[min(len(lat)-1,int(.95*len(lat)))]:.0f} & {ns}/{len(g)} & "
          f"{(ti+to)//ns if ns else 0:,} \\\\")
    W(r"\bottomrule")
    W(r"\end{tabular}")
    W(r"\end{table}")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
