#!/usr/bin/env python3
"""Latency and token tables laid out like the pass-rate table: model x subtask, one block per arm.

TWO DIFFERENT SAMPLES, AND THEY MUST NOT BE MIXED.

  latency  comes from the stratified re-timing run (`data/latency/`): 5 calls per
           (model, subtask, arm), 20 per model per arm. Answers were discarded and not graded.
           A 5-sample median is noisy; the All column (n=20) is the one to quote.
  tokens   come from the graded run itself, and ONLY for `+catalog` (653 calls). `bare` and
           `rich` were collected before token counters were threaded through `run.py`, so
           their token fields are absent -- not zero. Output tokens for those arms could be
           recovered by re-tokenising the stored answers; prompt tokens would need the same
           tokenizer plus the chat-template overhead. Neither is done here.

Usage:
    python tools/build_cost_by_subtask.py
"""
from __future__ import annotations
import json, statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
LAT = ROOT / "data" / "latency"
ARMS = [("bare", "Unaugmented prompts"), ("cat", "Augmented: catalog facts"),
        ("rich", "Augmented: catalog facts + worked example")]
SUB = [("Software selection", "Soft."), ("Input preparation", "Input"),
       ("Resource selection", "Res."), ("Batch job creation", "Batch")]
LABEL = {"inkling-bf16": "Inkling-BF16", "nemotron-3-ultra": "Nemotron-3-Ultra",
         "gemma-4-31b": "Gemma-4-31B", "gpt-oss-120b": "GPT-OSS-120B",
         "llama-3.1-8b": "Llama-3.1-8B"}
ORDER = ["Inkling-BF16", "Nemotron-3-Ultra", "Gemma-4-31B", "GPT-OSS-120B", "Llama-3.1-8B"]
MODELS = [m for lab in ORDER for m, l in LABEL.items() if l == lab]


def latency_table() -> str:
    D = {a: json.loads((LAT / f"lat_v10{a}.json").read_text()) for a, _ in ARMS}
    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Median call latency in seconds, by model and subtask, across the "
         r"augmentation ladder. From the stratified re-timing run: five calls per "
         r"(model, subtask, arm) and 20 per row, with answers discarded and not graded. "
         r"Per-cell medians rest on five samples and are indicative; the \emph{All} column "
         r"($n=20$) is the reliable figure. Latency tracks how much a model writes, not how "
         r"much it is given: the ladder changes prompt length by more than a factor of two "
         r"and barely moves any row.}",
         r"\label{tab:latency-by-subtask}", r"\footnotesize",
         r"\setlength{\tabcolsep}{4pt}", r"\begin{tabular}{lccccr}", r"\toprule",
         r"Model & " + " & ".join(l for _, l in SUB) + r" & All \\", r"\midrule"]
    print(f"{'LATENCY (median s)':<20}" + "".join(f"{l:>9}" for _, l in SUB) + f"{'All':>9}")
    for i, (arm, title) in enumerate(ARMS):
        if i:
            L.append(r"\midrule")
        L.append(r"\multicolumn{6}{l}{\emph{" + title + r"}}\\")
        print(f"-- {arm}")
        for m in MODELS:
            v = [st.median(D[arm][f"{m}|{s}"]) for s, _ in SUB]
            al = st.median(D[arm][f"{m}|ALL"])
            L.append(f"{LABEL[m]:<16} & " + " & ".join(f"{x:.1f}" for x in v)
                     + f" & \\textbf{{{al:.1f}}}" + r" \\")
            print(f"  {LABEL[m]:<18}" + "".join(f"{x:>9.1f}" for x in v) + f"{al:>9.1f}")
        L.append(r"\cmidrule(l){1-6}")
        v = [st.median([x for m in MODELS for x in D[arm][f"{m}|{s}"]]) for s, _ in SUB]
        al = st.median([x for m in MODELS for x in D[arm][f"{m}|ALL"]])
        L.append(r"All models       & " + " & ".join(f"\\textbf{{{x:.1f}}}" for x in v)
                 + f" & \\textbf{{{al:.1f}}}" + r" \\")
        print(f"  {'All models':<18}" + "".join(f"{x:>9.1f}" for x in v) + f"{al:>9.1f}")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(L) + "\n"


def token_table() -> str:
    rows = [json.loads(l) for l in (TRIN / "answers_v10cat.jsonl").open()]
    by = defaultdict(list)
    for r in rows:
        if r.get("output_tokens") is None:
            continue
        by[(r["model"], r["subtask"])].append((r["prompt_tokens"], r["output_tokens"]))
        by[(r["model"], "ALL")].append((r["prompt_tokens"], r["output_tokens"]))
    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Mean prompt and completion tokens per call, by model and subtask, on the "
         r"\texttt{+catalog} arm (653 graded calls). Each cell reads "
         r"prompt\,/\,completion. This is the only arm with per-call token counters: "
         r"\texttt{bare} and \texttt{+example} were collected before the counters were added, "
         r"and their token fields are absent rather than zero. Prompt tokens are nearly "
         r"constant across models because the prompt is the same; completion tokens differ by "
         r"an order of magnitude and are what drives both latency and cost.}",
         r"\label{tab:tokens-by-subtask}", r"\footnotesize",
         r"\setlength{\tabcolsep}{4pt}", r"\begin{tabular}{lccccr}", r"\toprule",
         r"Model & " + " & ".join(l for _, l in SUB) + r" & All \\", r"\midrule",
         r"\multicolumn{6}{l}{\emph{Prompt\,/\,completion tokens per call, \texttt{+catalog} arm}}\\"]
    print(f"\n{'TOKENS in/out (+catalog)':<24}" + "".join(f"{l:>14}" for _, l in SUB) + f"{'All':>14}")
    for m in MODELS:
        cs = []
        for s, _ in SUB:
            v = by[(m, s)]
            cs.append(f"{st.mean(x for x, _ in v):.0f}/{st.mean(y for _, y in v):.0f}" if v else "---")
        v = by[(m, "ALL")]
        al = f"{st.mean(x for x, _ in v):.0f}/{st.mean(y for _, y in v):.0f}"
        L.append(f"{LABEL[m]:<16} & " + " & ".join(cs) + f" & \\textbf{{{al}}}" + r" \\")
        print(f"  {LABEL[m]:<22}" + "".join(f"{c:>14}" for c in cs) + f"{al:>14}")
    L.append(r"\cmidrule(l){1-6}")
    cs = []
    for s, _ in SUB:
        v = [x for m in MODELS for x in by[(m, s)]]
        cs.append(f"{st.mean(a for a, _ in v):.0f}/{st.mean(b for _, b in v):.0f}")
    v = [x for m in MODELS for x in by[(m, "ALL")]]
    al = f"{st.mean(a for a, _ in v):.0f}/{st.mean(b for _, b in v):.0f}"
    L.append(r"All models       & " + " & ".join(f"\\textbf{{{c}}}" for c in cs)
             + f" & \\textbf{{{al}}}" + r" \\")
    print(f"  {'All models':<22}" + "".join(f"{c:>14}" for c in cs) + f"{al:>14}")
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(L) + "\n"


(ROOT / "paper/paperv4/table_latency_by_subtask.tex").write_text(latency_table())
(ROOT / "paper/paperv4/table_tokens_by_subtask.tex").write_text(token_table())
print("\n-> table_latency_by_subtask.tex, table_tokens_by_subtask.tex")
