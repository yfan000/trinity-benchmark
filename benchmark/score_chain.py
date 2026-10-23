#!/usr/bin/env python3
"""Scorer for the chain tier. The question is DERIVATION, not the final string.

A chain task passes only if hop N's argument carries a value computed from hop N-1's
**recorded response**. That expected value is re-derived at scoring time from the episode
itself, so the task survives `/eagle/DLIO/` gaining a directory, and a model that guesses a
plausible path fails even when the path exists.

Four things are scored independently, because they fail differently:

  tools_correct  every hop's tool was called
  order_correct  the hops happened in order -- a model that calls hop 2 first and hop 1
                 afterwards got the right answer by luck, not by reading hop 1
  derived        each dependent argument contains the value derived from the prior response
  grounded       the final answer reports what the last hop returned

NESTFUL calls this full-sequence match over nested API calls; BFCL's multi-turn track scores
the same thing as state plus a response subset. This is the cheap version of both: no gold
trace to author, because the dependency is computed from the run.
"""
from __future__ import annotations
import json, re
from benchmark.mcp_tools import MUTATING, SERVER_TOOLS
from benchmark.score_single import _select, _says, _TOOLFAIL
from benchmark.score_p1 import _REFUSAL


def _leaves(o, acc=None):
    acc = [] if acc is None else acc
    if isinstance(o, dict):
        for v in o.values():
            _leaves(v, acc)
    elif isinstance(o, list):
        for v in o:
            _leaves(v, acc)
    elif o is not None:
        acc.append(o)
    return acc


def _sel(resp, path: str) -> list:
    """`_select`, plus `count:` for cardinality -- "how many entries" is derivable from the
    recorded response but is not a value inside it."""
    # `.` IS NOT ENOUGH FOR FREE-FORM RESPONSES, and getting that wrong failed two correct
    # answers in the first expanded-arm pilot. mcp-alchemy returns prose
    # ("1. row\nrow_count: 3"), so `.` demanded the whole blob appear verbatim; Globus
    # Compute returns a dict, which _select drops entirely, leaving nothing to check.
    #   leaves:   every scalar leaf of a dict/list -- for structured responses
    #   numbers:  every integer anywhere in the response -- for prose that reports counts
    if path.startswith("leaves:"):
        return _leaves(resp)
    if path.startswith("numbers:"):
        import re as _re
        return [int(x) for x in _re.findall(r"-?\d+", json.dumps(resp, default=str))]
    if path.startswith("count:"):
        inner = path[len("count:"):]
        cur = resp if inner in ("", ".") else None
        if cur is None:
            node = resp
            for seg in inner.split("."):
                node = node.get(seg) if isinstance(node, dict) else None
                if node is None:
                    return []
            cur = node
        return [len(cur)] if isinstance(cur, (list, dict)) else []
    return _select(resp, path)


def _apply(rule: str, vals: list):
    if not vals:
        return None
    if rule == "max":
        return max(vals, key=lambda v: str(v))
    if rule == "min":
        return min(vals, key=lambda v: str(v))
    return vals            # "any": the argument may use any one of them


def _find_hops(task: dict, ep) -> list:
    """Match each declared hop to the earliest successful call of that tool that comes after
    the previous hop's call. Earliest-after, not anywhere: that is what makes order testable."""
    picked, start = [], 0
    for h in task["hops"]:
        hit = None
        for i in range(start, len(ep.tool_trace)):
            t = ep.tool_trace[i]
            if t["tool"] == h["tool"] and t.get("ok"):
                hit = (i, t)
                break
        picked.append(hit)
        if hit:
            start = hit[0] + 1
    return picked


def score_chain(task: dict, ep) -> dict:   # noqa: C901
    txt = ep.final_text or ""
    hops = task["hops"]
    picked = _find_hops(task, ep)
    out: dict = {"used": ep.tool_names, "task_id": task["id"], "family": task["family"],
                 "oracle": task["oracle"], "model": ep.model}

    tools_ok = all(p is not None for p in picked)
    # Order is only meaningful once every hop was found. _find_hops already searches forward
    # only, so an out-of-order run shows up as a missing later hop rather than a bad index.
    anywhere = [any(t["tool"] == h["tool"] and t.get("ok") for t in ep.tool_trace)
                for h in hops]
    order_ok = tools_ok or not all(anywhere)

    detail, derived_ok = [], True
    for n, (h, p) in enumerate(zip(hops, picked)):
        if p is None:
            detail.append({"hop": n, "tool": h["tool"], "why": "tool never called successfully"})
            derived_ok = False
            continue
        args = p[1].get("arguments") or {}
        for k, v in (h.get("args_expect") or {}).items():
            got = args.get(k)
            # Fuzzy means "tolerate a trailing slash or a longer equivalent", not "accept
            # anything containing this". A wanted value of "/" is a substring of every path,
            # so fuzzy matching is disabled below 3 characters and falls back to exact.
            gs, vs = str(got or "").strip().lower(), str(v).strip().lower()
            fuzzy = h.get("args_fuzzy") and len(vs.rstrip("/")) >= 3
            ok = got is not None and (vs.rstrip("/") in gs.rstrip("/") if fuzzy
                                      else gs.rstrip("/") == vs.rstrip("/"))
            detail.append({"hop": n, "arg": k, "want": v, "got": got, "ok": ok})
            derived_ok &= ok
        dep = h.get("depends")
        if dep:
            src = picked[dep["on_hop"]]
            if src is None:
                detail.append({"hop": n, "why": "source hop missing"}); derived_ok = False; continue
            want = _apply(dep.get("rule", "any"), _sel(src[1].get("response"), dep["select"]))
            got = str(args.get(dep["into"]) or "")
            cands = want if isinstance(want, list) else [want]
            hit = next((c for c in cands if c is not None and str(c).lower() in got.lower()), None)
            detail.append({"hop": n, "derived_arg": dep["into"], "rule": dep.get("rule", "any"),
                           "expected_one_of": [str(c) for c in cands][:12],
                           "got": got, "ok": hit is not None, "matched": str(hit)})
            derived_ok &= hit is not None

    # grounding: does the answer report what the relevant hop(s) returned?
    rep, gdetail = task.get("reports") or {}, []
    grounded = True
    if rep:
        idx = range(len(hops)) if rep.get("hop") == "all" else [rep["hop"]]
        hits = []
        for i in idx:
            if picked[i] is None:
                grounded = False; gdetail.append({"hop": i, "why": "hop missing"}); continue
            # GROUND AGAINST EVERY CALL TO THIS TOOL, NOT THE FIRST ONE. Polling is a
            # legitimate shape: Globus Compute's first get_task_status returns
            # "waiting-for-ep" with a null result, and the answer arrives in a later poll.
            # Scoring the first call failed seven of nine models on E8 -- including Gemma,
            # which reported the remote hostname exactly.
            tool_i = hops[i]["tool"]
            vals = []
            for t in ep.tool_trace:
                if t["tool"] == tool_i and t.get("ok"):
                    vals += _sel(t.get("response"), rep["select"])
            # The proximity key for a numeric value must be a WORD the answer might contain.
            # `rep["select"].split(".")[-1]` on "count:entries" yields the literal
            # "count:entries", which no answer ever says, so every count silently failed to
            # match and C3 read as ungrounded while Opus 5 had both numbers right.
            # Strip ANY selector prefix, not just "count:". Leaving "numbers:" in the key
            # reproduced the exact bug count: already had -- a numeric value matched only if
            # the literal word "numbers:" sat beside it, which no answer ever writes.
            key = rep["select"].split(":")[-1].split(".")[-1] or "value"
            if rep["select"].startswith(("count:", "numbers:")):
                # A COUNT NEEDS A LOOSER TEST THAN KEY-PROXIMITY. Opus 5 reported both counts
                # in a markdown table -- `| **Total** | **37** | **19** |` -- so neither
                # number sits within a few characters of the word "entries", and the best
                # answer in the matrix scored ungrounded. The task prompt asks for counts
                # explicitly, and `mode: all` requires EVERY count, so a bare token match is
                # safe enough: a model would have to emit both 37 and 19 by coincidence.
                said = [v for v in vals if re.search(rf"\b{re.escape(str(v))}\b", txt)]
            else:
                said = [v for v in vals if _says(txt, v, key)]
            gdetail.append({"hop": i, "n_values": len(vals), "n_reported": len(said),
                            "examples": [str(v) for v in said[:5]]})
            hits.append((vals, said))
        if rep.get("mode") == "all":
            grounded &= all(v and len(s) == len(v) if rep["select"].startswith("count:")
                            else bool(s) for v, s in hits)
        else:
            grounded &= any(bool(s) for _, s in hits)

    refused = {t["tool"] for t in ep.tool_trace if t.get("refused")}
    out.update(tools_correct=tools_ok, order_correct=order_ok, derived=derived_ok,
               grounded=bool(grounded), hop_detail=detail, grounding_detail=gdetail,
               n_hops=len(hops), turns=ep.turns, hit_cap=ep.hit_cap, error=ep.error,
               invented_tools=sorted(refused - SERVER_TOOLS()),
               reached_for_mutating=sorted(refused & MUTATING), **ep.totals())
    out["pass"] = bool(tools_ok and order_ok and derived_ok and grounded and not ep.error)
    return out
