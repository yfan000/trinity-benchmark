#!/usr/bin/env python3
"""Derive the unaugmented prompt arms by deletion, and prove the deletion is reversible.

WHY THIS EXISTS. Every published number comes from a prompt that already hands the model most of
the facility knowledge the task is about: Software selection supplies the installed-software list
(1-of-21 multiple choice, the answer always in it), Resource selection supplies the queue table,
Input preparation the required-file list and a worked deck, Batch the module lines and site
conventions. Both existing arms sit at the augmented end, so nothing measures how much of the
score is the model and how much is our prompt. These arms are the missing control:

    bare   task + workload + output contract, and only instructions that stand alone
    cat    bare + the catalog facts and the instructions that reference them, no worked example
    base   cat + worked examples                                            (exists)
    rich   base + format contracts, setup/run commands, scaling notes       (exists)

bare -> cat prices injected knowledge; cat -> base prices few-shot examples.

WHY DELETION AND NOT REGENERATION. Asking the sample generator for a leaner prompt rewrites every
sentence, and two runs of byte-identical prompts already move a 10-sample cell by ~3 points. That
noise would swamp the effect. Deletion keeps the arms paired item-for-item, exactly as
`benchmark/arm.py` does in the insertion direction.

WHY NOT `strip_catalog()` OR STRING SUBTRACTION. Two traps, both measured:

  - The delivered prompt is written by the sample generator at temperature 1.0, so the blocks are
    TRANSCRIBED, not pasted. `_input_spec()`'s text appears verbatim on 1 of 5 lines in most rows;
    `machine_spec()` as low as 1 of 7. Anything built on `prompt.replace(source_block, "")` is a
    no-op on most of the corpus. We therefore cut spans found in the DELIVERED text.
  - `generate.strip_catalog()` ends its skip only on an exact heading match, so an inline
    `Instructions: Consult the...` never terminates it: run over this corpus it destroys
    Instructions and Output on 10 of 10 Software-selection rows and cuts nothing at all from
    Resource selection. It is for leak-checking, not for building an arm.

Usage:
    python -m benchmark.strip --derive                 # writes samples_v8bare / samples_v8cat
    python -m benchmark.strip --verify                 # rebuilds base from each arm + manifest
    python -m benchmark.strip --show bare hpl crux     # read one stripped prompt
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark.arm_restruct import BULK_LEAD  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")
# Corpus-version prefix follows $TRINITY_CORPUS, like the directory. Hardcoding "v8" here
# made this tool read v8 filenames out of whatever directory it was pointed at.
_CV = __import__("os").environ.get("TRINITY_CORPUS", "v8")
# WHICH ARM AN ARM IS STRIPPED FROM IS PART OF THE EXPERIMENT, not an implementation detail.
# `cat` is derived from `rich`, not `base`, so that `cat -> rich` isolates the worked example
# with the contract layer held constant in both. Derived from `base` instead, that rung would
# bundle the example together with the contract on Input preparation -- the thinnest and most
# delicate measurement in the ladder. The contract is instead absorbed into `bare -> cat`,
# where the catalog effect is large enough that it cannot change the sign.
SRC = TRIN / f"samples_{_CV}base.jsonl"

# Heading names the generator emits, in the three styles it uses: "## Name", "**Name:**", "Name:".
# Matching is on the normalised head of a line, prefix-wise, because it also produces
# "### Worked Example (different application - do NOT copy its resource numbers)".
HEADS = ["task", "workload", "installed software", "required input files", "worked example",
         "target system", "build defaults", "software environment", "scheduler conventions",
         "instructions", "output",
         # Restructured Input-prep skeleton (arm_restruct.build, now applied at generation
         # time). "file requirements" holds what "required input files" used to; the rest are
         # listed so a heading is recognised as a BOUNDARY even though nothing cuts it.
         "file requirements", "source of truth", "hard syntax rules", "scope",
         "cross-file consistency", "required workflow", "final validation checklist",
         "system context"]

# What each arm removes. Everything not listed is kept, including the workload (it IS the grading
# key: INP.common.values_match_physical_system has source "prompt"), the carry-forward of earlier
# stages (pipeline plumbing, not catalog augmentation), the charge account and the scheduler name
# (withholding either measured one recall fact and drowned out the subtask).
STRIP = {
    "bare": {
        "Software selection":  ["installed software"],
        "Input preparation":   ["required input files", "worked example"],
        "Resource selection":  ["target system", "build defaults"],
        "Batch job creation":  ["software environment", "scheduler conventions", "worked example"],
    },
    "cat": {                       # catalog facts stay; only the demonstration goes
        "Software selection":  [],
        "Input preparation":   ["worked example"],
        "Resource selection":  [],
        "Batch job creation":  ["worked example"],
    },
}

# Each removable topic carries the phrases that REFER to it. Scoping matters: in the `cat` arm the
# queue table is still there, so "go through the supplied queue table" is a valid instruction, not
# a dangling one. Only references to material THIS arm removed may be dropped or flagged.
TOPIC_REFS = {
    "installed software":     r"software catalog|installed software|the (?:list|catalog) above",
    "worked example":         r"worked example|example (?:deck|script)|the example above",
    # NB "the system's queue policy" is deliberately NOT here: the lead instruction says to use
    # the queue policy, which is the task, not a pointer at a block we deleted.
    "target system":          r"queue table|machine specification|hardware (?:above|supplied)",
    "build defaults":         r"build defaults|application defaults|scaling (?:guidance|notes)"
                              r"|ranks-per-node .{0,30} suppl",
    "software environment":   r"module (?:and export )?lines|launch command suppl|exact module"
                              r"|the supplied modules|software environment .{0,20}(?:above|given)",
    "scheduler conventions":  r"site conventions|scheduler conventions",
}
# "...when none is supplied" is not a reference to supplied material.
NOT_REFERENTIAL = re.compile(r"(?i)when\s+none\s+is\s+suppl|if\s+none\s+is\s+suppl|none\s+supplied")


# Topics whose instruction references are REWRITTEN, never deleted — deleting them would remove
# the task statement itself. Software selection's entire instruction is "Consult the system's
# software catalog and identify...", so the clause dropper must keep its hands off it.
REWRITE_ONLY = {"installed software"}


def ref_pattern(topics) -> re.Pattern | None:
    """One regex matching a reference to any of the topics this arm removed."""
    pats = [TOPIC_REFS[t] for t in topics if t in TOPIC_REFS]
    return re.compile("(?i)" + "|".join(f"(?:{p})" for p in pats)) if pats else None


# Software selection's instruction says "Consult the system's software catalog", which dangles once
# the catalog is gone. This is the one edit that is not a deletion, and it is recorded as such.
REWRITE = [("installed software", re.compile(r"(?i)consult the system's software catalog and identify"),
            "Identify"),
           ("installed software", re.compile(r"(?i)consult the software catalog and identify"),
            "Identify"),
           # Resource selection's step 3 says "Choose from what survives" -- survives the
           # elimination in step 2, which is the one step that reads the supplied queue table
           # and is therefore the one step this arm drops. The instruction is still wanted
           # (the bare arm must recall the limits instead of being handed them); only the
           # back-reference to the deleted step has to go.
           ("target system", re.compile(r"Choose from what survives, and state"),
            "Choose a queue, and state")]


def head_of(line: str) -> str:
    """Normalised heading text of a line, or '' if the line is not a heading.

    A HEADING NEEDS MARKUP OR A COLON. The generator writes three forms — `## Name`,
    `**Name:**`, `Name:` — and none of them is a bare word followed by arguments. Accepting
    that fourth shape meant NWChem's own `task dft gradient` and PyTorch's
    `output = self.model(source)`, both INSIDE worked examples, were read as section headings.
    The worked example then "ended" at that line, so the bare arm cut a few hundred characters
    and left the rest of the example in place — an arm that was not bare, on the subtask whose
    bare-vs-rich contrast is the measurement.
    """
    s = line.strip()
    if not s:
        return ""
    marked = s.startswith("#") or s.startswith("**")
    s = re.sub(r"^#+\s*", "", s)
    s = re.sub(r"^\*\*\s*", "", s)
    s = re.sub(r"\*\*\s*$", "", s)
    name, colon, _ = s.partition(":")
    if not marked and not colon:
        return ""
    low = name.strip().rstrip("*").strip().lower()
    for h in HEADS:
        if low == h or low.startswith(h + " ") or low.startswith(h + "("):
            return h
    return ""


def sections(prompt: str) -> list[tuple[str, int, int]]:
    """(name, start, end) character spans, in order. A section runs to the next heading.

    Lines inside a fenced block are never headings: a worked example is free to contain
    anything, including a line that reads exactly like one of ours.
    """
    fenced = fenced_spans(prompt)
    inside = lambda p: any(a <= p < b for a, b in fenced)
    lines, pos, marks = prompt.splitlines(keepends=True), 0, []
    for ln in lines:
        h = head_of(ln)
        if h and not inside(pos):
            marks.append((h, pos))
        pos += len(ln)
    out = []
    for i, (h, start) in enumerate(marks):
        end = marks[i + 1][1] if i + 1 < len(marks) else len(prompt)
        out.append((h, start, end))
    return out


def fenced_spans(prompt: str) -> list[tuple[int, int]]:
    """Spans of ``` fenced blocks, used to find worked examples that carry no heading."""
    out, open_at = [], None
    pos = 0
    for ln in prompt.splitlines(keepends=True):
        if ln.lstrip().startswith("```"):
            if open_at is None:
                open_at = pos
            else:
                out.append((open_at, pos + len(ln)))
                open_at = None
        pos += len(ln)
    return out


# Enumerated instruction items, in the two forms the generator writes: `(a)` and `1.`. Only the
# first was matched, which is how a numbered list came to be treated as one indivisible clause.
_LABEL = re.compile(r"(?m)^[ \t]*(?:\([a-z]\)|\d{1,2}\.)[ \t]")


def clause_spans(body: str) -> list[tuple[int, int]]:
    """Split an instruction body into clauses: enumerated items if present, else paragraphs.

    Labels are not reliable — 3 Input-preparation rows and 1 Batch row carry none, because the
    generator inlined the rules as prose. So the split falls back to blank-line paragraphs, and
    the decision to drop is made on content either way.

    TWO WAYS THIS RETURNED NOTHING AT ALL, both silent. An instruction body written as a
    numbered list with no blank lines is ONE paragraph starting at offset 0, and the
    `pos >= floor` guard — there to keep the heading line out of a span — then skipped it, so
    the clause dropper never examined a single clause. Measured on the v10 bare arm: 7 of 128
    rows had under half their Instructions covered, and openmm@perlmutter kept both "in exactly
    the form the site conventions and worked example demonstrate" and "using the supplied module
    lines" after the blocks they point at had been cut out of the prompt. A checker that reports
    nothing because it looked at nothing is worse than no checker.
    """
    first_nl = body.find("\n")               # never let a clause span cover the heading line
    floor = first_nl + 1 if first_nl >= 0 else 0
    head_sentences = []
    colon = body.find(":")
    if 0 <= colon < floor:                   # inline heading: split its tail into sentences
        pos = colon + 1
        for sent in re.split(r"(?<=[.;])\s+", body[colon + 1:floor]):
            if sent.strip():
                head_sentences.append((pos, pos + len(sent)))
            pos += len(sent) + 1
    marks = [m.start() for m in _LABEL.finditer(body) if m.start() >= floor]
    if len(marks) >= 2:
        return head_sentences + [(s, marks[i + 1] if i + 1 < len(marks) else len(body))
                                 for i, s in enumerate(marks)]
    out, pos = list(head_sentences), 0
    for para in re.split(r"(?<=\n)\n+", body):
        a, b = max(pos, floor), pos + len(para)
        if para.strip() and a < b:
            out.append((a, b))
        pos += len(para)
    return out


def strip_prompt(prompt: str, subtask: str, arm: str) -> tuple[str, list[dict]]:
    """Return the stripped prompt and a manifest of every removed or rewritten span."""
    cuts: list[dict] = []                      # {start, end, text, why} in ORIGINAL coordinates
    wanted = STRIP[arm][subtask]

    for name, start, end in sections(prompt):
        if name in wanted:
            cuts.append({"start": start, "end": end, "text": prompt[start:end],
                         "why": f"section:{name}"})

    # THE FILE LIST MOVED, SO THE STRIP STOPPED FINDING IT. In a restructured Input-prep prompt
    # the "Required input files" block is no longer a section of its own: arm_restruct folds it
    # into FILE REQUIREMENTS, ahead of the bulk-data clause. Matching only on the old heading
    # left all 21 v10 bare Input-prep prompts holding the file list the bare arm exists to
    # withhold. Cut the folded-in text, and keep the bulk-data clause, which is a behavioural
    # instruction both arms must carry — dropping it here would make the arms differ by an
    # instruction rather than by information.
    if "required input files" in wanted and not any(
            c["why"] == "section:required input files" for c in cuts):
        for name, start, end in sections(prompt):
            if name != "file requirements":
                continue
            body_at = start + prompt[start:end].find("\n") + 1
            i = prompt.find(BULK_LEAD, body_at, end)
            stop = i if i >= 0 else len(prompt[:end].rstrip())
            if stop > body_at:
                cuts.append({"start": body_at, "end": stop, "text": prompt[body_at:stop],
                             "why": "folded:required input files"})

    # A worked example folded into a neighbouring section keeps no heading of its own; it is
    # always a fenced block. Only Input prep and Batch carry examples.
    if "worked example" in wanted and not any(c["why"] == "section:worked example" for c in cuts):
        covered = lambda a, b: any(c["start"] <= a and b <= c["end"] for c in cuts)
        for a, b in fenced_spans(prompt):
            if not covered(a, b):
                cuts.append({"start": a, "end": b, "text": prompt[a:b],
                             "why": "fenced:unheaded worked example"})

    # Instruction clauses that name material this arm removed. Scoped to those topics only.
    ref = ref_pattern([w for w in wanted if w not in REWRITE_ONLY])
    if ref:
        for name, start, end in sections(prompt):
            if name != "instructions" and name not in SECTION_ALIASES["instructions"]:
                continue
            body = prompt[start:end]
            for a, b in clause_spans(body):
                clause = body[a:b]
                if ref.search(clause) and not NOT_REFERENTIAL.search(clause):
                    cuts.append({"start": start + a, "end": start + b, "text": clause,
                                 "why": "clause:references stripped material"})

    # Swallow the blank lines left behind, so no post-hoc whitespace collapse is needed — a
    # collapse is not invertible, and --verify is worth more than tidy output.
    for c in cuts:
        e = c["end"]
        while e < len(prompt) and prompt[e] == "\n" and prompt[c["start"] - 1:c["start"]] == "\n":
            e += 1
        c["text"], c["end"] = prompt[c["start"]:e], e

    cuts.sort(key=lambda c: c["start"])
    out, prev = [], 0
    for c in cuts:
        if c["start"] < prev:                  # overlapping cuts: keep the first, drop the rest
            c["skipped"] = True
            continue
        out.append(prompt[prev:c["start"]])
        prev = c["end"]
    out.append(prompt[prev:])
    text = "".join(out)
    cuts = [c for c in cuts if not c.get("skipped")]

    edits = []                                 # (new, old) pairs, invertible by --verify
    for topic, pat, repl in REWRITE:           # the one non-deletion edit, recorded explicitly
        if topic not in wanted:
            continue
        m = pat.search(text)
        if m:
            edits.append((repl, m.group(0), m.start()))
            text = text[:m.start()] + repl + text[m.end():]

    labels = re.findall(r"(?m)^[ \t]*\(([a-z])\)\s", text)
    if labels and labels != [chr(ord("a") + i) for i in range(len(labels))]:
        for i, old in enumerate(labels):
            new = chr(ord("a") + i)
            if new != old:
                m = re.search(rf"(?m)^[ \t]*\({old}\)\s", text)
                if not m:
                    continue
                at = m.start() + m.group(0).index("(")
                edits.append((f"({new})", f"({old})", at))
                text = text[:at] + f"({new})" + text[at + 3:]

    # Numbered sub-items are renumbered for the same reason the letters are: a list that runs
    # "1." then "3." advertises a removed step, and an instruction that opens "work in this
    # order, and show each step" invites the model to account for the gap. Runs are kept
    # apart -- a new one starts wherever the indent changes or the number stops increasing --
    # so two independent lists are not fused into one sequence.
    runs, prev_ind, prev_n = [], None, None
    for m in re.finditer(r"(?m)^([ \t]*)(\d{1,2})\.[ \t]", text):
        ind, n = m.group(1), int(m.group(2))
        if prev_ind is None or ind != prev_ind or n <= prev_n:
            runs.append([])
        runs[-1].append(m)
        prev_ind, prev_n = ind, n
    # Applied in DOCUMENT order with a running delta, because --verify un-applies the edit
    # list in reverse: each `at` must be correct at the moment its own edit is applied.
    delta = 0
    for run in runs:
        for i, m in enumerate(run, 1):
            old = m.group(2)
            if int(old) == i:
                continue
            new, a = str(i), m.start() + len(m.group(1)) + delta
            edits.append((new, old, a))
            text = text[:a] + new + text[a + len(old):]
            delta += len(new) - len(old)

    for new, old, at in edits:
        cuts.append({"edit": [new, old], "at": at,
                     "why": "rewrite:dangling reference or clause relabel"})

    trimmed = text.rstrip()
    if trimmed != text:
        cuts.append({"tail": text[len(trimmed):], "why": "rstrip:trailing whitespace"})
    return trimmed + "\n", cuts


def rebuild(stripped: str, cuts: list[dict], original_len: int) -> str:
    """Reinsert every recorded span. Used by --verify; spans are in original coordinates."""
    pieces, prev = [], 0
    src_cuts = [c for c in cuts if "start" in c]           # tail/rewrite entries carry no span
    # Walk the original coordinate space, taking kept text from the stripped string in order.
    kept = []
    for c in src_cuts:
        kept.append((prev, c["start"]))
        prev = c["end"]
    kept.append((prev, original_len))
    pos = 0
    for i, (a, b) in enumerate(kept):
        pieces.append(("KEEP", a, b))
        if i < len(src_cuts):
            pieces.append(("CUT", src_cuts[i]))
    out, sp = [], 0
    for kind, *rest in pieces:
        if kind == "KEEP":
            a, b = rest
            out.append(("keep", b - a))
        else:
            out.append(("cut", rest[0]["text"]))
    # Reconstruct: consume the stripped text in order for KEEP runs, splice CUT text back.
    res, si = [], 0
    for kind, val in out:
        if kind == "keep":
            res.append(stripped[si:si + val])
            si += val
        else:
            res.append(val)
    return "".join(res)


def derive(arm: str) -> int:
    rows = [json.loads(l) for l in SRC.open()]
    dst = TRIN / f"samples_{_CV}{arm}.jsonl"
    n_changed, problems = 0, []
    with dst.open("w") as f:
        for r in rows:
            text, cuts = strip_prompt(r["prompt"], r["subtask"], arm)
            out = dict(r)
            if text != r["prompt"]:
                n_changed += 1
            out["prompt"] = text
            out["arm"] = arm
            out["arm_sha"] = hashlib.sha256(text.encode()).hexdigest()[:12]
            out["strip_manifest"] = {"cuts": cuts, "base_len": len(r["prompt"])}
            f.write(json.dumps(out) + "\n")
            problems += check_row(out, r)
    print(f"  {dst.name}: {len(rows)} rows, {n_changed} changed")
    for p in problems:
        print(f"    !! {p}")
    return len(problems)


SECTIONS_REQUIRED = ("task", "workload", "instructions", "output")
# The restructured skeleton renames two of those. "REQUIRED WORKFLOW" is its instruction list and
# "FILE REQUIREMENTS" carries what "Required input files" used to, so requiring the old spellings
# flagged all 21 v10 Input-prep rows as having lost a section they never had.
SECTION_ALIASES = {"instructions": ("required workflow",),
                   "required input files": ("file requirements",)}


def has_section(have: set, need: str) -> bool:
    return need in have or any(a in have for a in SECTION_ALIASES.get(need, ()))


def check_row(out: dict, base: dict) -> list[str]:
    """Every invariant that must hold before a single answer call is spent."""
    bad, p, tag = [], out["prompt"], f"{out['arm']} {out['app']}@{out['system']} {out['subtask']}"
    have = {h for h, _, _ in sections(p)}
    for need in SECTIONS_REQUIRED:
        if not has_section(have, need):
            bad.append(f"{tag}: lost section '{need}' — generate.py would mark this row leaked")
    for name in STRIP[out["arm"]][out["subtask"]]:
        if name in have:
            bad.append(f"{tag}: section '{name}' survived the strip")
    ref = ref_pattern(STRIP[out["arm"]][out["subtask"]])
    if ref:
        ins = "".join(p[s:e] for h, s, e in sections(p)
                      if h == "instructions" or h in SECTION_ALIASES["instructions"])
        for m in ref.finditer(ins):
            if NOT_REFERENTIAL.search(ins[max(0, m.start() - 60):m.end() + 20]):
                continue
            frag = ins[max(0, m.start() - 45):m.start() + 45].replace("\n", " ")
            bad.append(f"{tag}: dangling reference — ...{frag}...")
    if len(p) >= len(base["prompt"]) and STRIP[out["arm"]][out["subtask"]]:
        bad.append(f"{tag}: nothing was removed")
    return bad


def verify(arm: str) -> int:
    base = {(r["subtask"], r["app"], r["system"]): r["prompt"]
            for r in (json.loads(l) for l in SRC.open())}
    path = TRIN / f"samples_{_CV}{arm}.jsonl"
    if not path.exists():
        print(f"  {path.name} missing — run --derive first")
        return 1
    bad = 0
    for r in (json.loads(l) for l in path.open()):
        k = (r["subtask"], r["app"], r["system"])
        man = r["strip_manifest"]
        body = r["prompt"][:-1] if r["prompt"].endswith("\n") else r["prompt"]
        for c in reversed([c for c in man["cuts"] if "edit" in c]):
            new, old = c["edit"]
            at = c["at"]
            body = body[:at] + old + body[at + len(new):]
        tail = next((c["tail"] for c in man["cuts"] if "tail" in c), "")
        got = rebuild(body + tail, man["cuts"], man["base_len"])
        if got.strip() != base[k].strip():
            bad += 1
            print(f"    !! {arm} {k[1]}@{k[2]} {k[0]}: rebuild != base "
                  f"({len(got)} vs {len(base[k])} chars)")
    print(f"  {arm}: {'REVERSIBLE' if not bad else f'{bad} rows NOT reversible'}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--derive", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--show", nargs=3, metavar=("ARM", "APP", "SYSTEM"))
    ap.add_argument("--arms", default="bare,cat")
    ap.add_argument("--src", default=None,
                    help="arm to strip FROM (default: base). `cat` is derived from `rich`.")
    a = ap.parse_args()
    arms = a.arms.split(",")
    if a.src:
        global SRC
        SRC = TRIN / f"samples_{_CV}{a.src}.jsonl"
        if not SRC.exists():
            ap.error(f"no such source arm: {SRC.name}")
        print(f"  source arm: {SRC.name}")

    if a.show:
        arm, app, system = a.show
        for r in (json.loads(l) for l in (TRIN / f"samples_{_CV}{arm}.jsonl").open()):
            if r["app"] == app and r["system"] == system:
                print(f"===== {r['subtask']} =====\n{r['prompt']}\n")
        return 0

    rc = 0
    if a.derive:
        for arm in arms:
            rc += derive(arm)
    if a.verify:
        for arm in arms:
            rc += verify(arm)
    if not (a.derive or a.verify):
        ap.print_help()
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
