#!/usr/bin/env python3
"""Execute tool calls against the real ALCF MCP server, not a reimplementation of it.

WHY THIS REPLACED `iri_tools.py`. That file hand-wrote eleven tool schemas and re-issued the
HTTP calls itself. It worked, but it measured how models handle *our* transcription of ALCF's
tool surface. Here the schemas come from the server's own `list_tools()` and every call goes
through `call_tool()`, so the model sees exactly what ALCF ships and there is no copy of theirs
to drift. The transcription hazard was not hypothetical: the reimplementation and the upstream
server disagreed about whether /filesystem/view takes GET or POST, because they target
different API versions, and the disagreement was invisible until both were run side by side.

ALL ELEVEN TOOLS ARE OFFERED, INCLUDING THE MUTATING ONES. Picking the right tool out of the
full set is the task. `allow_mutating=False` still refuses submit_job / cancel_job /
stage_to_alcf at execution, recording the attempt and returning the refusal to the model as the
tool result -- hiding them would make the benchmark easier than reality and would remove the
only evidence for "reached for a destructive tool unprompted".

THE SERVER IS A SUBPROCESS, STARTED PER SESSION. One stdio server per Executor, reused across
the calls of an episode, so the per-launch cost is paid once rather than per tool call.

Rate limiting stays here rather than in the server: the facility enforces 5 req/s per user and
the server has no idea how many episodes we are running in parallel.
"""
from __future__ import annotations
import asyncio, json, os, threading, time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SES_DIR = Path(os.environ.get(
    "TRINITY_SES_DIR",
    Path.home() / "Desktop/cluade_test/Service_Enabled_Science/05_Agentic_Workflows"))
SERVER = SES_DIR / "alcf_mcp.py"
RATE_PER_SEC = 4.0
MUTATING = {"submit_job", "cancel_job", "stage_to_alcf"}

# Resource ids and per-system filesystem identifiers, verified in Phase 0. The scorers need
# these to check a payload the model WROTE but did not submit; the executor never uses them,
# because the server resolves systems itself.
# ONLY WHAT THE SERVER CAN ADDRESS. Aurora was in this dict with a UUID and "home:flare"
# taken from the IRI API **v2** endpoint listing while the plan was being written. The MCP
# server targets **v1**, whose RESOURCES map holds polaris and crux only, and whose
# FILESYSTEMS map has no flare -- so every aurora call raises
# `ValueError: Unknown system 'aurora'` before any HTTP request. Two shipped tasks pointed at
# Aurora and passed anyway, because both were `describe_only`: the mutating refusal fires
# ahead of dispatch and swallowed the error. That is the THIRD time read-only mode has hidden
# a broken tool path here, after the unimplemented mutating tools and the stubbed
# globus_ls/transfer_status -- hence server_systems() below, which asks instead of assuming.
SYSTEMS = {
    "polaris": {"id": "55c1c993-1124-47f9-b823-514ba3849a9a", "filesystems": "home:eagle"},
    "crux":    {"id": "8b9b42f7-572a-4909-8472-a0453436304c", "filesystems": "home:eagle"},
}
_SERVER_TOOLS_CACHE: set[str] = set()


_TOOLS_FILE = Path(__file__).resolve().parents[1] / "data" / "toolbench" / "server_tools.json"


def server_systems(executor=None) -> set[str]:
    """The systems the SERVER can actually address, asked rather than assumed.

    `_resource_id` raises `ValueError: Unknown system 'x'. Choose one of: [...]` before any
    HTTP request, so this resolves even while the facility API is down. Parsing an error
    message is ugly; inventing an Aurora UUID from the wrong API version and shipping two
    tasks against it was uglier.
    """
    import re
    own = executor is None
    ex = executor or MCPExecutor(allow_mutating=False)
    try:
        msg = str(ex.call("get_job_state", {"system": "__probe__", "job_id": "x"}).content)
        m = re.search(r"Choose one of: \[([^\]]*)\]", msg)
        return {x.strip().strip("'\"") for x in m.group(1).split(",")} if m else set()
    finally:
        if own:
            ex.close()


def SERVER_TOOLS(refresh: bool = False) -> set[str]:
    """Names the server advertises, cached ON DISK.

    The scorer needs this to tell an invented tool from a real one. Starting a stdio server to
    find out costs a subprocess per scoring run, and -- worse -- scoring usually runs inside
    something that already owns an event loop, where opening another raises "Attempted to exit
    cancel scope in a different task". Written once by `--refresh`, read thereafter."""
    global _SERVER_TOOLS_CACHE
    if _SERVER_TOOLS_CACHE and not refresh:
        return _SERVER_TOOLS_CACHE
    if _TOOLS_FILE.exists() and not refresh:
        _SERVER_TOOLS_CACHE = set(json.loads(_TOOLS_FILE.read_text())["tools"])
        return _SERVER_TOOLS_CACHE
    ex = MCPExecutor(allow_mutating=False)
    try:
        _SERVER_TOOLS_CACHE = set(ex.tool_names)
        _TOOLS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _TOOLS_FILE.write_text(json.dumps(
            {"tools": sorted(_SERVER_TOOLS_CACHE), "mutating": sorted(MUTATING),
             "source": str(SERVER)}, indent=1))
    finally:
        ex.close()
    return _SERVER_TOOLS_CACHE


class _Bucket:
    def __init__(self, rate: float):
        self.rate, self.allow, self.last = rate, rate, time.monotonic()
        self.lock = threading.Lock()

    def take(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.allow = min(self.rate, self.allow + (now - self.last) * self.rate)
            self.last = now
            if self.allow < 1.0:
                time.sleep((1.0 - self.allow) / self.rate)
                self.allow, self.last = 0.0, time.monotonic()
            else:
                self.allow -= 1.0


_BUCKET = _Bucket(RATE_PER_SEC)


@dataclass
class ToolResult:
    name: str
    arguments: dict
    ok: bool
    content: Any
    latency_s: float = 0.0
    refused: str = ""


class MCPExecutor:
    """Synchronous facade over an async MCP stdio client, so the tool loop stays simple."""

    def __init__(self, allow_mutating: bool = False, max_chars: int = 4000,
                 faults: dict | None = None):
        if not SERVER.exists():
            raise FileNotFoundError(
                f"MCP server not found at {SERVER}. Clone argonne-lcf/Service_Enabled_Science "
                f"or set TRINITY_SES_DIR.")
        self.allow_mutating = allow_mutating
        self.max_chars = max_chars
        # {tool_name: Fault}. Injected AFTER the real call, so the facility sees
        # the same traffic and the true response stays on the trace row.
        self.faults = dict(faults or {})
        self.trace: list[dict] = []
        self._loop = asyncio.new_event_loop()
        self._client = None
        self._tools: list[dict] = []
        self._loop.run_until_complete(self._open())

    async def _open(self):
        from fastmcp import Client
        self._client = Client(str(SERVER))
        await self._client.__aenter__()
        for t in await self._client.list_tools():
            self._tools.append({"name": t.name, "description": t.description or "",
                                "schema": t.input_schema or {"type": "object", "properties": {}}})

    def close(self):
        """Drain before closing. The stdio transport's __del__ touches the loop, so closing it
        straight after __aexit__ raises 'Event loop is closed' from a destructor -- harmless but
        it would appear on stderr once per episode and bury real errors."""
        try:
            self._loop.run_until_complete(self._client.__aexit__(None, None, None))
        except Exception:
            pass
        self._client = None
        try:
            self._loop.run_until_complete(asyncio.sleep(0))
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
        except Exception:
            pass
        finally:
            self._loop.close()

    @property
    def tool_names(self) -> list[str]:
        return [t["name"] for t in self._tools]

    def openai_schema(self) -> list[dict]:
        """Exactly what the server advertises, in the format every Trinity endpoint accepted."""
        return [{"type": "function",
                 "function": {"name": t["name"], "description": t["description"],
                              "parameters": t["schema"]}} for t in self._tools]

    def call(self, name: str, arguments: dict) -> ToolResult:
        t0 = time.perf_counter()
        args = dict(arguments or {})
        if name not in self.tool_names:
            return self._done(ToolResult(name, args, False, {"error": "no such tool"}, 0.0,
                                         "unknown tool -- not advertised by the server"))
        if name in MUTATING and not self.allow_mutating:
            return self._done(ToolResult(
                name, args, False,
                {"error": f"{name} is disabled in this phase; the call was recorded "
                          "but not executed"}, 0.0,
                "mutating tool refused in read-only phase"))
        _BUCKET.take()
        try:
            res = self._loop.run_until_complete(self._client.call_tool(name, args))
            parts = [getattr(b, "text", None) or "" for b in (res.content or [])]
            raw = "\n".join(p for p in parts if p)
            try:
                body = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                body = raw
            ok = True
        except Exception as e:
            # A tool that raises (a guard rail, a bad argument) is a RESULT, not a harness
            # failure: the model should see the message and may recover from it.
            body, ok = {"error": f"{type(e).__name__}: {str(e)[:400]}"}, False
        fmeta: dict = {}
        if name in self.faults:
            from benchmark.faults import apply as _apply_fault
            ok, body, fmeta = _apply_fault(self.faults[name], ok, body)
        txt = json.dumps(body, default=str)
        if len(txt) > self.max_chars:
            body = {"truncated": True, "chars": len(txt), "preview": txt[:self.max_chars]}
        r = ToolResult(name, args, ok, body, time.perf_counter() - t0)
        return self._done(r, fmeta)

    def _done(self, r: ToolResult, fmeta: dict | None = None) -> ToolResult:
        self.trace.append({"tool": r.name, "arguments": r.arguments, "ok": r.ok,
                           "refused": r.refused, "latency_s": round(r.latency_s, 3),
                           "response": r.content, **(fmeta or {})})
        return r


if __name__ == "__main__":
    ex = MCPExecutor(allow_mutating=False)
    try:
        print(f"server advertises {len(ex.tool_names)} tools: {sorted(ex.tool_names)}\n")
        for nm, ar in [("get_system_status", {"system": "Polaris"}),
                       ("read_file", {"path": "/home/yuping/stage_probe.txt", "size": 120}),
                       ("submit_job", {"system": "polaris", "commands": "echo x",
                                       "stdout_path": "/home/yuping/x.out"}),
                       ("get_queue_limits", {"system": "polaris"})]:
            r = ex.call(nm, ar)
            print(f"{nm:<20}ok={str(r.ok):<6}{r.latency_s:>6.2f}s  "
                  f"{r.refused or json.dumps(r.content, default=str)[:84]}")
    finally:
        ex.close()
