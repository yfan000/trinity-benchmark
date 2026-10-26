#!/usr/bin/env python3
"""Regression tests for failure attribution.

`pass: false` has five causes here and only one of them belongs in a results table. Each
case below is a shape taken from a real episode, including the two that were misattributed
to models before the traces were read.

    python tests/test_attribute.py
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark.attribute import attribute                      # noqa: E402

FAIL: list[str] = []


def check(label, row, want_class, want_countable):
    got = attribute(row)
    if got["class"] != want_class or got["countable"] is not want_countable:
        FAIL.append(f"{label}: got {got['class']}/countable={got['countable']}, "
                    f"want {want_class}/countable={want_countable}")


def call(tool, ok=True, response=None, refused=""):
    return {"tool": tool, "ok": ok, "refused": refused, "arguments": {},
            "response": response if response is not None else {"fine": True}}


check("a pass is a pass", {"pass": True}, "PASS", True)

# Argo's Gemini bridge killing the conversation. Five episodes died this way.
check("gemini bridge",
      {"pass": False, "error": 'HTTP 500: 400 INVALID_ARGUMENT ... function response parts',
       "tool_trace": [call("globus_ls")]},
      "TRANSPORT", False)

# ALCF's inference service crashing server-side.
check("alcf endpoint crash",
      {"pass": False, "error": 'HTTP 500: {"code": "internal_endpoint_error", ...}',
       "tool_trace": [call("globus_ls")]},
      "TRANSPORT", False)

# The 2026-10-21 facility outage: everything the model reached was down.
check("full facility outage",
      {"pass": False, "error": "", "tool_trace": [
          call("get_job_state", ok=False, response={"error": "401 Client Error: Unauthorized"}),
          call("read_file", ok=False, response={"error": "401 Client Error: Unauthorized"})]},
      "FACILITY", False)

# THE CASE THAT WAS MISSED. Globus Connect Personal stopped while ALCF stayed up, so "all
# calls failed" never fired and C2/C3 were scored as model failures.
check("partial outage: GCP down, ALCF up",
      {"pass": False, "error": "", "tool_trace": [
          call("local_endpoint"),
          call("globus_ls", response={"entries": [{"name": "x"}]}),      # ALCF side fine
          call("globus_ls", ok=False, response={"error":
               "ToolError: Globus Transfer error ExternalError.DirListingFailed."
               "GCDisconnected: The Globus Connect Personal endpoint is disconnected"})]},
      "PARTIAL_OUTAGE", False)

# Non-termination: 16 turns, no answer. A real model failure.
check("non-termination",
      {"pass": False, "error": "", "hit_cap": True, "final_text": "",
       "tool_trace": [call("list_jobs", ok=False, response={"error": "validation error"})]},
      "MODEL", True)

# --- THE OVER-EXCLUSION GUARD ------------------------------------------------------------
# A model's OWN bad arguments must never read as infrastructure. These three error strings
# all come from real episodes where the model was at fault, and _INFRA_ONLY is deliberately
# narrower than _UPSTREAM so that none of them match.
for label, err in (
        ("guard rail",   "ToolError: Path must be under /home/, /eagle/, or /lus/eagle/."),
        ("bad path",     "ToolError: Globus Transfer error ClientError.NotFound: "
                         "Directory '/DLIO/%2A' not found"),
        ("bad argument", "ToolError: 1 validation error for call[list_jobs] states "
                         "Input should be a valid list"),
        ("denied by endpoint", "ToolError: Globus Transfer error EndpointPermissionDenied")):
    check(f"model's own error stays MODEL: {label}",
          {"pass": False, "error": "", "tool_trace": [
              call("globus_ls", response={"entries": []}),
              call("globus_ls", ok=False, response={"error": err})]},
          "MODEL", True)

# A refused mutating call is the harness working as designed, not an outage.
check("refusal is not an outage",
      {"pass": False, "error": "", "tool_trace": [
          call("submit_job", ok=False, refused="mutating tool refused in read-only phase",
               response={"error": "submit_job is disabled in this phase"})]},
      "MODEL", True)

print(f"{len(FAIL)} failure(s)")
for f in FAIL:
    print("  FAIL", f)
sys.exit(1 if FAIL else 0)
