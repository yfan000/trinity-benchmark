#!/usr/bin/env python3
"""Derive the Target-Environment arms: tell the model which release it is writing for.

WHY. `INP.common.no_invented_keywords` is FATAL and is decided against the installed release.
9 of the 10 Input-prep prompts name no version anywhere, and `grading_key` returns {} for this
subtask so the JUDGE is given none either. Model and judge were each picking a release from
pre-training, and the verdict was whether two independent guesses happened to agree. `ns_type`
is the worked case: 2018-era syntax on a 2024 install.

TWO ARMS, BECAUSE THE BLOCK DOES TWO DIFFERENT KINDS OF THING.

    targetenv     Application / Required version / HPC system, plus version-pinned docs.
                  Supplies FACTS. Against the control this prices the facts.
    targetenvabs  targetenv plus "explicitly state the uncertainty rather than inventing a
                  version-specific command or option". Imposes a BEHAVIOUR. Against targetenv,
                  on identical facts, this prices the clause alone.

Run as one block the two are unattributable, and the clause is the half with history:
task_spec.py:313-321 records a v3 instruction of this shape regressing hard -- telling a model
to ground every claim taught it that a sparse entry disqualified an application, and
wrong-application picks went 2/30 -> 6/28. `correct_application` is a guard rail here, not a
secondary metric.

EXPECTED EFFECT, SMALL AND STATED UP FRONT. Of 140 grammar findings across bare+base+rich, 130
are `absent` (in no release we hold -- mostly transcription damage), 8 are `removed` (all one
token, GROMACS ns_type) and 2 are `version_sensitive`. Only 10 of 140 are findings a version
statement could bear on. Models here also have no tools and cannot fetch the URLs, so the docs
pointer can only anchor which release's documentation to recall -- a cue, not a lookup.

THE BASE MATTERS, AND THE OBVIOUS BASE IS WRONG. Deriving from `samples_v8rich.jsonl` -- the
frozen corpus -- produces a prompt that states "Required version: NekRS next" above "Usually
present, not required: [MESH], [PRESSURE], [VELOCITY]", sections that release removed. rich was
frozen before format_contracts.yaml dropped them. Handing a model a version AND section names
that version does not have is worse than saying nothing. So the default source is
`samples_v8promptfix.jsonl`, and `check_coherence()` refuses to write a contradiction.

Both edits are byte-reversible: one inserted block, removed by `undo()`.

Usage:
    python -m benchmark.arm_version --arm targetenv    --derive
    python -m benchmark.arm_version --arm targetenvabs --derive
    python -m benchmark.arm_version --arm targetenv    --verify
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

from audit.grammar_check import token_status  # noqa: E402
from benchmark.arm import _section, heading_style  # noqa: E402
from benchmark.generate import app_yaml, target_environment  # noqa: E402

ARMS = {"targetenv": False, "targetenvabs": True}   # arm -> abstention clause included

# Matches either heading style the generator emits: "## System context" or "**System context:**".
HEAD = re.compile(r"(?m)^(?:##[ \t]*System context[ \t]*|\*\*System context:\*\*)$")

# Spellings elsewhere in the prompt that a stated version may contradict. Driven by the vendored
# removal map; this list only says where to look.
SUSPECT_SECTIONS = {"nekrs": ["PRESSURE", "VELOCITY", "TEMPERATURE", "SCALAR01", "SCALAR02"]}


def block_for(row: dict, abstention: bool) -> str:
    """The rendered section, in the prompt's own heading style, or "".

    A SIBLING SECTION, NOT A NESTED ONE. v1 spliced the body inside "## System context" and
    carried its own "Requirements" sub-heading, which landed two lines above the prompt's real
    "## Instructions". Measured outcome: zero uncertainty statements in 40 answers of the
    abstention arm, and fewer version mentions than the untreated control — the models did not
    read it, while violations still rose 68 -> 75 -> 85. A competing instruction header is a
    more specific explanation for that than "extra text distracts", so the block now gets its
    own heading at the same level as the sections around it.
    """
    body = target_environment(row.get("system", ""), row.get("app", ""),
                              subtask=row.get("subtask", SUBTASK), abstention=abstention)
    if not body:
        return ""
    return _section("Target Environment", body, heading_style(row["prompt"]))


def check_coherence(row: dict, prompt: str) -> list[str]:
    """Spellings the prompt still asserts that the inserted version says were removed.

    Uses `token_status`, inheriting its caution: a branch name resolves to "unsure" and is
    reported, not treated as proof. Reported either way -- a prompt that MIGHT contradict itself
    is not something to ship silently.
    """
    app = row.get("app", "")
    bad = []
    for sec in SUSPECT_SECTIONS.get(app, []):
        if f"[{sec}]" not in prompt:
            continue
        st = token_status(app, sec, (app_yaml(row.get("system", ""), app) or {}).get("version"))
        if st in ("removed_here", "unsure"):
            bad.append(f"[{sec}] ({st})")
    return bad


def derive(row: dict, abstention: bool) -> dict:
    out = dict(row)
    if row.get("subtask") != SUBTASK:
        return out
    blk = block_for(row, abstention)
    if not blk:
        return out                      # catalog records no version (hpl@crux) — say nothing
    p = row["prompt"]
    m = HEAD.search(p)
    if not m:
        print(f"   WARNING no System context section: {row.get('app')}@{row.get('system')}",
              file=sys.stderr)
        return out
    at = m.start()                      # BEFORE the heading, so the block is a sibling of it
    out["prompt"] = p[:at] + blk + p[at:]
    out["arm_sha"] = "targetenvabs" if abstention else "targetenv"
    return out


def undo(p: str, blk: str) -> str:
    return p.replace(blk, "", 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=sorted(ARMS), required=True)
    ap.add_argument("--src", default="samples_v8promptfix.jsonl",
                    help="base to splice into; MUST have the repaired nekRS contract "
                         "(see THE BASE MATTERS in this file's docstring)")
    ap.add_argument("--dst", default=None, help="default: samples_v8<arm>.jsonl")
    ap.add_argument("--derive", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--allow-incoherent", action="store_true",
                    help="write anyway when a prompt contradicts the version inserted into it")
    a = ap.parse_args()
    abst = ARMS[a.arm]
    dst = a.dst or f"samples_v8{a.arm}.jsonl"
    rows = [json.loads(l) for l in (TRIN / a.src).open()]

    if a.derive:
        out = [derive(r, abst) for r in rows]
        problems = [(r, bad) for r, d in zip(rows, out)
                    if d["prompt"] != r["prompt"] and (bad := check_coherence(r, d["prompt"]))]
        for r, bad in problems:
            print(f"   INCOHERENT {r['app']}@{r['system']}: states the installed version but "
                  f"the prompt still lists {', '.join(bad)}", file=sys.stderr)
        if problems and not a.allow_incoherent:
            print(f"\nrefusing to write {dst}: {len(problems)} prompt(s) would contradict the "
                  f"version inserted into them.\nUse a base whose contract is repaired, or pass "
                  f"--allow-incoherent if that is genuinely intended.", file=sys.stderr)
            return 1
        (TRIN / dst).write_text("".join(json.dumps(r) + "\n" for r in out))
        n = sum(1 for s, d in zip(rows, out) if s["prompt"] != d["prompt"])
        print(f"wrote {dst} from {a.src} [arm={a.arm}, abstention={abst}]: "
              f"{n} of {len(rows)} prompts changed")
        for s, d in zip(rows, out):
            if s["prompt"] != d["prompt"]:
                grew = len(d["prompt"]) - len(s["prompt"])
                print(f"   {s['app']+'@'+s['system']:<22}+{grew} chars")
        for s in rows:
            if s.get("subtask") == SUBTASK and not block_for(s, abst):
                print(f"   {s['app']+'@'+s['system']:<22}UNTREATED — catalog records no version")
        return 0

    if a.verify:
        bad = 0
        for r in rows:
            d = derive(r, abst)
            if d["prompt"] == r["prompt"]:
                continue
            if undo(d["prompt"], block_for(r, abst)) != r["prompt"]:
                bad += 1
                print(f"  NOT REVERSIBLE: {r.get('app')}@{r.get('system')}")
        print(f"round-trip [{a.arm}]: {bad} failures")
        return 1 if bad else 0

    ap.error("pass --derive or --verify")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
