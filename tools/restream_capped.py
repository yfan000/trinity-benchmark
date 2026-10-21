#!/usr/bin/env python3
"""Re-answer the cells that exhausted the non-streaming token budget, using a streaming request.

WHY THESE CELLS AND NO OTHERS. Argo calls the Anthropic SDK non-streaming, and the SDK refuses
a large `max_tokens` on that path ("Streaming is required for operations that may take longer
than 10 minutes" -- a client-side ValueError, not a gateway policy and not a model limit; the
model allows 128K output). The effective ceiling is 16384. Two Claude models reach it on the
longest multi-file Input-preparation decks: the answer is cut off, or thinking consumes the
whole budget and nothing comes back at all. Every capped cell fails grading, 8 of 8, so the
ceiling converts directly into recorded failures.

Argo DOES accept `"stream": true` at 32768 and 65536 (measured 2026-10-07), so these cells can
be collected properly. They then differ from every other answer in the corpus by transport,
which is why each rewritten row carries `transport: "stream"` and `restreamed_from` recording
what it replaced. Report them as a transport exception; never silently fold them in.

WHAT IT TOUCHES. Only the named cells. The prior answer row is replaced, its grade row is
deleted so the cell re-grades, and both files are backed up first. Everything else is
untouched.

Usage:
    python tools/restream_capped.py --targets tmp/restream_targets.json [--dry-run]
"""
from __future__ import annotations
import argparse, json, shutil, sys, time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config                                                    # noqa: E402
import httpx                                                     # noqa: E402
from benchmark._run_base import endpoint, STYLES, MODELS         # noqa: E402

TRIN = ROOT / "data" / "corpus" / "v10"
STREAM_MAX_TOKENS = 65536
JUDGE, RUBRIC = "gpt56sol", "r34"


def stream_call(model: str, prompt: str) -> dict:
    kind, full = MODELS[model]
    url, hdr = endpoint(kind)
    body = {"model": full, "max_tokens": STREAM_MAX_TOKENS, "stream": True,
            "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": STYLES["plain"] + prompt}]}
    if kind == "argo":
        body["user"] = config.ARGO_USER
    txt, usage, finish = "", {}, None
    t0 = time.perf_counter()
    with httpx.stream("POST", url.rstrip("/") + "/chat/completions",
                      headers={**hdr, "Content-Type": "application/json"},
                      json=body, timeout=1800.0) as r:
        if r.status_code != 200:
            return {"error": f"HTTP {r.status_code}: {r.read()[:150]!r}",
                    "latency_s": round(time.perf_counter() - t0, 1)}
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if payload == "[DONE]":
                break
            try:
                c = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if c.get("usage"):
                usage = c["usage"]
            ch = (c.get("choices") or [{}])[0]
            txt += (ch.get("delta") or {}).get("content") or ""
            if ch.get("finish_reason"):
                finish = ch["finish_reason"]
    return {"answer": txt, "error": "" if txt else "empty generation",
            "prompt_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "finish_reason": finish, "latency_s": round(time.perf_counter() - t0, 1),
            "temperature": None, "max_tokens": STREAM_MAX_TOKENS,
            "endpoint": kind, "attempts": 1, "transport": "stream",
            "restreamed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", default="tmp/restream_targets.json")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    t = json.loads((ROOT / a.targets).read_text())
    jobs = [(m, arm, tuple(k), "capped") for m, arm, k in t["capped"]] + \
           [(m, arm, tuple(k), "missing") for m, arm, k in t["missing"]]
    print(f"{len(jobs)} cells to re-stream at max_tokens={STREAM_MAX_TOKENS}")
    if a.dry_run:
        for m, arm, k, why in jobs:
            print(f"   {why:<8} {m:<14} {arm:<5} {k[1]}@{k[2]}")
        return 0

    by_arm: dict[str, list] = {}
    for j in jobs:
        by_arm.setdefault(j[1], []).append(j)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for arm, group in by_arm.items():
        ap_ = TRIN / f"answers_v10{arm}_ho.jsonl"
        gp = TRIN / f"grades_v10{arm}_ho__{JUDGE}__{RUBRIC}__SKILLMODE__run1.jsonl"
        shutil.copy(ap_, ROOT / "tmp" / f"{ap_.name}.bak.{stamp}")
        shutil.copy(gp, ROOT / "tmp" / f"{gp.name}.bak.{stamp}")
        samples = {(s["subtask"], s["app"], s["system"]): s
                   for s in map(json.loads, (TRIN / f"samples_v10{arm}_ho.jsonl").open())}
        rows = [json.loads(l) for l in ap_.open()]
        ck = lambda r: (r["model"], r["subtask"], r["app"], r["system"])
        drop, new = set(), []
        for m, _, k, why in group:
            s = samples[k]
            res = stream_call(m, s["prompt"])
            prev = next((r for r in rows if ck(r) == (m, *k)), None)
            old = prev["output_tokens"] if prev else None
            if res.get("error"):
                print(f"   FAIL {m:<14} {arm:<5} {k[1]}@{k[2]:<10} {res['error'][:70]}")
                continue
            row = {"model": m, "subtask": k[0], "app": k[1], "system": k[2],
                   "domain": s.get("domain"), **res,
                   "restreamed_from": {"reason": why, "prev_output_tokens": old,
                                       "prev_max_tokens": 16384}}
            new.append(row)
            drop.add((m, *k))
            print(f"   ok   {m:<14} {arm:<5} {k[1]}@{k[2]:<10} "
                  f"out {old} -> {res['output_tokens']}  {res['latency_s']}s  "
                  f"{len(res['answer']):,} chars  finish={res['finish_reason']}")
        if not new:
            continue
        kept = [r for r in rows if ck(r) not in drop]
        with ap_.open("w") as f:
            for r in kept + new:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        g = [json.loads(l) for l in gp.open()]
        gk = lambda r: (r["model"], r["subtask"], r["app"], r["system"])
        with gp.open("w") as f:
            for r in g:
                if gk(r) not in drop:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"   [{arm}] {len(new)} rows rewritten, "
              f"{len(g) - sum(1 for r in g if gk(r) not in drop)} grade rows removed")
    print("\nnow re-grade:  python -m judge.rejudge --corpus v10<arm>_ho "
          f"--judge {JUDGE} --rubric {RUBRIC} --runs 1 --mode skill")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
