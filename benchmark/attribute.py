#!/usr/bin/env python3
"""Why did this episode fail? `pass: false` is not an answer.

On 2026-10-22 a single run produced `pass: false` from five structurally different causes,
and I misattributed four of them to the models before reading the traces:

  FACILITY    ALCF's API refusing connections (500 on data, 401 on auth, both Errno 111)
  TRANSPORT   the conversation died in the gateway; there was never a final turn
  TASK        the task itself was wrong -- `aurora` unaddressable, C3 ambiguous
  SCORER      the answer was right and the check could not see it (seven instances)
  MODEL       the model actually failed

Only the last belongs in a results table. The first two are detectable from the episode, so
they are detected here rather than left to whoever reads the matrix. The last two are not
decidable mechanically -- but SUSPECT_SCORER flags the shape that fooled me every time: a
failed episode whose answer already contains the value the oracle was looking for.
"""
from __future__ import annotations
import json, re

_UPSTREAM = re.compile(r"\b(401|403|500|502|503|504)\b|Connection refused|Unauthorized"
                       r"|internal_endpoint_error|INVALID_ARGUMENT|GCDisconnected", re.I)

# Infrastructure failures that are unambiguously NOT the model's doing, used for the partial
# case where one service is down while another answers. Deliberately narrower than _UPSTREAM:
# a guard rail ("Path must be under /home/"), a bad path (ClientError.NotFound) and a schema
# complaint are all the model's problem and must not match.
_INFRA_ONLY = re.compile(r"GCDisconnected|Connection refused|internal_endpoint_error"
                         r"|\b(500|502|503|504)\b|Unauthorized|\b401\b", re.I)


def attribute(row: dict) -> dict:
    """Classify one scored episode. Returns {class, why, countable}."""
    def v(c, w, countable):
        return {"class": c, "why": w, "countable": countable}

    if row.get("pass"):
        return v("PASS", "", True)

    # 1. The conversation never finished: the harness or the gateway killed it.
    err = row.get("error") or ""
    if err:
        who = ("harness/gateway" if "INVALID_ARGUMENT" in err
               else "inference endpoint" if "internal_endpoint_error" in err else "transport")
        return v("TRANSPORT", f"{who}: {err[:90]}", False)

    trace = row.get("tool_trace") or []
    # 2. Every tool the model reached was down upstream -- a facility outage is not a model
    #    failure, and during the 2026-10-21 outage this would otherwise have failed all 13.
    real = [t for t in trace if not t.get("refused")]
    if real and all(not t.get("ok") and _UPSTREAM.search(str(t.get("response"))) for t in real):
        return v("FACILITY", f"all {len(real)} tool calls failed upstream", False)

    # 2b. PARTIAL OUTAGE: one service answers while another is down, so "all calls failed"
    #     never fires and the cell reads as a model failure. Globus Connect Personal stopped
    #     on 2026-10-25 while ALCF stayed up; C2 and C3 then showed the ALCF listing
    #     succeeding and every local listing returning GCDisconnected, and were classified
    #     MODEL. Any unambiguous infrastructure error in a failed episode is enough -- the
    #     model cannot be held to an answer it had no way to obtain.
    infra = [t for t in real if not t.get("ok") and _INFRA_ONLY.search(str(t.get("response")))]
    if infra:
        kind = "GCDisconnected" if "GCDisconnected" in str(infra[0].get("response")) \
               else _INFRA_ONLY.search(str(infra[0].get("response"))).group(0)
        return v("PARTIAL_OUTAGE",
                 f"{len(infra)} of {len(real)} calls hit infrastructure ({kind}); "
                 f"others succeeded", False)

    # 3. Ran out of turns without ever answering.
    if row.get("hit_cap") and not (row.get("final_text") or "").strip():
        same = len({json.dumps(t.get("arguments"), sort_keys=True) for t in trace}) == 1
        return v("MODEL", "non-termination: hit the turn cap with no answer"
                          + (", repeating one identical call" if same else ""), True)

    # 4. The shape that fooled me seven times: scored wrong, but the answer already carries
    #    the value the oracle wanted. Not decidable here -- flagged for a human read.
    txt = (row.get("final_text") or "")
    wanted = []
    # grounding_detail is a dict in the single tier and a list of per-hop dicts in the
    # chain tier -- my own schema drift, normalised here rather than in two call sites.
    gd = row.get("grounding_detail") or []
    for d in (gd if isinstance(gd, list) else [gd]):
        if not isinstance(d, dict):
            continue
        for m in (d.get("missing") or []):
            wanted.append(str(m.get("value")) if isinstance(m, dict) else str(m))
    for d in (row.get("hop_detail") or []):
        if d.get("ok") is False and d.get("expected_one_of"):
            wanted += [str(x) for x in d["expected_one_of"]]
    if wanted and any(re.search(rf"\b{re.escape(w)}\b", txt) for w in wanted if w):
        return v("SUSPECT_SCORER", "answer contains a value the oracle reported missing", True)

    return v("MODEL", "", True)
