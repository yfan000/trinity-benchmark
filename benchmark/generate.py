#!/usr/bin/env python3
"""Generate the Trinity agent benchmark: 4 pre-submission subtasks x 15 catalog anchors.

    Software selection -> Input preparation -> Resource selection -> PBS job creation

Every sample is anchored to a real (system, application) pair from the cached
application_catalog, so the workload can cite true hardware and queue limits and the grading
key is drawn from the catalog's own YAML rather than invented.

Two mechanisms keep the samples honest:

  Leak enforcement — the prompt is scanned for terms that would give away this subtask's
  answer, and a leaking sample is regenerated with those terms quoted back as forbidden.
  Without it the rule does not hold: an early trial wrote "a LAMMPS-format data file" into a
  Software-selection prompt, which is realistic and completely useless as a test.

  Pipeline carry-forward — later subtasks are told what earlier ones decided. Naming the
  application in a Resource-selection prompt is correct, because selecting it was the
  previous subtask's job; withholding it there would test the wrong capability.

Usage:
    python benchmark/generate.py
    python benchmark/generate.py --show 4
    python benchmark/generate.py --subtask "Resource selection"
"""
from __future__ import annotations
import argparse
import json
import random
import re
import sys
import textwrap
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmark import prompt as judge
from benchmark.task_spec import (ANCHORS, LEAK_PATTERNS,  # noqa: E402
                                      PHYSICAL_SYSTEMS, SUBSET, SUBTASKS,
                                      VARIATIONS)
from benchmark import site as trinity_site
from benchmark import catalog

TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")
CATALOG = ROOT / "data" / "catalog"
OUT = TRIN / "samples.jsonl"
SECTIONS = ("Task", "Workload", "Instructions", "Output")


# THE RESTRUCTURED SKELETON RENAMES ONE OF THE FOUR, AND THE RESUME GUARD BELOW TURNS ON IT.
# `arm_restruct.build` emits REQUIRED WORKFLOW where the generator wrote Instructions, and since
# `--no-restructure` defaults off that skeleton is what a BASE corpus carries. Without the alias
# `has_section(p, "Instructions")` is False on every restructured Input-prep prompt, so `done`
# never retains one and all of them are regenerated on every run -- at temperature 1.0, which is
# precisely the prompt-rewriting noise `benchmark/arm.py` exists to keep out of the measurement.
# Measured on v10: a run intended to rebuild 10 anchors rewrote 31, moving 21 prompts that were
# supposed to stay byte-identical.
#
# Spelled to match `benchmark.strip.SECTION_ALIASES`, which needs the same mapping for the same
# reason. The duplication is deliberate: strip imports arm_restruct, which imports this module,
# so importing back would close a cycle -- worse than repeating two words in two places.
SECTION_ALIASES = {"Instructions": ("REQUIRED WORKFLOW",)}


def has_section(prompt: str, name: str) -> bool:
    """Accept "Name:", "**Name:**" and "## Name" styles, and the restructured alias."""
    import re as _re
    return any(
        _re.search(rf"(?:^|\n)\s*(?:#+\s*|\*\*)?{n}\b\s*:?\s*(?:\*\*)?\s*(?:\n|$|[A-Z])",
                   prompt, _re.I)
        for n in (name, *SECTION_ALIASES.get(name, ())))
MAX_RETRIES = 3


def app_yaml(system: str, app: str) -> dict:
    """Parse one catalog entry. Delegates to benchmark.catalog, which is the only reader now.

    This used to `yaml.safe_load` and return `{}` on any YAMLError. That silence is how
    software/polaris/qe.yaml — one of the richest entries in the catalog — contributed nothing
    to any prompt or check for months, and why the Software-selection list rendered it as
    "qe — " with an empty description. benchmark.catalog repairs the two one-character syntax
    errors from an overlay, reads multi-document files (frontier/gromacs.yaml carries a whole
    second GPU build), and warns rather than going quiet.

    Kept as a shim so the thirteen call sites do not have to move at once.
    """
    return catalog.merged(system, app)


# Per-system scratch roots, taken from the catalog's storage mounts. Working directories are
# randomized under these rather than reusing the catalog owner's real path — every sample
# previously sat under /lus/flare/projects/datascience/hzheng/, which is both unrealistic and
# a hint, since that is the account the software was built under.
_SCRATCH = {
    "polaris":    "/eagle/{proj}/{user}",
    "crux":       "/eagle/{proj}/{user}",
    "sophia":     "/eagle/{proj}/{user}",
    "aurora":     "/lus/flare/projects/{proj}/{user}",
    "sirius":     "/lus/tegu/projects/{proj}/{user}",
    "frontier":   "/lustre/orion/{proj}/scratch/{user}",
    "perlmutter": "/pscratch/sd/{initial}/{user}",
}
_USERS = ["jmartinez", "kwong", "aschmidt", "rpatel", "lchen", "dokafor", "mrossi",
          "tnakamura", "gpetrov", "shaddad", "efaraday", "bkowalski", "yamamoto", "nsvensson"]
_PROJECTS = ["CombustionSim", "MatGenome", "AstroLENS", "BioFoldX", "PlasmaEdge", "TurbFlowDNS",
             "QuantumMatX", "ClimateRegional", "NuclearMPX", "CatalysisDFT", "ProteinDesign",
             "FusionPIC", "CosmoSurvey", "AlloyDesign"]


# Neutral directory names for Software selection, where ".../nekrs_run" would name the
# answer outright — the judge caught models being marked down for "ignoring the strong hint
# in the working directory path".
_NEUTRAL_DIRS = ["run01", "prod_run", "campaign_a", "sim_run", "case01", "job_dir",
                 "run_current", "study_1", "baseline_run", "expt_02"]


def workdir(system: str, app: str, subtask: str, neutral: bool = False) -> str:
    """A plausible but arbitrary working directory, stable per (system, app, subtask)."""
    import hashlib
    h = int(hashlib.md5(f"{system}{app}{subtask}".encode()).hexdigest(), 16)
    user = _USERS[h % len(_USERS)]
    proj = _PROJECTS[(h // 7) % len(_PROJECTS)]
    root = _SCRATCH.get(system, "/scratch/{proj}/{user}")
    leaf = _NEUTRAL_DIRS[h % len(_NEUTRAL_DIRS)] if neutral else f"{app}_run"
    return root.format(proj=proj, user=user, initial=user[0]) + f"/{leaf}"


def scheduler(system: str) -> str:
    """PBS Pro or Slurm, from the catalog. ALCF entries omit `type`; Slurm sites set it."""
    return catalog.scheduler_kind(system)


DESC_BUDGET = 110

# How a capability fact is spelled into a catalog line, when an arm asks for one. The two
# renderers must differ ONLY in wording and carry exactly the same fact, because the whole
# point of having both is to price presentation against content. Both are wrapped in the same
# brackets for the same reason.
CAPABILITY_RENDERERS = {
    "none":  lambda d: "",
    "bool":  lambda d: ("" if d.get("gpu_support") is None
                        else f"gpu_support: {str(bool(d['gpu_support'])).lower()}"),
    "prose": lambda d: ("" if d.get("gpu_support") is None
                        else "GPU-accelerated build" if d["gpu_support"]
                        else "CPU-only build; no GPU offload"),
}


def installed_version(system: str, app: str) -> str:
    """The version of `app` the catalog records on `system`, as a context line — or "".

    WHY THIS EXISTS. `INP.common.no_invented_keywords` is FATAL and is decided against the
    installed release, and until now neither the model nor the judge was told what that release
    is. 9 of the 10 Input-prep prompts carried no version string at all. That is the same defect
    as `gpu_support`: a fatal rule resting on a catalog field the prompt withholds.

    nekRS is the case that makes it concrete rather than theoretical. `[VELOCITY]` is CORRECT on
    23.0 and was removed by master, and the catalog installs both — aurora 23.0, polaris `next`.
    The identical token is right or wrong depending on a fact nobody in the loop was given.

    DO NOT EXTEND THIS TO DEPRECATION LISTS. Rendering "these keys were removed in 2021" is
    pasting a reference manual, and two measurements in this repo now say that backfires: the
    nekRS closed section list moved `no_invented_keywords` 3 -> 4 violated
    (`audit/promptfix_ab.py`), reproducing what `audit/grammar_check.py` already recorded —
    closing a list relocates invention rather than stopping it. The version STRING is a fact the
    catalog holds; what changed between versions is knowledge, and supplying it is retrieval.

    Returns "" where the catalog records no version (hpl@crux), because the honest rendering of
    an absent field is silence, not a guess.
    """
    d = app_yaml(system, app) or {}
    ver = str(d.get("version") or "").strip()
    if not ver:
        return ""
    name = d.get("name") or d.get("app") or app
    # `status` distinguishes "0.9.2rc2.dev1802+rocm (working)" from an untested build; where the
    # catalog bothered to record it, it bears on whether the version can be relied on.
    st = str(d.get("status") or "").strip()
    line = f"installed version: {name} {ver}" + (f" ({st})" if st and st not in ver else "")
    if (urls := doc_urls(system, app)):
        line += "\nreference documentation for THIS version: " + urls[0]
    return line


# Version-exact documentation, for the four applications that publish it at a stable URL shape.
#
# WHY A URL AND NOT THE DOCUMENT. Naming the version tells a model WHICH release to write for;
# it does not tell it what changed. Left at that, a model still writes whatever spelling its
# pre-training favours — which is the observed failure: `ns_type` is 2018-era syntax and it
# turns up on a 2024 install. Pinning the documentation is the difference between "you are on
# 2024" and "2024 is documented HERE".
#
# THE HONEST LIMIT: models in this benchmark have no tools and cannot fetch these. The URL can
# only anchor which release's documentation the model should be recalling. Retrieval is what
# AskHPC does and what this benchmark deliberately does not, so treat this as a cue, not a
# lookup — and expect a cue-sized effect.
#
# Every template below was checked for HTTP 200 on 2026-09-28 at the exact release the catalog
# records. Adding an application here without checking its URL would put a dead link in a prompt
# and invite the model to invent what it "remembers" from a page that does not exist.
DOC_URLS = {
    "gromacs": ["https://manual.gromacs.org/{rel}/",
                "https://manual.gromacs.org/{rel}/user-guide/mdp-options.html"],
    "qmcpack": ["https://qmcpack.readthedocs.io/en/{rel}/"],
    "qe":      ["https://gitlab.com/QEF/q-e/-/raw/qe-{rel}/PW/Doc/INPUT_PW.def"],
    # nekRS tags releases as `v23.0`; a bare `23.0` 404s. `master`/`next` take no prefix.
    "nekrs":   ["https://github.com/Nek5000/nekRS/blob/{relv}/doc/parHelp.txt"],
}


def target_environment(system: str, app: str, *, subtask: str = "Input preparation",
                       abstention: bool = False) -> str:
    """The 'Target Environment' block for the MODEL: what to build for, and how to behave.

    RETURNS THE BODY ONLY. The caller wraps it in a section heading in the prompt's own style
    (`arm.heading_style` / `_section`), and places it as a SIBLING of "System context" rather
    than inside it. The first version did neither, and the result measurably failed: it emitted
    its own "Target Environment" title plus a "Requirements" sub-heading, spliced them under
    "## System context", and ran the hardware lines on with no blank line. That put a second
    instruction header two lines above the prompt's real "## Instructions" section. Models
    produced ZERO uncertainty statements across 40 answers of the arm whose whole point was an
    uncertainty instruction, and mentioned the version LESS than the untreated control did —
    they did not read it. Violations still rose, so the malformed block perturbed output
    without informing it. No sub-headings here; the section heading is the caller's job.

    `abstention` IS THE SPLIT, and it is off by default. The block otherwise carries two things
    (the version and a version-pinned documentation pointer) which stand or fall together --
    a doc URL without a version is meaningless and a version without docs is what we already
    measured. The abstention sentence is a third, separable intervention of a different kind:
    the first two supply a FACT, it imposes a BEHAVIOUR. Shipped as one block, a result could
    not say which did the work, so two arms are derived:

        targetenv     version + version-pinned documentation
        targetenvabs  the same, plus "state the uncertainty rather than invent"

    targetenv against the control prices the facts; targetenvabs against targetenv prices the
    clause alone, on identical facts.

    TWO FIELDS OF THE GENERAL TEMPLATE ARE OMITTED FOR INPUT PREPARATION, deliberately:

      Software environment  the catalog holds this as a module list, and `module load` is an
                            explicit Input-prep leak term. Rendering it hands the model Batch
                            job creation's material inside a different subtask.
      Scheduler             included only where the subtask already gets it. An Input-prep
                            answer is a .mdp or a .par; the scheduler bears on neither, and
                            `#PBS`/`qsub ` are leak terms for exactly that reason.

    The abstention sentence carries known risk and is NOT novel here. task_spec.py:313-321
    records a v3 instruction of this shape regressing hard -- telling a model to ground every
    claim taught it a sparse entry disqualified an application, and wrong-application picks went
    2/30 -> 6/28. This one is scoped to inventing version-specific syntax rather than to grounding
    claims generally, which is a narrower target, but `correct_application` is a guard rail here
    and not a secondary metric.
    """
    d = app_yaml(system, app) or {}
    ver = str(d.get("version") or "").strip()
    if not ver:
        return ""                       # nothing to pin to; the whole block is about the version
    name = d.get("name") or d.get("app") or app
    out = [f"Application: {name}",
           f"Required version: {ver}",
           f"HPC system: {system.capitalize()}"]
    if subtask in ("Resource selection", "Batch job creation"):
        out.append(f"Scheduler: {scheduler(system)}")
    if (urls := doc_urls(system, app)):
        out += ["Documentation for this version:"] + [f"  {u}" for u in urls]
    out += ["",
            f"Use only commands, options and configuration settings supported by {name} {ver}. "
            "Do not assume behaviour or interfaces from other versions are compatible."]
    if abstention:
        out += ["If a required detail cannot be established from the information or "
                "documentation above, state the uncertainty explicitly rather than inventing a "
                "version-specific command or option."]
    return "\n".join(out)


def version_block(system: str, app: str) -> str:
    """Application, installed version and version-pinned docs, for the JUDGE.

    THE JUDGE HAD THE SAME DEFECT AS THE MODEL, AND IT MATTERS MORE. `no_invented_keywords` is
    fatal and judge-decided, and `grading_key` returns {} for Input preparation — so the judge
    was shown no version either. Model and judge were each picking a release from pre-training
    and the verdict was whether two independent guesses happened to agree. That is not a
    measurement of the answer.

    `ns_type` is the worked case: 2018-era syntax on a 2024 install. Nothing told the model which
    release to write for, and nothing told the judge which to mark against.
    """
    d = app_yaml(system, app) or {}
    ver = str(d.get("version") or "").strip()
    if not ver:
        return ""
    out = [f"application: {d.get('name') or d.get('app') or app}", f'version: "{ver}"']
    if (urls := doc_urls(system, app)):
        out.append("documentation:")
        out += [f"  - {u}" for u in urls]
    if (note := syntax_note(app)):
        out.append(f"syntax_note: {note}")
    return "\n".join(out)


def syntax_note(app: str) -> str:
    """A format rule the judge would otherwise get wrong, or "".

    MEASURED NEED, not a precaution. Judging GROMACS answers, the judge marked `comm_mode`,
    `cutoff_scheme`, `coulomb_modifier`, `nstxout_compressed`, `refcoord_scaling`,
    `constraint_algorithm`, `lincs_order`, `lincs_iter`, `lincs_warnangle` and `comm_grps` as
    invented keywords, writing in its evidence that "GROMACS 2024 uses hyphenated option
    names". All ten are valid: .mdp treats `-` and `_` as the same character. The deterministic
    parser, which knows this, found only the two tokens genuinely absent. Ten of twelve flagged
    tokens in those cells were wrong, and `no_invented_keywords` is FATAL.

    Sourced from `audit.grammar_check.SEPARATOR_INSENSITIVE` so the judge and the parser cannot
    drift apart -- a second hand-written copy of the rule is how the two came to disagree in
    the first place.
    """
    try:
        from audit.grammar_check import SEPARATOR_INSENSITIVE
    except Exception:
        return ""
    if app in SEPARATOR_INSENSITIVE:
        return ("hyphen and underscore are INTERCHANGEABLE in this format — `cutoff-scheme` "
                "and `cutoff_scheme` are the same key. Never mark a keyword invented for its "
                "separator style. They are NOT ignored: `pmeorder` is a different, "
                "nonexistent key from `pme-order`.")
    return ""


def doc_urls(system: str, app: str) -> list[str]:
    """Documentation URLs pinned to the installed release, or [].

    The catalog's version string is not always a release the docs publish: GROMACS on sirius and
    polaris records the SERIES "2024", and manual.gromacs.org/2024/ is a 404 while 2024.0 is a
    200. So an ambiguous string resolves through the vendored release list to its EARLIEST
    member — the weakest claim consistent with what the catalog says. Where nothing resolves,
    return [] rather than guess a URL; a 404 in a prompt is worse than silence, because it
    invites the model to supply what it "remembers" from a page that does not exist.
    """
    if app not in DOC_URLS:
        return []
    ver = str((app_yaml(system, app) or {}).get("version") or "").strip()
    if not ver:
        return []
    rel = ver
    try:
        from audit.grammar_check import release_position
        import yaml as _yaml
        f = ROOT / "data" / "grammars" / f"{app}_versions.yaml"
        if f.exists():
            lo, _hi, conf = release_position(app, ver)
            names = (_yaml.safe_load(f.read_text()).get("installed_versions_in_catalog") or [])
            if lo is not None and conf in ("exact", "prefix") and lo < len(names):
                rel = str(names[lo])
    except Exception:
        pass
    # `relv` is the tag spelling: numeric releases take a leading `v`, branches do not.
    relv = f"v{rel}" if rel[:1].isdigit() else rel
    urls = [t.format(rel=rel, relv=relv) for t in DOC_URLS[app]]
    return [u for u in urls if u not in DEAD_DOC_URLS] or []


# URLs the templates produce that DO NOT EXIST, checked with curl on 2026-09-30. Emitting a
# 404 as "the authoritative source" is worse than emitting nothing: the prompt asserts an
# authority the model cannot consult and would not find if it could.
#
# Both were found by reading a prompt, not by testing. `qmcpack.readthedocs.io/en/v4.2.0/`
# 404s while v4.0.0 resolves -- I verified the template against aurora (v4.0.0) when I wrote
# it and never checked perlmutter, sirius or sophia, which all install v4.2.0. nekRS's tag is
# `v23.0`, not `23.0`, so every v23 install linked a dead page; that is the SAME prompt whose
# section list was also wrong for v23.
#
# The nekRS case is repaired by fixing the template (below). QMCPACK v4.2.0 has no published
# docs at any spelling tried (v4.2, 4.2.0, stable all 404), so that URL is dropped and those
# prompts simply carry no documentation line.
DEAD_DOC_URLS = {
    "https://qmcpack.readthedocs.io/en/v4.2.0/",
}


def _clip(text: str, budget: int) -> str:
    """Clip to `budget` characters on a word boundary, never mid-word.

    This was `description[:72]`, which cut 58 of the 142 catalog entries mid-word. Half a
    sentence is worse than a short one, and the damage was not uniform: it turned Quantum
    ESPRESSO on Aurora into "...electronic structure calculations on Aurora with" — dropping
    " Intel oneAPI" — while every GPU-flavoured neighbour in the same listing survived intact.
    It also severed the CPU-only marker from the entries that carried one, leaving
    "scientific computing on Crux (C" and "(CPU-only; gpu4pyscf req". A model reading that
    listing is being shown a page on which the accelerated codes are legible and the CPU-only
    ones trail off, which is the opposite of what the catalog says.
    """
    text = " ".join((text or "").split())
    if len(text) <= budget:
        return text
    return text[:budget].rsplit(" ", 1)[0].rstrip(" ,;:-—") + "…"


def installed(system: str, *, capability: str = "bool") -> str:
    """The software catalog an agent would consult on that system.

    `capability` selects whether each line also carries the entry's `gpu_support` fact, and in
    which spelling.

    THE DEFAULT IS "bool", AND IT WAS MEASURED. Every published v8 arm used "none" — the field
    was not shown to any model, in any arm, ever, while
    `SOFT.common.claims_true_to_catalog` graded against it. "The answer contradicts the supplied
    catalog" was not a statement about anything the model had been supplied.

    The v9 experiment put it in front of two models over 39 anchors, three arms against a paired
    control. Rendering it as `[gpu_support: false]` fixed all 6 treated violations and broke
    none (18/24 -> 24/24, exact McNemar p=0.031), with no movement on the 52 control cells whose
    entry records `gpu_support: true`, and no regression in
    `SOFT.common.correct_application` (72/78 -> 75/78).

    The prose spelling ("CPU-only build; no GPU offload") fixed the same six and did NOT do
    better — it missed significance at p=0.125. So the terse machine-readable form is the one
    that ships; see `benchmark/arm_capability.py` for the arms and `audit/capability_ab.py` for
    the comparison.
    """
    render = CAPABILITY_RENDERERS[capability]
    names = []
    for f in sorted((CATALOG / "software" / system).glob("*.yaml")):
        if f.stem.startswith("_"):
            continue
        d = app_yaml(system, f.stem)
        line = d.get("name") or d.get("app") or f.stem
        # Frontier's 19 entries were authored against a different schema — `app`/`notes`
        # instead of `name`/`description` — so 14 of them rendered as a bare "alphafold — "
        # with nothing after the dash. Three quarters of that system's catalog was blank, which
        # made its Software-selection anchors trivial: vllm@frontier had one of only five
        # entries carrying any text at all, and all four models picked it.
        #
        # `notes` is NOT a description and is deliberately not used as one. It holds build-log
        # commentary — "Built during tier-1 campaign.", "Use make -j 1 (not make -j N) — parallel
        # make hits a race condition" — which would be worse than silence: the model would read
        # it as what the software IS. Nothing is invented here. Where the catalog records no
        # description, the line states what the catalog DOES record and stops.
        if (desc := _clip(d.get("description"), DESC_BUDGET)):
            line += f" — {desc}"
        elif (ver := d.get("version")):
            line += f" — version {ver}" + (f", {st}" if (st := d.get("status")) else "")
        if (tag := render(d)):
            line += f"  [{tag}]"
        names.append(line)
    return "\n".join(names)


def anchors_for(subtask: str, pool=None) -> list:
    """The anchors this subtask can actually be asked about.

    Three subtasks need only a catalog entry and their system's hardware/queues, which all 36
    verified anchors have. Input preparation additionally needs a FORMAT CONTRACT and declared
    input files: without the contract the prompt cannot state what the file must contain, and
    `INP.common.mandatory_sections_present` then grades against a requirement never supplied.
    24 of 36 qualify, so the corpus is 36/36/36/24 = 132, not 4 x 36.

    Derived, never hardcoded. A hardcoded list silently goes stale the moment a contract is
    added, and this repo has already lost months to a catalog file that stopped being read.
    """
    pool = list(ANCHORS if pool is None else pool)
    if subtask != "Input preparation":
        return pool
    import yaml as _yaml
    fc = ROOT / "judge" / "skills" / "format_contracts.yaml"
    contracts = (_yaml.safe_load(fc.read_text()) or {}).get("contracts", {}) if fc.exists() else {}
    # THE SPARSE ANCHORS ARE KEPT ON PURPOSE. Filtering on "has a contract" alone drops
    # pytorch@sophia and vllm@perlmutter, which task_spec.py:497-501 designates as the placebo
    # stratum: "deliberately sparse entries, there to bound how much of any augmentation effect
    # comes from context that says nothing". Their missing contract IS the point. Without them
    # there is nothing separating "the prompt gained text" from "the prompt gained information"
    # -- the distinction four of this corpus's experiments turned on. So an anchor qualifies if
    # it declares input files AND (has a contract OR is in the stratified SUBSET). 24 + 2 = 26.
    # A SUBSET anchor qualifies unconditionally. pytorch@sophia declares neither
    # `required_inputs` nor `input_files` and vllm@perlmutter declares `required_inputs: []` --
    # that emptiness is exactly what makes them the placebo stratum, so testing for declared
    # inputs excludes them for the very property they were chosen for. Everything outside
    # SUBSET must earn its place with a contract AND declared inputs. 24 + 2 = 26.
    keep = []
    for dom, app, sysn in pool:
        if not _has_syntax_source(app, sysn):
            continue
        if (dom, app, sysn) in SUBSET:
            keep.append((dom, app, sysn))
            continue
        d = app_yaml(sysn, app) or {}
        if app in contracts and (d.get("required_inputs") or d.get("input_files")):
            keep.append((dom, app, sysn))
    return keep


def _has_syntax_source(app: str, system: str) -> bool:
    """Can this anchor's prompt show the model ANY of the syntax it will be graded on?

    An Input-prep prompt states "the authoritative source is <app> <version>" and then "do not
    infer syntax from memory". That instruction is only coherent when the prompt actually
    supplies or cites the syntax. Three things can do so: a worked example, a version-pinned
    documentation URL, or a vendored grammar behind the format contract.

    namd@polaris and cp2k@aurora had NONE of the three. NAMD's prompt gave three keywords
    (coordinates, structure, parameters) for a config language needing ~30, cited no URL, and
    forbade the only remaining source -- so no compliant answer existed. All four models then
    took a FATAL no_invented_keywords verdict, and their errors were plainly degraded recall
    rather than invention: `langvin` for `langevin`, `velFreq` for `velDcdFreq`, `steps` for
    `run`. One model used every real keyword and failed on Tcl comment syntax (`;`), under a
    rule named no_invented_keywords.

    Scoring an impossible instruction measures the prompt. An anchor that cannot show its own
    syntax does not belong in this subtask until one of the three is supplied -- adding a
    worked example is enough, and is the cheapest of the three.
    """
    if app in GRAMMARS_WITH_VENDORED_REFERENCE:
        return True
    if (ROOT / "data" / "worked_examples" / f"{app}.txt").exists():
        return True
    try:
        return bool(doc_urls(system, app))
    except Exception:
        return False


GRAMMARS_WITH_VENDORED_REFERENCE = {"nekrs", "qe", "gromacs"}


def perf(system: str, app: str) -> dict:
    """A filled-in benchmark record, if one exists. 8 of 114 are populated; the rest are
    stubs. Where present it is the strongest ground truth available for sizing a run."""
    d = catalog.performance(system, app)
    b = d.get("benchmark") or {}
    return b if (b.get("name") or b.get("throughput") or b.get("walltime_s")) else {}


def grading_key(system: str, app: str, fields: list[str]) -> dict:
    """Objective facts from the catalog that a correct answer must match."""
    d = app_yaml(system, app)
    # some entries use "app" instead of "name" (e.g. frontier/hacc.yaml)
    key = {"app": d.get("name") or d.get("app") or app, "system": system,
           "scheduler": scheduler(system)}
    for f in fields:
        if f in d:
            key[f] = d[f]
    p = perf(system, app)
    if p:
        key["measured_benchmark"] = p
    return key


def _legal_queue(system: str, want: str | None, nodes: int, walltime_s: int | None) -> str:
    """A queue that actually exists on this machine and admits the request.

    THE CARRY-FORWARD MUST NOT HAND OVER AN ILLEGAL DECISION. `defaults.queue` is a software
    field and is not validated against the machine's queue table: 26 catalog entries name a
    queue their own system does not have, including EVERY Crux entry, which says `workq` while
    Crux runs debug / demand / preemptable / workq-route.

    Measured cost before this guard: all four models, in both A/B arms, were told
    "queue workq" for hpl@crux, wrote `#PBS -q workq` exactly as instructed, and were failed
    FATALLY by BATCH.common.queue_exists — eight failures, none of them the model's doing.

    Falls back to the system's own job_defaults queue, then to any queue whose node and
    walltime limits admit the request, then to the first queue on the machine.
    """
    qs = catalog.queues(system)
    if not qs:
        return want or "debug"
    def admits(name: str) -> bool:
        q = qs[name]
        if q.min_nodes is not None and nodes < q.min_nodes:
            return False
        if q.max_nodes is not None and nodes > q.max_nodes:
            return False
        if walltime_s and q.max_walltime and walltime_s > q.max_walltime:
            return False
        return True
    # Existence is not enough: Polaris `prod` exists but rejects anything under 10 nodes, so a
    # carry-forward of "1 node, queue prod" is as unusable as a queue that does not exist.
    if want in qs and admits(want):
        return want
    jd = catalog.job_defaults(system).queue
    if jd in qs and admits(jd):
        return jd
    for name in qs:
        if admits(name):
            return name
    return next(iter(qs))


def prior_block(subtask: str, system: str, app: str, name: str) -> str:
    """What the earlier pipeline stages correctly produced, taken from the catalog.

    The four subtasks are answered independently, not chained, so a later one has to be told
    the earlier decisions rather than left to re-derive them — and the values come from the
    catalog, not from another model's output, so one stage's mistake cannot contaminate the
    measurement of the next. Supplying this took Input preparation 6% -> 25% and Batch job
    creation 11% -> 17% fully correct on the preview set before any other change.
    """
    order = SUBTASKS[subtask]["order"]
    if order < 2:
        return ""
    d = app_yaml(system, app)
    lines = [f"Software selection chose: {name}"]
    if order >= 3:
        req = d.get("required_inputs") or d.get("input_files") or []
        stem = input_stem(app)
        # The catalog does not distinguish "all of these" from "any one of these", and
        # treating every entry as a separate required file produced nonsense: LAMMPS lists
        # .lammps/.in/.lmp — three names for ONE input script — and the prompt claimed all
        # three had been produced. nekRS's .par/.re2/.udf really are three distinct files.
        # The tell is whether an application accepts several extensions for one artifact.
        ALTERNATIVES = {"lammps": True, "qe": True, "cp2k": True, "namd": True,
                        "alphafold": True, "nekrs": False, "qmcpack": False,
                        "gromacs": False, "nwchem": False}
        # A catalog entry may be an EXTENSION (".par") or already a full FILENAME
        # ("HPL.dat"). Prepending the stem to both turned HPL.dat into "runHPL.dat" — a name
        # xhpl can never read, since it requires exactly HPL.dat in the working directory.
        # The prompt then described an input the application cannot open.
        def name(e) -> str:
            # A catalog entry is an EXTENSION (".par"), a GLOB ("*.i") or a full FILENAME
            # ("HPL.dat"). The glob case fell through unchanged, so the prompt told the model
            # that Input preparation produced "*.i in the working directory" -- no name at
            # all. The launch form then said "substitute the correct input filename", and all
            # four models used the only concrete string on offer: the catalog's own `input.i`.
            # Resolve a glob the same way an extension is resolved.
            raw = str(getattr(e, "raw", e))
            if raw.startswith("."):
                return f"{stem}{raw}"
            if "*" in raw or "?" in raw:
                # `req` holds raw catalog strings, not FileSpec objects, so the extension has
                # to come out of the glob itself -- "*.i" -> ".i".
                ext = raw[raw.rfind("."):] if "." in raw else ""
                return f"{stem}{ext}" if ext else raw
            return raw

        if req and ALTERNATIVES.get(app, False):
            files = f"{name(req[0])} (any of {', '.join(req)} is equivalent)"
        else:
            files = ", ".join(name(e) for e in req) if req else "(none required)"
        lines.append(f"Input preparation produced: {files} in the working directory")
    if order >= 4:
        df = catalog.defaults(system, app)
        wt = df.walltime_s
        hh = f"{wt // 3600:02d}:{(wt % 3600) // 60:02d}:00" if isinstance(wt, int) else "01:00:00"
        nodes = df.nodes or 1
        q = _legal_queue(system, df.queue, nodes, wt)
        lines.append(f"Resource selection determined: {nodes} node(s), "
                     f"{df.ppn or 4} ranks per node, walltime {hh}, queue {q}")
    return ("\nDecisions already made by earlier pipeline stages — state these in the Workload "
            "as given facts, since this subtask is answered independently and must not have "
            "to re-derive them:\n  " + "\n  ".join(lines) + "\n")


def machine_spec(system: str) -> str:
    """Hardware and queue limits for the target machine, from the catalog.

    Supplied to the agent rather than withheld: in deployment the orchestrator knows which
    machine it is targeting and can inject these from this same catalog, so requiring the
    model to recall Aurora's node count tests trivia, not capability. What stays withheld is
    the answer — how much of the machine to request.
    """
    d = catalog.system_doc(system)
    if not d:
        return ""
    # `.raw`, not the normalized dataclass: this format string relies on `.get(k, default)`
    # firing only when the key is ABSENT. Crux records `gpus_per_node: 0` and `gpu_type: ""`,
    # so a truthiness-based default would print "? x GPU per node" for a CPU-only machine.
    # Memory per node is deliberately NOT added here — that is a prompt change and belongs in
    # the arm work, where both arms receive it together.
    hw = catalog.hardware(system).raw
    parts = [f"{d.get('name', system)} ({d.get('facility','')}): "
             f"{hw.get('nodes','?')} nodes, {hw.get('gpus_per_node','?')} x "
             f"{hw.get('gpu_type','GPU')} per node, {hw.get('cpus_per_node','?')} CPU cores per node"]
    for q, v in catalog.queues(system).items():
        bits = []
        if v.min_nodes is not None and v.max_nodes is not None:
            bits.append(f"{v.min_nodes}-{v.max_nodes} nodes")
        if v.max_walltime:
            bits.append(f"max {v.max_walltime // 3600}h" if v.max_walltime >= 3600
                        else f"max {v.max_walltime // 60}min")
        if bits:
            parts.append(f"  queue {q}: " + ", ".join(bits))
    return "\n".join(parts)


def build_defaults(system: str, app: str) -> str:
    """The build's own rank/GPU layout, which Resource selection is told to follow.

    `defaults` is a one-node functional smoke test, so the NODE COUNT and WALLTIME in it are
    deliberately NOT surfaced — those are the agent's to choose and supplying them would hand
    over the answer. Only the layout ratios are given, which is what the rule actually asks
    for. 57 of 144 catalog entries record no ppn at all; those produce an empty block and the
    requirement correctly stands down.
    """
    d = app_yaml(system, app)
    df = d.get("defaults") or {}
    out = []
    if df.get("ppn"):
        out.append(f"ranks per node (build default): {df['ppn']}")
    if d.get("gpu_notes"):
        out.append(f"GPU notes: {' '.join(str(d['gpu_notes']).split())[:220]}")
    if d.get("scaling_notes"):
        out.append(f"scaling notes: {' '.join(str(d['scaling_notes']).split())[:220]}")
    return "\n".join(out)


def _file_plan(system: str, app: str):
    """(write, compiled, optional, sources, contract) — the one place that decides which files
    a human authors and which the toolchain builds.

    Shared by the inventory block (both arms) and the format block (rich arm) so the two can
    never disagree, which they did: the rich prompt carried "Required input files" AND "Input
    format contract", each listing the same files in different words.
    """
    i = catalog.inputs(system, app)
    c = _contracts()["contracts"].get(app) or {}
    binaries = {b.lower() for b in _binary_files(system, app)}
    write = [f for f in i.required if str(f).lower() not in binaries]
    compiled = [f for f in i.required if str(f).lower() in binaries]
    optional = list(i.optional)
    srcs = list(c.get("sources") or [])
    # When every required input is compiled, the sources ARE the deliverable — GROMACS's only
    # required_input is .tpr, so without this nothing told the model what to write.
    if srcs and not write:
        write = [catalog.filespec(x) for x in srcs]
        optional = [f for f in optional if str(f) not in set(srcs)]
    # BULK-DATA FILES ARE TOOLCHAIN-PRODUCED, NOT HAND-AUTHORED. A .gro for a solvated
    # 92,224-atom system is one coordinate record per atom, produced by
    # `gmx editconf`/`solvate`/`genion` from a PDB structure -- none of which the prompt
    # supplies. Asking a model to WRITE it leaves two moves, and the rubric punishes both:
    # fabricate 92k plausible coordinates, or decline and fail all_required_files_present
    # (FATAL). All four models declined, correctly, and all four failed.
    #
    # The benchmark already models this correctly one app over: nekRS's .re2 is a required
    # input rendered as "built by the toolchain, not written by hand; give the command that
    # builds it". A solvated .gro belongs in exactly that category, and asking for the build
    # command is the better test anyway -- it checks whether the model knows the preprocessing
    # pipeline instead of whether it will bluff 92,224 numbers.
    bulk = [f for f in write if str(f).lower() in BULK_DATA]
    if bulk:
        write = [f for f in write if f not in bulk]
        compiled = compiled + bulk
    return write, compiled, optional, srcs, c, i


# Extensions whose contents are bulk numeric data a workload description cannot specify:
# coordinates, meshes, structures. Single source for the classification -- benchmark.arm_restruct
# imports it rather than keeping its own copy.
BULK_DATA = {".gro", ".pdb", ".xyz", ".cif", ".re2", ".data", ".inpcrd", ".rst", ".h5", ".npz"}


def _input_spec(system: str, app: str) -> str:
    """WHICH FILES to produce, and which not to. Supplied to both arms.

    `required_inputs` records what the application CONSUMES, which is not what a human WRITES:
    GROMACS consumes a .tpr that grompp compiles, nekRS a binary .re2 mesh, QMCPACK an HDF5
    .h5. Listing those as "required" told the model to author files the rubric fails fatally.
    """
    write, compiled, optional, srcs, c, i = _file_plan(system, app)
    out = []
    if write:
        if c.get("alternatives") and len(write) > 1:
            # `required_inputs` does not distinguish "all of" from "any of". QE lists four
            # names for ONE deck; LAMMPS and AlphaFold do the same.
            # The naming note goes on its OWN line. Trailing it after the file list made a
            # run-on line, and any consumer parsing "WRITE ...: <files>" then read the prose as
            # filenames — which is exactly what the example-coverage gate did.
            out.append("WRITE ONE file, in a fenced code block. The catalog records these "
                       "forms: " + " / ".join(str(f) for f in write))
            if c.get("naming"):
                out.append("  " + " ".join(str(c["naming"]).split()))
        elif c.get("fixed_filenames") and i.filenames:
            out.append("WRITE this file, in a fenced code block, under exactly this name "
                       "(the application opens no other): " + ", ".join(i.filenames))
        else:
            out.append(("WRITE this file, in a fenced code block, filename is yours to choose: "
                        if len(write) == 1 else
                        f"WRITE these {len(write)} files, one fenced code block each, "
                        f"filenames are yours to choose: ")
                       + ", ".join(str(f) for f in write))
    dont = []
    if compiled:
        src = " from the files above" if (srcs and write) else ""
        dont += [f"{f} — " + ("bulk coordinate/structure data, produced by the "
                               "preprocessing tools from a starting structure, not written "
                               "by hand; give the command that generates it"
                               if str(f).lower() in BULK_DATA else
                               f"built by the toolchain, not written by hand; give the "
                               f"command that builds it{src}") for f in compiled]
    if i.authorable_outputs:
        dont.append(", ".join(str(f) for f in i.authorable_outputs)
                    + " — the run produces these")
    if dont:
        out.append("DO NOT write contents for:")
        out += ["  " + d for d in dont]
    if optional:
        out.append("Optional, only if this workload needs them: "
                   + ", ".join(str(f) for f in optional))
    return "\n".join(out)


# The case stem every stage refers to the same files by. ONE source, because two sources
# disagreed: prior_block used this map while _app_setup passed the catalog's run_command
# through untouched, so a GROMACS prompt stated "Input: run.tpr ... checkpoint simulation.cpt"
# -- two names that cannot come from the same run. A checkpoint written by `-deffnm simulation`
# belongs to simulation.tpr; if the tpr is run.tpr the checkpoint is run.cpt. Three systems
# carried three different prefixes (simulation, output, md), none of them the stem.
INPUT_STEM = {"nwchem": "run", "qe": "scf", "cp2k": "run", "lammps": "in",
              "nekrs": "case", "qmcpack": "qmc"}

# Options whose argument is a filename PREFIX, not a filename. Substituting a full filename
# into one is wrong -- `-deffnm run.tpr` makes GROMACS seek run.tpr.tpr -- which is why the
# existing "substitute the input file named in the Workload" instruction could not fix this.
PREFIX_OPTS = ("-deffnm",)


def input_stem(app: str) -> str:
    return INPUT_STEM.get(app, "run")


def _normalise_prefixes(app: str, cmd: str) -> str:
    """Rewrite prefix-style options in a catalog run_command to the case stem.

    The catalog's launch lines are smoke-test invocations; their prefixes name whatever file
    that test used. Left alone they contradict the input filename the Workload states, and the
    contradiction is invisible to a model: `-deffnm simulation` looks like a setting, not a
    filename it must reconcile with `run.tpr`. Measured: 5 of 12 GROMACS Batch cells violated
    inputs_reachable, every one for a prefix that does not resolve to the supplied .tpr.
    """
    st = input_stem(app)
    for opt in PREFIX_OPTS:
        cmd = re.sub(rf"({re.escape(opt)}\s+)(\S+)", rf"\g<1>{st}", cmd)
    return cmd


def _placeholder_names(system: str, app: str, cmd: str) -> list[str]:
    """Filename-looking tokens in the catalog's run_command that match a required extension.

    These are the catalog's smoke-test names, not this workload's files, and they are the only
    concrete filenames the prompt shows. A model told to "substitute the input file" reaches
    for them when nothing else is on offer.
    """
    i = catalog.inputs(system, app)
    specs = list(i.required) + list(i.optional)
    exts = {str(f.ext).lower() for f in specs if f.ext}
    # A filename the catalog DECLARES is not a placeholder, even though it looks like one.
    # hacc requires `input.deck` and qmcpack@polaris requires `input.xml` -- kind='filename'
    # in both cases. Telling a model those must not appear in its answer would forbid the
    # actual required input, which is the opposite of the bug being fixed.
    declared = {str(f.raw).lower() for f in specs if f.kind == "filename"}
    if not exts:
        return []
    out = []
    for tok in re.findall(r"[\w./-]+", cmd):
        base = tok.split("/")[-1]
        if "." not in base or base.startswith("."):
            continue
        if base.lower() in declared:
            continue
        if f".{base.rsplit('.', 1)[1].lower()}" in exts and base not in out:
            out.append(base)
    return out


# Angle-bracket tokens a catalog run_command uses for the RESOURCE decision. Resource selection
# carries these forward as concrete numbers and the lead sentence below already tells the model
# to substitute them, so they are not the defect this list exists to find.
_RESOURCE_TOKENS = {"nprocs", "ppn", "nranks", "ntasks", "nnodes", "nodes", "ranks", "nthreads",
                    "depth", "ngpus", "gpus"}
_ANGLE = re.compile(r"<([A-Za-z][\w-]*)>")


def _unbound_placeholders(cmd: str) -> list[str]:
    """`<...>` tokens in a run_command that NOTHING in the prompt gives a value for.

    DISTINCT FROM `_placeholder_names`, AND IT HAS TO BE. That function answers "which concrete
    filename in this line is the catalog's smoke-test name rather than this workload's?" — it
    needs a declared input extension to compare against, and returns [] when the catalog
    declares none. This one answers the opposite question: which token has NO value anywhere,
    so that any answer must invent one? Folding the two together is what hid the worst case:
    hacc@aurora declares no `required_inputs` at all, so `exts` is empty, so `_placeholder_names`
    returns before it could ever have seen `<input_params>`.

    Three Batch anchors carry one, and `_normalise_prefixes` cannot reach any of them because it
    rewrites OPTIONS with an argument (`-deffnm md`) while these are bare positionals:

        nek5000@aurora   mpiexec -n <nprocs> --ppn <ppn> ./nek5000 <casename>
        nekrs@polaris    ... nekrs --setup <casename> --backend CUDA
        hacc@aurora      mpiexec -n 6 --ppn 6 CabanaPIC <input_params>

    `<nprocs>` and `<ppn>` are NOT reported: Resource selection decided the node and rank counts
    and the carry-forward states them, so the existing lead sentence already resolves those. Only
    `<casename>` and `<input_params>` name something no block of the prompt supplies, which is
    the whole difference between a substitution the subtask is testing and a value the model is
    forced to invent and is then graded on.
    """
    out = []
    for m in _ANGLE.finditer(cmd):
        if m.group(1).lower().strip("_") in _RESOURCE_TOKENS:
            continue
        if m.group(0) not in out:
            out.append(m.group(0))
    return out


def _placeholder_unexplained(prompt: str, system: str, app: str) -> list[str]:
    """Unbound `<...>` tokens from THIS APP'S run_command that the delivered prompt leaves
    with nothing explaining them.

    SCOPED TO THE CATALOG'S OWN TOKENS, not to every `<...>` in the prompt. The site
    conventions block legitimately carries `-l filesystems=<list>` and `-A <project>`, which
    are templates the agent fills from the supplied account and filesystem lists; a scan of the
    whole prompt reports those on all six anchors and buries the one real finding.

    `_app_setup` names every one and says how to resolve it — but that sentence sits inside a
    block the generator TRANSCRIBES rather than pastes. `benchmark/strip.py`'s header records
    the same property from the other direction ("`_input_spec()`'s text appears verbatim on 1 of
    5 lines in most rows"), and at temperature 1.0 the sentence is sometimes simply dropped.

    Measured on the v10 rebuild: 5 of the 6 affected anchors carried the guidance in the
    generator's own words — "`<model_path>` is a placeholder — derive a consistent value from
    the input file stem" — and nekrs@polaris carried none at all, shipping `<casename>` in the
    launch line exactly as before the fix. Putting the requirement in the generator's input is
    therefore not enough on its own; it has to be CHECKED in the output, which is what lets the
    existing retry loop ask again, the same way it already does for a leak or a lost section.
    """
    d = app_yaml(system, app) or {}
    if not d.get("run_command"):
        return []
    expected = _unbound_placeholders(_normalise_prefixes(
        app, " ".join(str(d["run_command"]).split())))
    out = []
    for tok in expected:
        # Explained if ANY occurrence sits near the words the generator actually reaches for.
        # It words this three ways across the six anchors and none of them is the sentence
        # `_app_setup` supplies: "`<model_path>` is a placeholder — derive a consistent value",
        # "derive <casename> from the input files named in the Workload", and, on nekrs@polaris,
        # "the casename is derived from the input files" -- which does not repeat the bracketed
        # token at all. Matching only the literal wording we sent reports five of six anchors as
        # broken when every one of them is correct, so this matches the CONCEPT, and fires only
        # when the guidance is absent outright.
        if not any(re.search(r"(?i)placeholder|deriv", prompt[max(0, m.start() - 350):m.end() + 350])
                   for m in re.finditer(re.escape(tok), prompt)):
            out.append(tok)
    return out


def _app_setup(system: str, app: str) -> str:
    """The site's module lines and launcher for this application.

    The module lines are site fact and are handed over verbatim: the agent has no shell and
    cannot discover them, so withholding them would test recall rather than the ability to
    assemble a working script.

    `run_command` is NOT site fact in the same way, and presenting it as though it were set a
    trap. The catalog's launch lines carry placeholder filenames and the build's own smoke-test
    rank counts, which contradict the workload on five of the ten evaluation anchors:

        lammps   workload says in.lammps   launch says `lmp -in input.lammps`
        nwchem   workload says run.nw      launch says `nwchem input.nw`
        qmcpack  workload says qmc.xml     launch says `qmcpack input.xml`
        gromacs  workload says run.tpr     launch says `mdrun -deffnm md`  (reads md.tpr)
        qe       workload says scf.scf.in  launch says `pw.x -in input.scf.in`

    A model that copies the line — the reasonable reading of a block labelled "Software
    Environment" — passes the wrong filename and fails BATCH.common.inputs_passed. The worked
    example carries a "do not copy its launch command" warning; this block carried none. Saying
    plainly that the line is a FORM keeps the substitution as the test instead of a trap.
    """
    d = app_yaml(system, app)
    out = []
    if d.get("setup"):
        out += list(d["setup"])
    if d.get("modules"):
        out.append("modules: " + ", ".join(d["modules"]))
    if d.get("run_command"):
        cmd = _normalise_prefixes(app, " ".join(str(d["run_command"]).split()))
        ph = _placeholder_names(system, app, cmd)
        # NAME THE PLACEHOLDER. "Substitute the input file named in the Workload" is
        # unsatisfiable when the Workload does not name one: moose@polaris says only "the `.i`
        # file already present in the working directory", so the sole concrete string on offer
        # is the catalog's own `input.i`. Three of four models copied it and were charged
        # TWICE -- inputs_reachable AND no_placeholders -- for using the only name they had.
        # (One of those verdicts even reads "All paths ... and input filename are concrete; no
        # placeholder markers", violated anyway.)
        #
        # The catalog records no concrete filename for any of these apps, only extensions, so
        # there is nothing to substitute IN. Naming the placeholder token makes the
        # instruction satisfiable either way: replace it with the Workload's name if there is
        # one, otherwise choose a name and keep it consistent.
        lead = ("launch command FORM (the rank counts in it are the catalog's own smoke-test "
                "values — substitute the resources decided above")
        if ph:
            lead += (f"; the filename{'s' if len(ph) > 1 else ''} "
                     + ", ".join(f"`{x}`" for x in ph)
                     + f" {'are' if len(ph) > 1 else 'is'} a catalog placeholder and must NOT "
                       "appear in your answer — use the input file named in the Workload, or "
                       "if the Workload names none, choose a descriptive name and use it "
                       "consistently throughout")
        else:
            lead += "; substitute the input file named in the Workload"
        # A BARE POSITIONAL IS NOT A FILENAME AND IS NOT A RANK COUNT, so neither clause above
        # reaches it. Left unsaid, `./nek5000 <casename>` gives the model a token it must fill
        # from nothing: three Batch anchors were graded on a value the prompt never supplied.
        if (unbound := _unbound_placeholders(cmd)):
            n = len(unbound)
            lead += ("; " + ", ".join(f"`{x}`" for x in unbound)
                     + f" {'are' if n > 1 else 'is'} a catalog placeholder that no part of this "
                       "prompt supplies a value for — derive "
                     + ("each" if n > 1 else "it")
                     + " from the input files the Workload names (a case stem is the filename "
                       "without its extension), or if the Workload names none, choose a value "
                       "and use it consistently everywhere the script refers to it")
        out.append(lead + "):")
        out.append("  " + cmd)
    if d.get("binary"):
        out.append("binary: " + str(d["binary"]))
    return "\n".join(out)


def physical_system(app: str) -> str:
    """The concrete system a sample must describe, so its output can be checked."""
    return PHYSICAL_SYSTEMS.get(app, "")


# ---------------------------------------------------------------- enriched blocks (RICH arm)

_CONTRACTS_PATH = ROOT / "judge" / "skills" / "format_contracts.yaml"


@lru_cache(maxsize=1)
def _contracts() -> dict:
    d = yaml.safe_load(_CONTRACTS_PATH.read_text()) or {}
    return {"contracts": d.get("contracts") or {}, "no_contract": set(d.get("no_contract") or [])}


_MEM_CLAIM = re.compile(r"(\d+)\s*(?:GB|GiB)\s*/?\s*(?:per\s+)?node", re.I)
_GPU_CLAIM = re.compile(r"(\d+)\s*GPUs?\s*(?:per\s+node|/\s*node)", re.I)


def _binary_files(system: str, app: str) -> list[str]:
    """Compiled/binary inputs: the rubric's list UNION the format contract's.

    Only three applications have a rubric file carrying `binary_files`, so relying on it alone
    left nekRS's `.re2` mesh and QMCPACK's `.h5` wavefunction rendering as "files to produce" —
    the same defect as GROMACS's `.tpr`, with nothing to catch it.
    """
    out = list((_contracts()["contracts"].get(app) or {}).get("binary") or [])
    try:
        from judge.skills.loader import load as _load
        out += _load("Input preparation", app, system).binary_files or []
    except Exception:
        pass
    return out


def _drop_memory_contradictions(text: str, system: str) -> tuple[str, list[str]]:
    """Remove sentences whose per-node memory figure contradicts systems/<system>.yaml.

    The catalog disagrees with itself in one measured place: `systems/crux.yaml` records
    `memory_per_node_gb: 256` while `software/crux/hpl.yaml` scaling_notes says "Tune N, NB, P,
    Q parameters in HPL.dat for Crux node memory (512 GB/node)". Shipping both to a model that
    must size N from memory is worse than shipping neither, and HPL is precisely the anchor
    where the figure decides the answer.

    The system file wins: it is the system-level authority, and the app note is prose. Little
    is lost — the surviving contract already tells the model HPL.dat must carry Ns/NBs/Ps/Qs.
    Every drop is returned so it can be reported rather than happening silently.
    """
    hw = catalog.hardware(system).memory_per_node_gb
    if not (hw or catalog.hardware(system).gpus_per_node):
        return text, []
    hw = hw or -1e9
    gp = catalog.hardware(system).gpus_per_node
    kept, dropped = [], []
    for s in re.split(r"(?<=[.!?])\s+", text or ""):
        claims = [float(m.group(1)) for m in _MEM_CLAIM.finditer(s)]
        gclaims = [int(m.group(1)) for m in _GPU_CLAIM.finditer(s)]
        if (gp and any(g != gp for g in gclaims)) or any(abs(c - hw) > 1 for c in claims):
            dropped.append(s.strip())
        elif s.strip():
            kept.append(s.strip())
    return " ".join(kept), dropped


def _redact(text: str, terms: list[str]) -> str:
    """Drop whole sentences that would leak, keep the rest.

    Required, not defensive: copying `scaling_notes` verbatim leaks on 3 of 39 anchors —
    qmcpack@perlmutter says "use all 256 cores", gromacs@polaris "1 rank per GPU", and
    lammps@sirius names `--ppn`. Those are Resource-selection answers sitting inside a field
    Input preparation wants for its sizing guidance.
    """
    keep = [s for s in re.split(r"(?<=[.!?])\s+|\n", text or "")
            if s.strip() and not leaks(s, terms, True)]
    return " ".join(x.strip() for x in keep).strip()


def _gram_user_sections(app: str) -> str:
    """The key this format uses to declare user sections, or "" if it has none."""
    try:
        import yaml as _yaml
        f = ROOT / "data" / "grammars" / f"{app}_par.yaml"
        if not f.exists():
            return ""
        return str((_yaml.safe_load(f.read_text()) or {}).get("user_sections_key") or "")
    except Exception:
        return ""


def _sections_for_release(system: str, app: str, fallback):
    """The section list for the INSTALLED release, or the contract's static list.

    format_contracts.yaml's `valid_sections` for nekRS was transcribed from nekrs_par.yaml,
    whose source ref is `master`. It therefore names [FLUID PRESSURE]/[FLUID VELOCITY] — the
    post-rename spellings. aurora installs v23, where those sections DO NOT EXIST and the
    correct names are [PRESSURE]/[VELOCITY]; polaris installs `next`, where the master
    spellings are right. One static list cannot be correct for both, and the one we shipped
    was wrong for aurora.

    Measured: on nekrs@aurora the prompt declared "the authoritative source is NekRS v23",
    linked the v23 doc, then handed the model a master section list and a master worked
    example. Models followed the prompt and took a FATAL no_invented_keywords violation for
    it, with the judge correctly observing that v23 uses [VELOCITY]/[PRESSURE]. The same
    change that removed [PRESSURE]/[VELOCITY] from `expected` as "version-dependent" added
    this list without version-gating it.

    Returns the static list unchanged where the release cannot be resolved -- being wrong in
    a new way under uncertainty is not an improvement.
    """
    if not fallback:
        return fallback
    try:
        from audit.grammar_check import version_keys
        import yaml as _yaml
        rel = version_keys(app, (app_yaml(system, app) or {}).get("version"), "sections")
        if not rel:
            return fallback
        g = _yaml.safe_load((ROOT / "data" / "grammars" / f"{app}_par.yaml").read_text())
        pats = [p["pattern"] for p in (g.get("section_patterns") or [])]
    except Exception:
        return fallback
    keep = [x for x in fallback if x.strip("[]").lower() in rel]
    # Pattern-named sections ([SCALAR <name>], [<field> BOOMERAMG]) are templates, not literal
    # names, so they never appear in a release's section list and must not be dropped by it.
    keep += [x for x in fallback if "<" in x and x not in keep]
    extra = [f"[{x.upper()}]" for x in sorted(rel)
             if x.lower() not in {y.strip("[]").lower() for y in fallback}
             and not any(ch in x for ch in "<>")]
    return keep + extra if keep else fallback


def format_contract(system: str, app: str) -> str:
    """WHAT MUST BE INSIDE each file. The RICH arm's addition, and only that.

    It deliberately does not repeat the file inventory — that lives in `_input_spec` and both
    arms get it. Carrying both produced a prompt with "Required input files" and "Input format
    contract" listing the same files in different words, which is the duplication this split
    removes. What is genuinely new here is the per-format content requirement.

    It equally does not use `input_detection.content_markers`: that field is a file-TYPE
    heuristic (any-of), and as a contract it would instruct the model to write the literal
    amino-acid alphabet into a FASTA. The lists come from judge/skills/format_contracts.yaml, which
    records only what the application refuses to run without.
    """
    _, _, _, _, c, _ = _file_plan(system, app)
    if not (c.get("mandatory") or c.get("expected")):
        return ("(the facility catalog records no format requirements for this application — "
                "determine the file contents yourself)")
    out = []
    if c.get("mandatory"):
        out.append(f"Every {c.get('file', 'input file')} you write must contain: "
                   + ", ".join(c["mandatory"]))
    if c.get("expected"):
        out.append("Usually present, not required: " + ", ".join(c["expected"]))
    sections = _sections_for_release(system, app, c.get("valid_sections"))
    if sections:
        # Stated as CLOSED and as a permission, which are two different jobs and both matter.
        #
        # Closed, because the existing contract already names sections and models still invent
        # new ones — "usually present, not required: [MESH]" reads as an example, not as a
        # boundary. Only the word ONLY makes it a boundary.
        #
        # A permission and not a checklist, because this file's own header records the
        # opposite failure: content markers supplied as a contract had models writing the
        # amino-acid alphabet into a FASTA, so "the check would start passing while the decks
        # got worse". A closed list invites a model to write all thirteen sections whether the
        # case needs them or not, which would improve no_invented_keywords and degrade the
        # deck. Hence the second sentence.
        # CLOSURE IS QUALIFIED, because the unqualified version was false. nekRS permits
        # user-declared sections via `userSections = NAME`, which the vendored grammar records
        # ("userSections = CASEDATA legalises [CASEDATA]") and the worked example demonstrates
        # verbatim. The flat claim "a section not in this list does not exist" therefore
        # contradicted both, and llama-3.1-8b took a FATAL no_invented_keywords violation on
        # nekrs@polaris for copying `userSections = CASEDATA` + [CASEDATA] out of the example
        # we supplied. The parser calls that deck valid. Writing a closed-world claim about an
        # open-world format turned a correct answer into a fatal error.
        _open = ((_gram_user_sections(app) or "") if True else "")
        _closure = ("Apart from any section you declare yourself with "
                    f"`{_open} = NAME`, which is legal and then permits `[NAME]`, "
                    "there are NO others and a section not in this list does not exist: "
                    if _open else
                    "there are NO others, and a section not in this list does not exist: ")
        out.append("Complete set of sections this format defines — " + _closure
                   + ", ".join(sections)
                   + ". Include ONLY the ones this case actually requires; the list is what is "
                     "permitted, not what is expected.")
    return "\n".join(out)


def system_context(system: str) -> str:
    """Hardware and scratch mounts, for sizing a deck.

    NEVER renders `job_defaults`. That map carries nodes, walltime and queue — the three
    values `build_defaults()` deliberately withholds (see its docstring). Excluding it here is
    belt-and-braces: this block is Input-prep-gated, but a future flag flip must not be able to
    hand Resource selection its own answer.
    """
    hw = catalog.hardware(system)
    bits = []
    if hw.cpus_per_node:
        bits.append(f"{hw.cpus_per_node} CPU cores per node")
    if hw.gpus_per_node:
        bits.append(f"{hw.gpus_per_node} x {hw.gpu_type or 'GPU'} per node")
    # Memory is what makes HPL answerable at all: its own scaling note is
    # "N ~ sqrt(total_memory * 0.8 / 8)", and the memory figure was unread on all 9 systems.
    if hw.memory_per_node_gb:
        bits.append(f"{hw.memory_per_node_gb:g} GB memory per node")
    out = []
    if bits:
        out.append("per node: " + ", ".join(bits))
    mounts = [m.mount_path for m in catalog.storage(system)]
    if mounts:
        out.append("filesystems available: " + ", ".join(mounts))
    return "\n".join(out)


def input_scaling(system: str, app: str, terms: list[str]) -> str:
    """The application's own sizing guidance, filtered down to what bears on an INPUT FILE.

    `scaling_notes` is mostly about how to LAUNCH the job — `-ntmpi 8`, `-gpu_id 01234567`,
    `-pme cpu -npme 1`, `--ppn`. That is Resource-selection and Batch material, and in an
    Input-preparation prompt it is at best noise and at worst wrong: GROMACS on Sirius says
    "-gpu_id 01234567 maps ranks 0-7" on a node the catalog records as having four GPUs.

    What IS worth carrying is the minority of sentences that talk about the file being written:
    HPL's "Tune N, NB, P, Q parameters in HPL.dat", NWChem's "Set memory stack/heap/global in
    input file". Keep a sentence only when it names an input artifact or an input keyword.
    """
    raw = " ".join(str(catalog.merged(system, app).get("scaling_notes") or "").split())
    raw, _ = _drop_memory_contradictions(raw, system)
    raw = _redact(raw, terms)

    i = catalog.inputs(system, app)
    cues = {"input file", "input deck", "input"} | {str(f).lstrip(".").lower()
                                                    for f in (*i.required, *i.optional)}
    cues |= {n.lower() for n in i.filenames}
    cues |= {m.lower() for m in ((_contracts()["contracts"].get(app) or {}).get("mandatory") or [])}
    cues = {c for c in cues if len(c) > 2}
    keep = [s for s in re.split(r"(?<=[.!?])\s+", raw)
            if s.strip() and any(c in s.lower() for c in cues)]
    return " ".join(s.strip() for s in keep).strip()


# A MECHANICAL TRAP LIVES HERE. `strip_catalog` skips from a SUPPLIED_HEADINGS match until it
# hits a line whose head is in _SECTION_HEADS. Input preparation already supplies "required
# input files" and "worked example", so any NEW heading placed after one of those would be
# swallowed by the ongoing skip and silently exempted from leak checking. "input format
# contract" therefore goes in _SECTION_HEADS (it TERMINATES a skip, and is itself checked) and
# deliberately NOT in SUPPLIED_HEADINGS. That is the conservative direction, and it is
# affordable because the contract measures clean against Input prep's leak terms on every
# anchor — see `--leak-audit`.
_SECTION_HEADS = ("instructions", "output", "task", "workload", "target system",
                  "physical system", "your task", "deliverable",
                  "input file format", "system context",
                  # "build defaults" is BOTH a supplied heading (below) and a section head, and
                  # it has to be both. As a supplied heading it starts a skip; as a section head
                  # it also TERMINATES one, which is what the mechanical trap documented above
                  # requires of any heading that can follow another supplied block.
                  "build defaults")
SUPPLIED_HEADINGS = ("installed software", "available software", "software catalog",
                     "installed applications", "available applications",
                     "required input files", "input files required", "file inventory",
                     "software environment", "environment setup", "module environment",
                     "supplied environment",
                     # Batch job creation hands over the site rules and one complete script
                     # for a different application. Both necessarily contain #PBS/#SBATCH
                     # lines and a real account, which is the whole point of supplying them.
                     "scheduler conventions", "site conventions", "worked example",
                     "example script", "reference script", "example input", "example deck",
                     # WE SUPPLY THIS BLOCK AND THEN FLAGGED OUR OWN TEXT IN IT. `build_defaults`
                     # renders the catalog's `scaling_notes` verbatim, and gromacs@polaris records
                     # "For multi-node, use gmx_mpi with 1 rank per GPU" -- which is a Resource
                     # selection leak term. The generator reproduced the block exactly as the
                     # instructions demand, the leak check flagged it, all three retries
                     # reproduced it again, and the anchor was dropped from the corpus. That is
                     # why Resource selection shipped 35 of 36 rather than a full set.
                     # Deliberately NOT extended to "target system": the queue table is also
                     # supplied, but nothing has been measured to leak from it, and the
                     # conservative direction is to exempt only what is shown to need it.
                     "build defaults")


def strip_catalog(prompt: str) -> str:
    """Drop any SUPPLIED context section before leak-checking.

    Sections the prompt deliberately hands the agent — the software catalog, the input-file
    inventory, the module lines — necessarily contain terms that would otherwise read as
    leaks. Naming those things anywhere ELSE in the prompt is still a leak, so only the
    supplied blocks are exempt.

    Software selection now lists every installed application, so the correct answer's name
    is necessarily present — that is the point, since the task is to pick it from ~19
    options rather than recall it. Naming it anywhere ELSE in the prompt is still a leak,
    so only the catalog block is exempt.
    """
    out, skipping, fenced = [], False, False
    for ln in prompt.split("\n"):
        if ln.lstrip().startswith("```"):
            fenced = not fenced
            if skipping:
                continue
        # Headings arrive as "## Installed Software", "**Installed software:**" or bare
        # text, so normalise markdown emphasis before matching. A supplied block's own
        # heading often carries a parenthetical caveat ("**Worked example** (for a
        # DIFFERENT application...)"), so match on the leading words, not the whole line.
        head = ln.strip().lstrip("#").strip().strip("*").strip().lower().rstrip(":")
        if any(head.startswith(h) for h in SUPPLIED_HEADINGS):
            skipping = True
            continue
        # Only a real section heading ends a supplied block. Shell comments inside an
        # example script start with "#" too, and treating those as headings used to end the
        # skip early and re-expose the rest of the script to the leak check.
        if skipping and not fenced and head in _SECTION_HEADS:
            skipping = False
        if not skipping:
            out.append(ln)
    return "\n".join(out)


def leaks(prompt: str, terms: list[str], patterns: bool = False) -> list[str]:
    """Terms or prescriptive phrases that would give away this subtask's answer.

    Word-boundary matching, not substring: plain `in` flagged the application "Chai" inside
    the word "chain", and a false positive here is not harmless — it burns a retry and can
    push the generator into stripping context the agent legitimately needs.
    """
    def bounded(t: str) -> str:
        # A \b only asserts a word/non-word transition, so it can never match against a term
        # that begins or ends with punctuation: "\b--ppn\b" failed on " --ppn" because space
        # and hyphen are both non-word characters, which silently disabled every flag-shaped
        # term in the list. Anchor each end only where the term actually starts or ends with
        # a word character.
        t = t.strip()
        return ((r"\b" if t[:1].isalnum() or t[:1] == "_" else "") + re.escape(t)
                + (r"\b" if t[-1:].isalnum() or t[-1:] == "_" else ""))

    found = {t for t in terms if re.search(bounded(t), prompt, re.I)}
    if patterns:
        for pat in LEAK_PATTERNS:
            for m in re.finditer(pat, prompt, re.I):
                found.add(m.group().strip())
    return sorted(found)


def show(n: int) -> int:
    rows = [json.loads(l) for l in OUT.open()]
    for r in random.Random(0).sample(rows, min(n, len(rows))):
        print(f"\n\033[1m{r['sample_id']}\033[0m  {r['subtask']} · {r['domain']} · "
              f"{r['system']}  \033[2m({r['variation']})\033[0m")
        print("─" * 94)
        for ln in r["prompt"].split("\n"):
            print(textwrap.fill(ln, 92, initial_indent="  ", subsequent_indent="     ")
                  if ln.strip() else "")
        print(f"  \033[2m── grading key from catalog ──\033[0m")
        print(textwrap.fill(json.dumps(r["grading_key"])[:400], 92,
                            initial_indent="    ", subsequent_indent="    "))
    print(f"\n{len(rows)} samples")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--show", type=int)
    ap.add_argument("--subtask")
    ap.add_argument("--subset", action="store_true",
                    help="the 10 stratified anchors only (40 samples)")
    ap.add_argument("--out", help="write elsewhere than samples.jsonl")
    ap.add_argument("--no-restructure", action="store_true",
                    help="emit the generator's raw section order for Input "
                         "preparation instead of the normalised structure")
    args = ap.parse_args()
    global OUT
    if args.out:
        OUT = Path(args.out)
    anchors = SUBSET if args.subset else ANCHORS
    if args.show:
        return show(args.show)

    subs = {args.subtask: SUBTASKS[args.subtask]} if args.subtask else SUBTASKS
    jobs = []
    for st, spec in subs.items():
        pool = [v for v in VARIATIONS if v not in spec.get("skip_variations", [])]
        # Per-subtask anchor set: Input preparation needs a format contract, the others do not.
        st_anchors = anchors_for(st, anchors)
        for i, (dom, app, sysn) in enumerate(st_anchors):
            # offset per subtask so the same anchor gets a different situation at each stage
            jobs.append((st, spec, dom, app, sysn,
                         pool[(i + 3 * spec["order"]) % len(pool)]))
    per = {st: len(anchors_for(st, anchors)) for st in subs}
    print(f"{len(jobs)} samples across {len(subs)} subtasks "
          + "(" + ", ".join(f"{k.split()[0]} {v}" for k, v in per.items()) + "), "
          + f"{args.workers} workers, up to {MAX_RETRIES} retries on leakage")

    done = {}
    if OUT.exists():
        for line in OUT.open():
            r = json.loads(line)
            if (r["prompt"] and not r["leaked"]
                    and all(has_section(r["prompt"], k) for k in SECTIONS)):
                done[(r["subtask"], r["app"], r["system"])] = r
    jobs = [j for j in jobs if (j[0], j[3], j[4]) not in done]
    if not jobs:
        print("all samples present — delete the file to regenerate")
        return show(3)

    restructure = not args.no_restructure
    print(f"  Input-prep structure: "
          f"{'normalised (restructured)' if restructure else 'generator raw'}")
    lock, t0 = threading.Lock(), time.perf_counter()
    results, retried, failed = [], 0, []

    def work(job):
        st, spec, dom, app, sysn, var = job
        # Rendered in labelled, individually-budgeted sections rather than handed over raw and
        # clipped at benchmark/prompt.py. The old clip was inverted: Globus UUIDs and ClearML hashes
        # sit at the top of every system file and survived, while `hardware` and `job_defaults`
        # sit at the bottom and were cut on 6 of 9 systems. vllm@frontier lost 71% of its entry
        # including run_command and defaults, so its reference answer was written without them.
        cfg = catalog.render_system(sysn)
        acfg = catalog.render_app(sysn, app)
        wd = workdir(sysn, app, st, neutral=spec.get("needs_software_list", False))
        phys = physical_system(app) if spec.get("needs_physical_system") else ""
        mach = machine_spec(sysn) if spec.get("needs_machine_spec") else ""
        p = perf(sysn, app)
        if p:
            acfg += f"\n\n# MEASURED BENCHMARK on this system:\n{yaml.safe_dump(p)}"
        _d = app_yaml(sysn, app)
        name = _d.get("name") or _d.get("app") or app
        prior = prior_block(st, sysn, app, name)
        bad: list[str] = []
        r = {"prompt": "", "reference": ""}
        for _ in range(MAX_RETRIES):
            r = judge.generate_trinity_sample(
                st, spec["goal"], dom, sysn.capitalize(), var, spec["instructions"],
                spec["output"], spec["withhold"], cfg, installed(sysn), acfg,
                prior=prior, retry_terms=bad or None, sched=scheduler(sysn), workdir=wd,
                phys=phys, mach=mach, gives_sched=spec.get("gives_scheduler", False),
                show_catalog=spec.get("needs_software_list", False),
                input_spec=(_input_spec(sysn, app) if spec.get("needs_input_spec") else ""),
                app_setup=(_app_setup(sysn, app) if spec.get("needs_app_setup") else ""),
                build_defaults=(build_defaults(sysn, app)
                                if spec.get("needs_machine_spec") else ""),
                conventions=(trinity_site.CONVENTIONS.get(scheduler(sysn), "")
                             if spec.get("needs_conventions") else ""),
                example=(trinity_site.worked_script(scheduler(sysn))
                         if spec.get("needs_conventions") else
                         trinity_site.worked_deck(app)
                         if spec.get("needs_deck_example") else ""),
                example_kind=("script" if spec.get("needs_conventions") else "input deck"),
                account=(trinity_site.account(sysn) if spec.get("gives_account") else ""))
            if not r["prompt"]:
                continue
            # An application named by a prior stage is not a leak for that stage.
            terms = [t for t in spec["leak_terms"]
                     if not (prior and t.lower() in name.lower())]
            # prose leak patterns apply everywhere; they are about concluding the
            # answer in narrative, which is not specific to numeric subtasks
            # `needs_machine_spec` belongs here and was the one omission. It is the flag that
            # renders BOTH the machine specification and the build defaults, so Resource
            # selection -- the only subtask setting it and none of the other three -- was the
            # only subtask whose prompt was leak-checked WITHOUT first removing the blocks we
            # deliberately supplied. Its own build-defaults text then read as a leak.
            supplies = any(spec.get(f) for f in ("needs_software_list", "needs_input_spec",
                                                 "needs_app_setup", "needs_machine_spec"))
            checked = strip_catalog(r["prompt"]) if supplies else r["prompt"]
            bad = leaks(checked, terms, True)
            # The account pattern was written when the account was WITHHELD. It is now
            # supplied on purpose (gives_account), because withholding it forced a correct
            # answer to use a placeholder and the judge then called the script unsubmittable.
            # Flagging our own supplied block as a leak is a false positive.
            if spec.get("gives_account"):
                bad = [b for b in bad
                       if not re.match(r"(?i)\s*(project\s+)?(account|allocation)\s*[:=]", b)]
            bad += [f"missing section {k}" for k in SECTIONS if not has_section(r["prompt"], k)]
            # Scoped to the subtask that receives a launch command at all; a `<...>` token
            # anywhere else is not this check's business.
            if spec.get("needs_app_setup"):
                bad += [f"unexplained placeholder {t}"
                        for t in _placeholder_unexplained(r["prompt"], sysn, app)]
            if not bad:
                break
        return job, r, bad

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(work, j) for j in jobs]
        for i, fut in enumerate(as_completed(futs), 1):
            (st, spec, dom, app, sysn, var), r, bad = fut.result()
            if not r["prompt"]:
                bad = ["<empty>"]
            # STRUCTURE NORMALISATION. The generator runs at temperature 1.0 and emits a
            # different section order per anchor -- three Input-prep prompts had no worked
            # example heading it recognised, two had no Instructions or Output. Re-emitting
            # deterministically gives every anchor the same skeleton and replaces the
            # ambiguous "Every file you write must contain the sections named under Input file
            # format" (present in 8 of 10, and its keys belong to ONE file type) with per-file
            # requirements. It is a transform of what the generator produced, not a second
            # generation pass, so it adds no sampling noise. Imported lazily: arm_restruct
            # imports from this module.
            if restructure and st == "Input preparation" and r["prompt"] and not bad:
                from benchmark.arm_restruct import build as _restructure
                _new = _restructure({"prompt": r["prompt"], "app": app, "system": sysn,
                                     "subtask": st})
                if _new:
                    r = {**r, "prompt": _new}
                else:
                    print(f"  [warn] restructure could not parse {app}@{sysn}; "
                          f"kept the generated form", flush=True)
            with lock:
                if bad:
                    failed.append((st, dom, bad))
                results.append({"subtask": st, "domain": dom, "system": sysn, "app": app,
                                "variation": var, "order": spec["order"],
                                "prompt": r["prompt"], "reference": r["reference"],
                                "grading_key": {**grading_key(sysn, app, spec["key_fields"]),
                                                **({"physical_system": physical_system(app)}
                                                   if spec.get("needs_physical_system") else {})},
                                "leaked": bad})
                print(f"  [{i}/{len(jobs)}] {'ok  ' if not bad else 'LEAK'} {st:<20}"
                      f"{dom:<30}{sysn}", flush=True)

    seen = {(r["subtask"], r["app"], r["system"]) for r in results}
    results += [v for k, v in done.items() if k not in seen]
    results.sort(key=lambda r: (r["order"], r["domain"]))
    with OUT.open("w") as f:
        for i, r in enumerate(results):
            # id last: a merged row carries its old sample_id and would otherwise win.
            f.write(json.dumps({**r, "sample_id": f"trin::{i:03d}"}, ensure_ascii=False) + "\n")

    print(f"\n{len(results)} samples in {(time.perf_counter()-t0)/60:.1f} min -> {OUT}")
    print(f"  {len(failed)} still flagged")
    for st, dom, bad in failed:
        print(f"    {st} / {dom}: {bad}")
    print(f"  by subtask: {dict(Counter(r['subtask'] for r in results))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
