#!/usr/bin/env python3
"""Derive the `catalog` arm: restructure PLUS the complete allowed-keyword vocabulary.

THE PROPOSAL. Rather than "use only keywords you are certain exist" -- which rests on the
model's own confidence -- paste the vocabulary extracted from the application's documentation
and make it the authority. Then nothing is left to invent.

WHY THIS IS NOT THE EXPERIMENT ALREADY RUN AND LOST. Twice in this repo, closing a list moved
invention rather than stopping it: the nekRS `valid_sections` fix took no_invented_keywords
3 -> 4, and audit/grammar_check records that closing SECTIONS stopped 2 of 4 models inventing
sections while the other 2 moved the invention down to KEYS. Both closed ONE LEVEL of the
grammar. This closes the whole vocabulary, which is a different intervention and the specific
answer to that failure -- there is no lower level to move to.

ONLY THREE OF TEN ANCHORS CAN HAVE ONE, and that is a hard limit, not a scoping choice.
gromacs, qe and nekrs have a vendored upstream grammar with a recorded blob sha. The other
seven have only format_contracts' `mandatory` + `expected`, which is a MINIMUM a file must
contain, not the set of keys it MAY contain. Labelling that "ALLOWED" would forbid every valid
key outside it -- precisely the error that put a wrong nekRS section into format_contracts and
cost a false verdict. Those anchors get no catalog and are left byte-identical to restruct.

POWER, STATED BEFORE RUNNING. 10 reachable cells, 7 of which currently violate
no_invented_keywords under restruct. McNemar needs 6 one-directional flips, so the catalog must
fix nearly all of them to reach p<0.05. A partial fix will look like nothing.

A CONFOUND THAT WILL BE EASY TO MISREAD. Two of those 7 violations are judge errors, not model
errors: the judge flagged `comm_mode`, `lincs_order` and eight other VALID GROMACS 2024 keys as
invented because it does not know that GROMACS treats `-` and `_` as one character (the
deterministic parser, which does, found only `ns_type` and `vdw_type`). A catalog printed in
the documented hyphenated spelling may cause models to write hyphens and so stop tripping that
error. If this arm "works" on GROMACS, check whether it fixed invention or merely aligned the
model with a judge that is wrong -- those are different results and only one is worth shipping.

Usage:
    python -m benchmark.arm_catalog --derive
    python -m benchmark.arm_catalog --verify
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")
GRAM = ROOT / "data" / "grammars"
SUBTASK = "Input preparation"

import yaml  # noqa: E402

from audit.grammar_check import release_position  # noqa: E402
from benchmark.generate import app_yaml  # noqa: E402

WITH_GRAMMAR = ("gromacs", "qe", "nekrs")
# Insert after the SOURCE OF TRUTH section, whose authority claim the catalog completes.
ANCHOR = re.compile(r"(?m)^(?:##[ \t]*SOURCE OF TRUTH[ \t]*|\*\*SOURCE OF TRUTH:?\*\*)[ \t]*$")
NEXT = re.compile(r"(?m)^(?:##[ \t]*[A-Z]|\*\*[A-Z][^\n*]{2,60}?:?\*\*[^\n]{0,80}$)")


def releases_for(app: str, system: str) -> list[str]:
    f = GRAM / f"{app}_versions.yaml"
    if not f.exists():
        return []
    d = yaml.safe_load(f.read_text())
    rel = d.get("installed_versions_in_catalog") or []
    inst = (app_yaml(system, app) or {}).get("version")
    lo, hi, conf = release_position(app, inst)
    if lo is None or conf == "branch":
        return []
    return [str(x) for x in rel[lo:hi + 1]]


def catalog_text(app: str, system: str) -> str:
    """The allowed vocabulary for the installed release, or "".

    Where the catalog string spans a release SERIES the union is taken, so a key valid in any
    candidate release is permitted. Being permissive under uncertainty is the standing rule:
    a wrongly forbidden key is a fatal verdict on a correct answer.
    """
    names = releases_for(app, system)
    if not names:
        return ""
    d = yaml.safe_load((GRAM / f"{app}_versions.yaml").read_text())
    vers = d.get("versions") or {}
    ver_label = "/".join(names)

    if app == "gromacs":
        keys = sorted({k for n in names for k in (vers.get(n) or {}).get("flat_keys") or []})
        if not keys:
            return ""
        # COMMA-SEPARATED AND WRAPPED, not one key per line. A sorted one-per-line list puts
        # `iontype0-in-a` directly above `iontype0-in-b`, and the leak gate's `-A\s+\w+` pattern
        # (an account flag) matches the `-a` + newline + word that creates. A comma after the
        # key removes the whitespace that pattern needs, and the gate goes clean without
        # weakening it. Also saves ~300 newlines.
        return (f"ALLOWED_MDP_OPTIONS ({ver_label}) — the complete set. Any option not in this "
                f"list does not exist. Hyphen and underscore are interchangeable in .mdp, so a "
                f"key here may be written either way.\n"
                # break_on_hyphens MUST be off: it is True by default and split
                # `density-guided-simulation-gaussian-transform-...` across lines, corrupting
                # 28 of 310 keys into fragments the model would have read as the real spelling.
                # The --verify check caught it; a prompt full of half-keys would otherwise have
                # taught models to invent exactly the thing this arm exists to prevent.
                + textwrap.fill(", ".join(keys), width=100,
                                break_on_hyphens=False, break_long_words=False))

    if app == "qe":
        out = []
        for n in names:
            b = vers.get(n) or {}
            for nm, vs in sorted((b.get("namelists") or {}).items()):
                out.append(f"&{nm.upper()}: " + ", ".join(sorted(vs)))
            if b.get("cards"):
                out.append("CARDS: " + ", ".join(sorted(b["cards"])))
        return (f"ALLOWED_PWSCF_INPUT ({ver_label}) — the complete set of namelist variables and "
                f"cards. Anything not listed does not exist.\n" + "\n".join(out)) if out else ""

    if app == "nekrs":
        g = yaml.safe_load((GRAM / "nekrs_par.yaml").read_text())
        lines = [f"[{s}]: " + (", ".join(sorted(ks)) if ks else "(keys not enumerated upstream)")
                 for s, ks in sorted((g.get("sections") or {}).items())]
        if g.get("common_field_keys"):
            lines.append("COMMON to every field section: "
                         + ", ".join(sorted(g["common_field_keys"])))
        if g.get("toplevel_keys"):
            lines.append("Outside any section: " + ", ".join(sorted(g["toplevel_keys"])))
        return (f"ALLOWED_PAR_SYNTAX ({ver_label}) — the complete set of sections and their "
                f"keys. Anything not listed does not exist.\n" + "\n".join(lines))
    return ""


def derive(row: dict) -> dict:
    out = dict(row)
    if row.get("subtask") != SUBTASK or row.get("app") not in WITH_GRAMMAR:
        return out
    cat = catalog_text(row["app"], row["system"])
    if not cat:
        return out
    p = row["prompt"]
    m = ANCHOR.search(p)
    if not m:
        print(f"   WARNING no SOURCE OF TRUTH section: {row['app']}@{row['system']}",
              file=sys.stderr)
        return out
    rest = p[m.end():]
    n = NEXT.search(rest)
    at = m.end() + (n.start() if n else len(rest))
    # Insert WITHOUT touching surrounding whitespace. An earlier version rstrip()ed the head
    # and lstrip()ed the tail, which reads the same but is not byte-reversible -- and
    # reversibility is the property that proves the arms differ only by the inserted block.
    out["prompt"] = p[:at] + cat + "\n\n" + p[at:]
    out["arm_sha"] = "catalog"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="samples_v8restruct.jsonl")
    ap.add_argument("--dst", default="samples_v8catalog.jsonl")
    ap.add_argument("--derive", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    rows = [json.loads(l) for l in (TRIN / a.src).open()]

    if a.derive:
        out = [derive(r) for r in rows]
        (TRIN / a.dst).write_text("".join(json.dumps(r) + "\n" for r in out))
        n = sum(1 for s, d in zip(rows, out) if s["prompt"] != d["prompt"])
        print(f"wrote {a.dst}: {n} of {len(rows)} prompts gained a catalog")
        for s, d in zip(rows, out):
            if s["prompt"] != d["prompt"]:
                print(f"   {s['app']+'@'+s['system']:<22}{len(s['prompt']):>5} -> "
                      f"{len(d['prompt']):>6}  (+{len(d['prompt'])-len(s['prompt'])})")
        for s in rows:
            if s.get("subtask") == SUBTASK and s["prompt"] == derive(s)["prompt"]:
                why = ("no vendored grammar" if s["app"] not in WITH_GRAMMAR
                       else "release could not be resolved")
                print(f"   {s['app']+'@'+s['system']:<22}UNTREATED — {why}")
        return 0

    if a.verify:
        bad = 0
        for r in rows:
            d = derive(r)
            if d["prompt"] == r["prompt"]:
                continue
            cat = catalog_text(r["app"], r["system"])
            # 1. reversible: removing the inserted block returns the source byte-for-byte
            back = d["prompt"].replace(cat + "\n\n", "", 1)
            if back != r["prompt"]:
                bad += 1
                print(f"  NOT REVERSIBLE: {r['app']}@{r['system']}")
            # 2. every token the checker would accept is actually offered to the model, or the
            #    prompt forbids syntax the grader permits -- a trap, not a constraint.
            from audit.grammar_check import version_keys, _sep
            vk = version_keys(r["app"], (app_yaml(r["system"], r["app"]) or {}).get("version"),
                              "flat_keys")
            if vk:
                low = _sep(cat)
                missing = [k for k in vk if _sep(k) not in low]
                if missing:
                    bad += 1
                    print(f"  CATALOG OMITS KEYS THE CHECKER ACCEPTS: {r['app']} "
                          f"{len(missing)} e.g. {missing[:5]}")
        print(f"catalog consistent with the checker: {bad} problems")
        return 1 if bad else 0

    ap.error("pass --derive or --verify")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
