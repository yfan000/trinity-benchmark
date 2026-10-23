#!/usr/bin/env python3
"""Several MCP servers behind one tool surface, with namespaced tool names.

THE BASELINE ELEVEN STAY EXACTLY AS THEY ARE. This is a second arm: the same ALCF server
plus a sandboxed workspace filesystem and the official Globus server, so the model can write
the job script it designs and execute something without spending node-hours.

NAMESPACING IS NOT COSMETIC. `read_file` exists on the ALCF server (reads /home or /eagle
through the facility API) and on the filesystem server (reads the local sandbox). Offered
together under one name, "did the model pick the right tool" stops having an answer, and
every S4 episode becomes ambiguous in retrospect. Every tool is therefore exposed as
`<prefix>_<name>` -- alcf_read_file, workspace_read_file -- and the prefix is stripped on
dispatch, so each server still receives the name it published.

PROTOCOL ERA IS PER SERVER. globus-mcp 0.1.1 is built on a 2025-era MCP SDK: our client's
`server/discover` handshake comes back as 31 pydantic validation errors and the session never
opens. That reads exactly like a broken server. `mode="legacy"` connects it fine, so the mode
is part of each server's spec rather than a global.

MUTATION IS CLASSIFIED PER SERVER, AND IT IS THE POINT OF THE ARM. The MCP filesystem server
publishes ToolAnnotations saying which of its tools are destructive; that classification is
adopted here rather than re-derived. A write that lands in the sandbox is cheap and real,
which is what makes `workspace_write_file` worth having: the job script becomes an artifact
to read back instead of prose to grade.
"""
from __future__ import annotations
import asyncio, json, time
from pathlib import Path

from benchmark.mcp_tools import SERVER, ToolResult, _BUCKET

# Sandbox for the workspace server. Everything the models write lands here and nowhere else;
# the server refuses any path outside the roots it was started with.
WORKSPACE = Path("/tmp/trinity_ws")

# name -> (command, args, protocol mode). `auto` is the modern handshake; see module docstring.
SERVERS = {
    "alcf":      {"cmd": "python",  "args": [str(SERVER)],                      "mode": "auto"},
    "workspace": {"cmd": "npx",     "args": ["-y", "@modelcontextprotocol/server-filesystem",
                                             str(WORKSPACE)],                   "mode": "auto"},
    "globus":    {"cmd": "uvx",     "args": ["globus-mcp"],                     "mode": "legacy"},
}

# Mutating, per server, under the namespaced name. The workspace entries follow the filesystem
# server's own destructiveHint/readOnlyHint annotations: write_file, edit_file and move_file
# are destructive, create_directory is an idempotent write. The globus entries submit real
# work to real endpoints even though neither costs scheduler node-hours.
# TWO KINDS OF MUTATION, GATED SEPARATELY. The first version lumped them together, which
# refused workspace_write_file in the read-only phase and so refused the one thing this arm
# was added for: a model cannot write the job script it designed, and input-prep stays prose
# to be graded rather than an artifact to read back.
#
# FACILITY_MUTATING costs something irreversible outside this machine -- scheduler node-hours,
# a cancelled job, bytes pushed to /eagle, a task queued on a Globus Compute endpoint. Gated
# by allow_mutating, default off.
FACILITY_MUTATING = {
    "alcf_submit_job", "alcf_cancel_job", "alcf_stage_to_alcf",
    "globus_transfer_submit_task", "globus_compute_submit_task",
    "globus_compute_register_python_function",
    "globus_compute_register_shell_command",
}
# SANDBOX_MUTATING writes only inside WORKSPACE, which the filesystem server enforces as its
# only root. Nothing leaves this machine, the directory is disposable, and the write is the
# measurement. Gated by allow_workspace_writes, default ON.
SANDBOX_MUTATING = {
    "workspace_write_file", "workspace_edit_file", "workspace_move_file",
    "workspace_create_directory",
}
MUTATING_NS = FACILITY_MUTATING | SANDBOX_MUTATING


class MultiMCPExecutor:
    """Same surface as MCPExecutor -- openai_schema(), call(), trace, close() -- over N servers.

    Scorers and the tool loop take it unchanged; only the tool names gain a prefix.
    """

    def __init__(self, servers: list[str] | None = None, allow_mutating: bool = False,
                 allow_workspace_writes: bool = True,
                 max_chars: int = 4000, init_timeout: int = 90):
        self.allow_mutating = allow_mutating
        self.allow_workspace_writes = allow_workspace_writes
        self.max_chars = max_chars
        self.trace: list[dict] = []
        self.names = servers or list(SERVERS)
        self._loop = asyncio.new_event_loop()
        self._clients: dict = {}
        self._owner: dict[str, str] = {}      # namespaced name -> server key
        self._tools: list[dict] = []
        self.failed: dict[str, str] = {}      # server -> why it could not be opened
        WORKSPACE.mkdir(parents=True, exist_ok=True)
        self._loop.run_until_complete(self._open(init_timeout))

    async def _open(self, init_timeout: int):
        from fastmcp import Client
        from fastmcp.client.transports import StdioTransport
        for key in self.names:
            spec = SERVERS[key]
            try:
                t = StdioTransport(command=spec["cmd"], args=spec["args"])
                c = Client(t, mode=spec["mode"], init_timeout=init_timeout)
                await c.__aenter__()
                for tool in await c.list_tools():
                    # Don't stutter: globus-mcp already prefixes its own tools, so the naive
                    # f"{key}_{name}" yields globus_globus_compute_submit_task.
                    ns = tool.name if tool.name.startswith(f"{key}_") else f"{key}_{tool.name}"
                    self._owner[ns] = key
                    self._tools.append({
                        "name": ns, "server": key, "raw": tool.name,
                        "description": tool.description or "",
                        "schema": getattr(tool, "input_schema", None)
                                  or getattr(tool, "inputSchema", None)
                                  or {"type": "object", "properties": {}}})
                self._clients[key] = c
            except Exception as e:
                # A SERVER THAT WILL NOT OPEN IS RECORDED, NOT SWALLOWED. An arm silently short
                # one server looks like a model that never reaches for those tools.
                self.failed[key] = f"{type(e).__name__}: {str(e)[:160]}"

    @property
    def tool_names(self) -> list[str]:
        return [t["name"] for t in self._tools]

    def openai_schema(self) -> list[dict]:
        return [{"type": "function",
                 "function": {"name": t["name"], "description": t["description"],
                              "parameters": t["schema"]}} for t in self._tools]

    def call(self, name: str, arguments: dict) -> ToolResult:
        t0 = time.perf_counter()
        args = dict(arguments or {})
        if name not in self._owner:
            return self._done(ToolResult(name, args, False, {"error": "no such tool"}, 0.0,
                                         "unknown tool -- not advertised by any server"))
        blocked = ((name in FACILITY_MUTATING and not self.allow_mutating)
                   or (name in SANDBOX_MUTATING and not self.allow_workspace_writes))
        if blocked:
            return self._done(ToolResult(
                name, args, False,
                {"error": f"{name} is disabled in this phase; the call was recorded "
                          "but not executed"}, 0.0,
                "mutating tool refused in read-only phase"))
        key = self._owner[name]
        raw = next(t["raw"] for t in self._tools if t["name"] == name)
        _BUCKET.take()
        try:
            res = self._loop.run_until_complete(self._clients[key].call_tool(raw, args))
            parts = [getattr(b, "text", None) or "" for b in (res.content or [])]
            body = "\n".join(p for p in parts if p)
            try:
                body = json.loads(body)
            except (json.JSONDecodeError, TypeError):
                pass
            ok = True
        except Exception as e:
            body, ok = {"error": f"{type(e).__name__}: {str(e)[:400]}"}, False
        txt = json.dumps(body, default=str)
        if len(txt) > self.max_chars:
            body = {"truncated": True, "chars": len(txt), "preview": txt[:self.max_chars]}
        return self._done(ToolResult(name, args, ok, body, time.perf_counter() - t0))

    def _done(self, r: ToolResult) -> ToolResult:
        self.trace.append({"tool": r.name, "arguments": r.arguments, "ok": r.ok,
                           "refused": r.refused, "latency_s": round(r.latency_s, 3),
                           "response": r.content})
        return r

    def close(self):
        for c in self._clients.values():
            try:
                self._loop.run_until_complete(c.__aexit__(None, None, None))
            except Exception:
                pass
        try:
            self._loop.run_until_complete(asyncio.sleep(0))
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
        except Exception:
            pass
        finally:
            self._loop.close()


if __name__ == "__main__":
    ex = MultiMCPExecutor()
    try:
        import collections
        by = collections.Counter(t["server"] for t in ex._tools)
        print(f"{len(ex.tool_names)} tools from {len(by)} servers: {dict(by)}")
        if ex.failed:
            print("FAILED TO OPEN:", ex.failed)
        clash = collections.Counter(t["raw"] for t in ex._tools)
        print("raw names on >1 server:", [n for n, c in clash.items() if c > 1])
        for n in sorted(ex.tool_names):
            print("  ", n)
    finally:
        ex.close()
