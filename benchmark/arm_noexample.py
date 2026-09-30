#!/usr/bin/env python3
"""Derive the `noexample` arm: the Input-prep prompt with its worked example REMOVED.

WHY AN ABLATION AND NOT AN EXISTING CONTRAST. The worked example is 37% of the Input-prep
prompt, and nothing in the frozen corpus isolates it:

  * bare -> base adds the worked example, but bundles it with "Required input files" AND
    restores context across every other subtask too. Measured: Input prep improved 26/8 cells
    (mean +1.25 violations, p=0.00038) while the three subtasks that get NO worked example
    improved MORE (89/3, mean +1.62, p=2.5e-16). So that contrast prices the deletion arm, not
    the example.
  * All ten anchors carry an example in base and rich, so there is no no-example stratum to
    compare against. (An earlier count of "7 of 10" was a regex artifact: three anchors write
    the heading as `**Worked example** (real input for a DIFFERENT system - form only):`, with
    trailing text the pattern required to be absent.)

Removing it is therefore the only way to price it. This arm is `promptfix` minus the example
section, everything else byte-identical, so the contrast is exactly the example's contribution.

WHY THE ANSWER IS NOT OBVIOUS IN EITHER DIRECTION. The example demonstrates block names and
keyword spellings that no other part of the prompt supplies, which should reduce invented
syntax. But this repo has twice charged models for following it: r28 retired
`INP.common.not_copied_from_example` with the note that "we added [worked examples] to help,
then charged models for following them", and the scaffold elision marker inside the example
body was copied into deliverables and scored as truncation. A prompt section that is 37% of
the text and has caused two rubric defects deserves a measurement rather than an assumption.

THE HEADING VARIES and the removal must not take the next section with it. Three anchors put
descriptive text after the heading, and the following section may be `##`-style or `**`-style.
`--verify` asserts that every OTHER section survives byte-identical and that the example is
gone, which is what makes the contrast clean.

Usage:
    python -m benchmark.arm_noexample --derive
    python -m benchmark.arm_noexample --verify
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

# The heading, in every spelling the generator emits, including trailing descriptive text.
HEAD = re.compile(r"(?mi)^(?:##[ \t]*worked example\b[^\n]*|\*\*worked example\*\*[^\n]*|"
                  r"\*\*worked example[^\n]*\*\*[^\n]*)$")
# The start of whatever section comes next. Must match both heading styles, and must NOT match
# a bold run inside the example body, so it requires the line to be a heading on its own.
NEXT = re.compile(r"(?m)^(?:##[ \t]*[A-Za-z]|\*\*[A-Z][^\n*]{2,60}?:?\*\*[^\n]{0,80}$)")


def split_example(p: str) -> tuple[str, str, str] | None:
    """(before, example_block, after) or None when there is no worked example."""
    m = HEAD.search(p)
    if not m:
        return None
    rest = p[m.end():]
    n = NEXT.search(rest)
    end = m.end() + (n.start() if n else len(rest))
    return p[:m.start()], p[m.start():end], p[end:]


# Lines elsewhere in the prompt that TALK ABOUT the example. Removing the section without
# these leaves instructions referring to something that is no longer there -- every prompt
# keeps "(c) Treat the worked example above as a demonstration of FORM ONLY", and five keep
# "The worked example above was shortened for prompt length". That is not the no-example
# condition, it is a broken prompt, and it would confound the contrast with confusion rather
# than measure the example's contribution.
#
# Both are ABOUT the example and are moot without it: (c) is a guard against copying it, and
# the shortening note explains an artifact of it. Removing them is part of the ablation, not
# an extra change. The lettering gap left in (a)/(b)/(d) is deliberate -- renumbering would
# rewrite lines the control also has, and a gap is far less confusing to a reader than a
# pointer to a missing section.
REFERS = re.compile(r"(?im)^.*\bworked example\b.*$\n?")


def derive(row: dict) -> dict:
    out = dict(row)
    if row.get("subtask") != SUBTASK:
        return out
    parts = split_example(row["prompt"])
    if not parts:
        print(f"   WARNING no worked example to remove: {row.get('app')}@{row.get('system')}",
              file=sys.stderr)
        return out
    before, _ex, after = parts
    p = (before.rstrip() + "\n\n" + after.lstrip()).strip() + "\n"
    p = REFERS.sub("", p)
    out["prompt"] = re.sub(r"\n{3,}", "\n\n", p).strip() + "\n"
    out["arm_sha"] = "noexample"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="samples_v8promptfix.jsonl")
    ap.add_argument("--dst", default="samples_v8noexample.jsonl")
    ap.add_argument("--derive", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    rows = [json.loads(l) for l in (TRIN / a.src).open()]

    if a.derive:
        out = [derive(r) for r in rows]
        (TRIN / a.dst).write_text("".join(json.dumps(r) + "\n" for r in out))
        n = sum(1 for s, d in zip(rows, out) if s["prompt"] != d["prompt"])
        print(f"wrote {a.dst}: {n} of {len(rows)} prompts had their example removed")
        for s, d in zip(rows, out):
            if s["prompt"] != d["prompt"]:
                cut = len(s["prompt"]) - len(d["prompt"])
                print(f"   {s['app']+'@'+s['system']:<22}{len(s['prompt']):>5} -> "
                      f"{len(d['prompt']):>5}  (-{cut}, {100*cut/len(s['prompt']):.0f}%)")
        return 0

    if a.verify:
        bad = 0
        for r in rows:
            if r.get("subtask") != SUBTASK:
                continue
            parts = split_example(r["prompt"])
            if not parts:
                continue
            before, ex, after = parts
            d = derive(r)["prompt"]
            tag = f"{r['app']}@{r['system']}"
            # 1. the example section is gone, and so is every reference to it
            if HEAD.search(d) or re.search(r"(?i)\bworked example\b", d):
                bad += 1
                print(f"  EXAMPLE OR REFERENCE SURVIVES: {tag}")
            # 2. nothing ELSE went with it. Lines that mention the example are expected to be
            #    gone, so they are excluded from this check rather than counted as losses.
            for chunk in (before, after):
                for line in [l for l in chunk.splitlines()
                             if len(l.strip()) > 25 and "worked example" not in l.lower()][:40]:
                    if line not in d:
                        bad += 1
                        print(f"  LOST LINE: {tag} :: {line.strip()[:70]}")
                        break
            # 3. the cut is the example plus its references, and nothing more
            refs = sum(len(m.group(0)) for m in REFERS.finditer(before + after))
            over = (len(r["prompt"]) - len(d)) - len(ex) - refs
            if over > 40:
                bad += 1
                print(f"  CUT TOO LARGE: {tag} removed {len(r['prompt'])-len(d)} chars, "
                      f"example {len(ex)} + references {refs} = {len(ex)+refs}")
        print(f"ablation is surgical: {bad} problems")
        return 1 if bad else 0

    ap.error("pass --derive or --verify")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
