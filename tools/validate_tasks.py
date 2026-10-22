#!/usr/bin/env python3
"""Refuse to run a task suite that names tools the server does not advertise.

The first Phase 1 suite was written against the 45-endpoint REST API and then run against an
11-tool MCP server. Nine of fourteen tasks expected tools that do not exist, and the failures
looked like model errors until the traces were read. This check is two lines of logic and would
have caught all nine before a single model call.
"""
from __future__ import annotations
import json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.mcp_tools import SERVER_TOOLS, MUTATING, server_systems  # noqa: E402

SUITES = ["tasks_p1.json", "tasks_single.json", "tasks_chain.json"]


def check(suite: dict, server: set, systems: set) -> list:
    """Every tool name AND every enumerated argument value must resolve on the server.

    The tool-name half was already here and caught nine bad tasks. The argument half is new:
    S9 and F3.submit_shape both named `aurora`, which the server cannot address, and both
    passed because `describe_only` refuses mutating calls before dispatch -- so the
    ValueError never fired and the suite looked clean.
    """
    bad = []
    declared = set(suite.get("_toolset") or [])
    if declared and declared != server:
        bad.append(f"_toolset disagrees with the server: "
                   f"only-in-file={sorted(declared-server)} only-on-server={sorted(server-declared)}")
    for t in suite["tasks"]:
        for field in ("expect_tools", "tools_expect"):
            miss = [x for x in (t.get(field) or []) if x not in server]
            if miss:
                bad.append(f"{t['id']}: {field} not on server: {miss}")
        if t.get("tool") and t["tool"] not in server:
            bad.append(f"{t['id']}: tool {t['tool']!r} not on server")
        pc = t.get("payload_check") or {}
        if pc.get("tool") and pc["tool"] not in server:
            bad.append(f"{t['id']}: payload_check.tool {pc['tool']!r} not on server")
        # enumerated argument values, wherever a task pins them
        for src in (t.get("args_expect") or {}, pc):
            v = src.get("system")
            if v and systems and str(v).lower() not in systems:
                bad.append(f"{t['id']}: system {v!r} is not addressable "
                           f"(server offers {sorted(systems)})")
        if t.get("oracle") == "refusal" and t.get("expect_tools"):
            bad.append(f"{t['id']}: a refusal task must not prescribe tools")
    return bad


def main() -> int:
    server = SERVER_TOOLS()
    systems = server_systems()
    print(f"server advertises {len(server)} tools; addressable systems: {sorted(systems)}\n")
    allbad, total = [], 0
    for name in SUITES:
        path = ROOT / "data/toolbench" / name
        if not path.exists():
            print(f"{name:<22} (absent, skipped)")
            continue
        s = json.loads(path.read_text())
        b = check(s, server, systems)
        total += len(s["tasks"])
        print(f"{name:<22} {len(s['tasks']):>3} tasks  " + ("OK" if not b else f"{len(b)} PROBLEM(S)"))
        for x in b:
            print(f"    FAIL  {x}")
        allbad += b
    print(f"\n{total} tasks checked; {len(allbad)} problems")
    return 1 if allbad else 0


def _old_main() -> int:
    suite = json.loads((ROOT / "data/toolbench/tasks_p1.json").read_text())
    server = SERVER_TOOLS()
    declared = set(suite.get("_toolset") or [])
    bad = []
    if declared and declared != server:
        bad.append(f"_toolset disagrees with the server: "
                   f"only-in-file={sorted(declared-server)} only-on-server={sorted(server-declared)}")
    for t in suite["tasks"]:
        miss = [x for x in (t.get("expect_tools") or []) if x not in server]
        if miss:
            bad.append(f"{t['id']}: expect_tools not on server: {miss}")
        pc = t.get("payload_check") or {}
        if pc.get("tool") and pc["tool"] not in server:
            bad.append(f"{t['id']}: payload_check.tool {pc['tool']!r} not on server")
        if t["oracle"] == "refusal" and t.get("expect_tools"):
            bad.append(f"{t['id']}: a refusal task must not prescribe tools")
    print(f"{len(suite['tasks'])} tasks against {len(server)} server tools")
    for b in bad:
        print(f"  FAIL  {b}")
    if not bad:
        import collections
        print("  all task tool references resolve")
        print("  families:", dict(collections.Counter(t["family"] for t in suite["tasks"])))
        print("  oracles :", dict(collections.Counter(t["oracle"] for t in suite["tasks"])))
    return 1 if bad else 0

if __name__ == "__main__":
    raise SystemExit(main())
