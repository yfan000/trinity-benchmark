#!/usr/bin/env python3
"""Prompt and completion tokens by model and subtask, one block per ladder arm.

THREE ARMS, TWO PROVENANCES -- SAY SO WHEREVER THIS IS QUOTED.
  +catalog  tokens come from the GRADED run itself (`answers_v10cat.jsonl`), so they describe
            exactly the answers that were scored.
  bare, +example  tokens come from a later re-measurement (`tokens_v10<arm>__full.jsonl`).
            No sampling temperature was pinned on either occasion, so those are fresh draws of
            the same prompts, not the graded answers. Mean tokens per call is a property of the
            model and the prompt and transfers fine; a per-cell join to pass/fail does NOT.

PROMPT TOKENS ARE EXACT. Validated against the max_tokens=1 probe: the probe and the full run
agree on prompt_tokens for all 655 bare cells.

COMPLETION TOKENS ARE RIGHT-CENSORED where the budget ran out (finish_reason == "length").
Those calls wanted more tokens than the cap allowed, so the reported mean understates. The
count is printed per arm and stated in the caption.

Usage:
    python tools/build_token_table.py
"""
from __future__ import annotations
import json, statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
SRC = {"bare": ("tokens_v10bare__full.jsonl", "re-measured"),
       "cat": ("answers_v10cat.jsonl", "graded run"),
       "rich": ("tokens_v10rich__full.jsonl", "re-measured")}
TITLE = {"bare": "Unaugmented prompts", "cat": "Augmented: catalog facts",
         "rich": "Augmented: catalog facts + worked example"}
SUB = [("Software selection", "Soft."), ("Input preparation", "Input"),
       ("Resource selection", "Res."), ("Batch job creation", "Batch")]
LABEL = {"inkling-bf16": "Inkling-BF16", "nemotron-3-ultra": "Nemotron-3-Ultra",
         "gemma-4-31b": "Gemma-4-31B", "gpt-oss-120b": "GPT-OSS-120B",
         "llama-3.1-8b": "Llama-3.1-8B"}
ORDER = ["Inkling-BF16", "Nemotron-3-Ultra", "Gemma-4-31B", "GPT-OSS-120B", "Llama-3.1-8B"]
MODELS = [m for lab in ORDER for m, l in LABEL.items() if l == lab]

D, capped, n_ok = {}, {}, {}
for arm, (fn, _) in SRC.items():
    rows = [r for r in map(json.loads, (TRIN / fn).open())
            if not r.get("error") and r.get("prompt_tokens") is not None]
    d = defaultdict(list)
    for r in rows:
        d[(r["model"], r["subtask"])].append((r["prompt_tokens"], r["output_tokens"]))
        d[(r["model"], "ALL")].append((r["prompt_tokens"], r["output_tokens"]))
        d[("ALL", r["subtask"])].append((r["prompt_tokens"], r["output_tokens"]))
        d[("ALL", "ALL")].append((r["prompt_tokens"], r["output_tokens"]))
    D[arm] = d
    capped[arm] = sum(1 for r in rows if r.get("finish_reason") == "length")
    n_ok[arm] = len(rows)

cell = lambda v: f"{st.mean(x for x, _ in v):.0f}/{st.mean(y for _, y in v):.0f}" if v else "---"
L = [r"\begin{table}[t]", r"\centering",
     r"\caption{Mean prompt and completion tokens per call, by model and subtask, across the "
     r"augmentation ladder. Each cell reads prompt\,/\,completion. Prompt tokens are exact and "
     r"validated against a \texttt{max\_tokens}=1 probe. Augmentation more than doubles the "
     r"prompt (495 to 1{,}182 tokens on average) while leaving completion length essentially "
     r"unchanged (2{,}205 to 2{,}312), which is why the ladder barely moves latency. "
     r"\texttt{+catalog} tokens come from the graded run; \texttt{bare} and \texttt{+example} "
     r"were re-measured afterwards, and since no sampling temperature was pinned these are "
     r"fresh draws of the same prompts rather than the graded answers --- adequate for "
     r"per-call means, not for pairing tokens with a pass or fail. Completion counts are "
     f"right-censored where the budget ran out ({capped['bare']}, {capped['cat']} and "
     f"{capped['rich']} calls respectively), so those means understate slightly.}}",
     r"\label{tab:tokens-by-subtask}", r"\footnotesize", r"\setlength{\tabcolsep}{3.5pt}",
     r"\begin{tabular}{lccccr}", r"\toprule",
     r"Model & " + " & ".join(l for _, l in SUB) + r" & All \\"]
print(f"{'MODEL':<18}" + "".join(f"{l:>14}" for _, l in SUB) + f"{'All':>14}")
for arm in ("bare", "cat", "rich"):
    L += [r"\midrule", r"\multicolumn{6}{l}{\emph{" + TITLE[arm] + r"}}\\"]
    print(f"-- {TITLE[arm]}  (n={n_ok[arm]}, {capped[arm]} length-capped)")
    for m in MODELS:
        cs = [cell(D[arm][(m, s)]) for s, _ in SUB]
        al = cell(D[arm][(m, "ALL")])
        L.append(f"{LABEL[m]:<16} & " + " & ".join(cs) + f" & \\textbf{{{al}}}" + r" \\")
        print(f"  {LABEL[m]:<16}" + "".join(f"{c:>14}" for c in cs) + f"{al:>14}")
    L.append(r"\cmidrule(l){1-6}")
    cs = [cell(D[arm][("ALL", s)]) for s, _ in SUB]
    al = cell(D[arm][("ALL", "ALL")])
    L.append(r"All models       & " + " & ".join(f"\\textbf{{{c}}}" for c in cs)
             + f" & \\textbf{{{al}}}" + r" \\")
    print(f"  {'All models':<16}" + "".join(f"{c:>14}" for c in cs) + f"{al:>14}")
L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
(ROOT / "paper/paperv4/table_tokens_by_subtask.tex").write_text("\n".join(L) + "\n")
print("\n-> paper/paperv4/table_tokens_by_subtask.tex")
