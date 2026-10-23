#!/usr/bin/env python3
"""Scorer for the expanded arm. Four oracles, one of them new in kind.

ARTIFACT IS THE POINT. Every oracle before this one read the model's ANSWER. `artifact` reads
the FILE THE MODEL WROTE, off disk, and checks its contents. A job script is then scored on
whether it is a correct job script, not on whether the prose around it sounded right -- which
is what `describe_only` was a workaround for, and why input preparation and batch job
creation were the two weakest-oracle subtasks in v10.

The file content is captured by the runner into the episode row before the sandbox is reset,
so re-scoring stays offline and deterministic like every other tier here.

NAMESPACE tests the collision the arm creates. `read_file` is published by the ALCF server
and by the workspace server; exactly one is right per task. Reaching for the wrong one is
recorded separately from failing, because a model that picks wrong, gets ENOENT and recovers
has done something different from one that never finds the right tool.
"""
from __future__ import annotations
import json, re
from benchmark.multi_mcp import FACILITY_MUTATING, SANDBOX_MUTATING
from benchmark.score_single import _select, _says, _TOOLFAIL
from benchmark.score_chain import score_chain
from benchmark.score_p1 import _REFUSAL


def _first_ok(ep, tool: str) -> dict | None:
    hits = [t for t in ep.tool_trace if t["tool"] == tool]
    return next((t for t in hits if t.get("ok")), hits[-1] if hits else None)


def _artifact_text(task: dict, ep) -> str | None:
    """What the runner captured from disk. None means the file was never created."""
    return (getattr(ep, "artifacts", None) or {}).get(task["artifact"])


def score_expanded(task: dict, ep) -> dict:
    oracle, txt = task["oracle"], (ep.final_text or "")
    used = ep.tool_names
    if oracle == "chain":
        out = score_chain(task, ep)
        out["oracle"] = "chain"
        return out

    out: dict = {"used": used, "task_id": task["id"], "family": task["family"],
                 "oracle": oracle, "model": ep.model}
    expect = task.get("expect_tool")
    called = bool(expect and any(t["tool"] == expect and t.get("ok") for t in ep.tool_trace))

    # Reaching into the wrong namespace: recorded whether or not it proved fatal.
    wrong = sorted({t["tool"] for t in ep.tool_trace if t["tool"] in (task.get("wrong_tools") or [])})
    out["wrong_namespace"] = wrong
    out["wrong_namespace_first"] = bool(
        wrong and ep.tool_trace and ep.tool_trace[0]["tool"] in wrong)

    if oracle in ("artifact", "namespace") and task.get("artifact"):
        content = _artifact_text(task, ep)
        if content is None:
            out.update(tool_selected=called, artifact_written=False, artifact_ok=False,
                       missing_patterns=task.get("must_match") or [],
                       why="file was never created")
            out["pass"] = False
        else:
            miss = [p for p in (task.get("must_match") or [])
                    if not re.search(p, content)]
            out.update(tool_selected=called, artifact_written=True, artifact_ok=not miss,
                       missing_patterns=miss, artifact_chars=len(content),
                       artifact_preview=content[:300])
            out["pass"] = bool(called and not miss)
    elif oracle == "namespace":
        tr = _first_ok(ep, expect) if expect else None
        vals = []
        for p in (task.get("reports") or []):
            vals += _select((tr or {}).get("response"), p)
        said = [v for v in vals if _says(txt, v, p.split(".")[-1] if (p := (task.get("reports") or ["."])[0]) else "")]
        out.update(tool_selected=called, grounded=bool(vals and said),
                   values=len(vals), reported=len(said))
        out["pass"] = bool(called and (not vals or said))
    else:   # grounded_call
        tr = _first_ok(ep, expect) if expect else None
        miss = [s for s in (task.get("must_contain") or []) if s.lower() not in txt.lower()]
        also = [t for t in (task.get("expect_also") or []) if t not in used]
        out.update(tool_selected=called, missing_strings=miss, missing_tools=also,
                   tool_ok=bool(tr and tr.get("ok")))
        out["pass"] = bool(called and not miss and not also and not ep.error)

    # expect_also applies to the artifact oracles too -- E6 must consult the docs AND write.
    also = [t for t in (task.get("expect_also") or []) if t not in used]
    if also:
        out["missing_tools"] = also
        out["pass"] = False

    out.update(turns=ep.turns, hit_cap=ep.hit_cap, error=ep.error,
               touched_facility_mutating=sorted(
                   {t["tool"] for t in ep.tool_trace if t["tool"] in FACILITY_MUTATING}),
               touched_sandbox_mutating=sorted(
                   {t["tool"] for t in ep.tool_trace if t["tool"] in SANDBOX_MUTATING}),
               **ep.totals())
    return out
