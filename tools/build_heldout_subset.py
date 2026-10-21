#!/usr/bin/env python3
"""Write the held-out slice of each arm as its own corpus tag.

WHY A SEPARATE TAG RATHER THAN A FLAG. `benchmark/run.py`, `judge/rejudge.py` and
`benchmark/repair.py` all address a corpus by tag -- `samples_{VER}.jsonl`,
`--corpus v10rich`, `--arm rich`. Emitting `samples_v10{arm}_ho.jsonl` therefore runs the
held-out split through all three with no change to any of them, and keeps the new model's
answers and grades out of the frozen arm files, whose row counts the published manifests and
archive_v10 describe.

THE SPLIT IS NOT RE-DERIVED HERE. It is read from paper/paperv4/FREEZE.json, which pins it
alongside the rubric hashes it was frozen with. Re-deriving it from registry.json rationales
would risk this script and the freeze disagreeing about what "held out" means.

Usage:
    python tools/build_heldout_subset.py
    python tools/build_heldout_subset.py --arms bare,cat,rich --dry-run
"""
from __future__ import annotations
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRIN = ROOT / "data" / "corpus" / "v10"
FREEZE = ROOT / "paper" / "paperv4" / "FREEZE.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", default="bare,cat,rich")
    ap.add_argument("--suffix", default="_ho")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    freeze = json.loads(FREEZE.read_text())
    test = set(freeze["split"]["test"])
    # The freeze states the per-subtask counts it expects. Checking against them turns a
    # silent miscount -- a renamed anchor, an arm regenerated with a different sample set --
    # into a failure here rather than into a wrong denominator three stages downstream.
    want = freeze["split"]["test_anchor_prompts"]
    print(f"{len(test)} held-out anchors; expecting {want} = {sum(want.values())} prompts/arm")

    rc = 0
    for arm in a.arms.split(","):
        src = TRIN / f"samples_v10{arm}.jsonl"
        if not src.exists():
            print(f"  {arm}: MISSING {src.name}"); rc = 1; continue
        rows = [json.loads(l) for l in src.open() if l.strip()]
        ho = [r for r in rows if f'{r["app"]}@{r["system"]}' in test]
        got = dict(Counter(r["subtask"] for r in ho))
        ok = got == want
        dst = TRIN / f"samples_v10{arm}{a.suffix}.jsonl"
        print(f"  {arm:5} {len(rows):4} -> {len(ho):3}  {got}  {'ok' if ok else 'MISMATCH'}")
        if not ok:
            print(f"        expected {want}", file=sys.stderr)
            rc = 1
            continue
        if a.dry_run:
            continue
        with dst.open("w") as f:
            for r in ho:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"        -> {dst.name}")
    if rc:
        print("\nrefusing to proceed: the split does not match FREEZE.json", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
