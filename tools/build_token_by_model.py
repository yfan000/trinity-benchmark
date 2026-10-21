#!/usr/bin/env python3
"""Mean input and output tokens per call, by model and subtask, both model groups.

WHERE EACH NUMBER COMES FROM, because it differs by arm and the difference matters for one
of the two tables but not the other:

  open-weight bare/rich   tokens_v10<arm>__full.jsonl -- a dedicated re-run by
                          tools/measure_tokens.py, because those arms were collected before
                          per-call counters existed.
  open-weight cat         answers_v10cat.jsonl, which carries native counters.
  commercial  all arms    answers_v10<arm>_ho.jsonl, native counters, held-out cells.

INPUT tokens are a property of the prompt, so the re-run measures the same thing the original
would have: those rows are comparable across groups. OUTPUT tokens are not -- the open-weight
bare and rich figures describe a FRESH sample of the same prompts, not the answers that were
graded, and no temperature was pinned. The output table says so in its caption.

Lower is better for both, so bold marks the minimum, within each group.

Usage:
    python tools/build_token_by_model.py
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


def load(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.open() if l.strip()] if p.exists() else []


def source(arm: str, commercial: bool) -> list[dict]:
    if commercial:
        return load(TRIN / f"answers_v10{arm}_ho.jsonl")
    if arm == "cat":
        return load(TRIN / "answers_v10cat.jsonl")          # native counters
    return load(TRIN / f"tokens_v10{arm}__full.jsonl")      # measure_tokens re-run


def row(model: str, arm: str, field: str, commercial: bool) -> list[int | None]:
    rs = [r for r in source(arm, commercial)
          if r["model"] == model and r.get(field) is not None]
    out = []
    for s in SUB:
        v = [r[field] for r in rs if r["subtask"] == s]
        out.append(round(st.mean(v)) if v else None)
    out.append(round(st.mean([r[field] for r in rs])) if rs else None)
    return out


def emit(group, got: dict, L: list) -> None:
    """Bold the leanest model in each column, within the group. Lower is better."""
    best = []
    for i in range(len(SUB) + 1):
        col = [got[m][i] for m, _ in group if got[m][i] is not None]
        best.append(min(col) if col else None)
    for m, label in group:
        cells = ["--" if v is None else (rf"\textbf{{{v:,}}}" if v == best[i] else f"{v:,}")
                 for i, v in enumerate(got[m])]
        L.append(f"{label:<17}& " + " & ".join(cells) + r" \\")


def table(field: str, title: str, label: str, extra: str) -> str:
    L = [r"\begin{table}[t]", r"\centering",
         rf"\caption{{{title} \textbf{{Bold}} marks the leanest model in each column, within "
         rf"its own group.{extra}}}",
         rf"\label{{{label}}}", r"\footnotesize", r"\setlength{\tabcolsep}{4pt}",
         r"\begin{tabular}{@{}lccccc@{}}", r"\toprule",
         r"Model & Soft. & Input & Res. & Batch & All \\"]
    for arm, head in ARMS:
        L.append(r"\midrule")
        L.append(rf"\multicolumn{{6}}{{@{{}}l}}{{{head}}}\\")
        emit(OPEN, {m: row(m, arm, field, False) for m, _ in OPEN}, L)
        emit(COMM, {m: row(m, arm, field, True) for m, _ in COMM}, L)
    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--outdir", default="paper/paperv4")
    a = ap.parse_args()
    out = ROOT / a.outdir
    (out / "table_input_tokens.tex").write_text(table(
        "prompt_tokens",
        "Mean input tokens per call, by model and subtask, across the augmentation ladder.",
        "tab:input-tokens",
        " Input tokens are a property of the prompt, so the open-weight re-measurement and "
        "the commercial run's own counters measure the same quantity; commercial figures "
        "cover held-out anchors only."))
    (out / "table_output_tokens.tex").write_text(table(
        "output_tokens",
        "Mean output tokens per call, by model and subtask, across the augmentation ladder. "
        "Counts are endpoint-reported and include reasoning tokens that never appear in the "
        "answer.",
        "tab:output-tokens",
        " The open-weight \\texttt{bare} and \\texttt{rich} figures come from a re-run of the "
        "same prompts rather than from the graded answers, and no sampling temperature was "
        "pinned, so they describe a fresh draw; the \\texttt{catalog} row and all commercial "
        "rows are the graded calls themselves."))
    print("-> paper/paperv4/table_input_tokens.tex")
    print("-> paper/paperv4/table_output_tokens.tex")
    return 0


if __name__ == "__main__":
    sys.exit(main())
