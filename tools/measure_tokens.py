#!/usr/bin/env python3
"""Measure prompt and completion tokens for an arm that was collected without token counters.

WHY RE-TOKENISING THE STORED ANSWERS DOES NOT WORK. The obvious cheap route -- run a tokenizer
over `answers_v10<arm>.jsonl` -- recovers only what the model RETURNED. For a reasoning model
the API's completion count also includes chain-of-thought that never appears in the answer.
Calibrated against the one arm that has ground truth (`+catalog`, 653 calls), answer characters
per reported completion token are:

    gemma-4-31b       3.29      <- plain prose; re-tokenising would be close
    llama-3.1-8b      3.63      <- same
    gpt-oss-120b      1.66      <- about half the output is hidden reasoning
    nemotron-3-ultra  0.70      <- most of it is
    inkling-bf16      0.42      <- ~8x more tokens than the visible text accounts for

So recovery is viable for two of five models and badly wrong for three. The hidden tokens are
not in any stored artifact; they must be measured at the endpoint.

TWO MODES, AND THEY COST VERY DIFFERENT AMOUNTS.

  --probe  Sends each prompt with max_tokens=1 and reads `usage.prompt_tokens`. Exact,
           deterministic, and nearly free: the model generates one token. Gives INPUT tokens
           only. Prefer this whenever you only need prompt sizes.

  --full   Actually generates, and records prompt AND completion tokens. Needed for output
           tokens. Expensive, and slow for reasoning models.

WHAT A --full RUN DOES AND DOES NOT GIVE YOU. No sampling temperature was pinned on the graded
runs, so a re-run produces DIFFERENT answers. The token counts it yields describe a fresh
sample of the same prompts, not the answers that were graded. That is fine for reporting mean
tokens per call, which is a property of the model and the prompt. It is NOT fine for
tokens-per-solved-item, which pairs tokens with a pass/fail decision cell by cell -- for that
you would have to re-grade the new answers too, or keep using the `+catalog` arm, which already
has both. This script never touches `answers_v10<arm>.jsonl`; it writes its own file.

Usage:
    python tools/measure_tokens.py --arm bare --probe              # input tokens, cheap
    python tools/measure_tokens.py --arm bare --full               # input + output, costly
    python tools/measure_tokens.py --arm rich --full --models inkling-bf16
"""
from __future__ import annotations
import argparse, json, os, sys, threading, time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark._run_base import MODELS, STYLES, endpoint, max_tokens_for   # noqa: E402
import config                                                              # noqa: E402
import httpx                                                               # noqa: E402

TRIN = ROOT / "data" / "corpus" / "v10"
WORKERS = {"nemotron-3-ultra": 2, "inkling-bf16": 2}


def call(model: str, prompt: str, cap: int | None) -> dict:
    """Record the RESOLVED request alongside the counts.

    The graded v10 runs stored no decoding parameters, so months later nobody could say what
    temperature produced them -- FREEZE.json asserts 0.0 while every instrumented row says the
    field was never sent. Every value that could change a token count is written into the row
    here, so this file is self-describing even if the code around it moves on.
    """
    kind, full = MODELS[model]
    url, hdr = endpoint(kind)
    mt = cap if cap else max_tokens_for(model)
    body = {"model": full, "max_tokens": mt,
            "messages": [{"role": "user", "content": STYLES["plain"] + prompt}]}
    if kind == "argo":
        body["user"] = config.ARGO_USER
    temp = os.environ.get("TRINITY_TEMPERATURE", "")
    if kind != "argo" and temp and temp.lower() != "none":
        body["temperature"] = float(temp)
    sent = {"model_id": full, "endpoint": kind, "max_tokens": mt,
            "temperature": body.get("temperature"), "style": "plain",
            "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    t0 = time.perf_counter()
    for attempt in (1, 2, 3):
        try:
            r = httpx.post(url.rstrip("/") + "/chat/completions",
                           headers={**hdr, "Content-Type": "application/json"},
                           json=body, timeout=600.0)
            if r.status_code != 200:
                if attempt < 3:
                    time.sleep(5 * attempt); continue
                return {**sent, "attempts": attempt,
                        "error": f"HTTP {r.status_code}: {r.text[:100]}"}
            u = (r.json().get("usage") or {})
            ch = (r.json().get("choices") or [{}])[0]
            return {**sent, "attempts": attempt,
                    "prompt_tokens": u.get("prompt_tokens"),
                    "output_tokens": u.get("completion_tokens"),
                    "total_tokens": u.get("total_tokens"),
                    "finish_reason": ch.get("finish_reason"),
                    "answer_chars": len(((ch.get("message") or {}).get("content") or "")),
                    "latency_s": round(time.perf_counter() - t0, 1), "error": ""}
        except Exception as e:
            if attempt < 3:
                time.sleep(5 * attempt); continue
            return {**sent, "attempts": attempt,
                    "error": f"{type(e).__name__}: {str(e)[:90]}"}
    return {**sent, "error": "exhausted retries"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--probe", action="store_true", help="input tokens only (max_tokens=1)")
    g.add_argument("--full", action="store_true", help="input + output tokens (generates)")
    ap.add_argument("--models", default="gemma-4-31b,gpt-oss-120b,inkling-bf16,"
                                        "llama-3.1-8b,nemotron-3-ultra")
    ap.add_argument("--limit", type=int, default=0, help="first N prompts per model, for a pilot")
    a = ap.parse_args()

    samples = [json.loads(l) for l in (TRIN / f"samples_v10{a.arm}.jsonl").open()]
    if a.limit:
        samples = samples[:a.limit]
    models = a.models.split(",")
    mode = "probe" if a.probe else "full"
    out = TRIN / f"tokens_v10{a.arm}__{mode}.jsonl"

    done = set()
    if out.exists():
        for r in map(json.loads, out.open()):
            if not r.get("error"):
                done.add((r["model"], r["subtask"], r["app"], r["system"]))
    jobs = [(m, s) for m in models for s in samples
            if (m, s["subtask"], s["app"], s["system"]) not in done]
    print(f"arm={a.arm} mode={mode}: {len(jobs)} calls ({len(done)} already on file) -> {out.name}")
    if mode == "full":
        print("NOTE: this generates fresh answers. Their token counts do NOT correspond to the\n"
              "      graded answers, because no temperature was pinned. Use for per-call means,\n"
              "      not for tokens-per-solve.")
    if not jobs:
        return 0

    lock, t0, n = threading.Lock(), time.perf_counter(), 0
    by_model: dict[str, list] = {}
    for m, s in jobs:
        by_model.setdefault(m, []).append(s)
    with out.open("a") as f:
        for m, group in by_model.items():
            with ThreadPoolExecutor(max_workers=WORKERS.get(m, 4)) as pool:
                futs = {pool.submit(call, m, s["prompt"], 1 if a.probe else None): s
                        for s in group}
                for fut in as_completed(futs):
                    s = futs[fut]
                    row = {"model": m, "subtask": s["subtask"], "app": s["app"],
                           "system": s["system"], "arm": a.arm, "mode": mode,
                           "prompt_chars": len(s["prompt"]), **fut.result()}
                    with lock:
                        f.write(json.dumps(row, ensure_ascii=False) + "\n"); f.flush()
                        n += 1
                        if n % 25 == 0:
                            print(f"  {n}/{len(jobs)}  {time.perf_counter()-t0:.0f}s", flush=True)
    print(f"done: {n} calls -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
