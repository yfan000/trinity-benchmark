#!/usr/bin/env python3
"""Iterative critique / repair: does telling a model it is wrong get it to a correct answer?

DISTINCT FROM THE ONE-SHOT SCORE, and reported separately. The v10 rich arm passes 367/528; the
161 failures that remain are mostly Class C -- domain arithmetic, units, invented syntax -- which
augmentation did not move (`INP.common.values_match_physical_system` went 49 -> 51 across the
entire bare->rich change). The question here is whether those failures are reachable by FEEDBACK
rather than by context.

PROTOCOL, fixed before the run:
  round 0   the existing answer and its existing grade
  round r   feedback -> model revises -> re-grade -> stop on pass
  cap       k rounds; still failing at the cap is recorded as unsolved, never as missing

SOLVE@K USES THE PUBLISHED PASS RULE -- no fatal and all three dimensions >= 2 -- so Solve@1 is
exactly the number already reported and the curve is comparable to it. If a run's Solve@1 does
not reproduce the published pass rate, the cell selection is wrong and the run is void.

CONDITIONS. `critique` is the treatment. `resample` is the control and it is not optional
decoration: the models answer at temperature > 0, so a second draw differs from the first with no
feedback at all. Without resample at the same k, a rising curve cannot be distinguished from
drawing again, which is the separation `paper/paperv4/EXPERIMENT_CHECKLIST.md` section 3 asks for
in as many words -- "report independent-generation variability separately from iterative-agent
improvement".

WHY THIS WRITES ITS OWN FILE. `benchmark/run.py` keys a finished answer on
(model, subtask, app, system) with no turn dimension, so a round-2 answer appended to
`answers_*.jsonl` is indistinguishable from the round-1 answer it replaces -- the resume check
would treat the cell as done and a reader would get whichever line it happened to find first.

Usage:
    python -m benchmark.repair --pilot 10 --k 1
    python -m benchmark.repair --k 3
    python -m benchmark.repair --k 3 --conditions critique
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmark._run_base import ask_messages, MODELS, STYLES          # noqa: E402
from judge.grade import judge_one_skill                               # noqa: E402
from judge import critique as crit                                    # noqa: E402

_CV = __import__("os").environ.get("TRINITY_CORPUS", "v10")
TRIN = ROOT / "data" / "corpus" / _CV
# Minerva 504s under concurrency; run.py already throttles nemotron for this reason.
WORKERS = {"nemotron-3-ultra": 2, "inkling-bf16": 2}
DEFAULT_WORKERS = 4


def passed(g: dict) -> bool:
    """The published pass rule. One definition, used for selection AND for Solve@k."""
    return (not g.get("fatal_error")) and min(g.get("correctness", 0),
                                              g.get("completeness", 0),
                                              g.get("usability", 0)) >= 2


def ck(r: dict) -> tuple:
    return (r["model"], r["subtask"], r["app"], r["system"], r["condition"], r["turn"])


def out_path(arm: str, condition: str, judge: str, rubric: str) -> Path:
    return TRIN / f"repair_{_CV}{arm}__{condition}__{judge}__{rubric}.jsonl"


def load_cells(arm: str, judge: str, rubric: str, run: int) -> list[dict]:
    """The failing cells of the graded arm, each with its prompt, answer and grade."""
    samples = {(s["subtask"], s["app"], s["system"]): s
               for s in map(json.loads, (TRIN / f"samples_{_CV}{arm}.jsonl").open())}
    answers = {(a["model"], a["subtask"], a["app"], a["system"]): a.get("answer") or ""
               for a in map(json.loads, (TRIN / f"answers_{_CV}{arm}.jsonl").open())}
    gp = TRIN / f"grades_{_CV}{arm}__{judge}__{rubric}__SKILLMODE__run{run}.jsonl"
    cells = []
    for g in map(json.loads, gp.open()):
        if passed(g):
            continue
        k = (g["subtask"], g["app"], g["system"])
        cells.append({"sample": samples[k], "answer": answers[(g["model"], *k)], "grade": g,
                      "model": g["model"], **dict(zip(("subtask", "app", "system"), k))})
    return cells


def row(c: dict, condition: str, turn: int, answer: str, g: dict | None,
        feedback: str, path: str, dt: float, err: str = "", meta: dict | None = None) -> dict:
    # `meta` arrived with the token counters added to ask_messages after the first repair run,
    # so rows written before that carry no token fields. Absent, not zero -- any cost-to-correct
    # aggregate must skip them rather than treat them as free.
    return {"model": c["model"], "subtask": c["subtask"], "app": c["app"],
            "system": c["system"], "condition": condition, "turn": turn,
            "answer": answer, "critique": feedback, "critique_path": path,
            "passed": bool(g and passed(g)),
            "c": (g or {}).get("correctness"), "p": (g or {}).get("completeness"),
            "u": (g or {}).get("usability"), "fatal": bool((g or {}).get("fatal_error")),
            "n_violated": sum(1 for v in ((g or {}).get("requirements") or {}).values()
                              if v.get("verdict") == "violated"),
            "requirements": {rid: v.get("verdict")
                             for rid, v in ((g or {}).get("requirements") or {}).items()},
            "answer_chars": len(answer or ""), "latency_s": round(dt, 1), "error": err,
            **{k: (meta or {}).get(k) for k in ("prompt_tokens", "output_tokens",
                                                "total_tokens", "finish_reason")}}


def run_cell(c: dict, condition: str, k: int, judge: str, rubric: str) -> list[dict]:
    """One cell through up to k revision rounds. Returns the rows to append."""
    out: list[dict] = []
    sample, answer, grade = c["sample"], c["answer"], c["grade"]
    base_user = STYLES["plain"] + sample["prompt"]

    for turn in range(c.get("_start_turn", 0) + 1, k + 1):
        t0 = time.perf_counter()
        if condition == "resample":
            feedback, path = "", "resample"
            msgs = [{"role": "user", "content": base_user}]
        else:
            feedback, path, _rej = crit.build(sample, answer, grade, judge_id=judge)
            if not feedback:
                break
            msgs = [{"role": "user", "content": base_user},
                    {"role": "assistant", "content": answer},
                    {"role": "user", "content": feedback +
                     "\n\nRevise your answer. Output the complete corrected answer, not a diff."}]
        new, err, meta = ask_messages(c["model"], msgs)
        if err or not new:
            out.append(row(c, condition, turn, "", None, feedback, path,
                           time.perf_counter() - t0, err or "empty", meta))
            break
        try:
            g = judge_one_skill(sample, new, judge_id=judge, rubric_id=rubric)
        except Exception as e:
            out.append(row(c, condition, turn, new, None, feedback, path,
                           time.perf_counter() - t0, f"judge: {type(e).__name__}", meta))
            break
        out.append(row(c, condition, turn, new, g, feedback, path, time.perf_counter() - t0, "", meta))
        if passed(g):
            break
        answer, grade = new, g           # the next critique targets the REVISED answer
    return out


def regrade(arm: str, condition: str, judge: str, old: str, new: str) -> int:
    """Re-grade stored repair rows under a different rubric. No new answers.

    A repair curve must be computed under the SAME rubric as the ladder it sits beside, or
    Solve@k and the arm pass rates are measuring different questions. r34 rescoped three
    Resource-selection claims, so stored r33 verdicts cannot simply be relabelled --
    `audit/matrix.py:replay` handles added, removed and re-severitied rules but not a changed
    claim. The answers are reusable; only the judging has to be redone.
    """
    src = out_path(arm, condition, judge, old)
    dst = out_path(arm, condition, judge, new)
    if not src.exists():
        print(f"  {src.name}: missing, skipped"); return 0
    samples = {(s["subtask"], s["app"], s["system"]): s
               for s in map(json.loads, (TRIN / f"samples_{_CV}{arm}.jsonl").open())}
    rows = [json.loads(l) for l in src.open() if l.strip()]
    done = {ck(r) for r in map(json.loads, dst.open())} if dst.exists() else set()
    todo = [r for r in rows if ck(r) not in done]
    print(f"  {src.name} -> {dst.name}: {len(todo)} of {len(rows)} rows to re-grade")
    n, t0 = 0, time.perf_counter()
    lock = threading.Lock()

    def one(r):
        smp = samples[(r["subtask"], r["app"], r["system"])]
        if not (r.get("answer") or "").strip():
            return {**r, "rubric": new}
        try:
            g = judge_one_skill(smp, r["answer"], judge_id=judge, rubric_id=new)
        except Exception as e:
            return {**r, "rubric": new, "error": f"judge: {type(e).__name__}"}
        return {**r, "rubric": new, "passed": passed(g),
                "c": g.get("correctness"), "p": g.get("completeness"),
                "u": g.get("usability"), "fatal": bool(g.get("fatal_error")),
                "n_violated": sum(1 for v in (g.get("requirements") or {}).values()
                                  if v.get("verdict") == "violated"),
                "requirements": {k: v.get("verdict")
                                 for k, v in (g.get("requirements") or {}).items()}}

    with dst.open("a") as f, ThreadPoolExecutor(max_workers=5) as pool:
        for fut in as_completed([pool.submit(one, r) for r in todo]):
            with lock:
                f.write(json.dumps(fut.result(), ensure_ascii=False) + "\n"); f.flush()
                n += 1
                if n % 50 == 0:
                    print(f"    {n}/{len(todo)}  {time.perf_counter()-t0:.0f}s", flush=True)
    print(f"  {condition}: {n} rows re-graded under {new}")
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--regrade", metavar="NEW_RUBRIC",
                    help="re-grade stored repair rows under NEW_RUBRIC; no new answers")
    ap.add_argument("--arm", default="rich")
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r33")
    ap.add_argument("--run", type=int, default=1)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--conditions", default="critique,resample")
    ap.add_argument("--models", default="")
    ap.add_argument("--pilot", type=int, default=0, help="only the first N failing cells")
    a = ap.parse_args()

    if a.regrade:
        tot = sum(regrade(a.arm, c, a.judge, a.rubric, a.regrade)
                  for c in a.conditions.split(","))
        print(f"\n{tot} rows re-graded {a.rubric} -> {a.regrade}")
        return 0

    cells = load_cells(a.arm, a.judge, a.rubric, a.run)
    if a.models:
        want = set(a.models.split(","))
        cells = [c for c in cells if c["model"] in want]
    if a.pilot:
        # Round-robin across models. Taking the first N in file order gave 5 of 5 from one
        # model, which tells you nothing about the three others' transport or token budgets.
        per: dict[str, list] = {}
        for c in cells:
            per.setdefault(c["model"], []).append(c)
        rr, i = [], 0
        while len(rr) < a.pilot and any(len(v) > i for v in per.values()):
            for v in per.values():
                if len(v) > i and len(rr) < a.pilot:
                    rr.append(v[i])
            i += 1
        cells = rr
    conds = a.conditions.split(",")
    print(f"{len(cells)} failing cells x {len(conds)} conditions, k={a.k}, "
          f"judge={a.judge} rubric={a.rubric}")

    for condition in conds:
        p = out_path(a.arm, condition, a.judge, a.rubric)
        # A CELL IS NOT DONE JUST BECAUSE IT HAS A TURN-1 ROW. It is done when it passed, when
        # it errored out, or when it used the whole budget. Keying resume on turn 1 alone meant
        # a k=1 pilot row blocked rounds 2-3 forever, and an interrupted run silently dropped
        # every unfinished cell's remaining rounds -- the loop would look complete at a lower
        # Solve@k.
        seen: dict[tuple, list[dict]] = {}
        if p.exists():
            for r in map(json.loads, p.open()):
                seen.setdefault((r["model"], r["subtask"], r["app"], r["system"],
                                 r["condition"]), []).append(r)

        def finished(c) -> bool:
            rs = seen.get((c["model"], c["subtask"], c["app"], c["system"], condition))
            if not rs:
                return False
            return (any(r.get("passed") for r in rs) or any(r.get("error") for r in rs)
                    or max(r["turn"] for r in rs) >= a.k)

        todo = [c for c in cells if not finished(c)]
        # A cell resumed mid-way restarts from its last answer, not from the original one.
        for c in todo:
            rs = sorted(seen.get((c["model"], c["subtask"], c["app"], c["system"], condition),
                                 []), key=lambda r: r["turn"])
            if rs and rs[-1].get("answer"):
                c["answer"], c["_start_turn"] = rs[-1]["answer"], rs[-1]["turn"]
        print(f"\n[{condition}] {len(todo)} cells to run ({len(cells)-len(todo)} already on file)")
        if not todo:
            continue
        lock, t0, n = threading.Lock(), time.perf_counter(), 0
        by_model: dict[str, list] = {}
        for c in todo:
            by_model.setdefault(c["model"], []).append(c)
        with p.open("a") as f:
            for model, group in by_model.items():
                w = WORKERS.get(model, DEFAULT_WORKERS)
                with ThreadPoolExecutor(max_workers=w) as pool:
                    futs = [pool.submit(run_cell, c, condition, a.k, a.judge, a.rubric)
                            for c in group]
                    for fut in as_completed(futs):
                        rows = fut.result()
                        with lock:
                            for r in rows:
                                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                            f.flush()
                            n += 1
                            if n % 10 == 0:
                                print(f"   {n}/{len(todo)}  {time.perf_counter()-t0:.0f}s",
                                      flush=True)
        print(f"[{condition}] done: {n} cells -> {p.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
