#!/usr/bin/env python3
"""Derive the `restruct` arm: the constraint-driven rewrite of the Input-preparation prompt.

WHAT THIS IS. A reviewer proposed replacing the prompt's structure wholesale -- source-of-truth
declaration, syntax-as-hard-constraint, per-file requirements, a keyword-hallucination
prohibition with worked counter-examples, a demoted worked example, an internal validation
procedure, and a closing checklist. This builds that, generalised across all ten anchors.

IT BUNDLES EIGHT CHANGES AND CANNOT ATTRIBUTE A RESULT TO ANY ONE. That is inherent to the
request ("restructure the whole prompt") and is the right first test of whether the ceiling
moves at all, but a positive result would need decomposing before anyone could act on it.

DETERMINISTIC REBUILD, NOT REGENERATION. The generator runs at temperature 1.0, so asking it
for a restructured prompt returns a rewritten prompt whose wording noise is the size of the
effect. Instead the existing prompt is PARSED into its sections and re-emitted in the new
order with the new rule text. Every fact the model receives is byte-identical to the control's;
only the framing and the rules change. Section structure varies by anchor -- three have no
worked example, two have no Instructions/Output -- so every section is optional on read.

TWO OF THE EIGHT POINTS TARGET REAL DEFECTS, confirmed before building:
  * "Every file you write must contain the sections named under Input file format above"
    appears in 8 of 10 prompts and is genuinely ambiguous: the listed keys are .mdp keys, and
    a literal reading puts them in .gro and .top. Replaced by per-file requirements.
  * The .gro ask is close to impossible as posed. A ~34,000-atom solvated lysozyme system
    cannot be reconstructed from a one-line workload description, so the model chooses between
    admitting that and fabricating 34,000 coordinate lines. The rewrite makes the first choice
    explicit and legitimate.

WHAT IS DELIBERATELY LEFT OUT. The proposal also suggests pasting an ALLOWED_KEYWORDS catalog.
Two measurements in this repo say closing a list relocates invention rather than stopping it
(nekRS sections went 3 -> 4 violated in audit/promptfix_ab; audit/grammar_check records the
same pattern moving invention down to the keys). It belongs in its own arm, not riding inside
this one.

A PREDICTION, recorded before the run. The REQUIRED WORKFLOW section asks for more internal
reasoning. gpt-oss-120b answers with a 4096-token budget that its chain-of-thought shares
(benchmark/_run_base.py:65 excludes it from REASONING_MODELS while config.py:122 includes it),
and it already returns empty generations on the longer arms. Expect more empty generations here,
concentrated in that model.

Usage:
    python -m benchmark.arm_restruct --derive
    python -m benchmark.arm_restruct --verify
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

import yaml  # noqa: E402

from benchmark.generate import app_yaml, doc_urls  # noqa: E402

_FC = ROOT / "judge" / "skills" / "format_contracts.yaml"
CONTRACTS = (yaml.safe_load(_FC.read_text()) or {}).get("contracts", {}) if _FC.exists() else {}

# TRAILING TEXT AFTER THE HEADING IS PART OF THE HEADING LINE, not a reason to miss it.
# The generator writes `**Worked example** (real input for a DIFFERENT system - form only):`
# on some anchors. Requiring the line to END at the closing `**` meant that heading was not
# recognised at all, so its body was absorbed into the previous section and `sec["Worked
# example"]` came back empty -- silently dropping the one prompt section measured to matter
# (removing it costs 8 passes, p=0.009). Anything after the heading is captured and ignored.
SEC = re.compile(r"(?m)^(?:##[ \t]*(?P<a>[A-Za-z][^\n]{0,70})|"
                 r"\*\*(?P<b>[A-Za-z][^\n*]{0,44}?):?\*\*[ \t]*[^\n]*)$")

# Extensions that carry bulk numeric data a one-line workload description cannot specify.
# Used only to decide whether the coordinate clause applies, never to name a file.
BULK_DATA = {".gro", ".pdb", ".xyz", ".cif", ".re2", ".data", ".fasta", ".fa", ".inpcrd", ".rst"}


def pick(sec: dict, *names: str) -> str:
    """Body of the first section whose name matches, case- and prefix-insensitively.

    Exact-name lookup is what let a heading spelled `Worked Example` (capital E) and one
    carrying a parenthetical both miss. A section that exists and is not found is worse than
    one that is absent: the caller cannot tell the two apart and emits a prompt missing a
    block it believes it included.
    """
    low = {k.strip().lower(): v for k, v in sec.items()}
    for n in names:
        t = n.strip().lower()
        for k, v in low.items():
            if k == t or k.startswith(t):
                return v
    return ""


def sections(prompt: str) -> dict[str, str]:
    """{name: body}. Names are whatever this prompt used; all are optional."""
    ms = list(SEC.finditer(prompt))
    out = {}
    for i, m in enumerate(ms):
        name = (m.group("a") or m.group("b")).strip()
        end = ms[i + 1].start() if i + 1 < len(ms) else len(prompt)
        out[name] = prompt[m.end():end].strip()
    return out


def _style(prompt: str) -> str:
    return "##" if len(re.findall(r"(?m)^##\s+\w", prompt)) >= \
                   len(re.findall(r"(?m)^\*\*[A-Z][^\n*]{2,40}:?\*\*", prompt)) else "**"


def _h(title: str, style: str) -> str:
    return f"## {title}" if style == "##" else f"**{title}:**"


def _writable(sec: dict) -> list[str]:
    """Extensions the prompt tells the model to WRITE, read from its own text."""
    m = re.search(r"WRITE these[^\n:]*:([^\n]*)", sec.get("Required input files", ""))
    return re.findall(r"`([^`]+)`", m.group(1)) if m else []


# Imported, never redefined: audit.grammar_check is the single source for which formats treat
# `-` and `_` as one character. A local copy is how the judge and this file came to disagree.
from audit.grammar_check import SEPARATOR_INSENSITIVE  # noqa: E402


def _counter_example(app: str) -> str:
    """A concrete illustration of what "invented keyword" means, or the generic wording.

    DO NOT ILLUSTRATE WITH A FLIPPED SEPARATOR. The first version did: it took a real key and
    swapped `-` for `_`, producing "if the documentation spells a setting `cutoff-scheme`, do
    not write `cutoff_scheme`". That is FALSE for GROMACS, whose parser treats the two as one
    character -- `cutoff_scheme` is valid. The measured consequence: the judge flagged
    `comm_mode`, `lincs_order`, `constraint_algorithm` and seven more valid 2024 keys as
    invented in this arm, while the deterministic parser found only the two tokens that are
    genuinely absent (`ns_type`, `vdw_type`). Two of six `no_invented_keywords` regressions were
    this artifact, and the prompt had drawn the model's attention to separators to produce them.

    Teaching a model a false syntax rule and then grading it against that rule measures the
    prompt, not the model. Where the separator carries no meaning, say nothing specific.
    """
    if app in SEPARATOR_INSENSITIVE:
        return ("For example, do not coin a plausible-sounding name for a setting you cannot "
                "verify, and do not use a term from another application as a keyword here. "
                "Separator style (hyphen or underscore) is not what makes a keyword valid.")
    c = CONTRACTS.get(app) or {}
    for k in (c.get("expected") or []) + (c.get("mandatory") or []):
        if re.search(r"[-_]", str(k)):
            real = str(k)
            alt = real.replace("-", "_") if "-" in real else real.replace("_", "-")
            return (f"For example, if the documentation spells a setting `{real}`, do not "
                    f"write `{alt}` or any other variant of it, and do not coin a "
                    f"plausible-sounding name for a setting you cannot verify.")
    return ("For example, do not turn a natural-language description of a setting into a "
            "keyword, and do not coin a plausible-sounding name for one you cannot verify.")


def build(row: dict) -> str | None:
    p = row["prompt"]
    sec = sections(p)
    if not pick(sec, "Workload"):
        return None
    app, system = row["app"], row["system"]
    d = app_yaml(system, app) or {}
    name = d.get("name") or d.get("app") or app
    ver = str(d.get("version") or "").strip()
    vtag = f"{name} {ver}" if ver else name
    st = _style(p)
    urls = doc_urls(system, app)
    write = _writable(sec)
    bulk = [e for e in write if e.lower() in BULK_DATA]
    out: list[str] = []

    out.append(f"{_h('TASK', st)}\n"
               + (pick(sec, "Task") or f"Determine and construct all input files that {name} "
                                     f"requires to run the specified workload.")
               + "\n\nYour output will be evaluated by both deterministic syntax and consistency "
                 "checks and semantic scientific checks. A syntactically invalid file is "
                 "incorrect even if its intended meaning is reasonable.\n")

    truth = [f"For all {name} syntax, the authoritative source is {vtag}"
             + (" as documented at:" if urls else ".")]
    truth += [f"  {u}" for u in urls]
    truth.append("Do not infer syntax from memory, and do not carry syntax over from another "
                 "version of this application or from a different application.")
    if "Worked example" in sec or "Worked Example" in sec:
        truth.append("The worked example below is illustrative only. It is NOT an authoritative "
                     "keyword list. Where the example and the documented syntax for "
                     f"{vtag} disagree, follow the documentation.")
    out.append(f"{_h('SOURCE OF TRUTH', st)}\n" + "\n".join(truth) + "\n")

    out.append(f"{_h('WORKLOAD', st)}\n{pick(sec, 'Workload')}\n")

    # FILE REQUIREMENTS replaces the ambiguous "Every file ... must contain the sections named
    # under Input file format", whose listed keys belong to ONE of the files, not all of them.
    fr = []
    if pick(sec, "Required input files"):
        fr.append(pick(sec, "Required input files"))
    if pick(sec, "Input file format"):
        fr.append("\nThe requirements below apply to the file type each line names, and to that "
                  "file type only. Do not carry a requirement from one file type into another.\n"
                  + pick(sec, "Input file format"))
    if bulk:
        fr.append("\nBulk-data files (" + ", ".join(f"`{e}`" for e in bulk) + "): do NOT invent, "
                  "approximate or fabricate coordinates, atom positions, or any other bulk "
                  "numeric array the workload description does not supply. Write such a file "
                  "only if the information given is sufficient to construct its complete and "
                  "correct contents. Otherwise state plainly that it cannot be constructed from "
                  "the supplied information and identify it as a required external input. Never "
                  "generate placeholder or approximate records merely to satisfy a declared "
                  "count.")
    out.append(f"{_h('FILE REQUIREMENTS', st)}\n" + "\n".join(fr) + "\n")

    out.append(f"{_h('HARD SYNTAX RULES', st)}\n"
               f"1. Every keyword, section and directive must exist in {vtag}.\n"
               + ("2. Use the exact documented spelling. Hyphen and underscore are "
                  "interchangeable in this format, so either is correct for a key that "
                  "exists.\n" if app in SEPARATOR_INSENSITIVE else
                  "2. Use the exact documented spelling, including case, hyphens and "
                  "underscores.\n")
               + "3. Every value must be valid for the keyword it is assigned to.\n"
               "4. Never create a keyword by modifying, combining or pluralising another one.\n"
               "5. Never use a term from a different application as a keyword here.\n"
               f"6. Never use syntax from another version unless it is also valid in {vtag}.\n"
               "7. If you cannot verify that a keyword exists, OMIT IT. Omission is preferred "
               "to invention, and an omitted optional setting is not an error.\n"
               "8. Never fabricate the contents of a binary or runtime-generated file.\n"
               "9. Never use `...`, `TBD`, `omitted for brevity` or any similar placeholder in "
               "a file whose contents are required to be complete.\n"
               f"{_counter_example(app)}\n")

    out.append(f"{_h('CROSS-FILE CONSISTENCY', st)}\n"
               "Check before answering:\n"
               "- every count you declare equals the number of records you actually write\n"
               "- names referenced in one file are defined in another or named as external "
               "dependencies\n"
               "- numbering and units are consistent across files\n"
               "- the parameters you choose are compatible with the stated workload\n")

    ex = pick(sec, "Worked example")
    if ex:
        out.append(f"{_h('WORKED EXAMPLE', st)}\n"
                   "Provided ONLY to illustrate structural organisation. It is not an "
                   "authoritative keyword list, and its values describe a different system.\n"
                   f"{ex}\n")
    if pick(sec, "System context"):
        out.append(f"{_h('System context', st)}\n{pick(sec, 'System context')}\n")

    out.append(f"{_h('REQUIRED WORKFLOW', st)}\n"
               "Work through these internally before answering:\n"
               "1. Determine which files are required.\n"
               "2. Determine the parameters the workload implies.\n"
               f"3. Verify every keyword and section against {vtag} syntax.\n"
               "4. Remove anything whose existence or spelling you cannot verify.\n"
               "5. Check cross-file consistency and every declared count.\n"
               "6. Produce the final files.\n"
               "Do not output this reasoning. Output only the files and their explanations.\n")

    out.append(f"{_h('FINAL VALIDATION CHECKLIST', st)}\n"
               f"- every keyword and section is documented for {vtag}, with exact spelling\n"
               "- every value is valid for its keyword\n"
               "- no keyword was inferred from another, from another application, or from "
               "another version\n"
               "- every declared count matches the records actually written\n"
               "- no binary or runtime-generated file has fabricated contents\n"
               "- no ellipsis or placeholder stands in for required content\n"
               "If any check fails, fix the output before returning it.\n")

    tail = pick(sec, "Output") or ("For each required file, give its filename and its complete "
                                 "contents in a fenced code block, then one line explaining why "
                                 "it is needed.")
    out.append(f"{_h('OUTPUT', st)}\n{tail}\n"
               "For a required file that cannot be constructed from the supplied information, "
               "do not fabricate it: state exactly what information is missing and identify the "
               "file as an external input.\n")
    return "\n".join(out).rstrip() + "\n"


def derive(row: dict) -> dict:
    out = dict(row)
    if row.get("subtask") != SUBTASK:
        return out
    new = build(row)
    if not new:
        print(f"   WARNING unparsed, left as control: {row.get('app')}@{row.get('system')}",
              file=sys.stderr)
        return out
    out["prompt"], out["arm_sha"] = new, "restruct"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="samples_v8promptfix.jsonl")
    ap.add_argument("--dst", default="samples_v8restruct.jsonl")
    ap.add_argument("--derive", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    rows = [json.loads(l) for l in (TRIN / a.src).open()]

    if a.derive:
        out = [derive(r) for r in rows]
        (TRIN / a.dst).write_text("".join(json.dumps(r) + "\n" for r in out))
        n = sum(1 for s, d in zip(rows, out) if s["prompt"] != d["prompt"])
        print(f"wrote {a.dst}: {n} of {len(rows)} prompts rebuilt")
        for s, d in zip(rows, out):
            if s["prompt"] != d["prompt"]:
                print(f"   {s['app']+'@'+s['system']:<22}{len(s['prompt']):>5} -> "
                      f"{len(d['prompt']):>5} chars  ({len(d['prompt'])/len(s['prompt']):.2f}x)")
        return 0

    if a.verify:
        # NOT byte-reversible by construction -- this is a rebuild, not an insertion. What CAN
        # be checked is that no fact was dropped: every section body the control carried must
        # still appear in the rebuilt prompt.
        bad = 0
        for r in rows:
            if r.get("subtask") != SUBTASK:
                continue
            new = build(r)
            if not new:
                continue
            for nm, body in sections(r["prompt"]).items():
                if nm in ("Instructions",):
                    continue          # deliberately replaced by the rule sections
                core = body.strip()[:160]
                if core and core not in new:
                    bad += 1
                    print(f"  DROPPED {r['app']}@{r['system']} :: {nm}")
        print(f"content preservation: {bad} sections lost "
              f"(Instructions is replaced by design and not checked)")
        return 1 if bad else 0

    ap.error("pass --derive or --verify")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
