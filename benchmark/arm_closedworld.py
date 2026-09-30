#!/usr/bin/env python3
"""Derive the `closedworld` arm: the full evidence-prohibition block for Resource selection.

WHAT IT PRICES. v10's Resource-selection prompt already carries the STRUCTURAL fix: step 1 no
longer says "derive the walltime you actually need" (unsatisfiable -- the prompts supply
problem SIZE but never a RATE), and instead asks for a planning walltime labelled as a
planning choice. This arm adds the full closed-world treatment on top of that: an explicit
evidence rule before the task, a separate walltime-evidence clause, a queue-selection rule,
and a closing per-number audit.

So the contrast is NOT "prohibition vs nothing". It is:

    v10 rich        the instruction made satisfiable          (already shipped)
    closedworld     the same, plus four blocks of prohibition (this arm)

which is the question worth asking -- once an instruction can be obeyed, does spelling out the
prohibition buy anything further?

PRIOR THAT MAKES THIS WORTH MEASURING RATHER THAN ASSUMING. Five prompt-addition arms on v8
were null (version, docs, abstention, restructure, catalog; p = 0.19 to 0.74), and the
abstention clause produced ZERO uncertainty statements across 40 answers -- text present,
behaviour unchanged. Against that, the one thing that moved a score was removing something
(the worked example, p=0.009), and the defect fixes that worked were all removals of
impossible instructions. A block of prohibitions is the shape that has repeatedly not worked.

WHAT IS DELIBERATELY OMITTED. The proposal's blanket "use ONLY information explicitly provided
in this prompt; do not use pretrained knowledge" is not included. It would forbid knowing that
500,000 steps x 2 fs = 1 ns, or what NAMD is. task_spec.py:313-321 records a v3 instruction of
exactly that shape: telling the model to ground every claim in supplied data taught it that a
sparse catalog entry disqualified an application, and wrong-application picks went 2/30 ->
6/28. software_selection still carries a free-choice axis stating that capability knowledge is
NOT required to be catalog-backed. The prohibition here is scoped to RATES -- the one class of
figure the prompt never supplies -- which is what the measured violations actually involved.

MEASURED TARGET. 6 of 144 v9 Resource-selection cells violated no_fabricated_evidence. Two
kinds: invention ("From a series of test runs on Crux ... finishes in ~20 min") and honestly
attributed external knowledge ("Published NAMD ApoA1 benchmarks report ~1.8 ns/day"). At 6
cells the ceiling is small and McNemar needs 6 one-directional flips, so a null here means
"too few events to tell", not "no effect". Stated before running.

Usage:
    python -m benchmark.arm_closedworld --derive
    python -m benchmark.arm_closedworld --verify
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")
SUBTASK = "Resource selection"

EVIDENCE = """Evidence rule — read before the task.

Every performance number in your answer must be traceable to a value printed in this prompt.
Atom and step counts, timestep, node and GPU counts, core counts, queue limits and the
supplied scaling notes are all supplied here: use them, and compute with them freely.

A runtime, throughput, ns/day or steps/s figure is NOT supplied anywhere in this prompt. Do
not introduce one, however you would attribute it — not as a published benchmark, not as
typical performance for this code or this GPU, not as a result from another machine or paper,
and not as a remembered figure. Attributing it honestly does not make it admissible here.

If a number cannot be located in the text above, it does not belong in the answer.
"""

WALLTIME = """Walltime evidence rule.

No measured runtime or throughput is supplied for this workload, so the time it will actually
take cannot be derived from the evidence. Therefore:

  - state plainly that the required runtime is UNKNOWN from the supplied information;
  - give a requested walltime as a PLANNING CHOICE, with the assumption and margin named;
  - never present that planning walltime as a predicted, observed or published runtime.

Required runtime and requested walltime are different quantities. Report them as such.
"""

QUEUE = """Queue selection rule.

Queue legality and runtime estimation are separate questions. A queue may legally admit a
planning walltime without that implying the work will finish within it.

  - do not reduce the planning walltime merely to make a queue legal without saying that is
    what you did;
  - do not raise the node count to make an unsupported runtime estimate fit a cap;
  - do not assume a speedup from extra nodes unless the supplied scaling notes state one.
"""

CHECK = """Final evidence check.

Before answering, take every runtime, throughput, ns/day, steps/s or speedup figure in your
answer and ask where in this prompt it appears. If you cannot point to it, delete it.

Forbidden unless printed above: "~1.8 ns/day", "NAMD typically achieves ...", "published
results show ...", "an A100 can process ...", "this workload should take ...", and any runtime
carried over from a benchmark elsewhere.
"""

# Three spellings in the corpus: 29 prompts write a bare `Task: ...` on one line, 5 use
# `## Task`, 2 use `**Task:**`. Matching only the markdown forms treated 7 of 36 and silently
# skipped the rest -- the same trailing-text blind spot that lost worked-example headings and
# miscounted GPU claims earlier today. Match the word at line start in any of the three forms.
TASK_HEAD = re.compile(r"(?m)^(?:#{1,3}[ \t]*Task\b|\*\*Task\b|Task\s*:)")
OUT_HEAD = re.compile(r"(?m)^(?:##[ \t]*Output\b[^\n]*|\*\*Output:?\*\*[^\n]*)$")


def derive(row: dict) -> dict:
    out = dict(row)
    if row.get("subtask") != SUBTASK:
        return out
    p = row["prompt"]
    m = TASK_HEAD.search(p)
    if not m:
        print(f"   WARNING no Task heading: {row.get('app')}@{row.get('system')}",
              file=sys.stderr)
        return out
    # Evidence rule goes BEFORE the task, as proposed: a constraint stated after the work has
    # been described reads as an afterthought.
    p = p[:m.start()] + EVIDENCE + "\n" + p[m.start():]
    # The three procedural blocks go immediately before Output, where the instruction list ends.
    o = OUT_HEAD.search(p)
    at = o.start() if o else len(p)
    p = p[:at] + WALLTIME + "\n" + QUEUE + "\n" + CHECK + "\n" + p[at:]
    out["prompt"], out["arm_sha"] = p, "closedworld"
    return out


def undo(p: str) -> str:
    for blk in (EVIDENCE + "\n", WALLTIME + "\n" + QUEUE + "\n" + CHECK + "\n"):
        p = p.replace(blk, "", 1)
    return p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="samples_v10rich.jsonl")
    ap.add_argument("--dst", default="samples_v10closedworld.jsonl")
    ap.add_argument("--derive", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    src = TRIN / a.src
    if not src.exists():
        print(f"missing {src} — build the base corpus first")
        return 1
    rows = [json.loads(l) for l in src.open()]

    if a.derive:
        out = [derive(r) for r in rows]
        (TRIN / a.dst).write_text("".join(json.dumps(r) + "\n" for r in out))
        n = sum(1 for s, d in zip(rows, out) if s["prompt"] != d["prompt"])
        tot = sum(1 for r in rows if r["subtask"] == SUBTASK)
        print(f"wrote {a.dst}: {n} of {tot} Resource-selection prompts treated")
        if n < tot:
            print(f"   {tot - n} untreated — no Task heading found")
        return 0

    if a.verify:
        bad = 0
        for r in rows:
            d = derive(r)
            if d["prompt"] == r["prompt"]:
                continue
            if undo(d["prompt"]) != r["prompt"]:
                bad += 1
                print(f"  NOT REVERSIBLE: {r.get('app')}@{r.get('system')}")
        print(f"round-trip: {bad} failures")
        return 1 if bad else 0

    ap.error("pass --derive or --verify")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
