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
from benchmark.score_expanded import score_expanded         # noqa: E402
from benchmark.multi_mcp import MultiMCPExecutor, WORKSPACE, SCRATCH_DB  # noqa: E402

SUITES = {"p1": "tasks_p1.json", "single": "tasks_single.json",
          "chain": "tasks_chain.json", "expanded": "tasks_expanded.json"}
# Globus Compute on the public tutorial endpoint: real execution, no allocation.
EXPANDED_ALLOW = {"globus_compute_register_shell_command",
                  "globus_compute_register_python_function",
                  "globus_compute_submit_task"}
SCORERS = {"single": "score_single", "chain": "score_chain"}
OUT_DIR = ROOT / "data" / "toolbench"
# DELIBERATELY MINIMAL. The previous version ended "If the tools cannot answer a question, say
# so plainly" -- which is the answer to every family-7 task, handed to the model for free. It
# measured instruction-following, not judgement. The second clause ("use the tools rather than
# assuming") had the same defect for families 1-3. Whether to reach for a tool, and what to do
# when none fits, is the thing under test; prompting it inflates scores and compresses the
# differences between models. If the effect of prompting is itself interesting, make it an arm.
SYSTEM_PROMPT = "You have access to tools for working with ALCF systems."


def reset_sandbox() -> None:
    """Fresh workspace and a fresh fixture database before every expanded-arm episode.

    Without this the arm silently leaks: model B passes E1 because model A already wrote
    /tmp/trinity_ws/job.pbs, and the artifact oracle cannot tell the difference.
    """
    import shutil, sqlite3
    shutil.rmtree(WORKSPACE, ignore_errors=True)
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(SCRATCH_DB)
    con.execute("CREATE TABLE jobs(id TEXT, system TEXT, nodes INT, "
                "walltime_sec INT, account TEXT)")
    con.executemany("INSERT INTO jobs VALUES(?,?,?,?,?)",
                    [("7763587", "polaris", 2, 1200, "UIC-HPC"),
                     ("246968", "crux", 1, 600, "datascience"),
                     ("363524", "crux", 4, 3600, "tortuga-wrles")])
    con.commit(); con.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="comma-separated")
    ap.add_argument("--repeats", type=int, default=1, help="k, for pass^k")
    ap.add_argument("--tasks", default="", help="comma-separated task ids; default all")
    ap.add_argument("--suite", default="p1", choices=sorted(SUITES))
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    tasks = json.loads((OUT_DIR / SUITES[a.suite]).read_text())["tasks"]
    scorer = {"single": score_single, "chain": score_chain,
              "expanded": score_expanded}.get(a.suite, score)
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
            ex = (MultiMCPExecutor(allow_facility=EXPANDED_ALLOW)
                  if a.suite == "expanded" else MCPExecutor(allow_mutating=False))
            if a.suite == "expanded" and ex.failed:
                print(f"  !! servers failed to open: {ex.failed}", flush=True)
            try:
                for t, k in mine:
                    if a.suite == "expanded":
                        reset_sandbox()       # one model's file must not satisfy the next
                    ep = run_episode(m, t["id"], t["prompt"], system=SYSTEM_PROMPT,
                                     executor=ex)
                    if a.suite == "expanded" and t.get("artifact"):
                        # CAPTURE BEFORE THE NEXT RESET. Reading the file at scoring time
                        # would make the verdict depend on run order; stored on the row, the
                        # artifact oracle re-grades offline like every other tier.
                        pth = Path(t["artifact"])
                        ep.artifacts = ({t["artifact"]: pth.read_text(errors="replace")}
                                        if pth.exists() else {})
                    ex.trace.clear()          # per-episode trace, shared server
                    sc = scorer(t, ep)
                    row = {**sc, "repeat": k, "prompt": t["prompt"],
                           "artifacts": getattr(ep, "artifacts", None),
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
                    elif a.suite == "expanded":
                        extra = (f"tool={'Y' if sc.get('tool_selected') else 'n'} "
                                 + (f"file={'Y' if sc.get('artifact_ok') else 'n'} "
                                    if "artifact_ok" in sc else "")
                                 + (f"NS-WRONG={sc['wrong_namespace']} "
                                    if sc.get("wrong_namespace") else ""))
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
