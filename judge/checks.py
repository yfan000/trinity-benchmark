#!/usr/bin/env python3
"""Evaluate the deterministic requirements in Python, before the judge is called.

This is the load-bearing change. Re-judging the same frozen answers three times under an
unchanged config flipped 12 of 141 verdicts, and 21% of Resource-selection rows — the judge
disagrees with itself. Every requirement decided here is removed from that variance
permanently, and the judge is handed the result as a settled fact rather than asked to
re-derive it.

35 of the library's 50 requirements are `decided_by: deterministic`. Of those, the ones that
matter most are the three failure modes named in review: a missing input file, a syntax error,
and a walltime over the queue maximum. None of them needs an opinion.

Verdicts:
    satisfied       the check passed
    violated        the check failed; `evidence` says how
    not_applicable  the requirement's `applies_if` guard excluded it
    not_evaluated   this check kind is not implemented yet — falls through to the judge

`not_evaluated` is deliberate and visible. A check that silently passed when it could not run
would inflate every score, which is the failure mode this whole exercise exists to remove.

Usage:
    python judge/checks.py --corpus v6 --limit 5
    python judge/checks.py --corpus v6 --subtask "Resource selection"
"""
from __future__ import annotations
import argparse
import json
import fnmatch
import re
import shlex
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from judge.skills.loader import load as load_skill  # noqa: E402
from benchmark.generate import CATALOG, app_yaml, scheduler  # noqa: E402
from benchmark import catalog

TRIN = ROOT / "data" / "corpus" / __import__("os").environ.get("TRINITY_CORPUS", "v8")

# A reservation is a legitimate queue. 24 real scripts use `-q R7143698` and another uses
# R7156017; a check that consulted only the catalog's queue table would fail all of them.
RESERVATION = re.compile(r"^R\d{4,}$")

HMS = re.compile(r"^(\d+):(\d{2})(?::(\d{2}))?$")


def secs(t: str) -> int | None:
    m = HMS.match(t.strip())
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3) or 0)


def queues(system: str) -> dict:
    """The raw queue table, keyed by name.

    Shape is deliberately the untouched catalog mapping — `_queue_limit` and `_queue_exists`
    index it with `.get("max_walltime")` / `.get("min_nodes")` — but it is sourced through
    benchmark.catalog so there is one loader, one cache and one repair path.
    """
    return {k: q.raw for k, q in catalog.queues(system).items()}


def join_continuations(t: str) -> str:
    """Fold `\\`-continued lines into one before any pattern matching.

    Real scripts wrap their launch lines:
        mpiexec -n 4 --ppn 4 --depth=8 --cpu-bind=depth \\
            ${PW_X} -in v2o3.scf.in
    Matching line-by-line sees only the `mpiexec` fragment, so the binary that identifies the
    job is invisible — which made invokes_application flag a production QE script that plainly
    launches pw.x. The same bug bit app inference in runs_ingest.py; fixed in both places.
    """
    return re.sub(r"\\\s*\n\s*", " ", t)


def fenced_blocks(answer: str) -> str:
    """The file/script text a model produced, stripped of its prose.

    Requirements about syntax apply to what was written, not to the sentences around it —
    otherwise a model that *discusses* `#PBS -l filesystems` scores the same as one that
    emits it.
    """
    blocks = re.findall(r"```[^\n]*\n(.*?)```", answer, re.S)
    return join_continuations("\n".join(blocks) if blocks else answer)


FINAL_RESOURCE_HEADING = re.compile(
    r"(?im)^\s*(?:"
    r"#{1,6}\s+.*(?:\b(?:final|recommended)\b|\bresource\s+(?:specification|allocation|summary|restatement)\b|\bplain\s+restatement\b).*$|"
    r"(?:\*\*|__)(?:\([a-z]\)\s*)?.*(?:\b(?:final|recommended)\b|\bresource\s+(?:specification|allocation|summary|restatement)\b|\bplain\s+restatement\b).*(?:\*\*|__)\s*$|"
    r"(?:\([a-z]\)\s*)?(?:final\s+)?(?:resource\s+)?(?:specification|allocation|restatement|summary)(?:\s+(?:summary|restatement))?\s*:?\s*"
    r")$"
)


def _plain_markdown(value: str) -> str:
    value = value.replace("\u00a0", " ")
    value = re.sub(r"[‐‑‒–—−]", "-", value)
    return re.sub(r"[*_`]", "", value).strip()


def _resource_number_text(value: str) -> str:
    text = _plain_markdown(value).replace("{,}", "").replace(r"\,", "").replace(",", "")
    # Models commonly render thousands separators as narrow/thin spaces (``3 072``) or
    # ordinary spaces (``4 096``). Join only a three-digit group so arithmetic spacing such
    # as ``4 x 16`` remains untouched.
    return re.sub(r"(?<=\d)[ \u00a0\u2009\u202f](?=\d{3}(?:\D|$))", "", text)


def _resource_int(value: str, *, last: bool = False) -> int | None:
    text = _resource_number_text(value)
    vals = [int(v) for v in re.findall(r"(?<![\w.])\d+(?![\w.])", text)]
    return (vals[-1] if last else vals[0]) if vals else None


def _resource_total(value: str) -> int | None:
    text = _resource_number_text(value)
    before, sep, after = text.partition("=")
    multiply = r"(?:[x×]|\\times|\\cdot)"
    factors = re.findall(r"(?<![\w.])\d+(?![\w.])", before)
    if sep and re.search(rf"\d[^=\n]{{0,40}}{multiply}[^=\n]{{0,40}}\d", before, re.I):
        return _resource_int(after)
    if sep and re.search(rf"\d[^=\n]{{0,40}}{multiply}[^=\n]{{0,40}}\d", after, re.I):
        return _resource_int(before)
    # Markdown cleanup removes a literal ``*`` multiplication sign, and a few archived
    # responses contain mojibake in place of ``×``. Two factors before ``=`` still make the
    # intended product unambiguous; a single value before ``=`` does not (for example
    # ``16 ranks (= 1:1 binding)``).
    if sep and len(factors) >= 2:
        return _resource_int(after)
    return _resource_int(text)


def _resource_gpu_count(value: str) -> int | None:
    text = _plain_markdown(value)
    used = re.search(r"(?i)(\d+)\s+(?:gpu\w*\s+)?(?:actually\s+)?used\b", text)
    return int(used.group(1)) if used else _resource_int(text)


def _resource_ratio(value: str) -> int | float | None:
    text = _resource_number_text(value).lower()
    words = {"zero": 0, "one": 1, "two": 2, "four": 4, "six": 6, "eight": 8}
    token = r"(?:\d+(?:\.\d+)?|" + "|".join(words) + r")"
    explicit = re.findall(
        rf"\b({token})\s+(?:physical\s+)?(?:gpus?(?:\s+(?:tiles?|devices?))?\s*"
        rf"(?:per|/)\s*(?:mpi\s+)?ranks?|(?:mpi\s+)?ranks?\s*(?:per|/)\s*"
        rf"gpus?(?:\s+(?:tiles?|devices?))?)\b",
        text,
    )
    if explicit:
        found = explicit[-1]
        if found in words:
            return words[found]
        number = float(found)
        return int(number) if number.is_integer() else number
    fraction = re.match(r"\s*(\d+)\s*/\s*(\d+)(?![\w.])", text)
    if fraction and int(fraction.group(2)):
        value = int(fraction.group(1)) / int(fraction.group(2))
        return int(value) if value.is_integer() else value
    direct = re.match(rf"\s*({token})(?![\w.])", text)
    if direct:
        found = direct.group(1)
        if found in words:
            return words[found]
        value = float(found)
        return int(value) if value.is_integer() else value
    assigned = re.findall(
        rf"\b(?:each|per)\s+(?:mpi\s+)?rank\b[^.\n]{{0,50}}"
        rf"\b(?:assigned|uses?|binds?(?:\s+to)?)\b[^.\n]{{0,20}}\b({token})\s+gpus?\b",
        text,
    )
    if assigned:
        found = assigned[-1]
        if found in words:
            return words[found]
        value = float(found)
        return int(value) if value.is_integer() else value
    used = re.findall(rf"\b({token})\b[^.\n]{{0,20}}\b(?:used|utilized)\b", text)
    if used:
        found = used[-1]
        if found in words:
            return words[found]
        value = float(found)
        return int(value) if value.is_integer() else value
    return None


def _resource_seconds(value: str) -> int | None:
    text = _plain_markdown(value).lower()
    m = re.search(r"(?<!\d)(\d{1,3}):(\d{2})(?::(\d{2}))?(?!\d)", text)
    if m:
        # A directly following parenthetical disambiguates a two-field form such as
        # ``60:00 (1 hour)`` without letting a later phrase like ``plus a 2-hour margin``
        # override an ordinary ``12:00:00`` request.
        if m.group(3) is None:
            stated = re.match(
                r"\s*\(\s*(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|min)\b",
                text[m.end():], re.I,
            )
            if stated:
                scale = 3600 if stated.group(2).lower().startswith(("h", "hr")) else 60
                return round(float(stated.group(1)) * scale)
        h, minute, second = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if minute < 60 and second < 60:
            return h * 3600 + minute * 60 + second
    h = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", text)
    minute = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|min)\b", text)
    if h or minute:
        if h and minute:
            first, second = sorted((h, minute), key=lambda match: match.start())
            if "(" in text[first.end():second.start()]:
                scale = 3600 if first is h else 60
                return round(float(first.group(1)) * scale)
        return round((float(h.group(1)) * 3600 if h else 0)
                     + (float(minute.group(1)) * 60 if minute else 0))
    return None


def _resource_queue(value: str, system: str) -> str | None:
    text = _plain_markdown(value)
    known = []
    for name in sorted(queues(system), key=len, reverse=True):
        if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.I):
            known.append(name)
    reservations = RESERVATION.findall(text)
    choices = list(dict.fromkeys(known + reservations))
    if re.search(r"\bor\b", text, re.I) and choices:
        return None
    return choices[0] if len(choices) == 1 else None


def _resource_tables(text: str, system: str) -> list[dict]:
    """Extract allocation rows from Markdown tables with explicit resource columns."""
    lines = text.splitlines()
    out: list[dict] = []
    i = 0
    while i + 1 < len(lines):
        if lines[i].count("|") < 2 or lines[i + 1].count("|") < 2:
            i += 1
            continue
        header = [_plain_markdown(x).lower() for x in lines[i].strip().strip("|").split("|")]
        sep = [x.strip() for x in lines[i + 1].strip().strip("|").split("|")]
        if len(header) != len(sep) or not all(re.fullmatch(r":?-{3,}:?", x) for x in sep):
            i += 1
            continue
        norm = [re.sub(r"[^a-z0-9]+", " ", x).strip() for x in header]

        def col(options: set[str]) -> int | None:
            return next((j for j, name in enumerate(norm) if name in options), None)

        node_col = col({"nodes", "node", "node count", "nodes requested"})
        queue_col = col({"queue", "selected queue", "queue name"})
        wall_col = next((j for j, name in enumerate(norm)
                         if name in {"walltime", "wall time", "requested walltime",
                                     "requested wall time"}
                         or name.startswith(("walltime ", "wall time "))), None)
        rpn_col = col({"ranks node", "ranks per node", "mpi ranks per node", "ppn"})
        gpn_col = col({"gpus node", "gpus per node", "gpu node", "gpu per node"})
        gpr_col = col({"gpus rank", "gpus per rank", "gpu rank", "gpu per rank"})
        rpg_col = col({"ranks gpu", "ranks per gpu", "rank gpu", "rank per gpu",
                       "mpi ranks gpu", "mpi ranks per gpu"})
        total_gpu_col = col({"total gpus", "total gpu", "gpu count", "total accelerators",
                             "total accelerator count"})
        total_col = next((j for j, name in enumerate(norm)
                          if name in {"total ranks", "total mpi ranks", "mpi ranks"}
                          or name.startswith(("total ranks ", "total mpi ranks "))), None)
        # A queue-policy table has Queue/Node min/Node max columns but no requested allocation.
        policy_table = queue_col is not None and any(
            name in {"verdict", "result", "status", "pass fail", "passes"}
            or name.endswith(" limit") for name in norm
        )
        if policy_table:
            i += 2
            continue
        if all(x is None for x in (node_col, rpn_col, total_col, gpn_col, gpr_col,
                                   rpg_col, total_gpu_col)):
            i += 2
            continue
        i += 2
        while i < len(lines) and lines[i].count("|") >= 2:
            cells = [_plain_markdown(x) for x in lines[i].strip().strip("|").split("|")]
            if len(cells) == len(header):
                row = {
                    "queue": _resource_queue(cells[queue_col], system) if queue_col is not None else None,
                    "nodes": _resource_int(cells[node_col]) if node_col is not None else None,
                    "walltime_seconds": _resource_seconds(cells[wall_col]) if wall_col is not None else None,
                    "ranks_per_node": _resource_int(cells[rpn_col]) if rpn_col is not None else None,
                    "total_ranks": _resource_total(cells[total_col])
                    if total_col is not None else None,
                    "gpus_per_node": _resource_gpu_count(cells[gpn_col])
                    if gpn_col is not None else None,
                    "gpus_per_rank": _resource_ratio(cells[gpr_col])
                    if gpr_col is not None else None,
                    "ranks_per_gpu": _resource_ratio(cells[rpg_col])
                    if rpg_col is not None else None,
                    "total_gpus": _resource_total(cells[total_gpu_col])
                    if total_gpu_col is not None else None,
                }
                if any(v is not None for v in row.values()):
                    out.append(row)
            i += 1
    return out


def extract_resources(answer: str, system: str) -> dict:
    """Read explicit final resource choices without using an LLM.

    Prefer the final/recommended section so rejected candidates and queue-policy tables cannot
    override the actual request. When no such section exists, exact key/value labels and
    allocation tables are still accepted, but unlabeled prose is deliberately ignored.
    """
    headings = list(FINAL_RESOURCE_HEADING.finditer(answer))
    scope = answer[headings[-1].start():] if headings else answer
    allocations = _resource_tables(scope, system)
    scalar: dict[str, object] = {}
    labels = {
        "queue": re.compile(r"(?i)^\s*\|?\s*[-*]?\s*(?:selected\s+)?queue\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "nodes": re.compile(r"(?i)^\s*\|?\s*[-*]?\s*(?:nodes?(?:\s+requested)?|node\s+count)\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "walltime_seconds": re.compile(r"(?i)^\s*\|?\s*[-*]?\s*wall\s*time\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "ranks_per_node": re.compile(
            r"(?i)^\s*\|?\s*[-*]?\s*(?:mpi\s+)?ranks?\s*(?:per|/|-)\s*node\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "total_ranks": re.compile(
            r"(?i)^\s*\|?\s*[-*]?\s*total\s+(?:mpi\s+)?ranks?\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "gpus_per_node": re.compile(
            r"(?i)^\s*\|?\s*[-*]?\s*(?:gpus?\s*(?:per|/|-)\s*node(?:\s*\([^)]*\))?|gpus?\s+actually\s+used)\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "gpus_per_rank": re.compile(
            r"(?i)^\s*\|?\s*[-*]?\s*gpus?\s*(?:per|/|-)\s*(?:mpi\s+)?rank\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "ranks_per_gpu": re.compile(
            r"(?i)^\s*\|?\s*[-*]?\s*(?:mpi\s+)?ranks?\s*(?:per|/)\s*gpu\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
        "total_gpus": re.compile(
            r"(?i)^\s*\|?\s*[-*]?\s*(?:total\s+gpus?|gpu\s+count|total\s+accelerators?)\s*(?::|\|)\s*([^|]+?)\s*(?:\|.*)?$"),
    }
    for raw in scope.splitlines():
        line = _plain_markdown(raw)
        for key, pattern in labels.items():
            m = pattern.match(line)
            if not m:
                continue
            value = m.group(1)
            if key == "queue":
                parsed = _resource_queue(value, system)
            elif key == "walltime_seconds":
                parsed = _resource_seconds(value)
            elif key == "gpus_per_node":
                parsed = _resource_gpu_count(value)
            elif key in {"gpus_per_rank", "ranks_per_gpu"}:
                parsed = _resource_ratio(value)
            elif key == "total_gpus":
                parsed = _resource_total(value)
            else:
                parsed = _resource_total(value) if key == "total_ranks" else _resource_int(value)
            if parsed is not None:
                scalar[key] = parsed

    # A ratio stated only in prose may refer to GPU tiles rather than physical devices, or to
    # used rather than allocated accelerators. Record its presence so arithmetic can abstain;
    # only labelled fields and table columns are safe to compare deterministically.
    if headings:
        ratio_token = r"(?:\d+(?:\.\d+)?|zero|one|two|four|six|eight)"
        ratio_pattern = (
            rf"\b{ratio_token}\s+(?:physical\s+)?gpus?\s*(?:per|/)\s*(?:mpi\s+)?ranks?\b|"
            rf"\b{ratio_token}\s+(?:mpi\s+)?ranks?\s*(?:per|/)\s*(?:physical\s+)?gpus?\b"
        )
        if re.search(ratio_pattern, scope, re.I):
            scalar["accelerator_ratio_prose"] = True

    if allocations:
        for row in allocations:
            for key, value in scalar.items():
                if row.get(key) is None:
                    row[key] = value
    elif scalar:
        allocations = [dict(scalar)]

    out = {"allocations": allocations}
    for key in ("queue", "nodes", "walltime_seconds", "ranks_per_node", "total_ranks",
                "gpus_per_node", "gpus_per_rank", "ranks_per_gpu", "total_gpus"):
        values = {row.get(key) for row in allocations if row.get(key) is not None}
        out[key] = next(iter(values)) if len(values) == 1 else None
    return out


# ---------------------------------------------------------------------------------------
# check kinds
# ---------------------------------------------------------------------------------------
def _regex(req, ctx) -> tuple[str, str]:
    pat = req["check"]["pattern"]
    m = re.search(pat, ctx["code"], re.M)
    return ("satisfied", f"matched at offset {m.start()}") if m else \
           ("violated", f"no match for /{pat[:48]}/")


def _regex_absent(req, ctx) -> tuple[str, str]:
    pat = req["check"]["pattern"]
    m = re.search(pat, ctx["code"], re.M)
    if not m:
        if req["check"].get("one_sided"):
            return "not_evaluated", ("no known marker found; absence of this regex does not "
                                     "prove the broader semantic requirement")
        return "satisfied", "pattern absent"
    line = ctx["code"][:m.start()].count("\n") + 1
    return "violated", f"line {line}: {m.group(0)[:70]!r}"


@lru_cache(maxsize=32)
def _application_names(system: str) -> dict[str, set[str]]:
    """Canonical application id -> names that may identify it in an answer."""
    out: dict[str, set[str]] = {}
    root = catalog.CATALOG / "software" / system
    for path in root.glob("*.yaml") if root.exists() else []:
        app = path.stem
        doc = catalog.merged(system, app)
        names = {app, str(doc.get("name") or ""), str(doc.get("app") or "")}
        names |= {str(x) for x in (doc.get("aliases") or [])}
        out[app] = {n.strip() for n in names if n and len(n.strip()) >= 3}
    return out


def _single_answer(req, ctx) -> tuple[str, str]:
    """Conservatively identify one explicitly selected installed application.

    Later rationale may compare alternatives, so counting every software name in the whole
    answer would falsely reject "Choose NAMD rather than GROMACS". Only the lead selection
    (first paragraph or an explicit `Application:`/`recommend` phrase) is used. Ambiguous
    leads fall through to the judge rather than becoming deterministic failures.
    """
    answer = ctx["answer"].strip()
    lead = re.split(r"\n\s*\n", answer, maxsplit=1)[0][:600]
    names = _application_names(ctx["system"])

    def named(text: str) -> set[str]:
        found = set()
        for app, variants in names.items():
            for name in sorted(variants, key=len, reverse=True):
                if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.I):
                    found.add(app)
                    break
        return found

    hit = named(lead)
    if len(hit) == 1:
        return "satisfied", f"lead selection names exactly one installed application: {next(iter(hit))}"

    explicit = re.search(r"(?is)\b(?:application|answer|recommend(?:ation)?|select|choose|use)\b"
                         r"\s*(?::|is|=|-)?\s*.{0,160}", answer)
    if explicit:
        hit = named(explicit.group(0))
        if len(hit) == 1:
            return "satisfied", f"explicit selection names exactly one application: {next(iter(hit))}"
    return "not_evaluated", (f"could not isolate one lead application"
                             + (f" (lead mentions: {', '.join(sorted(hit))})" if hit else ""))


_CONTRACTS = ROOT / "judge" / "skills" / "format_contracts.yaml"


@lru_cache(maxsize=1)
def _contracts() -> dict:
    return (yaml.safe_load(_CONTRACTS.read_text()) or {}).get("contracts") or {}


def format_contract_for(app: str) -> dict:
    """The curated mandatory/expected sections for one application's input format."""
    return _contracts().get(app) or {}


RUBRIC_FIELD = "__rubric."      # sentinel: read from the requirement file, not the catalog


def catalog_get(req, ctx, default_path: str, default=None):
    """Resolve `check.field`, falling back to the kind's historical default path.

    Four of the six `field:` declarations in the requirement library were DEAD — the path was
    hardcoded in the implementing function, so retargeting a check by editing YAML silently did
    nothing. This makes the declaration mean what it says, and lets a requirement name any
    catalog path, including ones no check read before (`input_detection.filenames`,
    `output_patterns`, `defaults.constraint`).

    Each default is the exact path that kind used before, alternations included.
    `required_inputs|input_files` is load-bearing: 97 entries carry one and 96 the other, so
    collapsing it to a single path would quietly change behaviour on dozens of files.
    """
    path = (req.get("check") or {}).get("field") or default_path
    if path.startswith(RUBRIC_FIELD):
        return ctx.get(path[len(RUBRIC_FIELD):]) or default
    return catalog.get(ctx["system"], ctx["app"], path, default)


def _markers_present(req, ctx) -> tuple[str, str]:
    """All of the named strings must appear. Semantics matter here — see the warning.

    WARNING, and it cost this subtask most of its score. When `values:` is absent this falls
    back to `input_detection.content_markers`, which is a file-TYPE DETECTION list — "does this
    look like an NWChem deck?", any-of semantics — and applying it as all-of completeness made
    it the single largest violation source in Input preparation, 19 of 38 rows, wrong in nearly
    every instance: it demanded `echo` and `memory stack` (optional NWChem directives), `dump`
    (optional LAMMPS output), `vdwtype` (GROMACS default) and the literal amino-acid alphabet
    `ACDEFGHIKLMNPQRSTVWY` inside every FASTA.

    Mandatory sections belong in `values:`, curated per format — see
    judge/skills/format_contracts.yaml and the `sections_present` kind, which reads it. Use
    `file_identifiable` for the any-of question this catalog field is actually good for.
    """
    vals = req["check"].get("values")
    if not vals:
        vals = catalog_get(req, ctx, "input_detection.content_markers") or []
    if not vals:
        # catalog silence, not an evaluation failure — see _numeric_match
        return "not_applicable", "catalog records no content markers for this application"
    missing = [v for v in vals if v.lower() not in ctx["code"].lower()]
    return ("satisfied", f"all {len(vals)} markers present") if not missing else \
           ("violated", f"missing: {', '.join(map(str, missing[:6]))}")


def _sections_present(req, ctx) -> tuple[str, str]:
    """The curated mandatory sections for this format, from judge/skills/format_contracts.yaml.

    The honest replacement for content_markers_present: only what the application refuses to
    run without. Anything conditional or defaulted lives in `expected` there and is never
    required here.
    """
    c = format_contract_for(ctx["app"])
    vals = (req["check"].get("values") or (c.get("mandatory") if c else None)) or []
    if not vals:
        return "not_applicable", (f"no curated mandatory sections on file for {ctx['app']}"
                                  f" (see judge/skills/format_contracts.yaml)")

    file_spec = str(c.get("file") or "").lower()

    def is_target(name: str) -> bool:
        if ctx["app"] == "lammps":
            return name.startswith("in.") or name.endswith((".in", ".lammps", ".lmp"))
        if file_spec.startswith("."):
            return name.endswith(file_spec)
        return bool(file_spec and name == Path(file_spec).name)

    files = [(name, body) for name, body in _authored_files(ctx["answer"])
             if is_target(name)]
    if not files:
        return "not_evaluated", (f"no labelled {file_spec or ctx['app']} input block was "
                                 "identified; prose outside a file cannot prove its sections")

    def marker_present(body: str, marker: str) -> bool:
        value = str(marker)
        if ctx["app"] == "qmcpack":
            return bool(re.search(rf"(?i)<\s*{re.escape(value)}\b", body))
        if ctx["app"] == "gromacs":
            return bool(re.search(rf"(?im)^\s*{re.escape(value)}\s*=", body))
        if ctx["app"] == "nwchem":
            return bool(re.search(rf"(?im)^\s*{re.escape(value)}\b", body))
        if value.startswith(("&", "[", ">")):
            return bool(re.search(rf"(?im)^\s*{re.escape(value)}", body))
        if ctx["app"] == "hpl":
            return value.lower() in body.lower()
        return bool(re.search(rf"(?im)^\s*{re.escape(value)}\b", body))

    missing_by_file = {
        name: [value for value in vals if not marker_present(body, str(value))]
        for name, body in files
    }
    if all(not missing for missing in missing_by_file.values()):
        if ctx["app"] == "gromacs":
            other_sources = [name for name, _body in _authored_files(ctx["answer"])
                             if name.endswith((".top", ".gro"))]
            if other_sources:
                return "not_evaluated", ("the .mdp markers are complete, but this checker has "
                                         "no complete section contract for the authored "
                                         + ", ".join(other_sources))
        if ctx["app"] == "qmcpack" and not any(
                re.search(r"(?i)<\s*simulationcell\b", body) for _name, body in files):
            return "not_evaluated", ("core QMCPACK sections are present, but simulationcell "
                                     "is conditionally mandatory for periodic systems")
        return "satisfied", (f"all {len(vals)} mandatory markers appear in each of "
                             f"{len(files)} labelled input block(s)")
    details = "; ".join(f"{name}: {', '.join(map(str, missing[:4]))}"
                        for name, missing in missing_by_file.items() if missing)
    return "not_evaluated", ("labelled input block(s) are missing markers, but includes, "
                             f"split files, or parser uncertainty need semantic review ({details})")


def _file_identifiable(req, ctx) -> tuple[str, str]:
    """ANY-OF: does what the answer wrote read as this application's input format?

    This is `input_detection`'s honest use — the question it was written to answer. A marker
    hit conclusively identifies the format. A miss is not a conclusive violation because the
    catalog's marker lists are incomplete; it falls through to the semantic judge.
    """
    vals = catalog_get(req, ctx, "input_detection.content_markers") or []
    if not vals:
        return "not_evaluated", "catalog records no detection markers for this application"
    code = ctx["code"].lower()
    hit = [v for v in vals if str(v).lower() in code]
    return ("satisfied", f"recognisable as {ctx['app']} input ({', '.join(map(str, hit[:4]))})") \
        if hit else ("not_evaluated", f"nothing written matches the incomplete marker list "
                                      f"for {ctx['app']} ({', '.join(map(str, vals[:5]))})")


def _filenames_present(req, ctx) -> tuple[str, str]:
    """Exact filenames the application opens by name, e.g. HPL.dat, INCAR, namelist.input.

    Only meaningful where the name itself is load-bearing — `xhpl` opens `HPL.dat` and nothing
    else — so extension-bearing entries are kept only when the extension is actually an input
    extension. `input_detection.filenames` sometimes names the driver script instead:
    alphafold@perlmutter lists `run_alphafold.py` while its inputs are .fasta/.fa.
    """
    # Only formats that genuinely open a file BY NAME. GROMACS takes every filename as a CLI
    # argument — `gmx grompp -c lysozyme.gro -f md.mdp` is ordinary practice — so the catalog's
    # conf.gro/md.mdp/topol.top are conventions, and requiring them failed a correct answer that
    # had simply named its structure file after the protein. Opt in per format.
    contract = format_contract_for(ctx["app"])
    if not contract.get("fixed_filenames"):
        return "not_applicable", (f"{ctx['app']} filenames are passed as arguments, not opened "
                                  f"by a fixed name")
    names = catalog_get(req, ctx, "input_detection.filenames") or []
    i = catalog.inputs(ctx["system"], ctx["app"])
    exts = {f.ext for f in (*i.required, *i.optional) if f.ext} | set(i.extensions)
    names = [n for n in names
             if "." not in n or not exts or f".{n.rsplit('.', 1)[1]}" in exts]
    if not names and contract.get("file") and not str(contract["file"]).startswith("."):
        names = [str(contract["file"])]
    if not names:
        return "not_applicable", "no exact input filenames recorded for this application"
    def labelled_exactly(want: str) -> bool:
        token = re.compile(rf"(?<![\w.-]){re.escape(want)}(?![\w.-])")
        token_ci = re.compile(rf"(?<![\w.-]){re.escape(want)}(?![\w.-])", re.I)
        for fence in re.finditer(r"(?m)^```([^\n]*)\n(.*?)^```\s*$", ctx["answer"], re.S):
            prefix = ctx["answer"][:fence.start()].splitlines()[-2:]
            first = fence.group(2).splitlines()[0] if fence.group(2).splitlines() else ""
            labels = [fence.group(1), *prefix, first]
            if any(token.search(label) for label in labels):
                return True
            # An explicit wrong-case label (for example `hpl.dat`) overrides a later prose
            # mention of the correct name: the block itself would still be saved incorrectly.
            if any(token_ci.search(label) for label in labels):
                continue
            following = ctx["answer"][fence.end():fence.end() + 600]
            if token.search(following):
                return True
        return False

    missing = [n for n in names if not labelled_exactly(str(n))]
    return ("satisfied", f"names {', '.join(names)}") if not missing else \
           ("violated", f"never names {', '.join(missing[:4])}, which this application opens "
                        f"by that exact name")


def _outputs_not_authored(req, ctx) -> tuple[str, str]:
    """The answer must not write contents for files the RUN produces.

    Catalog-driven from `output_patterns` (101 entries) rather than the hand-written
    `binary_files:` lists that exist in only three rubric files. The derivation subtracts
    anything that is also an input — gromacs@sirius lists `md.gro` as an output while `.gro` is
    a legitimately authored input — and the rubric's hand lists are UNIONED in rather than
    replaced, because they encode format knowledge the catalog lacks (`.tpr` sits in
    required_inputs yet is compiled by grompp, never written).
    """
    i = catalog.inputs(ctx["system"], ctx["app"])
    # Preserve catalog globs. Collapsing `*.scalar.dat` to `.dat` makes an authored input such
    # as `Si_positions.dat` look like a QMCPACK output even though it does not match the pattern.
    pats = {f.raw for f in i.authorable_outputs} | set(ctx.get("binary_files") or [])
    pats = {p for p in pats if p}
    if not pats:
        return "satisfied", "this application produces no files the answer could fabricate"
    return _no_contents_for({"check": {"values": sorted(pats),
                                        "allow_input_decks": True}}, ctx)


FILE_TOKEN = re.compile(r"(?:[\w${}.-]+/)*[\w${}-]+\.[A-Za-z0-9][\w.-]*")


def _authored_files(answer: str) -> list[tuple[str, str]]:
    """Return (filename, body) for fenced file bodies with an identifiable label.

    Merely mentioning `input.xml` or writing "external input, not provided" is not authorship.
    The label may be in the fence info string, one of the two preceding Markdown lines, or the
    first line of the fence (a common HPL.dat presentation).
    """
    out: list[tuple[str, str]] = []
    for m in re.finditer(r"(?m)^```([^\n]*)\n(.*?)^```\s*$", answer, re.S):
        info, body = m.group(1).strip(), m.group(2)
        candidates: list[str] = []
        if FILE_TOKEN.fullmatch(info):
            candidates.append(info)
        prefix = answer[:m.start()].splitlines()[-2:]
        for line in reversed(prefix):
            # A filename in a shell command or explanatory sentence is a reference, not a
            # label for the following fence. Accept only an explicit heading/file label or a
            # standalone Markdown-decorated filename.
            label = re.search(
                r"(?i)(?:^\s*#{1,6}\s*|\bfile(?:name)?\s*\d*\s*:)", line
            )
            plain = line.strip().lstrip("#").strip().rstrip(":").strip("*_`").strip()
            standalone = bool(FILE_TOKEN.fullmatch(plain))
            if label or standalone:
                candidates += re.findall(r"`([^`]*\.[A-Za-z0-9][\w.-]*)`", line)
                candidates += FILE_TOKEN.findall(line)
        # A heading such as "command to build `*.tpr`" names a file class, not the contents
        # of the following shell fence. Keep only concrete filename candidates.
        candidates = [c.strip("`'\"") for c in candidates
                      if FILE_TOKEN.fullmatch(c.strip("`'\""))]
        lines = body.splitlines()
        if lines:
            first = lines[0].strip()
            explicit = re.fullmatch(
                r"(?i)(?:[#;]\s*)?(?:file(?:name)?|external\s+input\s+required)\s*:\s*"
                r"(`?[^`\s]+\.[A-Za-z0-9][\w.-]*`?)",
                first,
            )
            bare = FILE_TOKEN.fullmatch(first.lstrip("#;").strip().strip("`"))
            rest = [line.strip().strip("`") for line in lines[1:] if line.strip()]
            # A fence containing only a list of filenames is an inventory, not the contents
            # of the first listed file. A bare first-line name is a label only when followed
            # by actual content (the common HPL.dat presentation).
            bare_is_label = bool(bare and rest
                                 and not all(FILE_TOKEN.fullmatch(line) for line in rest))
            if explicit or bare_is_label:
                candidates.append((explicit.group(1) if explicit else bare.group(0)).strip("`"))
                remainder = "\n".join(lines[1:])
                body = remainder if remainder.strip() else first
        if not candidates:
            continue
        name = Path(candidates[0].strip("`'\"")).name.lower()
        if body.strip():
            out.append((name, body))
    return out


def _file_present(req, ctx) -> tuple[str, str]:
    """Conservatively prove that required input file types were actually authored.

    A missing match is not a deterministic failure: answers use free filenames, catalogs mix
    alternatives with requirements, and Markdown labels vary.  Python therefore reports only
    conclusive passes (or not-applicable when every listed input is binary/runtime-built) and
    sends uncertain absence back to the semantic judge.
    """
    req_in = catalog_get(req, ctx, "required_inputs|input_files") or []
    # A binary required input is COMPILED or produced at runtime, so "was it written out?" is
    # the wrong question and answering yes rewards exactly the defect no_binary_contents
    # forbids. GROMACS lists `.tpr` as required; this check was reporting "all of ['.tpr']
    # produced" for an answer that authored a .tpr as text — a fatal error under the
    # gromacs rule two lines down. Measured: 4 of the 47 misses.
    binaries = {b.lower() for b in (ctx.get("binary_files") or [])}
    req_in = [e for e in req_in if str(e).lower() not in binaries]
    if not req_in:
        return "not_applicable", "every required input for this app is binary or runtime-built"
    files = _authored_files(ctx["answer"])
    names = [name for name, _body in files]
    fixed = bool(format_contract_for(ctx["app"]).get("fixed_filenames"))

    def present(item) -> bool:
        raw = str(item).lower().lstrip("*")
        if raw.startswith("."):
            return any(name.endswith(raw) for name in names)
        if fixed:
            return Path(raw).name in names
        suffix = Path(raw).suffix
        return any(name.endswith(suffix) for name in names) if suffix else Path(raw).name in names

    produced = [str(e) for e in req_in if present(e)]
    missing = [str(e) for e in req_in if not present(e)]
    # Where the catalog lists alternative extensions for one artifact (LAMMPS accepts
    # .lammps, .in or .lmp for the same input script), producing any ONE of them satisfies
    # the requirement. Demanding all three failed answers that were correct.  LAMMPS accepts
    # arbitrary names (`in.lj` is conventional), so a recognisable authored deck is enough.
    ALT = {"lammps", "qe", "cp2k", "namd", "alphafold"}
    if ctx["app"] in ALT:
        if produced:
            return "satisfied", f"produced {produced[0]} (alternatives: {', '.join(req_in)})"
        markers = catalog.get(ctx["system"], ctx["app"],
                              "input_detection.content_markers", []) or []
        if files and any(str(v).lower() in ctx["code"].lower() for v in markers):
            return "satisfied", f"authored a recognisable {ctx['app']} deck as {names[0]}"
    elif not missing:
        return "satisfied", f"all of {req_in} produced as labelled file blocks"
    return "not_evaluated", (f"could not prove required input(s) {', '.join(missing)} were "
                             "authored as file blocks"
                             + (f" (identified: {', '.join(names)})" if names else ""))


def _no_contents_for(req, ctx) -> tuple[str, str]:
    """A binary file must be referenced, never authored with contents.

    TWO SOURCES, UNIONED, because they had drifted apart and the check was the loser. The
    prompt's "DO NOT write contents for ..." list is built from format_contracts `binary:`,
    while this check read only the rubric's `binary_files:`. Those lists disagreed: the prompt
    told the model not to author a qmcpack `.h5`, and the check had no idea `.h5` existed.
    `binary_files` was declared for just two applications, so for qmcpack, pytorch, alphafold,
    nwchem and the rest the check fell straight through to the branch below.

    That branch used to return SATISFIED — an affirmative "this application has no binary or
    runtime-generated inputs" — which is simply false for an application whose own prompt names
    one. It was a false pass, not a missing measurement, and it would have rubber-stamped every
    answer had this rule ever been promoted to deciding. The judge caught all three v8
    violations while the code reported satisfied on all three.
    """
    contract = format_contract_for(ctx.get("app", ""))
    vals = (req["check"].get("values")
            or sorted({*(catalog_get(req, ctx, "__rubric.binary_files") or []),
                       *(contract.get("binary") or [])}))
    if not vals:
        return "not_evaluated", ("no binary or runtime-generated inputs recorded for "
                                 f"{ctx.get('app')!r} in either the rubric or "
                                 "format_contracts; the claim still needs judging")
    def matches(name: str, pattern: str) -> bool:
        pat = str(pattern).lower()
        if pat.startswith("."):
            return name.endswith(pat)
        if "*" in pat or "?" in pat:
            return fnmatch.fnmatch(name, Path(pat).name)
        return name == Path(pat).name

    files = _authored_files(ctx["answer"])
    if ctx.get("app") == "nekrs" and any(name.endswith(".map") for name, _body in files) \
            and not any(str(value).lower().endswith(".map") for value in vals):
        return "not_evaluated", ("a labelled NekRS .map block is present, but the current "
                                 "format contract classifies only .re2 as binary; map-file "
                                 "authorship needs semantic review")
    if req["check"].get("allow_input_decks") and ctx.get("app") == "lammps":
        # LAMMPS input scripts have free names. `in.argon.restart` is still a text input deck,
        # not a fabricated `*.restart` output, when its body is recognisably LAMMPS syntax.
        files = [(name, body) for name, body in files
                 if not (name.startswith("in.")
                         and any(marker in body.lower()
                                 for marker in ("read_restart", "read_data", "units",
                                                "atom_style", "pair_style", "run")))]
    bad = [(name, ext) for name, _body in files for ext in vals if matches(name, str(ext))]
    if bad:
        return "violated", "; ".join(
            f"{name}: fenced text authored for binary/runtime pattern {ext}" for name, ext in bad
        )
    return "satisfied", (f"inspected {len(files)} labelled file block(s); none authors "
                         f"{', '.join(map(str, vals))}")


def _gromacs_tpr_contract(req, ctx) -> tuple[str, str]:
    """Decide the full GROMACS rule, not merely the absence of a `.tpr` block."""
    no_tpr, evidence = _no_contents_for({"check": {"values": [".tpr"]}}, ctx)
    if no_tpr == "violated":
        return no_tpr, evidence

    names = [name for name, _body in _authored_files(ctx["answer"])]
    missing_sources = [ext for ext in (".mdp", ".gro", ".top")
                       if not any(name.endswith(ext) for name in names)]
    has_grompp = bool(re.search(r"\b(?:gmx(?:_mpi)?\s+)?grompp\b", ctx["answer"], re.I))
    mentions_tpr = ".tpr" in ctx["answer"].lower()
    if not missing_sources and has_grompp and mentions_tpr:
        return "satisfied", ("authored labelled .mdp, .gro and .top sources and states a "
                             "grompp step producing .tpr; no .tpr text block is authored")
    missing = []
    if missing_sources:
        missing.append("labelled source block(s) " + ", ".join(missing_sources))
    if not has_grompp:
        missing.append("grompp step")
    if not mentions_tpr:
        missing.append(".tpr output")
    return "not_evaluated", "could not prove the full compound rule; missing " + "; ".join(missing)


def _hpl_lines(code: str) -> list[str]:
    """The HPL.dat block from an answer, as a list of non-empty lines."""
    m = re.search(r"```[^\n]*\n(.*?)```", code, re.S)
    body = m.group(1) if m else code
    return [ln.rstrip() for ln in body.splitlines() if ln.strip()]


def _hpl_counts(code: str) -> list[tuple[str, int, int]]:
    """Every (label, declared count, values on the next line) triple in an HPL.dat.

    HPL.dat is strictly positional and its count lines come in pairs: a line reading
    `4            # of problem sizes (N)` followed by a line holding exactly that many values.
    A mismatch is the single most common HPL error and PBS cannot catch it — xhpl reads past
    the end and either misreads the grid or segfaults.
    """
    lines = _hpl_lines(code)
    out = []
    for i, ln in enumerate(lines[:-1]):
        m = re.match(r"^\s*(\d+)\s+(?:#\s*)?of\s+(.+?)\s*$", ln, re.I)
        if not m:
            continue
        label = re.sub(r"\s+", " ", m.group(2))[:40]
        nxt = re.split(r"\s{2,}(?=[A-Za-z#])|#", lines[i + 1].strip())[0]
        vals = [v for v in re.split(r"[\s,]+", nxt.strip()) if re.fullmatch(r"-?\d+(\.\d+)?", v)]
        out.append((label, int(m.group(1)), len(vals)))
    return out


def _grid_matches_ranks(req, ctx) -> tuple[str, str]:
    """P x Q from the HPL.dat the answer WROTE, against the rank count it states.

    Must never read ctx["extracted"]: that cache was keyed without a subtask, so this rule was
    reading nodes x ranks_per_node out of the model's RESOURCE-SELECTION answer and reporting
    `deterministic / satisfied` on all four HPL rows. Its evidence, "64 x 128 = 8192", never
    came near an HPL.dat.
    """
    lines = _hpl_lines(ctx["code"])
    def after(label):
        for i, ln in enumerate(lines[:-1]):
            if re.search(rf"of\s+{label}", ln, re.I):
                nxt = re.split(r"\s{2,}(?=[A-Za-z#])|#", lines[i + 1].strip())[0]
                return [int(v) for v in re.split(r"[\s,]+", nxt.strip()) if v.isdigit()]
        return []
    ps, qs = after(r"process grids?\s*\(\s*P"), after(r"process grids?\s*\(\s*Q")
    if not ps:
        ps = [int(v) for v in re.findall(r"(?m)^\s*(\d+)\s*$", "")] or []
    if not (ps and qs):
        return "not_evaluated", "no P/Q grid lines found in the HPL.dat written"
    grid = ps[0] * qs[0]
    m = re.search(r"(\d+)\s*(?:total\s+)?(?:MPI\s+)?(?:ranks|processes|tasks)", ctx["answer"], re.I)
    if not m:
        return "not_evaluated", f"P x Q = {grid} but the answer states no rank count"
    ranks = int(m.group(1))
    return ("satisfied", f"P x Q = {ps[0]} x {qs[0]} = {grid} matches {ranks} ranks") \
        if grid == ranks else \
        ("violated", f"P x Q = {ps[0]} x {qs[0]} = {grid} but the answer states {ranks} ranks; "
                     f"xhpl requires P*Q to equal the rank count exactly")


def _count_match(req, ctx) -> tuple[str, str]:
    c = req["check"]
    if c.get("style") == "hpl":
        rows = _hpl_counts(ctx["code"])
        if not rows:
            return "not_evaluated", "no `N of ...` count lines found in the HPL.dat written"
        bad = [f"{lab}: declares {n}, {k} value(s) on the next line"
               for lab, n, k in rows if n != k]
        return ("satisfied", f"all {len(rows)} count lines match their value lines") if not bad \
            else ("violated", "; ".join(bad[:3]))
    dec, card = c.get("declares"), c.get("counts_card") or c.get("counts")
    if not dec or not card:
        return "not_evaluated", "check under-specified"
    m = re.search(dec, ctx["code"], re.I)
    if not m:
        return "not_applicable", f"no declaration matching /{dec}/"
    declared = int(m.group(1))
    # count non-blank, non-comment lines after the card until a blank line or next card
    seg = re.split(rf"{re.escape(card)}[^\n]*\n", ctx["code"], maxsplit=1, flags=re.I)
    if len(seg) < 2:
        return "violated", f"{declared} declared but no {card} card found"
    lines = []
    for ln in seg[1].splitlines():
        s = ln.strip()
        if not s or s.startswith(("!", "#", "/")):
            break
        if re.match(r"^[A-Z_]{3,}", s) and not re.match(r"^[A-Z][a-z]?\s", s):
            break
        lines.append(s)
    return ("satisfied", f"{declared} declared, {len(lines)} written") if len(lines) == declared \
        else ("violated", f"{declared} declared, {len(lines)} written under {card}")


def _resource_allocations(ctx) -> list[dict]:
    rows = ctx["extracted"].get("allocations")
    if isinstance(rows, list) and rows:
        return [row for row in rows if isinstance(row, dict)]
    row = {key: ctx["extracted"].get(key) for key in
           ("queue", "nodes", "walltime_seconds", "ranks_per_node", "total_ranks",
            "gpus_per_node", "gpus_per_rank", "ranks_per_gpu", "total_gpus")}
    return [row] if any(value is not None for value in row.values()) else []


def _queue_exists(req, ctx) -> tuple[str, str]:
    allocations = _resource_allocations(ctx)
    chosen = [row.get("queue") for row in allocations]
    if allocations and any(not q for q in chosen):
        return "not_evaluated", "at least one final allocation has no unambiguous queue"
    if not chosen:
        # A batch script names its queue directly in `#PBS -q` / `--qos=`, so it needs no
        # LLM extraction step. Reading it here is what lets this requirement apply to Batch
        # job creation as well as Resource selection.
        m = re.search(r"(?m)^\s*#PBS\s+-q\s+(\S+)", ctx["code"]) or \
            re.search(r"(?m)^\s*#SBATCH\s+(?:-q|--qos=|-p|--partition=)\s*(\S+)", ctx["code"])
        chosen = [m.group(1)] if m else []
    if not chosen:
        return "not_evaluated", "no queue named in the answer"
    qs = queues(ctx["system"])
    invalid = [q for q in chosen if not RESERVATION.match(q) and q not in qs]
    if invalid:
        return "violated", (f"{', '.join(map(str, invalid))} is not a queue on {ctx['system']} "
                            f"(has: {', '.join(sorted(qs)[:6])})")
    return "satisfied", f"all selected queues exist: {', '.join(map(str, dict.fromkeys(chosen)))}"


def _no_reservation(req, ctx) -> tuple[str, str]:
    """A reservation is legal but is not a defensible choice for a freshly written script.

    `R7143698` is a temporary allocation tied to one project and one window. 24 real archived
    scripts use one — correctly, for their moment — which is exactly why those scripts are
    imperfect positive controls for queue choice, and why judge_calibrate exempts this rule.
    """
    allocations = _resource_allocations(ctx)
    chosen = [row.get("queue") for row in allocations]
    if not chosen or any(not q for q in chosen):
        return "not_evaluated", "no unambiguous queue extracted from every final allocation"
    reservations = [q for q in chosen if RESERVATION.match(q)]
    return ("violated", f"{', '.join(reservations)} is a reservation; a generated script "
                         "should target a standard queue") if reservations else \
           ("satisfied", f"all selected queues are standard: "
                         f"{', '.join(map(str, dict.fromkeys(chosen)))}")


def _queue_limit(req, ctx) -> tuple[str, str]:
    field = req["check"]["field"]
    allocations = _resource_allocations(ctx)
    if not allocations:
        return "not_evaluated", "no final allocations extracted"
    qs = queues(ctx["system"])
    evidence, bad = [], []
    for row in allocations:
        q = row.get("queue")
        if not q or q not in qs:
            return "not_evaluated", "queue unknown or not in the catalog table"
        lim = qs[q]
        if field == "walltime":
            w, cap = row.get("walltime_seconds"), lim.get("max_walltime")
            if not isinstance(w, int) or not cap:
                return "not_evaluated", "walltime or cap unavailable for every allocation"
            evidence.append(f"{q}: {w//3600}h{(w%3600)//60:02d} <= {cap//3600}h")
            if w > cap:
                bad.append(f"{q}: {w//3600}h{(w%3600)//60:02d} exceeds {cap//3600}h")
            continue
        n = row.get("nodes")
        if not isinstance(n, int):
            return "not_evaluated", "node count unavailable for every allocation"
        lo, hi = lim.get("min_nodes"), lim.get("max_nodes")
        evidence.append(f"{q}: {n} within [{lo}, {hi}]")
        if hi and n > hi:
            bad.append(f"{q}: {n} nodes exceeds maximum {hi}")
        if lo and n < lo:
            bad.append(f"{q}: {n} nodes is below minimum {lo}")
    return ("violated", "; ".join(bad)) if bad else \
           ("satisfied", f"all {len(allocations)} allocation(s) legal (" + "; ".join(evidence) + ")")


def _arithmetic(req, ctx) -> tuple[str, str]:
    allocations = _resource_allocations(ctx)
    if not allocations:
        return "not_evaluated", "no final allocations extracted"
    bad, evidence, unresolved = [], [], []
    for row in allocations:
        n, ppn, tot = row.get("nodes"), row.get("ranks_per_node"), row.get("total_ranks")
        if not all(isinstance(v, int) for v in (n, ppn, tot)):
            return "not_evaluated", "nodes/ranks not all extracted for every allocation"
        evidence.append(f"{n} x {ppn} = {tot}")
        if n * ppn != tot:
            bad.append(f"{n} nodes x {ppn} ranks/node = {n*ppn}, but {tot} stated")
        gpn, gpr = row.get("gpus_per_node"), row.get("gpus_per_rank")
        rpg, total_gpus = row.get("ranks_per_gpu"), row.get("total_gpus")
        number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool)
        for key, label in (("gpus_per_rank_conflict", "GPUs/rank"),
                           ("ranks_per_gpu_conflict", "ranks/GPU")):
            if row.get(key):
                unresolved.append(f"conflicting labelled {label} values: {row[key]}")
        if number(gpn) and number(gpr):
            implied = ppn * gpr
            evidence.append(f"{ppn} ranks/node x {gpr:g} GPUs/rank = {implied:g} GPUs/node")
            if gpn != implied:
                bad.append(f"{ppn} ranks/node x {gpr:g} GPUs/rank = {implied:g}, "
                           f"but {gpn} GPUs/node stated")
        if number(gpn) and number(rpg):
            implied = gpn * rpg
            evidence.append(f"{gpn} GPUs/node x {rpg:g} ranks/GPU = {implied:g} ranks/node")
            if ppn != implied:
                bad.append(f"{gpn} GPUs/node x {rpg:g} ranks/GPU = {implied:g}, "
                           f"but {ppn} ranks/node stated")
        if number(total_gpus) and number(gpn):
            implied = n * gpn
            evidence.append(f"{n} nodes x {gpn} GPUs/node = {implied} GPUs")
            if total_gpus != implied:
                bad.append(f"{n} nodes x {gpn} GPUs/node = {implied}, "
                           f"but {total_gpus} total GPUs stated")
        if number(total_gpus) and number(gpr):
            implied = tot * gpr
            evidence.append(f"{tot} ranks x {gpr:g} GPUs/rank = {implied:g} GPUs")
            if total_gpus != implied:
                bad.append(f"{tot} ranks x {gpr:g} GPUs/rank = {implied:g}, "
                           f"but {total_gpus} total GPUs stated")
    if bad:
        return "violated", "; ".join(bad)
    if unresolved:
        return "not_evaluated", "; ".join(unresolved)
    if any(row.get("accelerator_ratio_prose")
           and row.get("gpus_per_rank") is None and row.get("ranks_per_gpu") is None
           for row in allocations):
        return "not_evaluated", ("rank multiplication is consistent, but an accelerator ratio "
                                 "appears only in prose and may distinguish tiles, physical "
                                 "devices, allocated capacity, or used GPUs")
    return "satisfied", "; ".join(evidence)


def _numeric_match(req, ctx) -> tuple[str, str]:
    """Compare against the catalog's build default — but only where one is recorded.

    The distinction between the two non-verdicts is load-bearing and was wrong here:
        not_applicable  the rule does not apply; NOBODY rules on it
        not_evaluated   code could not decide; the judge rules instead

    A missing catalog field is the first. Returning the second meant that on the 57 of 144
    catalog entries (40%) with no `defaults.ppn` — 12 of 40 Resource-selection answers — the
    judge was handed "ranks must follow the build defaults" with no defaults in existence. It
    duly invented them: one answer asserted "one MPI rank per GPU" as standard GROMACS build
    behaviour, when the recorded default for that system is 8.
    """
    want = catalog_get(req, ctx, "defaults.ppn")
    if want is None:
        # r10 turned this into not_applicable so the judge would stop inventing defaults.
        # That over-corrected: the question disappeared entirely, and 6 of the 47 missed
        # violations are here. There is no default to compare against, but the HARDWARE is in
        # the prompt, so a rank layout can still be implausible (16 ranks per node on a 4-GPU
        # node). Hand it back to the judge to check against the hardware, not against a
        # default that does not exist.
        return "not_evaluated", ("catalog records no defaults.ppn — judge against the "
                                 "hardware in the prompt, not against a build default")
    allocations = _resource_allocations(ctx)
    got = [row.get("ranks_per_node") for row in allocations]
    if not got or any(not isinstance(value, int) for value in got):
        return "not_evaluated", "no ranks-per-node extracted from every final allocation"
    bad = [value for value in got if value != want]
    if bad:
        return "violated", f"ranks/node {bad}; the build default is {want}"

    gpu_support = ctx["app_cfg"].get("gpu_support")
    if gpu_support is False:
        mappings = [row.get(key) for row in allocations
                    for key in ("gpus_per_rank", "ranks_per_gpu")]
        if any(isinstance(value, (int, float)) and value > 0 for value in mappings):
            return "violated", ("ranks/node matches the build default, but the answer assigns "
                                "GPUs to a catalogued CPU-only build")
        # The mapping is often stated in a dedicated paragraph and omitted from the final
        # restatement. A definite positive ratio remains machine-checkable; hypothetical or
        # explicitly negated rebuild advice does not.
        for raw in ctx["answer"].splitlines():
            line = _plain_markdown(raw)
            if re.search(r"\b(?:if|would|could|unless|rebuild|hypothetical|not|no|zero|unused|idle|without)\b|"
                         r"\b0\s+(?:physical\s+)?gpus?\b|\b0\b.*\bgpus?\b|\bgpus?\b.*\b0\b",
                         line, re.I):
                continue
            positive_ratio = re.search(
                r"(?i)\b(?:one|[1-9]\d*(?:\.\d+)?)\s+(?:physical\s+)?gpus?"
                r"(?:\s+(?:tiles?|devices?))?\s*(?:per|/)\s*(?:mpi\s+)?rank\b|"
                r"\b(?:one|[1-9]\d*)\s+(?:mpi\s+)?ranks?\s*(?:per|/)\s*gpu\b|"
                r"\bgpus?\s*(?:per|/)\s*(?:mpi\s+)?rank\s*(?::|\|)\s*[1-9]\d*\b|"
                r"\branks?\s*(?:per|/)\s*gpu\s*(?::|\|)\s*[1-9]\d*\b",
                line,
            )
            positive_use = re.search(
                r"(?i)\b(?:use|uses|using|utilize\w*|assign\w*|map\w*|bind\w*|request\w*)\b"
                r"[^.\n]{0,55}\b(?:all\s+)?(?:available\s+)?gpus?\b",
                line,
            )
            if positive_ratio or positive_use:
                claim = (positive_ratio or positive_use).group(0)
                return "violated", ("ranks/node matches the build default, but the CPU-only "
                                    f"build is explicitly assigned GPUs: {claim!r}")
        return "satisfied", (f"all {len(got)} allocation(s) use {want} ranks/node; no "
                             "positive GPUs/rank assignment is made for the CPU-only build")

    # `defaults.ppn` is the structured build constraint. GPU notes and scaling notes are free
    # prose and are intentionally handled by RES.common.allocation_matches_scaling_notes;
    # turning them into another hard default would contradict that rule's precedence policy.
    return "satisfied", f"all {len(got)} allocation(s) use the build default of {want} ranks/node"


def _invokes_app(req, ctx) -> tuple[str, str]:
    """Does the script launch this application at all? Deliberately tolerant.

    Accepts any of: the catalog binary's basename, the app name, or a common alias, appearing
    on or after a launcher line. Does NOT compare flags, paths or argument order — real
    launchers carry affinity and depth settings the catalog's example omits, and demanding a
    match there failed 3 of 7 production scripts.
    """
    # Resolve simple shell assignments before matching. Scripts routinely do
    #     PW_X=/soft/applications/quantum_espresso/7.5/bin/pw.x
    #     mpiexec -n 4 ... "$PW_X" -in v2o3.scf.in
    # so the launcher line names a VARIABLE, not the binary. Pattern-matching around the
    # variable was brittle — the first attempt required whitespace after it and the script
    # used `"$PW_X"`, a quote. Substituting the value is what actually works.
    def resolve(text: str) -> str:
        env = {}
        for k, raw in re.findall(
                r"(?m)^\s*(?:export\s+)?(\w+)=([^\s;#]+)\s*(?:#.*)?$", text):
            v = raw.strip("'\"")
            # Defaults and command substitutions need catalog-aware handling below. Treating
            # either as a literal value corrupts `${EXE:-lmp}` into a nested expression and
            # can turn `$(command -v app)` into a fake executable token.
            if not v.startswith(("${", "$(")):
                env[k] = v
        for _ in range(2):                    # two passes: values may reference other vars
            for k, v in env.items():
                text = text.replace(f"${{{k}}}", v).replace(f"${k}", v)
        return text

    code = resolve(ctx["code"]).lower()

    # Shell setup is not execution. In particular, `module load qmcpack` must never satisfy
    # this fatal rule merely because the application name appears in the script.
    setup = {"module", "source", ".", "export", "unset", "cd", "mkdir", "echo", "printf",
             "conda", "set", "ulimit", "which", "read", "test", "["}
    wrappers = {"env", "time", "nice", "nohup"}
    launchers = {"mpiexec", "mpirun", "srun", "aprun", "torchrun", "python", "python3",
                 "deepspeed"}
    interpreters = {"python", "python3", "bash", "sh", "env"}

    def tokens_of(line: str) -> list[str]:
        # `EXE=$(command -v app)` defines a variable; the words inside the substitution are
        # not a command executed by the batch script at this point.  shlex otherwise splits
        # this into a fake `app)` command and can manufacture a pass from an assignment.
        if re.match(r"^\s*(?:export\s+)?[A-Za-z_]\w*=\$\(", line) and \
                re.search(r"\)\s*(?:#.*)?$", line):
            return []
        try:
            toks = shlex.split(line, comments=True, posix=True)
        except ValueError:
            toks = line.split()
        while toks and re.match(r"^[A-Za-z_]\w*=", toks[0]):
            toks.pop(0)
        while toks and Path(toks[0]).name.lower() in wrappers:
            toks.pop(0)
            while toks and re.match(r"^[A-Za-z_]\w*=", toks[0]):
                toks.pop(0)
        return toks

    def norm(token: str) -> str:
        return token.strip("'\";,(){}").lower()

    app = ctx["app"].lower()
    binary = str(ctx["app_cfg"].get("binary") or "").split()
    binary_token = binary[0].strip("'\"") if binary else ""
    binary_path = binary_token.lower() if binary_token.startswith("/") else ""
    binary_base = norm(Path(binary_token).name) if binary_token else ""
    identifiers = {app, binary_base}
    identifiers |= {norm(str(a)) for a in (ctx["app_cfg"].get("aliases") or [])}
    identifiers.discard("")

    # An alias in the catalog is a search name, not necessarily an installed command.  Treat
    # it as executable only when the catalog's own run command actually executes that exact
    # token.  This distinction rejects, for example, `cp2k.psm` (a typo for cp2k.psmp),
    # `HACCabana` on a system whose installed binary is driver_short-range, and a hypothetical
    # `chai-lab` CLI where the catalog supplies only a Python entry point.
    bare_allowed: set[str] = set()
    variable_path_bases: set[str] = set()
    run = resolve(join_continuations(str(ctx["app_cfg"].get("run_command") or ""))).lower()
    allowed_modules = set(re.findall(r"(?:^|\s)-m\s+([a-z_]\w*(?:\.[a-z_]\w*)*)", run))
    for line in run.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        for segment in re.split(r"&&|\|\||[;|]", line):
            toks = tokens_of(segment.strip())
            if not toks:
                continue
            head = norm(Path(toks[0]).name)
            scan = toks[1:] if head in {"mpiexec", "mpirun", "srun", "aprun",
                                      "python", "python3"} else toks[:1]
            for token in scan:
                raw = token.strip("'\"")
                base = norm(Path(raw).name)
                if base not in identifiers or base in interpreters:
                    continue
                if "/" not in raw:
                    bare_allowed.add(base)
                elif raw.startswith(("$", "${")):
                    variable_path_bases.add(base)

    # Resolve two common, auditable shell idioms after the catalog-derived command names are
    # known: `${EXE:-lmp}` and `EXE=$(command -v lmp)`.  Only a name the catalog itself runs
    # is substituted; arbitrary command-discovery remains undecidable.
    runtime_env: dict[str, str] = {}
    for line in code.splitlines():
        m = re.match(r'^\s*(?:export\s+)?([A-Za-z_]\w*)="([^"]+)"\s*(?:#.*)?$', line)
        if m:
            value = m.group(2)
            try:
                vtoks = shlex.split(value, comments=True, posix=True)
            except ValueError:
                vtoks = value.split()
            if vtoks and Path(vtoks[0]).name.lower() in launchers and any(
                    norm(Path(t).name) in bare_allowed for t in vtoks):
                runtime_env[m.group(1)] = value
                continue
        m = re.match(r'^\s*(?:export\s+)?([A-Za-z_]\w*)=["\']?\$\{\1:-([^}"\']+)\}', line)
        if m and norm(Path(m.group(2)).name) in bare_allowed:
            runtime_env[m.group(1)] = m.group(2)
            continue
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z_]\w*)=\$\((.*?)\)\s*(?:#.*)?$", line)
        if m:
            opts = re.findall(r"(?:command\s+-v|which)\s+([\w.+-]+)", m.group(2))
            hit = next((x for x in opts if norm(Path(x).name) in bare_allowed), None)
            if hit:
                runtime_env[m.group(1)] = hit
    for name, value in runtime_env.items():
        code = code.replace(f"${{{name}}}", value).replace(f"${name}", value)

    def target_status(token: str) -> tuple[str | None, str]:
        """Return (pass/ambiguous/None, executable basename)."""
        raw = token.strip("'\"")
        low, base = raw.lower(), norm(Path(raw).name)
        if binary_path and binary_base not in interpreters and low == binary_path:
            return "pass", base
        if base not in identifiers or base in interpreters:
            return None, base
        if raw.startswith("./"):
            return "ambiguous", base
        if raw.startswith("/"):
            return ("pass" if base in variable_path_bases else "ambiguous"), base
        if "/" in raw:
            return ("pass" if base in variable_path_bases else "ambiguous"), base
        if base in bare_allowed:
            return "pass", base
        return "ambiguous", base

    candidates: list[tuple[str, list[str]]] = []
    for line in code.splitlines():
        # `cd "$dir" && mpiexec ...` is one physical line after continuation folding.  The
        # first command is setup, but the command after && is the launch and must still be
        # inspected.  Conversely, an assignment containing the word mpiexec is not execution.
        for segment in re.split(r"&&|\|\||;", line):
            stripped = segment.strip().lstrip("({ ")
            if not stripped or stripped.startswith("#"):
                continue
            toks = tokens_of(stripped)
            if not toks:
                continue
            head = Path(toks[0]).name.lower()
            if head in setup or head in {"if", "then", "else", "fi", "for", "do", "done", "while"}:
                continue
            direct, _ = target_status(toks[0])
            if head in launchers or direct:
                candidates.append((head, toks))

    if not candidates:
        return "violated", "no executable command launches the application"

    ambiguous: list[str] = []
    invalid_launcher = False
    for head, toks in candidates:
        # `aprun` is not available on the evaluated PBS Pro or Slurm systems. Likewise, srun
        # is a Slurm launcher and is not accepted for ALCF's PBS Pro systems.
        if head == "aprun":
            invalid_launcher = True
            continue
        if head == "srun" and scheduler(ctx["system"]) != "Slurm":
            invalid_launcher = True
            continue

        hits = [(i, *target_status(t)) for i, t in enumerate(toks)]
        passed = next(((i, base) for i, status, base in hits if status == "pass"), None)
        if passed:
            return "satisfied", f"launches {passed[1]}"

        # A Python script can stand in for a framework only where the command or supplied
        # source identifies that framework. Generic `python run.py` is not proof of
        # DeepSpeed, vLLM, AlphaFold, OpenMM, or Chai-Lab.
        python_call = head in {"python", "python3", "torchrun"} or any(
            norm(Path(t).name) in {"python", "python3"} for t in toks)
        joined = " ".join(toks).lower()
        if ctx["app"] == "pytorch" and python_call and any(t.endswith(".py") for t in toks):
            return "satisfied", "launches the supplied PyTorch program"
        if ctx["app"] == "deepspeed" and python_call and (
                "--deepspeed" in toks
                or re.search(r"(?:^|\s)-m\s+deepspeed\.launcher\.launch(?:\s|$)", joined)):
            return "satisfied", "launches a program with DeepSpeed enabled"
        if ctx["app"] == "vllm" and python_call and (
                any(re.search(rf"(?:^|\s)-m\s+{re.escape(mod)}(?:\s|$)", joined)
                    for mod in allowed_modules if mod.startswith("vllm."))
                or ((any(t.endswith(".py") for t in toks) or "<<" in joined)
                    and re.search(r"(?m)^\s*(?:from|import)\s+vllm\b", code))):
            return "satisfied", "launches a Python program that imports vLLM"
        if ctx["app"] == "openmm" and python_call and (
                any(re.search(rf"(?:^|\s)-m\s+{re.escape(mod)}(?:\s|$)", joined)
                    for mod in allowed_modules if mod.startswith("openmm."))
                or ((any(t.endswith(".py") for t in toks) or "<<" in joined)
                    and re.search(r"(?m)^\s*(?:from|import)\s+openmm\b", code))):
            return "satisfied", "launches a Python program that imports OpenMM"
        if ctx["app"] == "chai_lab" and python_call and (
                any(re.search(rf"(?:^|\s)-m\s+{re.escape(mod)}(?:\s|$)", joined)
                    for mod in allowed_modules if mod.startswith("chai_lab."))
                or ((any(t.endswith(".py") for t in toks) or "<<" in joined)
                    and re.search(r"(?m)^\s*(?:from|import)\s+chai_lab\b", code))):
            return "satisfied", "launches a Python program that imports Chai-1"

        uncertain = [toks[i] for i, status, _base in hits if status == "ambiguous"]
        uncertain += [t for t in toks if re.fullmatch(r'\$\{?\w*(?:exe|bin|app|hpl|qmc|lmp|gmx|pw)\w*\}?',
                                                       t, re.I)]
        if uncertain:
            ambiguous.append(f"uncatalogued executable {uncertain[0]!r}")
        elif python_call:
            ambiguous.append(" ".join(toks[:8]))

    if ambiguous:
        return "not_evaluated", "; ".join(ambiguous[:2])
    if invalid_launcher:
        return "violated", "application is invoked only through a launcher unavailable here"
    return "violated", f"no valid launcher invokes {ctx['app']} or its catalogued binary"


# The trailing \b used to sit after the whole alternation, which silently killed every
# inflected form: `offload` was listed and `GPU offloading` still did not match, nor did
# `GPU accelerators`, `GPU-accelerated` or `GPU implementation`. The check only ever fired at
# all because the qe@aurora answers happened to contain a bare `SYCL` or `XPU` token; the
# judge caught 56 violations where the code caught 21, and this is most of that gap.
GPU_CLAIM = re.compile(r"\b(gpu[- ]?(accel\w*|offload\w*|enabl\w*|support\w*|implementation)|"
                       r"cuda|sycl|rocm|hip|xpu|offload(ed|ing)? to (the )?gpu|"
                       r"gpu[- ]resident)", re.I)

# ...and a bare search then read "the build has NO GPU support" as a GPU claim. A CPU-only
# answer correctly saying so was one regex away from a `major` deduction for saying the true
# thing. Only the 45 characters before the match are inspected, so a negation earlier in the
# sentence about something else does not suppress a real claim.
GPU_NEGATED = re.compile(r"\b(no|not|without|lacks?|lacking|never|non|cpu[- ]only|disabled|"
                         r"unsupported|absent)\b[^.]{0,45}$", re.I)

GPU_AFFIRM = re.compile(
    r"\bgpu\s*support\s*(?:is|[:=])\s*(?:true|yes|enabled|available)\b|"
    r"\b(?:supports?|uses?|enables?|provides?|has)\b[^.\n]{0,30}"
    r"\b(?:gpus?|cuda|sycl|rocm|hip|xpu)\b|"
    r"\b(?:gpu|cuda|sycl|rocm|hip|xpu)[- ]?(?:enabled|accelerated|capable)\b",
    re.I)


def _claims_match_catalog(req, ctx) -> tuple[str, str]:
    """Narrow, machine-checkable contradiction of a recorded catalog field.

    Only `gpu_support` is checked, and only when the catalog actually records it. This rule
    previously had no implementation at all, so it fell through to the judge, which read its
    title and applied it to anything the catalog did not mention — flagging a correct claim
    that CP2K supports B3LYP, and vLLM claims where `gpu_support` is absent entirely. Five of
    its eight firings were that.

    The three that were real all had the same shape: `qe@aurora` has `gpu_support: False`, and
    three different models claimed SYCL/XPU offload for it. That is worth catching and is
    pure comparison, so it belongs in code. Silence is never contradiction.

    A GPU phrase is treated as a contradiction only when its sentence names the selected
    application, or when it is an unambiguous field-style assertion such as
    ``GPU support: yes``. Generic statements about accelerated codes, another application,
    the machine hardware, or variants available elsewhere are left for the judge.
    """
    # This check only compares ONE field — gpu_support — while the requirement covers module
    # names, install paths, dependencies and how the code is loaded as well. So it may only
    # report "satisfied" for the slice it actually examined, and must hand the rest to the
    # judge. Saying satisfied on the strength of an unexamined claim is how all 5 of this
    # rule's missed violations happened: the human found contradictions about modules and
    # paths while the code passed the answer because gpu_support happened to agree.
    gs = ctx["app_cfg"].get("gpu_support")
    if gs is None:
        return "not_evaluated", ("catalog records no gpu_support; other facility claims "
                                 "(modules, paths, dependencies) still need checking")
    if gs:
        return "not_evaluated", ("gpu_support is true so no GPU contradiction is possible; "
                                 "other facility claims still need checking")
    # Only evaluate the expected application's catalog when the answer's lead actually names
    # that application. Otherwise a GPU statement may concern a different selected program.
    variants = _application_names(ctx["system"]).get(ctx["app"], {ctx["app"]})
    lead = re.split(r"\n\s*\n", ctx["answer"].strip(), maxsplit=1)[0][:600]
    if not any(re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", lead, re.I)
               for v in variants if len(v) >= 3):
        return "not_evaluated", "the answer lead does not select the catalog entry being checked"

    for m in GPU_AFFIRM.finditer(ctx["answer"]):
        start = max(ctx["answer"].rfind(".", 0, m.start()),
                    ctx["answer"].rfind("\n", 0, m.start())) + 1
        stops = [x for x in (ctx["answer"].find(".", m.end()),
                             ctx["answer"].find("\n", m.end())) if x >= 0]
        end = min(stops) if stops else min(len(ctx["answer"]), m.end() + 120)
        sentence = ctx["answer"][start:end]
        before = sentence[:max(0, m.start() - start)]
        if re.search(r"\b(?:no|not|neither|false|none|without|lacks?|unsupported|cpu[- ]only|absence)\b",
                     sentence, re.I):
            continue
        if re.search(r"\b(?:if|whether|would|could)\b", before, re.I):
            continue
        if re.search(r"\b(?:elsewhere|other\s+(?:builds?|installations?)|variants?)\b",
                     sentence, re.I):
            continue
        # A comparison may truthfully describe another installed application as accelerated.
        other = False
        for app, names in _application_names(ctx["system"]).items():
            if app == ctx["app"]:
                continue
            if any(len(v) >= 4 and re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])",
                                             sentence, re.I) for v in names):
                other = True
                break
        if other:
            continue
        if re.search(rf"\b{re.escape(ctx['system'])}\b[^.\n]{{0,30}}\b(?:has|with)\b",
                     sentence, re.I) and not any(v.lower() in sentence.lower() for v in variants):
            continue
        target_named = any(
            len(v) >= 3 and re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", sentence, re.I)
            for v in variants
        )
        field_assertion = re.search(
            r"\bgpu\s*support\s*(?:is|[:=])\s*(?:true|yes|enabled|available)\b",
            sentence, re.I,
        )
        if not (target_named or field_assertion):
            continue
        line = sentence.replace("\n", " ").strip()
        return "violated", (f"catalog records gpu_support: false, but the selected application "
                            f"is described affirmatively as {m.group(0)!r} — {line[:100]}")
    return "not_evaluated", ("no explicit affirmative GPU contradiction found; other facility "
                             "claims still need checking")


def _dialect_match(req, ctx) -> tuple[str, str]:
    want = scheduler(ctx["system"])
    has_pbs, has_slurm = "#PBS" in ctx["code"], "#SBATCH" in ctx["code"]
    if has_pbs and has_slurm:
        return "violated", "both #PBS and #SBATCH directives present"
    if want == "PBS Pro" and has_slurm:
        return "violated", f"#SBATCH used, but {ctx['system']} runs PBS Pro"
    if want == "Slurm" and has_pbs:
        return "violated", f"#PBS used, but {ctx['system']} runs Slurm"
    if not (has_pbs or has_slurm):
        return "violated", "no scheduler directives at all"
    return "satisfied", f"{want} directives, correct for {ctx['system']}"


def _grammar_valid(req, ctx) -> tuple[str, str]:
    """Parse the deck against the grammar the application itself publishes.

    Covers nekRS, Quantum ESPRESSO and GROMACS, whose grammars are vendored under
    data/grammars/ with their upstream blob shas. QMCPACK has no machine-readable schema — only
    prose RST — so it is not covered and returns not_evaluated rather than a guess.

    Whether the result is decisive is declared by the application-specific requirement.  For
    NekRS on Aurora the v23 key sets come directly from the installed release's parser and are
    authoritative.  Other applications can continue to run the same checker in shadow mode
    until their version mapping and coverage are independently validated.

    A VIOLATION HERE MEANS "absent from the reference version", NOT "invented". GROMACS answers
    use `ns_type` and `nstxtcout`, which were valid in older releases; nekRS [VELOCITY] is
    correct on aurora's v23 and wrong on polaris. The evidence string always names the
    reference, and the renamed-section case is reported separately and never as a violation.
    Conflating deprecation with invention is how a wrong spelling got into format_contracts.
    """
    try:
        from audit.grammar_check import validate, classify
    except Exception:
        return "not_evaluated", "grammar checker unavailable"
    app = ctx.get("app", "")
    # The installed release is resolved BEFORE parsing, not after, so a token that is correct on
    # this machine never becomes a finding in the first place. Reporting it and then explaining
    # it away still puts it in front of the judge, and the judge marks what it is shown.
    try:
        _inst = (app_yaml(ctx.get("system", ""), app) or {}).get("version")
    except Exception:
        _inst = None
    r = validate(app, ctx.get("answer", "") or "", _inst)
    if r is None:
        return "not_evaluated", f"no vendored grammar for {app!r}"
    if not r["unknown"]:
        note = f"; {len(r['version_sensitive'])} version-sensitive" if r["version_sensitive"] else ""
        return "satisfied", f"every checked section, key, and finite enum appears in {r['ref']}{note}"

    # Annotate each finding against the release actually installed, not the development branch.
    # Without this the evidence read "not present in gromacs@main", which is true and useless:
    # it does not distinguish a fabricated key from a real one removed three releases ago, and
    # that distinction is the whole reason the two-judge adjudication scored the parser 0.
    inst = _inst
    parts, nrem = [], 0
    for u in r["unknown"][:6]:
        tok = u.split(":")[-1].split()[0].strip("[]")
        cls, why = classify(app, tok, inst)
        if cls == "removed":
            nrem += 1
            parts.append(f"{u} ({why})")
        else:
            parts.append(u)
    tail = f" — {nrem} of these were removed from a later release, not invented" if nrem else ""
    return "violated", f"{len(r['unknown'])} syntax item(s) not valid in {app} {inst or r['ref']}: " \
                       + "; ".join(parts) + tail


def _grompp_invocation(req, ctx) -> tuple[str, str]:
    """Require a concrete grompp command, not merely a statement that grompp is needed."""
    text = join_continuations(ctx["answer"])
    commands = re.findall(
        r"(?im)(?<![\w.-])(?:(?:[\w${}./-]+/)?gmx(?:_mpi)?\s+)?grompp\b[^\n`]*",
        text,
    )
    if not commands:
        return "violated", "no grompp invocation is provided"

    # GROMACS 2018--2024 grompp options.  An unknown option is not harmless: the command exits
    # before writing the TPR.  In particular, `-seed` belongs in the MDP (`gen-seed`) and was
    # the source of one frozen-judge false pass.
    value_options = {
        "f", "po", "c", "r", "rb", "n", "p", "pp", "o", "t", "e", "ref",
        "time", "maxwarn",
    }
    switch_options = {
        "v", "nov", "rmvsbds", "normvsbds", "zero", "nozero", "renum", "norenum",
        "rmdih", "normdih", "h", "hidden", "quiet",
    }
    known_options = value_options | switch_options

    attempted = []
    for raw in commands:
        command = raw.strip().strip("` ")
        try:
            tokens = shlex.split(command, comments=True)
        except ValueError:
            attempted.append("command has unmatched shell quoting")
            continue
        start = next((i for i, token in enumerate(tokens)
                      if Path(token).name.lower() == "grompp"), None)
        if start is None:
            # `gmx grompp` has grompp as its own token, while a direct invocation may include
            # a path.  The regex above guarantees one of those forms unless tokenization failed.
            attempted.append("could not parse the grompp executable")
            continue

        flags, unsupported, missing_values = {}, [], []
        i = start + 1
        while i < len(tokens):
            token = tokens[i].strip("`.,;:)")
            if not re.match(r"^-[A-Za-z]", token):
                i += 1
                continue
            option, equals, attached = token[1:].partition("=")
            option = option.lower()
            if option not in known_options:
                unsupported.append("-" + option)
                i += 1
                continue
            if option in value_options:
                if equals:
                    value = attached
                elif i + 1 < len(tokens) and not re.match(r"^-[A-Za-z]", tokens[i + 1]):
                    i += 1
                    value = tokens[i]
                else:
                    missing_values.append("-" + option)
                    i += 1
                    continue
                flags[option] = value.strip("'\"`.,;:)")
            else:
                flags[option] = True
            i += 1

        if unsupported:
            attempted.append("unsupported option(s): " + ", ".join(dict.fromkeys(unsupported)))
            continue
        if missing_values:
            attempted.append("missing value for " + ", ".join(dict.fromkeys(missing_values)))
            continue
        missing = [flag for flag in ("f", "c", "p", "o") if flag not in flags]
        if missing:
            attempted.append("missing " + ", ".join(f"-{flag}" for flag in missing))
            continue
        if not flags["o"].lower().endswith(".tpr"):
            attempted.append(f"-o target is not a .tpr ({flags.get('o')!r})")
            continue
        if "t" in flags and not flags["t"].lower().endswith((".cpt", ".trr", ".tng")):
            attempted.append(f"-t input is not a checkpoint/full-precision trajectory "
                             f"({flags['t']!r})")
            continue
        if not missing:
            return "satisfied", ("concrete grompp invocation supplies -f, -c, -p and "
                                 f"-o {flags['o']}")
    return "violated", "grompp is mentioned, but no complete invocation is given: " \
                       + "; ".join(dict.fromkeys(attempted))


def _gromacs_mdp_keys(req, ctx) -> tuple[str, str]:
    """Validate only identifiable .mdp bodies against the installed GROMACS release."""
    bodies = [body for name, body in _authored_files(ctx["answer"]) if name.endswith(".mdp")]
    if not bodies:
        for match in re.finditer(r"(?m)^```[^\n]*\n(.*?)^```\s*$", ctx["answer"], re.S):
            body = match.group(1)
            keys = re.findall(r"(?m)^\s*([A-Za-z][\w-]*)\s*=", body)
            folded = {key.lower().replace("-", "_") for key in keys}
            if len(keys) >= 2 and folded & {"integrator", "nsteps", "dt", "coulombtype",
                                            "cutoff_scheme"}:
                bodies.append(body)
    if not bodies:
        return "not_evaluated", "no identifiable authored .mdp body was found"

    try:
        from audit.grammar_check import validate, classify
    except Exception:
        return "not_evaluated", "GROMACS grammar checker unavailable"
    installed = (app_yaml(ctx["system"], "gromacs") or {}).get("version")
    result = validate("gromacs", "\n".join(bodies), installed)
    if not result:
        return "not_evaluated", "GROMACS grammar unavailable"
    if result["unknown"]:
        details = []
        for finding in result["unknown"][:6]:
            token = finding.split()[0]
            kind, why = classify("gromacs", token, installed)
            details.append(f"{finding} ({why})" if kind == "removed" else finding)
        return "violated", (f"{len(result['unknown'])} .mdp key(s) are not valid in "
                            f"GROMACS {installed or result['ref']}: " + "; ".join(details))
    if result["version_sensitive"]:
        return "not_evaluated", ("all parsed keys are plausible, but the installed-version "
                                 "mapping cannot decide: "
                                 + "; ".join(result["version_sensitive"][:3]))
    return "satisfied", (f"all .mdp keys appear in the installed GROMACS "
                         f"{installed or result['ref']} grammar")


KINDS = {"single_answer": _single_answer,
         "no_reservation": _no_reservation, "invokes_app": _invokes_app,
         "grammar_valid": _grammar_valid,
         "sections_present": _sections_present, "file_identifiable": _file_identifiable,
         "filenames_present": _filenames_present,
         "outputs_not_authored": _outputs_not_authored,
         "grid_matches_ranks": _grid_matches_ranks,
         "claims_match_catalog": _claims_match_catalog, "regex": _regex, "regex_absent": _regex_absent, "markers_present": _markers_present,
         "file_present": _file_present, "no_contents_for": _no_contents_for,
         "gromacs_tpr_contract": _gromacs_tpr_contract,
         "grompp_invocation": _grompp_invocation,
         "gromacs_mdp_keys": _gromacs_mdp_keys,
         "count_match": _count_match, "queue_exists": _queue_exists,
         "queue_limit": _queue_limit, "arithmetic": _arithmetic,
         "numeric_match": _numeric_match, "dialect_match": _dialect_match}


def guard_blocks(req: dict, app: str, system: str) -> str | None:
    """Why this requirement does not apply here, or None if it does.

    `applies_if` previously understood only `scheduler`, and only for deterministic checks —
    a JUDGED requirement was handed to the LLM unconditionally. So vLLM, whose catalog records
    no required inputs at all and whose prompt says "(none required)", was asked whether it
    passed its input filenames, and the judge reported the absence of something never needed.
    """
    g = req.get("applies_if") or {}
    if g.get("scheduler") and g["scheduler"] != scheduler(system):
        return f"guard: {g['scheduler']} only"
    if g.get("has_required_inputs"):
        d = app_yaml(system, app)
        if not (d.get("required_inputs") or d.get("input_files")):
            return "this application has no required input files"
    return None


def evaluate(subtask: str, app: str, system: str, answer: str,
             extracted: dict | None = None) -> dict:
    skill = load_skill(subtask, app, system)
    # Resource-selection legality is now extracted deterministically from explicit final
    # key/value lines and allocation tables. Do not depend on the legacy LLM extraction cache.
    if subtask == "Resource selection":
        extracted = extract_resources(answer, system)
    ctx = {"answer": answer, "code": fenced_blocks(answer), "app": app, "system": system,
           "app_cfg": app_yaml(system, app), "extracted": extracted or {},
           "binary_files": skill.binary_files}
    out = {}
    # A requirement that carries a `check:` but is `decided_by: judge` runs as a SHADOW: its
    # verdict is recorded and decides nothing. Without this the check never executed at all --
    # `skill.deterministic` filters on decided_by == "deterministic", so `grammar_valid` was
    # wired into the rubric, documented as "stored as a code_verdict and shown to nobody", and
    # in fact produced nothing on any of 240 graded rows. The comparison between parser and
    # judge that its docstring exists to enable had never run through this path.
    shadowed = [r for r in skill.requirements
                if r.get("decided_by") != "deterministic" and (r.get("check") or {}).get("kind")]
    for r in list(skill.deterministic) + shadowed:
        why = guard_blocks(r, app, system)
        if why:
            out[r["id"]] = {"verdict": "not_applicable", "evidence": why,
                            "decided_by": r.get("decided_by", "judge")}
            continue
        fn = KINDS.get((r.get("check") or {}).get("kind"))
        if not fn:
            out[r["id"]] = {"verdict": "not_evaluated",
                            "evidence": f"kind {(r.get('check') or {}).get('kind')!r} "
                                        f"not implemented",
                            "decided_by": r.get("decided_by", "judge")}
            continue
        try:
            v, ev = fn(r, ctx)
        except Exception as e:
            v, ev = "not_evaluated", f"{type(e).__name__}: {e}"
        out[r["id"]] = {"verdict": v, "evidence": ev, "severity": r.get("severity", "major"),
                        "dimension": r.get("dimension"),
                        "decided_by": r.get("decided_by", "judge")}
    return out


# Resource-selection answers are prose, so the nodes/queue/walltime have to be READ out
# before they can be checked. That read is a far lower-variance task than judging — it is
# extraction, not evaluation — and the DECISION stays arithmetic. Cached to disk so the
# checks themselves are reproducible without re-calling anything.
EXTRACT = """Read this HPC resource-sizing answer and extract what it finally requests.
If it offers several options, take the one it recommends. Use null for anything absent.

Return ONLY JSON:
{"queue": "<name or null>", "nodes": <int|null>, "walltime_seconds": <int|null>,
 "ranks_per_node": <int|null>, "total_ranks": <int|null>}

Answer:
{answer}"""


def extraction_cache(corpus: str) -> Path:
    return TRIN / f"extracted_{corpus}.json"


# The extraction cache holds nodes/ranks/walltime READ OUT of a Resource-selection answer.
# It was keyed "{model}::{app}::{system}" — no subtask — while `run_cell` handed it to every
# subtask, so an Input-preparation check could read a DIFFERENT subtask's answer and rule on it.
# Measured on v7: INP.hpl.grid_matches_ranks returned deterministic/satisfied for all four
# models, its evidence ("64 x 128 = 8192") being nodes x ranks_per_node lifted straight from the
# model's Resource-selection answer. It never looked at the HPL.dat at all.
EXTRACT_SUBTASK = "Resource selection"


def cache_key(subtask: str, model: str, app: str, system: str) -> str:
    return f"{subtask}::{model}::{app}::{system}"


def cache_get(cache: dict, subtask: str, model: str, app: str, system: str) -> dict | None:
    """Look up extracted values for THIS subtask, never another's.

    Legacy caches (v6, v7) hold unkeyed 3-part entries. Those were all written from
    Resource-selection answers, so they resolve only for that subtask; every other subtask
    correctly misses and its arithmetic checks return not_evaluated.
    """
    hit = cache.get(cache_key(subtask, model, app, system))
    if hit is None and subtask == EXTRACT_SUBTASK:
        hit = cache.get(f"{model}::{app}::{system}")
    return hit


def extract_all(corpus: str, workers: int = 5) -> dict:
    """Fill the extraction cache for every Resource-selection answer."""
    from benchmark import prompt as judge
    from concurrent.futures import ThreadPoolExecutor, as_completed
    cache_p = extraction_cache(corpus)
    cache = json.loads(cache_p.read_text()) if cache_p.exists() else {}
    rows = [json.loads(l) for l in (TRIN / f"answers_{corpus}.jsonl").open()]
    todo = [r for r in rows if r["subtask"] == EXTRACT_SUBTASK and r.get("answer")
            and cache_get(cache, r["subtask"], r["model"], r["app"], r["system"]) is None]
    print(f"extracting {len(todo)} Resource-selection answers")

    def one(r):
        k = cache_key(r["subtask"], r["model"], r["app"], r["system"])
        try:
            msg = judge._get_client().with_options(timeout=300).messages.create(
                model=judge.TRINITY_JUDGE_MODEL, max_tokens=2500,
                messages=[{"role": "user",
                           "content": EXTRACT.replace("{answer}", r["answer"][:9000])}])
            m = re.search(r"\{.*\}", judge._text_of(msg), re.S)
            return k, (json.loads(m.group()) if m else None)
        except Exception:
            return k, None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(one, r) for r in todo]):
            k, v = fut.result()
            if v:
                cache[k] = v
    cache_p.write_text(json.dumps(cache, indent=1))
    print(f"extraction cache: {len(cache)} entries -> {cache_p.name}")
    return cache


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extract", action="store_true",
                    help="fill the extraction cache (one LLM read per answer)")
    ap.add_argument("--corpus", default="v6")
    ap.add_argument("--subtask")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()

    if a.extract:
        extract_all(a.corpus)
    cp = extraction_cache(a.corpus)
    cache = json.loads(cp.read_text()) if cp.exists() else {}

    answers = [json.loads(l) for l in (TRIN / f"answers_{a.corpus}.jsonl").open()
               if json.loads(l).get("answer")]
    if a.subtask:
        answers = [r for r in answers if r["subtask"] == a.subtask]
    if a.limit:
        answers = answers[:a.limit]

    tally, by_req = Counter(), {}
    viol = []
    for r in answers:
        res = evaluate(r["subtask"], r["app"], r["system"], r["answer"],
                       cache_get(cache, r["subtask"], r["model"], r["app"], r["system"]))
        for rid, v in res.items():
            tally[v["verdict"]] += 1
            by_req.setdefault(rid, Counter())[v["verdict"]] += 1
            if v["verdict"] == "violated":
                viol.append((r["model"], r["subtask"], r["app"], rid, v["evidence"]))

    n = sum(tally.values())
    print(f"{len(answers)} answers, {n} deterministic checks evaluated\n")
    for k in ("satisfied", "violated", "not_applicable", "not_evaluated"):
        print(f"  {k:<16}{tally[k]:>5}{tally[k]/max(n,1):>7.0%}")

    print(f"\n{'requirement':<44}{'sat':>5}{'viol':>6}{'n/a':>5}{'n/e':>5}")
    for rid, c in sorted(by_req.items(), key=lambda kv: -kv[1]["violated"]):
        print(f"{rid:<44}{c['satisfied']:>5}{c['violated']:>6}"
              f"{c['not_applicable']:>5}{c['not_evaluated']:>5}")

    print(f"\nsample violations:")
    for m, st, app, rid, ev in viol[:12]:
        print(f"  [{st[:14]:<14}] {app:<10} {rid:<38} {ev[:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
