#!/usr/bin/env python3
"""Held-out result tables for one model, and a cross-model comparison.

Supersedes tools/build_haiku_tables.py, which had the model baked into its captions and
filenames. Everything is recomputed from the corpus on every run, so two tables can never
disagree about the same number.

FOUR TABLES PER MODEL, AND TWO CARRY CAVEATS THE OTHERS DO NOT.

  <prefix>.tex           everything in one float: pass rate, tokens, latency, Solve@k
  <prefix>_pass.tex      passes per arm x subtask
  <prefix>_cost.tex      tokens and latency per arm x subtask
  <prefix>_solve.tex     the retry curve on its own

  LATENCY is recorded during the answer run under its own concurrency, and is NOT comparable
  to table_latency_by_subtask.tex, which tools/measure_latency.py sampled at --workers 3.
  The pool size is passed in, not inferred: the answer rows carry tokens, latency,
  finish_reason and the resolved budget, but not the pool size.

  SOLVE@K counts Solve@1 as the ONE-SHOT pass read from the grade file, not from a repair
  row, and Solve@(n+1) adds cells that first passed at retry round n. The denominator is
  every held-out cell at every k -- never the failing subset.

Usage:
    python tools/build_model_tables.py --model claudehaiku45 --workers 5
    python tools/build_model_tables.py --model claudesonnet5 --workers 5
    python tools/build_model_tables.py --compare claudehaiku45,claudesonnet5
"""
from __future__ import annotations
import argparse
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / "v10"
OUT = ROOT / "paper" / "paperv4"

ARMS = [("bare", "bare"), ("cat", "+catalog"), ("rich", "+example")]
SUB = [("Software selection", "Software"), ("Input preparation", "Input prep."),
       ("Resource selection", "Resource"), ("Batch job creation", "Batch job")]

# Display names and file prefixes. Argo's roster has no Sonnet 5.5 -- GET /v1/models tops out
# at "Claude Sonnet 5" -- so claudesonnet5 must never be labelled 5.5 in a caption.
LABELS = {"claudehaiku45": ("Claude Haiku 4.5", "table_haiku"),
          "claudesonnet5": ("Claude Sonnet 5", "table_sonnet5"),
          "claudeopus48":  ("Claude Opus 4.8", "table_opus48"),
          "gpt56luna":     ("GPT-5.6 Luna", "table_luna"),
          "gpt56sol":      ("GPT-5.6 Sol", "table_sol"),
          "gemini35flash": ("Gemini 3.5 Flash", "table_gemini35flash"),
          "gemini31flashlite": ("Gemini 3.1 Flash Lite", "table_gemini31flashlite")}

# A model that is also the judge grades its own answers. judge/client.py:8 declines that risk
# for a merely SAME-FAMILY model ("a self-preference risk that does not exist today"); a model
# judging itself is the strict case. The decision here was to keep one judge so every model in
# the study is graded identically, and to say so in the caption rather than bury it.
SELF_JUDGED_WARNING = (
    r" \emph{Self-graded:} this model is also the judge, so its answers were scored by "
    r"itself. Every other model in the study is graded by the same judge, which keeps the "
    r"rates comparable, but this row carries a self-preference risk the others do not and "
    r"should be read as an upper bound.")


def meta(model: str) -> tuple[str, str]:
    return LABELS.get(model, (model, f"table_{model}"))


def passed(g: dict) -> bool:
    """The published pass rule, imported so Solve@k and the arm rates share ONE definition."""
    from benchmark.repair import passed as _p
    return _p(g)


def load(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.open() if l.strip()] if p.exists() else []


def grades(arm: str, model: str, judge: str, rubric: str) -> list[dict]:
    return [g for g in load(TRIN / f"grades_v10{arm}_ho__{judge}__{rubric}__SKILLMODE__run1.jsonl")
            if g["model"] == model]


def answers(arm: str, model: str) -> list[dict]:
    return [r for r in load(TRIN / f"answers_v10{arm}_ho.jsonl")
            if r["model"] == model and r.get("answer")]


def coverage(model: str) -> tuple[int, int, int]:
    """(answered, expected, truncated) across the three arms.

    A cell that never returned text is MISSING, not a failure -- an errored call is never
    persisted precisely so a transport problem is not scored as the model's zero. But that
    makes the shortfall invisible in a pass rate, and the missing cells are not random: for
    claudesonnet5 every one is Input preparation, the hardest subtask, so dropping them
    flatters the model. A cell whose output_tokens reached max_tokens is TRUNCATED -- it was
    graded as a complete answer and is not one. Both counts belong beside the rate.
    """
    answered = truncated = 0
    expected = 0
    for arm, _ in ARMS:
        exp = len(load(TRIN / f"samples_v10{arm}_ho.jsonl"))
        expected += exp
        A = answers(arm, model)
        answered += len(A)
        truncated += sum(1 for r in A
                         if r.get("max_tokens") and r.get("output_tokens")
                         and r["output_tokens"] >= r["max_tokens"])
    return answered, expected, truncated


def judge_note(model: str, judge: str) -> str:
    """The self-grading disclosure, emitted only when the model IS the judge."""
    return SELF_JUDGED_WARNING if model == judge else ""


def coverage_note(model: str) -> str:
    a, e, t = coverage(model)
    if a == e and not t:
        return ""
    bits = []
    if a < e:
        bits.append(rf"{e - a} of {e} cells returned no text after three attempts and are "
                    r"counted as missing, not as failures, so the denominators below are "
                    r"short of 88")
    if t:
        bits.append(rf"{t} further cells reached the token ceiling mid-answer and were graded "
                    r"as complete")
    return " \\emph{Coverage:} " + "; ".join(bits) + "."


def pct(n: int, d: int) -> str:
    """Percentage with the sign ESCAPED. A bare % opens a LaTeX comment and eats the rest of
    the line, including the row terminator -- which silently merges two table rows."""
    return f"{n/d*100:.0f}\\%" if d else "--"


def tex(s: str) -> str:
    return s.replace("\\", r"\textbackslash{}").replace("_", r"\_").replace("%", r"\%") \
            .replace("&", r"\&").replace("#", r"\#")


def solve_curve(model: str, judge: str, rubric: str, k: int, arm: str):
    """(total, [(k, cumulative)], critique-path counts). Shared by the two tables that use it."""
    G = grades(arm, model, judge, rubric)
    if not G:
        return 0, [], {}
    cell = lambda r: (r["subtask"], r["app"], r["system"])
    solved = {cell(g): 1 for g in G if passed(g)}
    rp = [r for r in load(TRIN / f"repair_v10{arm}_ho__critique__{judge}__{rubric}.jsonl")
          if r["model"] == model]
    for r in sorted(rp, key=lambda x: x["turn"]):
        if r.get("passed") and cell(r) not in solved:
            solved[cell(r)] = r["turn"] + 1
    paths: dict[str, int] = defaultdict(int)
    for r in rp:
        paths[r.get("critique_path", "?")] += 1
    out, cum = [], 0
    for i in range(1, k + 2):
        cum += sum(1 for v in solved.values() if v == i)
        out.append((i, cum))
    return len(G), out, dict(paths)


def table_results(model, judge, rubric, k, workers, repair_arm="rich") -> str:
    label, _ = meta(model)
    body = []
    for arm, alabel in ARMS:
        G, A = grades(arm, model, judge, rubric), answers(arm, model)
        if not G or not A:
            continue
        n = sum(map(passed, G))
        ins = [r["prompt_tokens"] for r in A if r.get("prompt_tokens") is not None]
        out = [r["output_tokens"] for r in A if r.get("output_tokens") is not None]
        lat = [r["latency_s"] for r in A if r.get("latency_s") is not None]
        body.append(f"{alabel} & {n}/{len(G)} & {pct(n, len(G))} & {st.mean(ins):,.0f} & "
                    f"{st.mean(out):,.0f} & {st.median(lat):.1f} \\\\")

    total, curve, paths = solve_curve(model, judge, rubric, k, repair_arm)
    retry = []
    if curve:
        retry.append(rf"\multicolumn{{6}}{{l}}{{\emph{{\texttt{{{repair_arm}}} arm, {k} "
                     rf"critique-driven retries}}}} \\")
        for i, c in curve:
            tag = (r" \textit{(one-shot)}" if i == 1
                   else r" \textit{(final)}" if i == k + 1 else "")
            retry.append(rf"\quad Solve@{i}{tag} & {c}/{total} & {pct(c, total)} & & & \\")
        retry.insert(0, r"\midrule")

    return "\n".join([
        r"\begin{table}[t]", r"\centering",
        rf"\caption{{{label} on the held-out split (25 anchors, 88 prompts per arm). A pass "
        r"requires no fatal violation and all three dimensions $\geq 2$; judge "
        rf"{tex(judge)}, rubric {tex(rubric)}. Tokens are endpoint-reported means per call "
        r"and include any hidden reasoning. Latency was recorded during the answer run at "
        rf"{workers} concurrent workers and is \emph{{not}} comparable to the sampled latency "
        r"table. Solve@$k$ is cumulative over all cells; \emph{no resample control was run}, "
        r"so the gain above Solve@1 cannot be separated from the variance of drawing again."
        + judge_note(model, judge) + coverage_note(model) + "}",
        rf"\label{{tab:{meta(model)[1].replace('table_', '')}}}",
        r"\begin{tabular}{lrrrrr}", r"\toprule",
        r"\textbf{Arm} & \textbf{Passed} & \textbf{Rate} & \textbf{In tok.} & "
        r"\textbf{Out tok.} & \textbf{Lat. (s)} \\", r"\midrule",
        *body, *retry, r"\bottomrule", r"\end{tabular}", r"\end{table}"]) + "\n"


def table_pass(model, judge, rubric) -> str:
    label, pre = meta(model)
    L = [r"\begin{table}[t]", r"\centering",
         rf"\caption{{{label} on the held-out split: cells passed per augmentation arm and "
         r"subtask, out of 88 prompts. A pass requires no fatal violation and all three "
         rf"dimensions $\geq 2$. Judge {tex(judge)}, rubric {tex(rubric)}."
         + judge_note(model, judge) + coverage_note(model) + "}",
         rf"\label{{tab:{pre.replace('table_', '')}-pass}}",
         r"\begin{tabular}{l" + "r" * (len(SUB) + 1) + "}", r"\toprule",
         r"\textbf{Arm} & " + " & ".join(rf"\textbf{{{l}}}" for _, l in SUB)
         + r" & \textbf{Overall} \\", r"\midrule"]
    for arm, alabel in ARMS:
        rows = grades(arm, model, judge, rubric)
        if not rows:
            continue
        cells = []
        for sub, _ in SUB:
            r = [g for g in rows if g["subtask"] == sub]
            cells.append(f"{sum(map(passed, r))}/{len(r)}" if r else "--")
        n = sum(map(passed, rows))
        cells.append(rf"\textbf{{{n}/{len(rows)}}} ({pct(n, len(rows))})")
        L.append(f"{alabel} & " + " & ".join(cells) + r" \\")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(L) + "\n"


def table_cost(model, workers) -> str:
    label, pre = meta(model)
    L = [r"\begin{table}[t]", r"\centering",
         rf"\caption{{{label} cost per call on the held-out split, recorded by the answering "
         r"client on every cell. Tokens are endpoint-reported and include any hidden "
         r"reasoning. \emph{Latency is not comparable to Table~\ref{tab:latency-by-subtask}}, "
         r"which was sampled at three concurrent workers; these timings were taken during "
         rf"the answer run (measured at {workers} concurrent workers).}}",
         rf"\label{{tab:{pre.replace('table_', '')}-cost}}",
         r"\begin{tabular}{llrrrr}", r"\toprule",
         r"\textbf{Arm} & \textbf{Subtask} & \textbf{$n$} & \textbf{In tok.} & "
         r"\textbf{Out tok.} & \textbf{Med. lat. (s)} \\", r"\midrule"]
    for arm, alabel in ARMS:
        A = answers(arm, model)
        if not A:
            continue
        by = defaultdict(list)
        for r in A:
            by[r["subtask"]].append(r); by["ALL"].append(r)
        for sub, slabel in SUB + [("ALL", r"\textit{all}")]:
            rs = by.get(sub, [])
            if not rs:
                continue
            ins = [r["prompt_tokens"] for r in rs if r.get("prompt_tokens") is not None]
            out = [r["output_tokens"] for r in rs if r.get("output_tokens") is not None]
            lat = [r["latency_s"] for r in rs if r.get("latency_s") is not None]
            # A missing counter prints "--", never 0: one absent row averaged in as zero
            # would read as the model being cheap.
            g = lambda v, f: format(f(v), ",.0f") if v else "--"
            L.append(f"{alabel} & {slabel} & {len(rs)} & {g(ins, st.mean)} & "
                     f"{g(out, st.mean)} & {f'{st.median(lat):.1f}' if lat else '--'} \\\\")
        L.append(r"\midrule")
    L[-1] = r"\bottomrule"
    L += [r"\end{tabular}", r"\end{table}"]
    return "\n".join(L) + "\n"


def table_solve(model, judge, rubric, k, arm="rich") -> str:
    label, pre = meta(model)
    total, curve, paths = solve_curve(model, judge, rubric, k, arm)
    if not curve:
        return f"% no repair rows for {model} on {arm}\n"
    rows = " \\\\\n".join(
        rf"Solve@{i} & {c}/{total} & {pct(c, total)}"
        + (r" & \textit{final}" if i == k + 1 else " & ") for i, c in curve)
    pathline = ", ".join(f"{v} \\texttt{{{tex(kk)}}}" for kk, v in sorted(paths.items()))
    return "\n".join([
        r"\begin{table}[t]", r"\centering",
        rf"\caption{{{label} on the \texttt{{{arm}}} arm, held out: cumulative Solve@$k$ over "
        rf"{total} cells with up to {k} critique-driven retries. Solve@1 is the one-shot pass "
        r"rate. The denominator is every held-out cell at every $k$. \emph{No resample "
        r"control was run}, so the gain above Solve@1 cannot be separated from the variance "
        rf"of drawing again. Critique provenance: {pathline or 'n/a'}.}}",
        rf"\label{{tab:{pre.replace('table_', '')}-solve}}",
        r"\begin{tabular}{lrrl}", r"\toprule",
        r"& \textbf{Cells} & \textbf{Rate} & \\", r"\midrule",
        rows + r" \\", r"\bottomrule", r"\end{tabular}", r"\end{table}"]) + "\n"


def table_compare(models, judge, rubric, k, repair_arm="rich") -> str:
    """Side by side on identical prompts -- the only comparison the corpus actually supports."""
    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Commercial models on the held-out split (88 prompts per arm), same "
         rf"prompts, same judge ({tex(judge)}) and rubric ({tex(rubric)}). Tokens are "
         r"endpoint-reported means per call. Solve@$k$ runs on the \texttt{"
         rf"{repair_arm}}} arm only, with up to {k} critique-driven retries and no resample "
         r"control.}", r"\label{tab:commercial-compare}",
         r"\begin{tabular}{ll" + "r" * 5 + "}", r"\toprule",
         r"\textbf{Model} & \textbf{Arm} & \textbf{Passed} & \textbf{Rate} & "
         r"\textbf{In tok.} & \textbf{Out tok.} & \textbf{Lat. (s)} \\", r"\midrule"]
    for model in models:
        label, _ = meta(model)
        first = True
        for arm, alabel in ARMS:
            G, A = grades(arm, model, judge, rubric), answers(arm, model)
            if not G or not A:
                continue
            n = sum(map(passed, G))
            ins = [r["prompt_tokens"] for r in A if r.get("prompt_tokens") is not None]
            out = [r["output_tokens"] for r in A if r.get("output_tokens") is not None]
            lat = [r["latency_s"] for r in A if r.get("latency_s") is not None]
            L.append(f"{label if first else ''} & {alabel} & {n}/{len(G)} & "
                     f"{pct(n, len(G))} & {st.mean(ins):,.0f} & {st.mean(out):,.0f} & "
                     f"{st.median(lat):.1f} \\\\")
            first = False
        total, curve, _ = solve_curve(model, judge, rubric, k, repair_arm)
        if curve:
            i, c = curve[-1]
            L.append(rf"& \quad Solve@{i} \textit{{(final)}} & {c}/{total} & "
                     rf"{pct(c, total)} & & & \\")
        L.append(r"\midrule")
    L[-1] = r"\bottomrule"
    L += [r"\end{tabular}", r"\end{table}"]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="claudehaiku45")
    ap.add_argument("--compare", default="", help="comma-separated models -> comparison table")
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r34")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--workers", type=int, default=5,
                    help="pool size the answer run used; goes in the latency caption")
    a = ap.parse_args()

    if a.compare:
        models = a.compare.split(",")
        (OUT / "table_commercial_compare.tex").write_text(
            table_compare(models, a.judge, a.rubric, a.k))
        print("-> paper/paperv4/table_commercial_compare.tex")
        return 0

    pre = meta(a.model)[1]
    for name, text in (
            (f"{pre}.tex", table_results(a.model, a.judge, a.rubric, a.k, a.workers)),
            (f"{pre}_pass.tex", table_pass(a.model, a.judge, a.rubric)),
            (f"{pre}_cost.tex", table_cost(a.model, a.workers)),
            (f"{pre}_solve.tex", table_solve(a.model, a.judge, a.rubric, a.k))):
        (OUT / name).write_text(text)
        print(f"-> paper/paperv4/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
