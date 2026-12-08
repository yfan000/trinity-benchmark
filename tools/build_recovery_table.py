#!/usr/bin/env python3
"""Conditional-recovery table: of the cells that FAILED one-shot, how many does repair recover?

THE DENOMINATOR IS THE GRADED FAILING SET, NOT THE REPAIR FILE. Repair cells were selected
under r33; re-grading under r34 moved the failing set, so the repair file holds 11 cells that
now pass and misses 11 that now fail. Both sets happen to number 177, which makes the wrong
denominator easy to pick by accident -- `tools/build_repair_trace.py` keys on the repair file
and therefore reports a different per-model split for the same rubric. Here the denominator is
every cell failing under the stated rubric, and an unattempted failing cell counts as NOT
recovered, so every figure is a lower bound.

SOLVE@n is cumulative over REPAIR ROUNDS, not the Solve@k of the headline table: Solve@1 here
means recovered by the first critique, among cells that had already failed.

Usage:
    python tools/build_recovery_table.py                 # full corpus
    python tools/build_recovery_table.py --heldout       # test split only
"""
from __future__ import annotations
import argparse, json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
MODELS = [("gemma-4-31b", "Gemma-4-31B"), ("gpt-oss-120b", "GPT-OSS-120B"),
          ("inkling-bf16", "Inkling-BF16"), ("llama-3.1-8b", "Llama-3.1-8B"),
          ("nemotron-3-ultra", "Nemotron-3-Ultra")]
# The commercial models were run on the held-out split only, and their grades and repair rows
# live under the `_ho` corpus tags. Including them therefore FORCES --heldout: mixing
# all-anchor open-weight rows with held-out-only commercial rows in one table would put two
# different denominators in the same column.
COMMERCIAL = [("claudehaiku45", "Claude Haiku 4.5"), ("claudeopus48", "Claude Opus 4.8"),
              ("claudesonnet5", "Claude Sonnet 5"),
              ("gemini31flashlite", "Gemini 3.1 Flash Lite"),
              ("gemini35flash", "Gemini 3.5 Flash"),
              ("gpt56luna", "GPT-5.6 Luna"), ("gpt56sol", "GPT-5.6 Sol")]
# Below this many control cells the control rate is not reportable, only the absence of one.
MIN_CONTROL = 5


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--heldout", action="store_true")
    ap.add_argument("--rubric", default="r34")
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--commercial", action="store_true",
                    help="append the commercial models; implies --heldout")
    ap.add_argument("--simple", action="store_true",
                    help="five-column layout: Failing and Solve@1-3 only")
    ap.add_argument("--out", default="paper/paperv4/table_recovery.tex")
    a = ap.parse_args()
    if a.commercial:
        a.heldout = True

    dev = set(json.loads((ROOT / "paper/paperv4/FREEZE.json").read_text())["split"]["dev"])
    key = lambda r: (r["model"], r["subtask"], r["app"], r["system"])
    ok = lambda r: (not r["fatal_error"]) and min(r["correctness"], r["completeness"],
                                                  r["usability"]) >= 2
    gp = TRIN / f"grades_v10rich__{a.judge}__{a.rubric}__SKILLMODE__run1.jsonl"
    fail = [key(r) for r in map(json.loads, gp.open())
            if not ok(r) and not (a.heldout and f"{r['app']}@{r['system']}" in dev)]

    def rounds(cond):
        d = defaultdict(list)
        for r in map(json.loads, (TRIN / f"repair_v10rich__{cond}__{a.judge}__{a.rubric}.jsonl").open()):
            d[key(r)].append(r)
        return d
    C, S = rounds("critique"), rounds("resample")

    # Commercial models: same shape, different files. Their failing set comes from the _ho
    # grades and their repair rounds from the _ho repair files. Only claudeopus48 was run
    # under resample -- repair.py defaults to both conditions and that run did not override
    # it -- so the _ho resample file is loaded when present and the models absent from it
    # keep an empty Ctrl@3 rather than an invented zero.
    if a.commercial:
        gph = TRIN / f"grades_v10rich_ho__{a.judge}__{a.rubric}__SKILLMODE__run1.jsonl"
        commercial_ids = {m for m, _ in COMMERCIAL}
        fail += [key(r) for r in map(json.loads, gph.open())
                 if r["model"] in commercial_ids and not ok(r)]
        for cond, dest in (("critique", C), ("resample", S)):
            ph = TRIN / f"repair_v10rich_ho__{cond}__{a.judge}__{a.rubric}.jsonl"
            if not ph.exists():
                continue
            for r in map(json.loads, ph.open()):
                dest[key(r)].append(r)
    first = lambda k, R: min((x["turn"] for x in R.get(k, []) if x["passed"]), default=None)

    rows = []
    for m, lab in MODELS + (COMMERCIAL if a.commercial else []) + [(None, "All")]:
        f = [k for k in fail if m is None or k[0] == m]
        n = len(f)
        cum = [sum(1 for k in f if (t := first(k, C)) and t <= r) for r in (1, 2, 3)]
        ctl_n = sum(1 for k in f if k in S)
        ctl = sum(1 for k in f if (t := first(k, S)) and t <= 3)
        # The pooled row must not report a control rate when part of the pool HAS no
        # control. With the commercial models in, 72 of 183 failing cells were never run
        # under resample; they then count as unrecovered in the control and the gain reads
        # +42pp instead of the open-weight-only +23pp. Suppress it rather than dilute it.
        pooled_mixed = m is None and a.commercial
        rows.append({"lab": lab, "n": n, "cum": cum, "cov": sum(1 for k in f if k in C),
                     "ctl": ctl, "ctl_n": ctl_n,
                     "ctl_ok": (not pooled_mixed) and ctl_n >= MIN_CONTROL
                               and ctl_n >= 0.5 * n})

    scope = "held-out anchors" if a.heldout else "all anchors"
    hdr = f"{'MODEL':<18}{'FAIL':>5}{'SOLVE@1':>12}{'SOLVE@2':>12}{'SOLVE@3':>12}{'RECOV':>7}{'CTRL@3':>8}{'GAIN':>9}{'cov':>8}"
    print(f"-- {scope}, rubric {a.rubric} --\n{hdr}")
    for r in rows:
        n, c = r["n"], r["cum"]
        ctl = f"{100*r['ctl']/n:.0f}%" if r["ctl_ok"] else "n/a"
        gain = f"{100*(c[2]-r['ctl'])/n:+.0f}pp" if r["ctl_ok"] else "n/a"
        print(f"{r['lab']:<18}{n:>5}" + "".join(f"{x:>6}{100*x/n:>5.0f}%" for x in c)
              + f"{100*c[2]/n:>6.0f}%{ctl:>8}{gain:>9}{str(r['cov'])+'/'+str(n):>8}")

    if a.simple:
        L = [r"\begin{table}[t]", r"\centering",
             r"\caption{Conditional recovery under iterative critique-and-repair, " + scope +
             r". The Failing column reports the number of cells that failed in the one-shot "
             r"\texttt{+example} setting; \textsc{solve@}$n$ reports the cumulative number "
             r"and percentage of those failures recovered after up to $n$ repair rounds. "
             r"Failing cells that were never attempted count as unrecovered, so every figure "
             r"is a lower bound.}",
             r"\label{tab:recovery}", r"\footnotesize", r"\setlength{\tabcolsep}{3pt}",
             r"\begin{tabular}{@{}lrrrr@{}}", r"\toprule",
             r"\textbf{Model} & \textbf{Failing} & \textbf{Solve@1} & \textbf{Solve@2} & "
             r"\textbf{Solve@3} \\", r"\midrule"]
        for r in rows:
            if r["lab"] == "All":
                L.append(r"\midrule")
            n, c = r["n"], r["cum"]
            lab = r["lab"] if r["lab"] != "All" else r"\textbf{All}"
            L.append(f"{lab} & {n} & " +
                     " & ".join(f"{x} ({100*x/n:.0f}\\%)" for x in c) + r" \\")
        L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
        (ROOT / a.out).write_text("\n".join(L) + "\n")
        print(f"\n-> {a.out}")
        return 0

    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Conditional recovery under iterative critique-and-repair, " + scope +
         r". The denominator is the set of cells that \emph{failed} at one shot on the "
         r"\texttt{+example} arm, so these are recovery rates among failures, not pass rates. "
         r"\textsc{solve@}$n$ is cumulative over repair rounds. \textsc{ctrl@3} is the resample "
         r"control: the same three rounds with a fresh draw and no feedback. \textsc{gain} is "
         r"the difference, and is the part attributable to feedback rather than to redrawing. "
         r"Failing cells that were never attempted count as unrecovered, so every figure is a "
         r"lower bound.}",
         r"\label{tab:recovery}", r"\begin{tabular}{lrrrrrrr}", r"\toprule",
         r"\textbf{Model} & \textbf{Failing} & \textbf{Solve@1} & \textbf{Solve@2} & "
         r"\textbf{Solve@3} & \textbf{Recovery} & \textbf{Ctrl@3} & \textbf{Gain} \\",
         r"\midrule"]
    for i, r in enumerate(rows):
        if r["lab"] == "All":
            L.append(r"\midrule")
        n, c = r["n"], r["cum"]
        cells = [f"{x} ({100*x/n:.0f}\\%)" for x in c]
        ctl = f"{100*r['ctl']/n:.0f}\\%" if r["ctl_ok"] else r"---$^{\dagger}$"
        gain = f"{100*(c[2]-r['ctl'])/n:+.0f}\\,pp" if r["ctl_ok"] else r"---$^{\dagger}$"
        lab = r["lab"] if r["lab"] != "All" else r"\textbf{All}"
        L.append(f"{lab} & {n} & " + " & ".join(cells) +
                 f" & {100*c[2]/n:.0f}\\% & {ctl} & {gain}" + r" \\")
    L += [r"\bottomrule", r"\end{tabular}", "", r"\vspace{2pt}",
          r"\footnotesize $^{\dagger}$no resample control was run for this model, so its gain "
          r"cannot be separated from redrawing.", r"\end{table}"]
    (ROOT / a.out).write_text("\n".join(L) + "\n")
    print(f"\n-> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
