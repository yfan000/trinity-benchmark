#!/usr/bin/env python3
"""Multi-turn tool-calling loop for the Trinity v11 arms.

ONE REQUEST PATH, AS IN `_run_base`. The loop sends OpenAI-format `tools`, executes whatever the
model asks for through `mcp_tools.MCPExecutor` -- the real ALCF MCP server over stdio, with
mutating tools refused in read-only phases -- appends the results as `role: "tool"` messages and
goes round again until the model answers in prose or the turn cap is hit.

THE TOOL LIST IS THE SERVER'S, NOT OURS. Schemas come from `list_tools()`, so the model sees
exactly what ALCF ships and there is no second copy to drift out of step with it.

WHAT IS RECORDED, AND WHY ALL OF IT. Per episode: every model request's token counts and latency,
every tool call with its arguments and the raw response, refusals, and the final text. Scoring
runs off this record rather than re-executing, because facility state drifts -- v10 lost cells to
502s, a gateway token ceiling and two expired credentials, and none of that is reproducible.

TURN CAP IS A RESULT, NOT A GUARD. A model that loops -- re-calling the same tool with the same
arguments -- is exhibiting the failure the benchmark exists to measure, so the cap is recorded as
`hit_cap` and the episode is kept, never retried into looking like a success.
"""
from __future__ import annotations
import json, sys, time
from dataclasses import dataclass, field, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx                                                    # noqa: E402
import config                                                   # noqa: E402
from benchmark._run_base import MODELS, endpoint, max_tokens_for  # noqa: E402
from benchmark.mcp_tools import MCPExecutor                       # noqa: E402

# Set from the pilot, not guessed. 26 of 28 episodes finished within 8 turns, but the two that
# did not were both still working -- Opus 5 was 12 tool calls into an exhaustive search for a
# queue endpoint that does not exist, and was cut off with nothing written, which the scorer
# then had to label `hit_cap` rather than attribute to the model. Doubling the observed maximum
# leaves headroom for the longest legitimate behaviour (searching, then concluding) while still
# bounding a true loop.
MAX_TURNS = 16
MAX_TOOL_CALLS = 40


@dataclass
class Episode:
    model: str
    task_id: str
    toolset: str
    final_text: str = ""
    turns: int = 0
    hit_cap: bool = False
    error: str = ""
    tool_trace: list = field(default_factory=list)
    model_calls: list = field(default_factory=list)
    # How many parallel tool calls were discarded to keep the Gemini bridge coherent.
    # Non-zero means the episode is not a clean measurement of parallel tool use.
    dropped_parallel: int = 0
    messages: list = field(default_factory=list)

    @property
    def tool_names(self) -> list[str]:
        return [t["tool"] for t in self.tool_trace]

    def totals(self) -> dict:
        return {"prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in self.model_calls),
                "output_tokens": sum(c.get("output_tokens") or 0 for c in self.model_calls),
                "model_latency_s": round(sum(c.get("latency_s") or 0 for c in self.model_calls), 1),
                "tool_latency_s": round(sum(t.get("latency_s") or 0 for t in self.tool_trace), 1),
                "n_tool_calls": len(self.tool_trace),
                "n_refused": sum(1 for t in self.tool_trace if t.get("refused"))}


# ARGO'S GEMINI BRIDGE CANNOT ROUND-TRIP PARALLEL TOOL CALLS. When a Gemini model emits two
# function calls in one turn, the gateway returns one call carrying a ~1-3KB Gemini-encoded
# id and one with an id it minted itself ("call_1"). Our reply is well-formed OpenAI shape --
# two tool_calls, two matching tool messages, distinct ids -- and the gateway still fails to
# translate it back, answering
#
#   HTTP 500: 400 INVALID_ARGUMENT ... Please ensure that the number of function response
#   parts is equal to the number of function call parts
#
# which kills the conversation before the model's final turn. It cost five episodes across
# two runs, every one of them scored as a model failure until the traces were read.
#
# `parallel_tool_calls: false` is NOT honoured -- tested directly against the gateway, which
# still returns two calls with the same asymmetric ids -- so the only lever is on our side:
# keep the FIRST call of the turn and drop the rest from both the executed set and the
# history, so call and response counts cannot disagree. The model re-requests what it still
# needs on the next turn, at the cost of an extra round trip.
#
# This narrows what Gemini models are measured on: they cannot demonstrate parallel tool use
# here. That is a property of the gateway, not of the models, and belongs in any writeup.
SERIAL_TOOL_CALLS = {"gemini35flash", "gemini31flashlite", "gemini25pro", "gemini25flash"}


def _post(model: str, messages: list, tools: list) -> tuple[dict, dict]:
    kind, full = MODELS[model]
    url, hdr = endpoint(kind)
    body = {"model": full, "max_tokens": max_tokens_for(model) or 4096,
            "messages": messages, "tools": tools, "tool_choice": "auto"}
    if kind == "argo":
        body["user"] = config.ARGO_USER
    t0 = time.perf_counter()
    r = httpx.post(url.rstrip("/") + "/chat/completions",
                   headers={**hdr, "Content-Type": "application/json"},
                   json=body, timeout=600.0)
    dt = time.perf_counter() - t0
    meta = {"http": r.status_code, "latency_s": round(dt, 2)}
    if r.status_code != 200:
        meta["error"] = f"HTTP {r.status_code}: {r.text[:160]}"
        return {}, meta
    d = r.json()
    u = d.get("usage") or {}
    meta.update(prompt_tokens=u.get("prompt_tokens"), output_tokens=u.get("completion_tokens"))
    ch = (d.get("choices") or [{}])[0]
    meta["finish_reason"] = ch.get("finish_reason")
    return ch.get("message") or {}, meta


def run_episode(model: str, task_id: str, prompt: str, system: str = "",
                allow_mutating: bool = False, max_turns: int = MAX_TURNS,
                executor: "MCPExecutor | None" = None) -> Episode:
    """Pass `executor` to reuse one MCP server across episodes; otherwise one is started and
    stopped per episode, which costs a subprocess launch each time."""
    own = executor is None
    ex = executor or MCPExecutor(allow_mutating=allow_mutating)
    tools = ex.openai_schema()
    msgs = ([{"role": "system", "content": system}] if system else []) + \
           [{"role": "user", "content": prompt}]
    ep = Episode(model=model, task_id=task_id,
                 toolset="mcp-all" + ("" if allow_mutating else "-readonly"))
    for turn in range(1, max_turns + 1):
        ep.turns = turn
        msg, meta = _post(model, msgs, tools)
        ep.model_calls.append(meta)
        if meta.get("error"):
            ep.error = meta["error"]
            break
        calls = msg.get("tool_calls") or []
        if model in SERIAL_TOOL_CALLS and len(calls) > 1:
            ep.dropped_parallel += len(calls) - 1
            calls = calls[:1]
            msg = {**msg, "tool_calls": calls}
        msgs.append({"role": "assistant",
                     "content": msg.get("content") or "",
                     **({"tool_calls": calls} if calls else {})})
        if not calls:
            ep.final_text = msg.get("content") or ""
            break
        if len(ep.tool_trace) + len(calls) > MAX_TOOL_CALLS:
            ep.hit_cap = True
            ep.error = f"exceeded {MAX_TOOL_CALLS} tool calls"
            break
        for c in calls:
            fn = c.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"__unparseable__": fn.get("arguments")}
            res = ex.call(fn.get("name") or "", args)
            msgs.append({"role": "tool", "tool_call_id": c.get("id") or fn.get("name"),
                         "name": fn.get("name"), "content": json.dumps(res.content)[:4000]})
    else:
        ep.hit_cap = True
    ep.tool_trace = list(ex.trace)
    ep.messages = msgs
    if own:
        ex.close()
    return ep


if __name__ == "__main__":
    m = sys.argv[1] if len(sys.argv) > 1 else "claudeopus5"
    ep = run_episode(m, "smoke",
                     "Is Polaris up right now, and what is in /home/yuping? "
                     "Use the tools. Answer concisely.")
    print(f"model={ep.model} turns={ep.turns} cap={ep.hit_cap} err={ep.error[:70]}")
    print("tools:", ep.tool_names)
    print("totals:", ep.totals())
    print("\nfinal:", ep.final_text[:600])
