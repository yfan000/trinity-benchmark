#!/usr/bin/env python3
"""Measure the three Input-preparation prompt fixes: v8richIP (control) vs v8promptfixIP.

WHY NOT `audit/ab.py --arms richIP,promptfixIP`. That tool branches on arm NAME: base/rich gets
a control stratum, anything else is told it has none ("these arms differ on every item"). That
is false here. `arm_promptfix.derive()` touches 5 of 10 anchors, so the other 5 are byte-identical
across arms and are a genuine within-experiment noise floor — the single most useful thing in the
comparison, since it says how much movement to discount before believing the treated stratum.

The strata are derived by DIFFING THE TWO SAMPLES FILES, not hardcoded. An anchor is treated iff
its prompt bytes differ. That cannot drift out of sync with what was actually run, which a
hardcoded list can and (in this repo, twice) does.

WHAT THIS CAN AND CANNOT SHOW. 20 treated cells, and the exact McNemar needs >=6 one-directional
flips to clear 0.05. The targeted behaviours are rare in these answers — the elision marker
appears in roughly 1 in 24 — so the design is better powered to detect a REGRESSION than an
improvement. A null here is "no detectable harm", not "no effect".

Usage:
    python -m audit.promptfix_ab --runs 3
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")

from audit.ab import consensus, is_pass, load_runs, mcnemar, signed_rank  # noqa: E402


def strata(lo: str, hi: str) -> tuple[set, set]:
    """(treated, untreated) anchors, by diffing the prompts that were actually sent."""
    def load(a):
        return {(r["app"], r["system"]): r["prompt"]
                for r in map(json.loads, (TRIN / f"samples_v8{a}.jsonl").open())}
    C, T = load(lo), load(hi)
    both = set(C) & set(T)
    return {k for k in both if C[k] != T[k]}, {k for k in both if C[k] == T[k]}


def report(A: list[dict], B: list[dict], label: str, keys: list) -> dict:
    if not keys:
        print(f"\n  {label}: no rows")
        return {}
    a = [consensus(A, k) for k in keys]
    b = [consensus(B, k) for k in keys]
    pa, pb = sum(map(is_pass, a)), sum(map(is_pass, b))
    d = [x["_n_viol"] - y["_n_viol"] for x, y in zip(a, b)]   # +ve = treatment has fewer
    nz = [x for x in d if x]
    to_pass = sum(1 for x, y in zip(a, b) if not is_pass(x) and is_pass(y))
    to_fail = sum(1 for x, y in zip(a, b) if is_pass(x) and not is_pass(y))
    p = mcnemar(to_pass, to_fail)

    print(f"\n  {label}  (n={len(keys)})")
    print(f"    pass            control {pa:>3}   promptfix {pb:>3}   {pb-pa:+d}")
    print(f"    violations      {sum(1 for x in d if x>0)} rows improved, "
          f"{sum(1 for x in d if x<0)} worsened, {len(d)-len(nz)} unchanged"
          f"   mean {statistics.mean(d):+.2f}")
    if len(nz) >= 6:
        z, pw = signed_rank(nz)
        print(f"    Wilcoxon        z={z:+.2f}  p={pw:.4f}"
              + ("  significant" if pw < 0.05 else "  not significant"))
    elif nz:
        print(f"    Wilcoxon        only {len(nz)} non-zero pairs — too few to test")
    note = "" if p < 0.05 else f"   (needs >=6 one-directional flips; have {to_pass}/{to_fail})"
    print(f"    McNemar         {to_pass} fail->pass, {to_fail} pass->fail, exact p={p:.4g}{note}")
    print(f"    unstable        {sum(1 for x in a+b if x['_unstable'])}/{len(a)+len(b)} rows "
          f"flipped across replicates")
    return {"pass_a": pa, "pass_b": pb, "n": len(keys), "mean_d": statistics.mean(d)}


def rules_moved(A: list[dict], B: list[dict], keys: list, title: str) -> None:
    ch = Counter()
    for k in keys:
        a, b = consensus(A, k), consensus(B, k)
        for rid in set(a.get("requirements") or {}) | set(b.get("requirements") or {}):
            va = (a.get("requirements") or {}).get(rid, {}).get("verdict")
            vb = (b.get("requirements") or {}).get(rid, {}).get("verdict")
            if va != vb:
                ch[f"{rid}: {va} -> {vb}"] += 1
    print(f"\n  requirement verdicts that moved — {title}:")
    if not ch:
        print("    (none)")
    for c, n in ch.most_common(15):
        print(f"    {n:>3}  {c}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", default="gpt56terra")
    ap.add_argument("--rubric", default="r31")
    ap.add_argument("--score-rubric", default="r31")
    ap.add_argument("--mode", default="skill")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--lo", default="richIP")
    ap.add_argument("--hi", default="promptfixIP")
    a = ap.parse_args()

    A = load_runs(a.lo, a.judge, a.rubric, a.mode, a.runs, a.score_rubric)
    B = load_runs(a.hi, a.judge, a.rubric, a.mode, a.runs, a.score_rubric)
    if not A or not B:
        print(f"missing grades: {len(A)} {a.lo} runs, {len(B)} {a.hi} runs")
        return 1

    keys = sorted(set.intersection(*[set(m) for m in A + B]))
    treated, untreated = strata(a.lo, a.hi)
    tk = [k for k in keys if (k[2], k[3]) in treated]
    uk = [k for k in keys if (k[2], k[3]) in untreated]

    print(f"promptfix A/B — {a.judge}, collected {a.rubric}, scored {a.score_rubric}, "
          f"k={len(A)}/{len(B)}")
    print(f"{len(keys)} paired cells; {len(treated)} anchors treated, {len(untreated)} untreated")
    n_a = sum(len(m) for m in A) // max(len(A), 1)
    n_b = sum(len(m) for m in B) // max(len(B), 1)
    if n_a != n_b:
        print(f"NOTE: arms have different row counts ({n_a} vs {n_b}); "
              f"only the {len(keys)} cells present in BOTH are compared.")

    report(A, B, "CONTROL — untreated anchors, prompts byte-identical", uk)
    print("                    ^ any movement here is sampling noise. Read the next block "
          "against it, not against zero.")
    report(A, B, f"TREATED — the {len(treated)} spliced anchors", tk)
    for m in sorted({k[0] for k in tk}):
        report(A, B, f"  treated, model: {m}", [k for k in tk if k[0] == m])

    rules_moved(A, B, tk, "treated anchors")
    rules_moved(A, B, uk, "control anchors (this is the noise floor, in rule terms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
