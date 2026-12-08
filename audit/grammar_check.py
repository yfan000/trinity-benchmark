#!/usr/bin/env python3
"""Validate a generated input deck against the grammar its application publishes.

Supersedes `audit/par_validate.py`, which was nekRS-only and carried a bug bad enough to
invalidate its own numbers — see FENCE BUG below.

WHY. `INP.common.no_invented_keywords` is fatal, fires 11 times in the augmented arm, and is
judge-decided, so every verdict is a language model asserting from pre-training what a parser
would settle. Supplying the grammar in the prompt was measured and only half worked: closing
the list of SECTIONS stopped 2 of 4 models inventing sections, and the other 2 moved the
invention down to KEYS. Closing the other half in the prompt means pasting a reference manual,
which this repo has already learned makes decks worse. Checking costs nothing in the prompt.

THREE THINGS IT DELIBERATELY DOES NOT DO.

FENCE BUG, fixed here and the reason for the rewrite. par_validate extracted ``` blocks and
scanned those. One QE answer opens a fence and never closes it, so its deck fell outside every
captured block and the checker returned CLEAN on an answer containing thirty invented
variables. Every one of these formats is self-delimiting — `&NAME ... /`, `[SECTION]` — so the
whole answer is scanned and fences are ignored entirely. The nekRS figures reported before this
fix are a lower bound.

VERSION, which has already caused a real defect. nekRS renamed [VELOCITY]/[PRESSURE] to
[FLUID VELOCITY]/[FLUID PRESSURE] between v23 and master, and the catalog installs BOTH —
aurora records v23, polaris "next", frontier "git-main". A grammar taken from master will call
correct v23 syntax invented, which is exactly how a wrong spelling got into
format_contracts.yaml. Every grammar records the ref it came from; where the installed version
differs, findings are reported as VERSION-SENSITIVE and never as errors.

DEPRECATION IS NOT INVENTION, and this tool does not pretend to tell them apart. GROMACS answers
use `ns_type`, `nstxtcout`, `title` and `pmeorder`, none of which appear in the current
mdp-options.rst. They were valid in older releases. Asserting "deprecated" would mean me
supplying a list from recollection — the precise habit that put the wrong nekRS sections into
the contract. So the finding is stated as what it is: NOT IN the reference version named, with
the version printed. Resolving it needs the older reference fetched, not an opinion.

Usage:
    python -m audit.grammar_check --corpus
    python -m audit.grammar_check --app qe --file deck.in
"""
from __future__ import annotations

import argparse
import collections
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
GRAM = ROOT / "data" / "grammars"
CORPUS = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")

GRAMMARS = {"nekrs": "nekrs_par.yaml", "qe": "qe_pw_in.yaml", "gromacs": "gromacs_mdp.yaml"}
# Sections this grammar knows under another name in an older release. Reported, never an error.
RENAMED_NEKRS = {"VELOCITY": "FLUID VELOCITY", "PRESSURE": "FLUID PRESSURE"}


def grammar(app: str) -> dict | None:
    """The vendored grammar for `app`, or None when there is none.

    The membership test is load-bearing: `GRAM / ""` is the grammars DIRECTORY, whose .exists()
    is True, so an unmapped application (qmcpack, alphafold, vllm, pytorch — most of them) hit
    read_text() on a directory and raised instead of returning None.
    """
    if app not in GRAMMARS:
        return None
    f = GRAM / GRAMMARS[app]
    return yaml.safe_load(f.read_text()) if f.exists() else None


def _fold(s: str) -> str:
    return s.strip().lower()


# Formats whose parser treats `-` and `_` as the SAME character. THE SINGLE SOURCE for this
# fact: `_sep` below implements it, `benchmark.generate.syntax_note` tells the judge about it,
# and `benchmark.arm_restruct` uses it to avoid teaching models a false spelling rule. It was
# previously implicit in `_sep` alone, and both of the others got it wrong independently --
# the judge marked ten valid keys invented, and a generated prompt told models not to write
# `cutoff_scheme`, which is valid.
SEPARATOR_INSENSITIVE = {"gromacs"}


def _sep(s: str) -> str:
    """Fold a token for comparison in a separator-insensitive format.

    GROMACS and friends treat - and _ as the same character. They do NOT ignore separators:
    `pme-order` and `pme_order` are one key, `pmeorder` is a different (nonexistent) one.
    """
    return _fold(s).replace("-", "_")


def release_position(app: str, installed: str | None) -> tuple[int | None, int | None, str]:
    """The INCLUSIVE index range of releases `installed` could be, and how it was derived.

    A range rather than a point, because the catalog's version strings are not all releases.
    Confidence is one of:
      exact   the string names a release we hold. lo == hi.
      prefix  it names a SERIES ("2024" -> 2024.0, 2024.2, 2024.4). lo..hi spans its members.
              This is an inference but a BOUNDED one, so a caller can still decide a verdict
              whenever every candidate in the range falls the same side of a removal.
      branch  an unrecognised branch name ("next"), resolved to the newest release. This is a
              guess about another project's branching policy, so it is never decisive.
      unknown no mapping. Behave as if no version were supplied.

    WHY branch IS TREATED DIFFERENTLY FROM prefix. Both are inferences, but only one is bounded.
    "2024" cannot mean anything other than a 2024.x we hold, so `ns_type` (gone by 2021.7) is
    removed on ALL of them and the verdict is safe. `next` is not in ['23.0', 'master'] at all;
    resolving it to newest is plausible — nekRS develops on `next` — but the token it decides is
    `[VELOCITY]`, whose wrong call is precisely what put a bad spelling into format_contracts.
    A guess must not be allowed to produce a fatal verdict on the one case it has already lost.
    """
    f = GRAM / f"{app}_versions.yaml"
    if not installed or not f.exists():
        return None, None, "unknown"
    rel = (yaml.safe_load(f.read_text()).get("installed_versions_in_catalog") or [])
    if not rel:
        return None, None, "unknown"
    v = _fold(installed).split()[0] if installed.strip() else ""
    # The catalog spells releases inconsistently: nekRS is "v23" on aurora against a reference
    # list of ['23.0', 'master'], QMCPACK is "v4.0.0". Strip a leading `v` before a digit, or
    # aurora resolves to `unknown` and the one install where [VELOCITY] is CORRECT gets no
    # benefit from any of this.
    if len(v) > 1 and v[0] == "v" and v[1].isdigit():
        v = v[1:]
    for i, r in enumerate(rel):
        if _fold(r) == v:
            return i, i, "exact"
    hits = [i for i, r in enumerate(rel) if v and _fold(r).startswith(v + ".")]
    if hits:
        return min(hits), max(hits), "prefix"
    # Branch synonyms. `main`/`git-main`/`head` name the same thing as `master` where we hold it,
    # so point them there rather than at whatever happens to be last -- once `next` was added to
    # the list, "newest" silently became `next` for frontier and sophia, which install neither.
    # Still `branch`, so still never decisive; this only keeps the index honest for a reader.
    if v in {"main", "git-main", "head"} and "master" in [_fold(r) for r in rel]:
        i = [_fold(r) for r in rel].index("master")
        return i, i, "branch"
    if v in {"master", "main", "next", "develop", "git-main", "head"}:
        return len(rel) - 1, len(rel) - 1, "branch"
    return None, None, "unknown"


def added_after_reference(app: str, token: str, installed: str | None) -> str | None:
    """Why `token` is real on this install despite being absent from our reference, or None.

    THE DEPRECATION PROBLEM RUNNING BACKWARDS. `removed` handles a reference NEWER than the
    install. This handles the opposite, which the nekRS `next` verification turned up: `next`
    defines [LPM] and master does not, our vendored grammar IS master, and polaris installs
    `next` -- so a deck writing [LPM] there would be called invented for using a section the
    installed build genuinely has. Same failure as calling v23 syntax invented, opposite sign.
    """
    f = GRAM / f"{app}_versions.yaml"
    if not installed or not f.exists():
        return None
    d = yaml.safe_load(f.read_text())
    rec = next((v for k, v in (d.get("additions") or {}).items() if _sep(k) == _sep(token)), None)
    if not rec:
        return None
    rel = [_fold(r) for r in (d.get("installed_versions_in_catalog") or [])]
    lo, _hi, conf = release_position(app, installed)
    first = _fold(str(rec.get("first_seen", "")))
    if lo is None or conf == "branch" or first not in rel:
        return None
    if lo >= rel.index(first):
        return (f"added in {rec['first_seen']}, which is what is installed; absent from our "
                f"reference ({rec.get('absent_in', 'older')}) only because the reference is older")
    return None


def token_status(app: str, token: str, installed: str | None) -> str:
    """'valid_here' | 'removed_here' | 'unsure' | 'not_removed' for a token on this install.

    `classify` answers "was this ever real?"; this answers "is it real on THIS machine?", which
    is the question a fatal verdict actually turns on. They were the same function until the
    version arm, and conflating them is what let a v23-correct nekRS section be called invented.
    """
    f = GRAM / f"{app}_versions.yaml"
    if not f.exists():
        return "not_removed"
    d = yaml.safe_load(f.read_text())
    rel = [_fold(r) for r in (d.get("installed_versions_in_catalog") or [])]
    want = _sep(token)
    rec = next((v for k, v in (d.get("removed") or {}).items()
                if _sep(k.split(":")[-1]) == want), None)
    if not rec:
        return "not_removed"
    lo, hi, conf = release_position(app, installed)
    if lo is None or conf == "branch":
        return "unsure"
    last, gone = _fold(str(rec["last_seen"])), _fold(str(rec["gone_by"]))
    # The whole candidate range must agree, so a series like "2024" decides only when every
    # release it could name falls the same side of the removal.
    if last in rel and hi <= rel.index(last):
        return "valid_here"          # the install predates the removal: the token is CORRECT
    if gone in rel and lo >= rel.index(gone):
        return "removed_here"
    return "unsure"


def classify(app: str, token: str, installed: str | None = None) -> tuple[str, str]:
    """Was this token REMOVED from the grammar, or was it never in it?

    Derived by diffing adjacent upstream releases, never asserted. A token present in one
    release and absent from the next was removed in between; that is a fact about two files.
    Tokens absent from every release we hold are reported as such and NOT called invented —
    `title` and `nstxtcout` predate the oldest reference fetched, so this method cannot
    classify them and says so rather than guessing.

    The verdict is unaffected either way: a key removed in 2021 is still an error on a 2024
    install. This changes the EXPLANATION, which is what a reader needs to act on.
    """
    f = GRAM / f"{app}_versions.yaml"
    if not f.exists():
        return "unclassified", "no versioned grammar for this application"
    d = yaml.safe_load(f.read_text())
    want = _sep(token)
    for k, v in (d.get("removed") or {}).items():
        if _sep(k.split(":")[-1]) == want:
            inst = f" (installed {installed})" if installed else ""
            return "removed", (f"real in {v['last_seen']}, removed by {v['gone_by']}"
                               f"{inst} — not a fabrication, but not valid here either")
    oldest = (d.get("installed_versions_in_catalog") or ["?"])[0]
    return "absent", f"in no release we hold (oldest fetched: {oldest})"


def check_qe(text: str, g: dict) -> list[str]:
    """&NAMELIST ... / is self-delimiting; scan the whole answer.

    Also checks CARD ARGUMENTS, which the first version could not see. The judge caught
    `K_POINTS (mp)` — a real card taking an option that does not exist — and the checker passed
    it, because it validated namelist variables only. INPUT_PW.def declares each card's legal
    arguments as an `enum`, so this is a lookup like the rest.
    """
    known = {_fold(n): {_fold(v) for v in vs} for n, vs in g["namelists"].items()}
    cards = {_fold(c): {_fold(v) for v in vs} for c, vs in (g.get("card_options") or {}).items()}
    out, cur = [], None
    for ln in text.splitlines():
        s = ln.split("!")[0].strip()
        if (m := re.match(r"^&(\w+)", s)):
            cur = _fold(m.group(1))
            continue
        if s == "/":
            cur = None
            continue
        # A card line: NAME followed by an optional argument, bare or parenthesised/braced.
        if (m := re.match(r"^([A-Z][A-Z_]{3,})\b[ \t]*[({]?\s*([A-Za-z_][\w./^]*)?\s*[)}]?\s*$", s)):
            name, arg = _fold(m.group(1)), m.group(2)
            if name in cards:
                cur = None                       # a card closes any open namelist
                if arg and _fold(arg) not in cards[name]:
                    out.append(f"{m.group(1)}: option {arg!r} "
                               f"(accepts {', '.join(sorted(cards[name]))})")
                continue
        if cur in known and (m := re.match(r"^([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*=", s)):
            if _fold(m.group(1)) not in known[cur]:
                out.append(f"&{cur.upper()}: {m.group(1)}")
    return sorted(set(out))


def version_keys(app: str, installed: str | None, field: str) -> set[str] | None:
    """The key set the INSTALLED release documents, or None to fall back to the global grammar.

    THE GLOBAL GRAMMAR IS THE DEVELOPMENT BRANCH, AND THAT IS WRONG IN BOTH DIRECTIONS. GROMACS
    is vendored from `main` (332 keys) while every install in the catalog is 2024.x (309). So we
    accept 25 keys grompp would reject, and flag 2 (`expanded`, `table`) that are valid on 2024.
    nekRS is worse because the drift is not just additions: `next` renamed
    cubaturePolynomialOrder to overintegrationPolynomialOrder and added checkpointDirectory, so
    on polaris we flag the correct spelling and accept the stale one.

    Where a release span is ambiguous ("2024" -> 2024.0..2024.4) the UNION is returned: flag a
    key only if it is absent from EVERY release the catalog string could mean. Being lenient
    under uncertainty is the standing rule here — a false "invented" verdict is fatal and a
    missed one is not.
    """
    f = GRAM / f"{app}_versions.yaml"
    if not installed or not f.exists():
        return None
    d = yaml.safe_load(f.read_text())
    rel = (d.get("installed_versions_in_catalog") or [])
    lo, hi, conf = release_position(app, installed)
    if lo is None or conf == "branch":
        return None
    out: set[str] = set()
    for name in rel[lo:hi + 1]:
        body = ((d.get("versions") or {}).get(name) or {})
        ks = body.get(field)
        if ks:
            out |= {_fold(k) for k in ks}
    return out or None


def version_body(app: str, installed: str | None) -> dict | None:
    """Return one exact release record, or None when the installed version is ambiguous.

    Section-specific grammars cannot safely be unioned the way a flat key list can: the same
    key may be legal in one section and illegal in another.  Aurora's catalog value ``v23`` is
    a bounded prefix that resolves to the sole held release ``23.0``, so it is exact enough
    for the parser-derived NekRS grammar below.
    """
    f = GRAM / f"{app}_versions.yaml"
    if not installed or not f.exists():
        return None
    d = yaml.safe_load(f.read_text())
    rel = d.get("installed_versions_in_catalog") or []
    lo, hi, conf = release_position(app, installed)
    if lo is None or hi is None or lo != hi or conf == "branch":
        return None
    return ((d.get("versions") or {}).get(rel[lo]) or None)


def check_gromacs(text: str, g: dict, installed: str | None = None) -> list[str]:
    """.mdp is flat. Hyphen and underscore are interchangeable."""
    known = {_sep(k) for k in (version_keys("gromacs", installed, "flat_keys") or g["flat_keys"])}
    out = []
    for ln in text.splitlines():
        s = ln.split(";")[0].strip()
        if (m := re.match(r"^([A-Za-z][\w-]*)\s*=", s)):
            if _fold(m.group(1)).replace("-", "_") not in known:
                out.append(m.group(1))
    return sorted(set(out))


def _nekrs_par_text(text: str) -> str:
    """Return candidate ``.par`` regions without treating UDF C++ as INI assignments.

    The earlier whole-answer scan kept the last INI section active after a closing fence.  A
    later UDF line such as ``udf.properties = ...`` was therefore misread as a key in [OCCA]
    or [PRESSURE].  Prefer fenced blocks labelled as ``.par``, INI, or containing [GENERAL].
    The final alternative retains the old whole-answer behaviour for unlabelled malformed
    answers, where no plausible parameter block can be isolated.
    """
    blocks: list[str] = []
    fence = re.compile(r"(?ms)^```([^\n]*)\n(.*?)(?:^```\s*$|\Z)")
    for match in fence.finditer(text):
        info, body = match.group(1).strip().lower(), match.group(2)
        before = text[max(0, match.start() - 300):match.start()].lower()
        recent_heading = before[before.rfind("\n#"):] if "\n#" in before else before
        labelled_par = bool(re.search(r"(?:`|\b)[\w.-]+\.par(?:`|\b)", recent_heading))
        if labelled_par or info in {"ini", "par"} or re.search(r"(?mi)^\s*\[GENERAL\]\s*$", body):
            blocks.append(body)
    return "\n".join(blocks) if blocks else text


def check_nekrs(text: str, g: dict, installed: str | None = None) -> tuple[list[str], list[str]]:
    """Validate against the INSTALLED release's section list, not the vendored grammar's.

    `version_keys` was wired into check_gromacs and not here, so nekRS sections were always
    checked against master. The consequence is exactly backwards from the deprecation case:
    aurora installs v23, whose sections are [VELOCITY]/[PRESSURE], and master's
    [FLUID VELOCITY]/[FLUID PRESSURE] were accepted as valid there. The parser therefore
    reported CLEAN on a v23 deck using master-only sections, while the JUDGE correctly called
    it invalid -- the one case all session where the judge was right and the parser wrong.
    """
    known = {_fold(k): {_fold(x) for x in v} for k, v in g["sections"].items()}
    release = version_body("nekrs", installed)
    release_section_keys = (release or {}).get("section_keys") or {}
    if release_section_keys:
        # The v23 lists come from that release's parser, not by subtracting section names from
        # the development grammar.  This matters for writeInterval/checkpointInterval and for
        # every key inside the pre-rename [VELOCITY]/[PRESSURE] sections.
        known = {
            _fold(section): {_fold(key) for key in keys}
            for section, keys in release_section_keys.items()
        }
    rel_sections = version_keys("nekrs", installed, "sections")
    if rel_sections and not release_section_keys:
        # Keep the vendored grammar's KEY lists (the per-release data records section names
        # only), but restrict which SECTIONS exist to the installed release.
        known = {k: v for k, v in known.items() if k in rel_sections}
        for extra in rel_sections - set(known):
            known[extra] = set(g.get("common_field_keys") or ())
    pattern_source = ((release or {}).get("section_patterns")
                      if release_section_keys else None) or g["section_patterns"]
    pats = [(re.compile(p["pattern"], re.I), {_fold(k) for k in p["keys"]})
            for p in pattern_source]
    common = {_fold(k) for k in ((release or {}).get("common_field_keys")
                                 if release_section_keys else g["common_field_keys"])}
    field = {_fold(f) for f in ((release or {}).get("field_sections")
                                if release_section_keys else g["field_sections"])}
    field_patterns = [re.compile(f, re.I) for f in field if f.startswith("^")]
    enum_values = {
        _fold(path): {_fold(v) for v in values}
        for path, values in (((release or {}).get("enum_values") or {}).items())
    }
    toplevel = {_fold(x) for x in ((release or {}).get("toplevel_keys")
                                   if release_section_keys else g["toplevel_keys"])}
    scan = _nekrs_par_text(text)
    declared = {_fold(v) for m in re.finditer(r"(?mi)^\s*userSections\s*=([^\n]*)", scan)
                for v in re.split(r"[,\s]+", m.group(1)) if v.strip()}
    out, ver, cur = [], [], ""
    for ln in scan.splitlines():
        s = ln.split("#")[0].strip()
        if (m := re.match(r"^\[([^\]]+)\]$", s)):
            cur = m.group(1).strip()
            f = _fold(cur)
            if f in known or any(p.match(cur) for p, _ in pats) or f in declared:
                continue
            if f.upper() in RENAMED_NEKRS:
                # On an install that predates the rename this section is simply CORRECT, and
                # saying anything about it invites the judge to mark it. Only report where the
                # install is newer, or where we cannot tell.
                st = token_status("nekrs", cur, installed)
                if st == "valid_here":
                    continue
                new = RENAMED_NEKRS[f.upper()]
                ver.append(f"[{cur}] is the pre-v24 name for [{new}]"
                           + (f"; installed {installed} postdates the rename"
                              if st == "removed_here" else
                              f"; cannot place installed {installed!r} against the reference "
                              f"releases, so this is NOT treated as an error"))
            else:
                out.append(f"section [{cur}]")
        elif (m := re.match(r"^([A-Za-z_][\w./<>-]*)\s*=\s*(.*?)\s*$", s)):
            f, k = _fold(cur), _fold(m.group(1))
            if not cur:
                # A key before any [SECTION]. This used to `continue`, and it is the single
                # largest gap the two-judge adjudication exposed: four nekRS decks wrote bare
                # KEY = value with no sections at all (ELEMENT_ORDER, TIME_STEP, param(1),
                # lx1, lelg), the judge called every one invented, and the parser reported
                # clean because it never looked. .par requires [GENERAL], so a key outside any
                # section is malformed whatever the key is named.
                if k not in toplevel:
                    out.append(f"{m.group(1)} outside any section")
                continue
            if f in declared:
                continue
            allowed = set(known.get(f, ()))
            for p, ks in pats:
                if p.match(cur):
                    allowed |= ks
            if f in field or any(p.match(cur) for p in field_patterns) \
                    or any(p.match(cur) for p, _ in pats):
                allowed |= common
            if f.upper() in RENAMED_NEKRS:
                allowed |= known.get(_fold(RENAMED_NEKRS[f.upper()]), set()) | common
            if allowed and k not in allowed:
                out.append(f"[{cur}] {m.group(1)}")
                continue

            # A small set of finite parser enums can be settled exactly.  Numeric and
            # expression-valued settings intentionally stay out of this check.  Composite v23
            # values use '+', so every component must be one of the parser's accepted tokens.
            valid = enum_values.get(_fold(f"{cur}.{m.group(1)}"))
            if valid:
                raw_value = m.group(2).strip().strip('"\'')
                parts = [part.strip().split("=", 1)[0] for part in raw_value.split("+")]
                invalid = [part for part in parts if _fold(part) not in valid]
                if invalid:
                    out.append(
                        f"[{cur}] {m.group(1)} value {raw_value!r} "
                        f"(accepts {', '.join(sorted(valid))})"
                    )
    return sorted(set(out)), sorted(set(ver))


def validate(app: str, text: str, installed: str | None = None) -> dict | None:
    """Findings for `text`, resolved against the release actually installed where one is given.

    `installed` is optional and defaults to the old behaviour, so the 140-finding census and
    every existing caller keep working. Supplying it moves tokens in three directions:
    a token still valid on this release drops out of `unknown` entirely, one provably removed
    before it is annotated as such, and one we cannot place is demoted to `version_sensitive`
    rather than counted against the answer.
    """
    g = grammar(app)
    if not g:
        return None
    if app == "nekrs":
        bad, ver = check_nekrs(text, g, installed)
    else:
        bad = (check_gromacs(text, g, installed) if app == "gromacs"
               else check_qe(text, g))
        ver = []
    if installed:
        keep = []
        for u in bad:
            sec, tok = _finding_parts(u)
            if (why := added_after_reference(app, tok, installed)):
                ver.append(f"{u} — {why}")            # real on this install, missing from our ref
                continue
            st = token_status(app, tok, installed)
            if st == "valid_here":
                continue                              # correct on this release; not a finding
            if st == "removed_here":
                keep.append(u)                        # genuinely gone by this release
                continue
            if st == "unsure":
                ver.append(f"{u} — removed in some release, but installed {installed!r} could "
                           f"not be placed against the reference list")
                continue
            # st == not_removed: the KEY is not in any removal map. But if it sits inside a
            # section that this release spells differently, we cannot check its key set at all —
            # we hold exactly one grammar (the reference ref) and no key list for the older
            # spelling. Calling such a key invented would be asserting from a grammar that does
            # not describe the installed build, which is the original sin this file exists to
            # avoid. Report it; never count it.
            if sec and token_status(app, sec, installed) in ("valid_here", "unsure"):
                ver.append(f"{u} — inside [{sec}], which this release spells differently; "
                           f"no key list is held for that spelling, so this is NOT an error")
                continue
            keep.append(u)
        bad = keep
    resolved = version_body(app, installed)
    lo, _hi, conf = release_position(app, installed)
    version_doc = (yaml.safe_load((GRAM / f"{app}_versions.yaml").read_text())
                   if installed and (GRAM / f"{app}_versions.yaml").exists() else {})
    releases = version_doc.get("installed_versions_in_catalog", [])
    release_ref = (((version_doc.get("sources") or {}).get(releases[lo]) or {}).get("ref")
                   if resolved and lo is not None and lo < len(releases) else None)
    ref = (f"{g['source']['repo']}@{release_ref or releases[lo]}"
           if resolved and lo is not None and conf != "branch" and lo < len(releases)
           else f"{g['source']['repo']}@{g['source']['ref']}")
    return {"app": app, "unknown": bad, "version_sensitive": ver,
            "ref": ref,
            "installed": installed}


def _finding_parts(u: str) -> tuple[str | None, str]:
    """(section, token) for one finding string, so the removal map is asked about the right one.

    The checkers emit five shapes and a naive `split(":")[-1].split()[0]` mangles three of them.
    It pulled "VELOCITY" out of "[VELOCITY] maxIter" — the SECTION, not the key — so two invalid
    nekRS keys were excused by their section's version history rather than judged on their own.

        section [X]                -> (None, 'X')     the section itself
        [SEC] key                  -> ('SEC', 'key')  a key within a section
        key outside any section    -> (None, 'key')
        &NAMELIST: var             -> ('NAMELIST', 'var')
        key                        -> (None, 'key')   flat formats (.mdp)
    """
    s = u.strip()
    if s.startswith("section ["):
        return None, s[len("section ["):].split("]")[0]
    if s.startswith("["):
        sec, _, rest = s[1:].partition("]")
        return (sec.strip() or None), (rest.strip().split() or [sec])[0]
    if s.startswith("&") and ":" in s:
        sec, _, rest = s[1:].partition(":")
        return sec.strip(), rest.strip().split()[0]
    return None, s.split()[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", action="store_true")
    ap.add_argument("--app", choices=sorted(GRAMMARS))
    ap.add_argument("--file")
    a = ap.parse_args()
    if a.file:
        r = validate(a.app, Path(a.file).read_text())
        print(json.dumps(r, indent=1))
        return 1 if r and r["unknown"] else 0
    if not a.corpus:
        ap.error("pass --corpus or --app/--file")

    import sys
    sys.path.insert(0, str(ROOT))
    from benchmark.generate import app_yaml
    for app in sorted(GRAMMARS):
        g = grammar(app)
        print(f"\n=== {app}  vs {g['source']['repo']}@{g['source']['ref']} "
              f"({g['source']['path']}) ===")
        n = tot = 0
        for arm in ("bare", "base", "rich"):
            p = CORPUS / f"answers_v8{arm}.jsonl"
            for row in map(json.loads, p.open()):
                if row.get("subtask") != "Input preparation" or row.get("app") != app:
                    continue
                tot += 1
                inst = (app_yaml(row["system"], app) or {}).get("version") or "?"
                r = validate(app, row.get("answer") or "", inst if inst != "?" else None)
                if r["unknown"]:
                    n += 1
                    print(f"  {arm}/{row['model']:<18}installed {inst:<10}"
                          f"{len(r['unknown'])} not in reference: "
                          f"{', '.join(r['unknown'][:5])}" + (" …" if len(r['unknown']) > 5 else ""))
                for v in r["version_sensitive"]:
                    print(f"  {arm}/{row['model']:<18}installed {inst:<10}VERSION-SENSITIVE: {v}")
        print(f"  -> {n}/{tot} answers use syntax absent from the reference version")
    print("\n  A probe. Decides nothing, wired into no grading path. 'Absent from the reference'")
    print("  is NOT the same as invented — see the DEPRECATION note in this file's docstring.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
