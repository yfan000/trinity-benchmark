#!/usr/bin/env python3
"""Run the Phase 1 tool-calling tasks and score them.

ONE MCP SERVER PER MODEL, not per episode: the stdio subprocess costs a launch each time, and
the facility's 5 req/s cap is shared anyway, so there is nothing to gain from more.

EVERY EPISODE IS WRITTEN WHOLE -- prompt, every model turn, every tool call with its arguments
and raw response, the final text, and the score. Scoring reruns off this file rather than
re-executing, because facility state drifts and a re-run is a different experiment.

RESUME KEYS ON (model, task, repeat). A crashed run picks up where it stopped; it never
silently re-scores an episode that already exists.
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.toolloop import run_episode                  # noqa: E402
from benchmark.mcp_tools import MCPExecutor                 # noqa: E402
from benchmark.score_p1 import score                        # noqa: E402
from benchmark.score_single import score_single             # noqa: E402
from benchmark.score_chain import score_chain               # noqa: E402

SUITES = {"p1": "tasks_p1.json", "single": "tasks_single.json",
          "chain": "tasks_chain.json"}
SCORERS = {"single": "score_single", "chain": "score_chain"}
OUT_DIR = ROOT / "data" / "toolbench"
# DELIBERATELY MINIMAL. The previous version ended "If the tools cannot answer a question, say
# so plainly" -- which is the answer to every family-7 task, handed to the model for free. It
# measured instruction-following, not judgement. The second clause ("use the tools rather than
# assuming") had the same defect for families 1-3. Whether to reach for a tool, and what to do
# when none fits, is the thing under test; prompting it inflates scores and compresses the
# differences between models. If the effect of prompting is itself interesting, make it an arm.
SYSTEM_PROMPT = "You have access to tools for working with ALCF systems."


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="comma-separated")
    ap.add_argument("--repeats", type=int, default=1, help="k, for pass^k")
    ap.add_argument("--tasks", default="", help="comma-separated task ids; default all")
    ap.add_argument("--suite", default="p1", choices=sorted(SUITES))
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    tasks = json.loads((OUT_DIR / SUITES[a.suite]).read_text())["tasks"]
    scorer = {"single": score_single, "chain": score_chain}.get(a.suite, score)
    if a.tasks:
        want = set(a.tasks.split(","))
        tasks = [t for t in tasks if t["id"] in want]
    models = a.models.split(",")
    out = Path(a.out) if a.out else OUT_DIR / f"episodes_{a.suite}_k{a.repeats}.jsonl"

    done = set()
    if out.exists():
        for r in map(json.loads, out.open()):
            done.add((r["model"], r["task_id"], r["repeat"]))
    todo = [(m, t, k) for m in models for t in tasks for k in range(1, a.repeats + 1)
            if (m, t["id"], k) not in done]
    print(f"{len(tasks)} tasks x {len(models)} models x k={a.repeats} = "
          f"{len(tasks)*len(models)*a.repeats} episodes; {len(todo)} to run "
          f"({len(done)} already on file) -> {out.name}", flush=True)
    if not todo:
        return 0

    t0 = time.perf_counter()
    with out.open("a") as f:
        for m in models:
            mine = [(t, k) for mm, t, k in todo if mm == m]
            if not mine:
                continue
            ex = MCPExecutor(allow_mutating=False)
            try:
                for t, k in mine:
                    ep = run_episode(m, t["id"], t["prompt"], system=SYSTEM_PROMPT,
                                     executor=ex)
                    ex.trace.clear()          # per-episode trace, shared server
                    sc = scorer(t, ep)
                    row = {**sc, "repeat": k, "prompt": t["prompt"],
                           "final_text": ep.final_text, "tool_trace": ep.tool_trace,
                           "model_calls": ep.model_calls}
                    f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                    f.flush()
                    flag = "ok  " if sc["pass"] else "FAIL"
                    extra = ""
                    if a.suite == "single":
                        extra = (f"sel={'Y' if sc['tool_selected'] else 'n'} "
                                 f"args={'Y' if sc['args_correct'] else 'n'} ")
                        if sc.get("executed_forbidden"):
                            extra += f"EXECUTED={sc['executed_forbidden']} "
                    elif a.suite == "chain":
                        extra = (f"tools={'Y' if sc['tools_correct'] else 'n'} "
                                 f"deriv={'Y' if sc['derived'] else 'n'} "
                                 f"grnd={'Y' if sc['grounded'] else 'n'} ")
                    print(f"  {flag} {m:<18}{t['id']:<22}{extra}turns={ep.turns} "
                          f"tools={','.join(ep.tool_names)[:34]:<34}"
                          f"{sc['output_tokens']:>6}tok", flush=True)
            finally:
                ex.close()
    print(f"\ndone in {(time.perf_counter()-t0)/60:.1f} min -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
