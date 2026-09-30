#!/usr/bin/env python3
"""Derive an Input-preparation arm carrying the three prompt fixes, to measure them.

Seven prompt changes were made and never used to generate anything. Three of the seven cannot
be measured as interventions and are excluded here, with reasons, rather than counted:

  Frontier app/version fallback   moot — those anchors were removed from the benchmark
  site.py dead examples path      restores parity with v8, which already HAS its examples
                                  (generated before the reorg broke the path). Regenerating
                                  confirms no regression; it cannot show an improvement.
  Frontier anchors removed        a change of scope, not of prompt. 39 -> 36 anchors.

A fourth, the contract clause on Software selection, was already measured as the v9 `contract`
arm: no_vague_performance_claims 61/78 -> 74/78, p=0.0002.

That leaves three, all Input preparation, all derivable from the frozen rich prompts by text
transformation — which is how `arm.py` and `arm_capability.py` do it, and for the same reason:
the generator runs at temperature 1.0, so regenerating returns a rewritten prompt rather than
the same prompt plus a change, and the rewriting noise is the size of the effect.

  scaffold   the elision marker moves OUT of the example block  (5 of 10 anchors, 20 cells)
  sections   nekRS gains the closed list of valid sections      (1 anchor, 4 cells)
  contract   nekRS loses [PRESSURE]/[VELOCITY], which are the
             pre-v24 spelling and wrong for the installed build (1 anchor, 4 cells)

ONE APPROXIMATION, stated because it bounds what this can show. The real scaffold fix changes
`prompt.py`, i.e. what the GENERATOR is told, so the sample it produces is not exactly what
splicing produces here. This removes the marker and appends the note a fixed generator would
have asked for. It is the closest derivable form, not the identical one.

Usage:
    python -m benchmark.arm_promptfix --derive
    python -m benchmark.arm_promptfix --verify
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")
SUBTASK = "Input preparation"

ELISION = re.compile(r"(?m)^[ \t]*\[\.\.\.\s*\d+\s*more lines of this file omitted[^\]]*\]\s*\n?")
NOTE = ("\nThe worked example above was shortened for prompt length. That shortening is an "
        "artifact of the example, not a style to copy: the files you write must be complete, "
        "with no ellipsis or 'omitted for brevity' placeholder.\n")
SECTIONS = ("\nComplete set of sections this format defines — there are NO others, and a section "
            "not in this list does not exist: [OCCA], [GENERAL], [NEKNEK], [PROBLEMTYPE], [MESH], "
            "[GEOM], [FLUID PRESSURE], [FLUID VELOCITY], [SCALAR], [SCALAR <name>], "
            "[<field> BOOMERAMG], [CVODE], [ELLIPTIC <field>]. Include ONLY the ones this case "
            "actually requires; the list is what is permitted, not what is expected.")
STALE = "Usually present, not required: [MESH], [PRESSURE], [VELOCITY]"
FIXED = "Usually present, not required: [MESH]"


def derive(row: dict) -> dict:
    out = dict(row)
    if row.get("subtask") != SUBTASK:
        return out
    p = row["prompt"]
    if ELISION.search(p):                       # scaffold: marker out, note in
        p = ELISION.sub("", p) + NOTE
    if STALE in p:                              # contract: drop the pre-v24 spelling
        p = p.replace(STALE, FIXED, 1)
    if row.get("app") == "nekrs" and FIXED in p:   # sections: closed list
        p = p.replace(FIXED, FIXED + SECTIONS, 1)
    out["prompt"], out["arm_sha"] = p, "promptfix"
    return out


def undo(p: str) -> str:
    """Inverse, for --verify. Order is the reverse of derive()."""
    p = p.replace(FIXED + SECTIONS, FIXED, 1)
    p = p.replace(FIXED, STALE, 1) if FIXED in p and STALE not in p else p
    return p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="samples_v8rich.jsonl")
    ap.add_argument("--dst", default="samples_v8promptfix.jsonl")
    ap.add_argument("--derive", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    rows = [json.loads(l) for l in (TRIN / a.src).open()]

    if a.derive:
        out = [derive(r) for r in rows]
        (TRIN / a.dst).write_text("".join(json.dumps(r) + "\n" for r in out))
        n = sum(1 for s, d in zip(rows, out) if s["prompt"] != d["prompt"])
        print(f"wrote {a.dst}: {n} of {len(rows)} prompts changed")
        for s, d in zip(rows, out):
            if s["prompt"] != d["prompt"]:
                bits = [k for k, c in (("scaffold", ELISION.search(s["prompt"])),
                                       ("contract", STALE in s["prompt"]),
                                       ("sections", s.get("app") == "nekrs")) if c]
                print(f"   {s['app']+'@'+s['system']:<22}{', '.join(bits)}")
        return 0

    if a.verify:
        # The scaffold edit is a deletion plus an append and is NOT byte-reversible; the other
        # two are. Verify what can be verified and say plainly what cannot.
        bad = rev = 0
        for r in rows:
            d = derive(r)
            if d["prompt"] == r["prompt"]:
                continue
            if ELISION.search(r["prompt"]):
                rev += 1                        # scaffold present: reversibility not claimed
            elif undo(d["prompt"]) != r["prompt"]:
                bad += 1
                print(f"  NOT REVERSIBLE: {r.get('app')}@{r.get('system')}")
        print(f"reversible where claimed: {bad} failures; "
              f"{rev} rows carry the non-reversible scaffold edit (by design)")
        return 1 if bad else 0

    ap.error("pass --derive or --verify")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
