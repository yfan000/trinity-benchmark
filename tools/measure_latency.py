#!/usr/bin/env python3
"""Measure per-model latency on a stratified sample of real prompts. Answers are discarded.

WHY A SAMPLE AND WHY DISCARD. bare, rich and mcp were answered before per-call instrumentation
existed, so their latency was never recorded and cannot be reconstructed -- unlike tokens,
which are recoverable by re-tokenising the stored text, a duration leaves no trace in the
artifact. Re-answering those arms in full would capture it but would also produce DIFFERENT
answers (model resampling moves ~11% of cells), invalidating the pass rates already computed
from them.

So this times calls on a sample and throws the output away. Nothing it does can touch a stored
answer or grade: it never writes to the corpus.

Stratified by subtask, because latency varies several-fold across them -- Input preparation ran
13s median against Software selection's 3s on the one arm that was instrumented.

Usage:
    python tools/measure_latency.py --arm rich --per-subtask 5
    python tools/measure_latency.py --arm bare --models gemma-4-31b,llama-3.1-8b --per-subtask 3
"""
from __future__ import annotations
import argparse, json, os, random, statistics as st, sys, time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark._run_base import ask_messages, MODELS, STYLES          # noqa: E402

_CV = os.environ.get("TRINITY_CORPUS", "v10")
TRIN = ROOT / "data" / "corpus" / _CV
DEFAULT_MODELS = "gpt-oss-120b,gemma-4-31b,llama-3.1-8b,nemotron-3-ultra,inkling-bf16"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="rich")
    ap.add_argument("--models", default=DEFAULT_MODELS)
    ap.add_argument("--per-subtask", type=int, default=5, help="prompts sampled per subtask")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=None, help="write raw timings as JSON")
    a = ap.parse_args()

    rows = [json.loads(l) for l in (TRIN / f"samples_{_CV}{a.arm}.jsonl").open() if l.strip()]
    by_sub = defaultdict(list)
    for r in rows:
        by_sub[r["subtask"]].append(r)
    rnd = random.Random(a.seed)
    sample = [r for sub in sorted(by_sub)
              for r in rnd.sample(by_sub[sub], min(a.per_subtask, len(by_sub[sub])))]
    models = a.models.split(",")
    jobs = [(m, r) for m in models for r in sample]
    print(f"arm {a.arm}: {len(sample)} prompts x {len(models)} models = {len(jobs)} timed calls")
    print(f"  (answers discarded; nothing is written to the corpus)\n")

    res = defaultdict(list)
    errs = defaultdict(int)

    def one(job):
        m, r = job
        t0 = time.perf_counter()
        txt, err, meta = ask_messages(m, [{"role": "user",
                                           "content": STYLES["plain"] + r["prompt"]}])
        return m, r["subtask"], time.perf_counter() - t0, err, meta

    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        for i, fut in enumerate(as_completed([pool.submit(one, j) for j in jobs]), 1):
            m, sub, dt, err, meta = fut.result()
            if err:
                errs[m] += 1
            else:
                res[(m, sub)].append(dt)
                res[(m, "ALL")].append(dt)
            if i % 10 == 0:
                print(f"  {i}/{len(jobs)}", flush=True)

    def q(v, p):
        v = sorted(v)
        return v[min(len(v) - 1, int(p * len(v)))] if v else float("nan")

    print(f"\n{'model':<18}{'subtask':<22}{'n':>4}{'min':>7}{'med':>7}{'p95':>7}{'max':>7}")
    for m in models:
        for sub in sorted({k[1] for k in res if k[0] == m}, key=lambda x: (x == "ALL", x)):
            v = res[(m, sub)]
            if not v:
                continue
            print(f"{m:<18}{sub:<22}{len(v):>4}{min(v):>7.0f}{st.median(v):>7.0f}"
                  f"{q(v,.95):>7.0f}{max(v):>7.0f}")
        if errs[m]:
            print(f"{m:<18}{'(failed calls)':<22}{errs[m]:>4}")
    if a.out:
        Path(a.out).write_text(json.dumps(
            {f"{k[0]}|{k[1]}": v for k, v in res.items()}, indent=1))
        print(f"\nraw timings -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
