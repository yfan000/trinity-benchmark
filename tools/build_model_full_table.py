#!/usr/bin/env python3
"""One model, every metric, all three arms: pass rate, completion tokens and latency per arm.

READS A CONSISTENT SNAPSHOT. A restream is rewriting individual cells and deleting their grade
rows until they are re-judged, so the live files can disagree between arms mid-run. With
--snapshot the timestamped backups in tmp/ are used instead, which are the pre-restream state
of all three arms taken together. Pass --live once the restream and re-grade have finished.

Usage:
    python tools/build_model_full_table.py --model claudeopus5 [--snapshot TS | --live]
"""
from __future__ import annotations
import argparse, glob, json, statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
ARMS = [("bare", "bare"), ("cat", r"+catalog"), ("rich", r"+example")]
SUB = [("Software selection", "Software selection"), ("Input preparation", "Input preparation"),
       ("Resource selection", "Resource selection"), ("Batch job creation", "Batch job creation")]
NICE = {"claudeopus5": "Claude Opus 5", "claudeopus48": "Claude Opus 4.8",
        "claudesonnet5": "Claude Sonnet 5"}
JUDGE, RUBRIC = "gpt56sol", "r34"

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="claudeopus5")
ap.add_argument("--snapshot", default="")
ap.add_argument("--live", action="store_true")
ap.add_argument("--out", default="")
a = ap.parse_args()
M = a.model
ck = lambda r: (r["subtask"], r["app"], r["system"])
ok = lambda r: (not r["fatal_error"]) and min(r["correctness"], r["completeness"],
                                              r["usability"]) >= 2

ts = a.snapshot
if not a.live and not ts:
    b = sorted(glob.glob(str(ROOT / "tmp" / "answers_v10bare_ho.jsonl.bak.*")))
    ts = b[-1].rsplit(".", 1)[-1] if b else ""
def paths(arm):
    an = TRIN / f"answers_v10{arm}_ho.jsonl"
    gr = TRIN / f"grades_v10{arm}_ho__{JUDGE}__{RUBRIC}__SKILLMODE__run1.jsonl"
    if a.live or not ts:
        return an, gr
    return (ROOT / "tmp" / f"{an.name}.bak.{ts}", ROOT / "tmp" / f"{gr.name}.bak.{ts}")

A, G = {}, {}
for arm, _ in ARMS:
    ap_, gp = paths(arm)
    A[arm] = {ck(r): r for r in map(json.loads, ap_.open()) if r["model"] == M}
    G[arm] = {ck(r): ok(r) for r in map(json.loads, gp.open()) if r["model"] == M}
P = set(G["bare"]) & set(G["cat"]) & set(G["rich"]) & set(A["bare"]) & set(A["cat"]) & set(A["rich"])

R = {}
for c in ("critique", "resample"):
    d = defaultdict(list)
    for r in map(json.loads, (TRIN / f"repair_v10rich_ho__{c}__{JUDGE}__{RUBRIC}.jsonl").open()):
        if r["model"] == M:
            d[ck(r)].append(r)
    R[c] = d
after = lambda k, c: G["rich"][k] or any(x["passed"] for x in R[c].get(k, []))

rows = []
for s, lab in SUB + [(None, "All")]:
    ks = [k for k in P if s is None or k[0] == s]
    f = [k for k in ks if not G["rich"][k]]
    rows.append({
        "lab": lab, "n": len(ks),
        "arm": {arm: {"p": 100 * sum(G[arm][k] for k in ks) / len(ks),
                      "out": st.mean(A[arm][k]["output_tokens"] for k in ks),
                      "lat": st.median(A[arm][k]["latency_s"] for k in ks)}
                for arm, _ in ARMS},
        "rep": 100 * sum(after(k, "critique") for k in ks) / len(ks),
        "ctl": 100 * sum(after(k, "resample") for k in ks) / len(ks),
        "rec": f"{sum(1 for k in f if any(x['passed'] for x in R['critique'].get(k, [])))}/{len(f)}"
               if f else "---"})

state = "live files" if (a.live or not ts) else f"pre-restream snapshot {ts}"
L = [r"\begin{table*}[t]", r"\centering",
     r"\caption{" + NICE.get(M, M) + r" on Trinity, held-out anchors, graded by GPT-5.6 Sol "
     r"under rubric r34. For each arm: pass rate, mean completion tokens per call, and median "
     r"call latency. \emph{Repaired} applies up to three critique rounds to the cells that fail "
     r"the \texttt{+example} arm; \emph{Control} spends the same budget on a fresh draw with no "
     r"feedback. Cells are paired across arms, so $n$ counts cells answered and graded in all "
     r"three. Completion tokens fall as context is added while the prompt grows, so augmentation "
     r"reduces generation cost rather than raising it.}",
     r"\label{tab:" + M + "}", r"\scriptsize", r"\setlength{\tabcolsep}{3.5pt}",
     r"\begin{tabular}{@{}lr ccc ccc ccc cc r@{}}", r"\toprule",
     r"& & \multicolumn{3}{c}{\emph{Pass rate} (\%)} & \multicolumn{3}{c}{\emph{Completion tokens}} "
     r"& \multicolumn{3}{c}{\emph{Median latency} (s)} & \multicolumn{2}{c}{\emph{Retries} (\%)} & \\",
     r"\cmidrule(lr){3-5}\cmidrule(lr){6-8}\cmidrule(lr){9-11}\cmidrule(lr){12-13}",
     r"Subtask & $n$ & bare & +cat & +ex & bare & +cat & +ex & bare & +cat & +ex & Rep. & Ctrl. & Recov. \\",
     r"\midrule"]
hdr = f"{'subtask':<20}{'n':>4}" + "".join(f"{x:>7}" for x in ("bare","+cat","+ex")) \
      + "".join(f"{x:>9}" for x in ("out-b","out-c","out-x")) \
      + "".join(f"{x:>8}" for x in ("s-bare","s-cat","s-ex")) + f"{'rep':>6}{'ctl':>6}{'recov':>8}"
print(f"-- {NICE.get(M,M)}, {state} --\n{hdr}")
for r in rows:
    if r["lab"] == "All":
        L.append(r"\midrule")
    lab = r["lab"] if r["lab"] != "All" else r"\textbf{All}"
    p = [r["arm"][x]["p"] for x, _ in ARMS]
    o = [r["arm"][x]["out"] for x, _ in ARMS]
    s_ = [r["arm"][x]["lat"] for x, _ in ARMS]
    L.append(f"{lab} & {r['n']} & " + " & ".join(f"{v:.0f}" for v in p) + " & "
             + " & ".join(f"{v:,.0f}" for v in o) + " & "
             + " & ".join(f"{v:.1f}" for v in s_)
             + f" & \\textbf{{{r['rep']:.0f}}} & {r['ctl']:.0f} & {r['rec']}" + r" \\")
    print(f"{r['lab']:<20}{r['n']:>4}" + "".join(f"{v:>7.0f}" for v in p)
          + "".join(f"{v:>9,.0f}" for v in o) + "".join(f"{v:>8.1f}" for v in s_)
          + f"{r['rep']:>6.0f}{r['ctl']:>6.0f}{r['rec']:>8}")
L += [r"\bottomrule", r"\end{tabular}", r"\end{table*}"]
out = a.out or f"paper/paperv4/table_{M}_full.tex"
(ROOT / out).write_text("\n".join(L) + "\n")
print(f"\n-> {out}")
