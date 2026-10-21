#!/usr/bin/env python3
"""Every metric collected for one model, in one table. Defaults to claudeopus48.

PASS RATES AND COST COME FROM THE SAME CALLS. Unlike the open-weight arms, where latency was
re-timed separately and tokens were re-measured after the fact, this model's answers carried
token counters and latency from the start, so the cost columns describe exactly the answers
that were graded. Tokens and latency are reported for the +example arm, the configuration the
paper reports.

Usage:
    python tools/build_opus_summary.py [--model claudeopus48]
"""
from __future__ import annotations
import argparse, json, statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
SUB = [("Software selection", "Software selection"), ("Input preparation", "Input preparation"),
       ("Resource selection", "Resource selection"), ("Batch job creation", "Batch job creation")]
NICE = {"claudeopus48": "Claude Opus 4.8", "claudeopus5": "Claude Opus 5",
        "claudesonnet5": "Claude Sonnet 5"}

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="claudeopus48")
ap.add_argument("--judge", default="gpt56sol")
ap.add_argument("--rubric", default="r34")
ap.add_argument("--out", default="paper/paperv4/table_opus.tex")
a = ap.parse_args()
M = a.model
ck = lambda r: (r["subtask"], r["app"], r["system"])
ok = lambda r: (not r["fatal_error"]) and min(r["correctness"], r["completeness"],
                                              r["usability"]) >= 2

G = {}
for arm in ("bare", "cat", "rich"):
    p = TRIN / f"grades_v10{arm}_ho__{a.judge}__{a.rubric}__SKILLMODE__run1.jsonl"
    G[arm] = {ck(r): ok(r) for r in map(json.loads, p.open()) if r["model"] == M}
# PAIRED CELLS ONLY. An arm can be short a cell -- claudeopus5 lost nekrs@aurora on the
# catalog arm to budget exhaustion -- and taking the rich arm's keys then raises a KeyError
# on the shorter arm. Worse, silently falling back per-arm would put a different denominator
# behind each column of one row. Intersect, and report the resulting n.
PAIRED = set(G["bare"]) & set(G["cat"]) & set(G["rich"])
for arm in G:
    G[arm] = {k: v for k, v in G[arm].items() if k in PAIRED}
A = {ck(r): r for r in map(json.loads, (TRIN / "answers_v10rich_ho.jsonl").open())
     if r["model"] == M and ck(r) in PAIRED}
R = {}
for cond in ("critique", "resample"):
    d = defaultdict(list)
    for r in map(json.loads, (TRIN / f"repair_v10rich_ho__{cond}__{a.judge}__{a.rubric}.jsonl").open()):
        if r["model"] == M:
            d[ck(r)].append(r)
    R[cond] = d
after = lambda k, c: G["rich"][k] or any(x["passed"] for x in R[c].get(k, []))

rows = []
for s, lab in SUB + [(None, "All")]:
    ks = [k for k in G["rich"] if s is None or k[0] == s]
    ans = [A[k] for k in ks]
    f = [k for k in ks if not G["rich"][k]]
    rows.append({
        "lab": lab, "n": len(ks),
        "pass": [100 * sum(G[arm][k] for k in ks) / len(ks) for arm in ("bare", "cat", "rich")],
        "rep": 100 * sum(after(k, "critique") for k in ks) / len(ks),
        "ctl": 100 * sum(after(k, "resample") for k in ks) / len(ks),
        "tin": st.mean(x["prompt_tokens"] for x in ans),
        "tout": st.mean(x["output_tokens"] for x in ans),
        "lat": st.median(x["latency_s"] for x in ans),
        "fail": len(f),
        "rec": sum(1 for k in f if any(x["passed"] for x in R["critique"].get(k, []))),
    })

# Cells whose answer consumed the whole token budget are graded on truncated text. Argo
# reports finish_reason "stop" on these, so they can only be found by comparing tokens to the
# resolved cap -- the caption names them rather than let a reader assume a clean run. A cell
# re-collected over a streaming request carries transport="stream" and is reported separately,
# because it reached the model by a different path from every other answer in the corpus.
capped, streamed = [], []
for arm in ("bare", "cat", "rich"):
    for r in map(json.loads, (TRIN / f"answers_v10{arm}_ho.jsonl").open()):
        if r["model"] != M or ck(r) not in PAIRED:
            continue
        if r.get("transport") == "stream":
            streamed.append((arm, ck(r)))
        elif (r.get("output_tokens") or 0) >= (r.get("max_tokens") or 1 << 30):
            capped.append((arm, ck(r)))
cite = lambda xs: ", ".join(rf"\texttt{{{a}}}~{c[1]}@{c[2]}" for a, c in sorted(xs))
cap_note = "" if not capped else (
    rf" \textbf{{Truncation:}} {len(capped)} cell{'s' if len(capped) > 1 else ''} "
    rf"exhausted the 16{{,}}384-token non-streaming budget and {'are' if len(capped) > 1 else 'is'} "
    rf"graded on cut-off text ({cite(capped)}). The endpoint reports these as a normal stop, so "
    rf"they are detectable only by comparing tokens against the cap, and every such cell fails "
    rf"-- the figures here are a lower bound.")
str_note = "" if not streamed else (
    rf" \textbf{{Transport:}} {len(streamed)} cell{'s' if len(streamed) > 1 else ''} "
    rf"({cite(streamed)}) {'were' if len(streamed) > 1 else 'was'} re-collected over a streaming "
    rf"request at a 65{{,}}536-token budget, the others over the non-streaming path used "
    rf"throughout the corpus.")

name = NICE.get(M, M)
tot = rows[-1]
L = [r"\begin{table*}[t]", r"\centering",
     r"\caption{" + name + r" on Trinity, held-out anchors. Pass rate across the augmentation "
     r"ladder and after iterative repair, with the cost of the \texttt{+example} arm. "
     r"\emph{Repaired} is the pass rate after up to three critique rounds on the cells that "
     r"failed a single attempt; \emph{Control} is the same budget spent on a fresh draw with "
     r"no feedback, which isolates how much of the gain is feedback rather than resampling. "
     r"Tokens and latency come from the graded calls themselves, not a separate timing run. "
     f"Paired across arms, so $n$ is the cells answered in all three." + cap_note + str_note + "}",
     r"\label{tab:opus}", r"\footnotesize", r"\setlength{\tabcolsep}{5pt}",
     r"\begin{tabular}{@{}lr ccc cc r rrr@{}}", r"\toprule",
     r"& & \multicolumn{3}{c}{\emph{Pass rate} (\%)} & \multicolumn{2}{c}{\emph{After retries} (\%)} "
     r"& & \multicolumn{3}{c}{\emph{Cost}, \texttt{+example}} \\",
     r"\cmidrule(lr){3-5}\cmidrule(lr){6-7}\cmidrule(l){9-11}",
     r"Subtask & $n$ & bare & +cat & +ex & Repaired & Control & Recovered & Tok.\,in & Tok.\,out & Med.\,s \\",
     r"\midrule"]
print(f"{'subtask':<20}{'n':>4}{'bare':>7}{'+cat':>7}{'+ex':>7}{'rep':>7}{'ctl':>7}{'recov':>9}{'tok in':>9}{'tok out':>9}{'med s':>8}")
for i, r in enumerate(rows):
    if r["lab"] == "All":
        L.append(r"\midrule")
    lab = r["lab"] if r["lab"] != "All" else r"\textbf{All}"
    rec = f"{r['rec']}/{r['fail']}" if r["fail"] else "---"
    L.append(f"{lab} & {r['n']} & " + " & ".join(f"{x:.0f}" for x in r["pass"])
             + f" & \\textbf{{{r['rep']:.0f}}} & {r['ctl']:.0f} & {rec}"
             + f" & {r['tin']:,.0f} & {r['tout']:,.0f} & {r['lat']:.1f}" + r" \\")
    print(f"{r['lab']:<20}{r['n']:>4}" + "".join(f"{x:>7.0f}" for x in r["pass"])
          + f"{r['rep']:>7.0f}{r['ctl']:>7.0f}{rec:>9}{r['tin']:>9,.0f}{r['tout']:>9,.0f}{r['lat']:>8.1f}")
L += [r"\bottomrule", r"\end{tabular}", r"\end{table*}"]
(ROOT / a.out).write_text("\n".join(L) + "\n")
print(f"\n-> {a.out}")
