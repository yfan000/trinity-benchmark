#!/usr/bin/env python3
"""The three-arm Target-Environment comparison, as one table.

    promptfixIP     control   -- version never stated
    targetenvIP     +facts    -- Application / Required version / HPC system + pinned docs
    targetenvabsIP  +clause   -- the same, plus "state the uncertainty rather than invent"

Three contrasts, and only the middle one is clean:

    control -> facts    prices the version + documentation
    facts   -> clause   prices the abstention clause ALONE, on identical facts
    control -> both     the combined effect, unattributable on its own

Every arm is judged with the version block in `render_catalog`, so the judge knows the release
too. Grades collected before 2026-09-28 are in `_pre_version_judge/` and must NOT be mixed in.

WHAT THIS CAN SEE. 9 of 10 anchors are treated (hpl@crux has no catalog version), so there is
only ONE untreated anchor per arm -- 4 cells. That is too thin to be the noise floor the
promptfix comparison had, and it is stated in the output rather than papered over. The exact
McNemar needs >=6 one-directional flips regardless.

Usage:
    python -m audit.targetenv_table
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")

from audit.ab import consensus, is_pass, load_runs, mcnemar, signed_rank  # noqa: E402

ARMS = [("promptfixIP", "control"), ("targetenvIP", "+facts"), ("targetenvabsIP", "+clause")]
RULES = ["INP.common.no_invented_keywords", "INP.common.no_truncation",
         "INP.common.values_match_physical_system", "INP.common.mandatory_sections_present"]

# Contrasts worth printing for a given arm set. Each entry is (lo, hi, label); any naming an
# arm that was not loaded is skipped, so adding an arm does not require editing this list.
CONTRASTS = [
    ("promptfixIP", "targetenvIP", "control -> +facts"),
    ("targetenvIP", "targetenvabsIP", "+facts  -> +clause"),
    ("promptfixIP", "targetenvabsIP", "control -> +facts+clause"),
    ("promptfixIP", "restructIP", "control -> restructure"),
    # restructure CONTAINS the version + docs block, so this isolates everything else in it:
    # the hard syntax rules, per-file requirements, workflow and checklist.
    ("targetenvIP", "restructIP", "+facts  -> restructure"),
    # Only 3 of 10 anchors carry a catalog, so unlike every other arm today
    # this contrast HAS a within-experiment noise floor: 7 untreated anchors.
    ("restructIP", "catalogIP", "restruct -> +catalog"),
    ("promptfixIP", "catalogIP", "control  -> +catalog"),
]


def treated_anchors(lo: str, hi: str) -> set:
    def load(a):
        return {(r["app"], r["system"]): r["prompt"]
                for r in map(json.loads, (TRIN / f"samples_v8{a}.jsonl").open())}
    C, T = load(lo), load(hi)
    return {k for k in set(C) & set(T) if C[k] != T[k]}


def stats(A, B, keys):
    a = [consensus(A, k) for k in keys]
    b = [consensus(B, k) for k in keys]
    d = [x["_n_viol"] - y["_n_viol"] for x, y in zip(a, b)]
    nz = [x for x in d if x]
    to_pass = sum(1 for x, y in zip(a, b) if not is_pass(x) and is_pass(y))
    to_fail = sum(1 for x, y in zip(a, b) if is_pass(x) and not is_pass(y))
    w = signed_rank(nz)[1] if len(nz) >= 6 else None
    return {"n": len(keys), "pa": sum(map(is_pass, a)), "pb": sum(map(is_pass, b)),
            "mean": statistics.mean(d) if d else 0.0, "up": sum(1 for x in d if x > 0),
            "dn": sum(1 for x in d if x < 0), "to_pass": to_pass, "to_fail": to_fail,
            "mc": mcnemar(to_pass, to_fail), "w": w}


def viol(M, keys, rid):
    n = 0
    for k in keys:
        c = consensus(M, k)
        if (c.get("requirements") or {}).get(rid, {}).get("verdict") == "violated":
            n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--arms", default="promptfixIP:control,targetenvIP:+facts,"
                                      "targetenvabsIP:+clause",
                    help="comma-separated corpus:label pairs, least-augmented first")
    a = ap.parse_args()
    global ARMS
    ARMS = [tuple(x.split(":", 1)) for x in a.arms.split(",")]
    R = {}
    for arm, _ in list(ARMS):
        R[arm] = load_runs(arm, "gpt56terra", "r31", "skill", a.runs, "r31")
        if not R[arm]:
            print(f"missing grades for {arm}")
            return 1
    keys = sorted(set.intersection(*[set(m) for arms in R.values() for m in arms]))
    base, last = ARMS[0][0], ARMS[-1][0]
    tre = treated_anchors(base, last)
    tk = [k for k in keys if (k[2], k[3]) in tre]
    uk = [k for k in keys if (k[2], k[3]) not in tre]

    print(f"Input-prep prompt arms — {len(ARMS)} arms, k={a.runs}, gpt56terra, r31, "
          f"version-aware judge")
    print(f"{len(keys)} cells judged in every arm; {len(tk)} treated, {len(uk)} untreated\n")

    print(f"{'contrast':<22}{'n':>4}{'pass':>12}{'viol/cell':>11}{'rows +/-':>11}"
          f"{'McNemar':>10}{'Wilcoxon':>10}")
    print("-" * 80)
    for lo, hi, label in [c for c in CONTRASTS if c[0] in R and c[1] in R]:
        s = stats(R[lo], R[hi], tk)
        w = f"{s['w']:.3f}" if s["w"] is not None else "n/a"
        passes, rows = f"{s['pa']}->{s['pb']}", f"{s['up']}/{s['dn']}"
        print(f"{label:<22}{s['n']:>4}{passes:>12}{s['mean']:>+11.2f}{rows:>11}"
              f"{s['mc']:>10.3g}{w:>10}")
    print("-" * 80)
    if uk:
        s = stats(R[base], R[last], uk)
        passes, rows = f"{s['pa']}->{s['pb']}", f"{s['up']}/{s['dn']}"
        print(f"{'NOISE (untreated)':<22}{s['n']:>4}{passes:>12}{s['mean']:>+11.2f}{rows:>11}")
    if len(uk) < 8:
        # With every anchor treated there is NO within-experiment control, so nothing here
        # calibrates sampling noise. Saying so beats printing a floor computed from 4 cells
        # (or from none) and letting a reader treat it as one.
        print(f"  ^ {len(uk)} untreated cells — "
              + ("NO noise floor at all; every anchor is treated in this arm set."
                 if not uk else "too thin to calibrate noise.")
              + "\n    The promptfix run had 19. Import its floor (+0.00/cell, 19 cells) "
                "rather than reading these contrasts against zero.")

    print(f"\n{'rule (violations on treated cells)':<42}"
          + "".join(f"{lab:>12}" for _, lab in ARMS))
    print("-" * 80)
    for rid in RULES:
        row = "".join(f"{viol(R[arm], tk, rid):>12}" for arm, _ in ARMS)
        print(f"  {rid.split('.',1)[1]:<40}{row}")

    print(f"\n{'per model (pass on treated cells)':<42}"
          + "".join(f"{lab:>12}" for _, lab in ARMS))
    print("-" * 80)
    for m in sorted({k[0] for k in tk}):
        mk = [k for k in tk if k[0] == m]
        row = "".join(f"{sum(is_pass(consensus(R[arm], k)) for k in mk)}/{len(mk):<10}"
                      for arm, _ in ARMS)
        print(f"  {m:<40}{row}")

    engagement(tk)
    return 0


# Signals that the inserted block was READ, as opposed to merely present. This is not decoration:
# on v1 of these arms every score contrast was negative and the obvious story was "extra text
# distracts". These three lines said something more specific and more useful -- the abstention
# arm produced ZERO uncertainty statements in 40 answers, and the +facts arm mentioned the
# version LESS than the untreated control. The models had not read the block at all, so the
# contrast was measuring a malformed prompt rather than the value of stating a version.
# A score table without this cannot tell those two apart, so it ships with the scores.
UNCERTAIN = re.compile(r"(?i)\b(cannot be (established|determined)|uncertain|unable to "
                       r"(verify|confirm)|not (specified|documented) in|unclear from)")
MENTIONS_VER = re.compile(r"(?i)\b(20\d\d(\.\d+)?|version)\b")
ECHOES = re.compile(r"(?i)Target Environment|Required version:")


def engagement(tk: list) -> None:
    def answers(arm):
        return {(r["model"], r["app"]): (r.get("answer") or "") for r in
                map(json.loads, (TRIN / f"answers_v8{arm}.jsonl").open())}
    try:
        A = {arm: answers(arm) for arm, _ in ARMS}
    except FileNotFoundError as e:
        print(f"\n  (engagement check skipped: {e.filename} missing)")
        return
    ks = [(k[0], k[2]) for k in tk]
    ks = [k for k in ks if all(k in A[arm] for arm, _ in ARMS)]
    print(f"\n{'DID THE MODEL READ THE BLOCK? (treated cells)':<42}"
          + "".join(f"{lab:>12}" for _, lab in ARMS))
    print("-" * 80)
    for lab, pat in (("answers stating uncertainty", UNCERTAIN),
                     ("answers mentioning a version", MENTIONS_VER),
                     ("answers echoing the block's header", ECHOES)):
        cells = "".join(f"{sum(1 for k in ks if pat.search(A[arm][k])):>9}/{len(ks):<3}"
                        for arm, _ in ARMS)
        print(f"  {lab:<40}{cells}")
    lens = "".join(f"{sum(len(A[arm][k]) for k in ks)//max(len(ks),1):>12}" for arm, _ in ARMS)
    print(f"  {'mean answer length (chars)':<40}{lens}")
    print("  ^ if uncertainty stays at 0 and version mentions do not rise above control,")
    print("    the block was not read and the score contrasts price its PRESENCE, not its content.")


if __name__ == "__main__":
    raise SystemExit(main())
