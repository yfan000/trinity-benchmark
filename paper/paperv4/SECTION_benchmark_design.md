# Benchmark Design

## Scope: the pre-submission pipeline

Trinity evaluates the work an HPC agent must complete *before* a job reaches the scheduler. We
decompose that work into four subtasks, ordered as a practitioner encounters them:

1. **Software selection** — choose the installed application that fits a described workload.
2. **Input preparation** — write the application's input files for a specified physical system.
3. **Resource selection** — determine nodes, ranks per node, walltime and queue.
4. **Batch job creation** — assemble a submittable scheduler script.

The four are evaluated as independent tasks with related constraints rather than as a chained
pipeline. Chaining would make every measurement conditional on the previous stage's output, so
a single early error would propagate and the later stages would measure error recovery rather
than the capability named. Instead, later subtasks are told what earlier ones decided, and
those carried-forward values are drawn from the facility catalog rather than from a model's
answer. Supplying this carry-forward raised Input preparation from 6% to 25% and Batch job
creation from 11% to 17% fully correct on a preview set, confirming that withholding it
measured the wrong thing.

## Grounding: anchors in a real facility catalog

Every sample is anchored to a real `(system, application)` pair drawn from a cached catalog of
deployed software at ALCF, NERSC and OLCF. The catalog supplies module names, install paths,
launch commands, build defaults, required input types, queue tables and hardware
specifications. Anchoring serves two purposes: the workload can cite true hardware and queue
limits, and the grading key is read from the catalog's own YAML rather than invented.

The corpus comprises **36 anchors** spanning **18 applications**, **17 scientific domains** and
**6 systems** under two scheduler families (31 anchors PBS Pro, 5 Slurm). Applications range
from classical MD (GROMACS, LAMMPS, NAMD, OpenMM) through electronic structure (Quantum
ESPRESSO, CP2K, NWChem, QMCPACK) and CFD (nekRS, Nek5000) to ML workloads (PyTorch, vLLM,
DeepSpeed, AlphaFold).

Three subtasks use all 36 anchors. Input preparation uses **24**, because it additionally
requires a machine-readable format contract and declared input files: without them the prompt
cannot state what a file must contain, and a completeness rule would grade against a
requirement never supplied. The qualifying set is derived at generation time rather than
hardcoded, so it cannot silently go stale when a contract is added. Two deliberately sparse
anchors are admitted unconditionally as a placebo stratum — their emptiness is the property
they were selected for, and without them nothing separates "the prompt gained text" from "the
prompt gained information". The corpus is therefore **132 samples**: 36 / 24 / 36 / 36.

## Sample construction and leak enforcement

Samples are generated from catalog facts by a frontier model, then normalised. Two mechanisms
keep them honest.

**Leak enforcement.** Each subtask declares the fact it withholds — which application, the
exact file set, the node and queue counts, the module lines. The generated prompt is scanned
for terms and prescriptive phrasings that would give that answer away, and a leaking sample is
regenerated with the offending terms quoted back as forbidden. The scan is word-boundary
matched and exempts blocks the prompt deliberately supplies: a Software-selection prompt must
list every installed application, since the task is to choose among roughly twenty candidates
rather than to recall what a facility installs. Without enforcement the rule does not hold in
practice — an early trial wrote "a LAMMPS-format data file" into a Software-selection prompt,
which is realistic phrasing and completely destroys the item.

**Structural normalisation.** Generation runs at temperature 1.0 and emits a different section
order per anchor. Input-preparation prompts are therefore re-emitted deterministically into one
section skeleton after generation. This is a transform of what the generator produced, not a
second generation pass, so it introduces no additional sampling noise.

## Evaluation: a versioned requirement library

Answers are graded against **60 requirements** organised by subtask and, where formats differ,
by application. Each requirement declares an identifier, a claim in natural language, the
quality dimension it bears on (correctness, completeness, usability), a severity, how it is
decided, and the source of truth it is decided against.

**43 of 60 are decided deterministically in Python**, before any judge is invoked, via 20
implemented check kinds: queue existence against the machine's queue table, walltime and node
counts against per-queue limits, declared counts against records actually written, process-grid
dimensions against stated rank counts, and parsing against upstream grammars vendored for three
applications. The remaining **17 are judge-decided** and concern properties no parser settles —
whether a chosen application fits the science, whether values contradict the stated physical
system, whether an allocation is defensible.

This split exists because the judge disagrees with itself. Re-grading identical answers under
an unchanged configuration flipped 12 of 141 verdicts and moved the pass rate by 2.1 points,
with one subtask reaching 21% instability. Every requirement decided in code is removed from
that variance permanently.

**Scores are derived in Python from verdicts, never by the judge.** An earlier design stated
the derivation rule in the judge prompt; 19 of 159 rows then disagreed on the score while
agreeing on every underlying verdict. A fatal violation sets its dimension to 0, a major to 1,
and a minor does not reduce the score. An item **passes** only when no fatal rule fires and all
three dimensions reach 2.

**Free-choice axes.** The library explicitly licenses variation that must not be penalised:
which of several fitting applications is chosen, filenames the prompt does not fix, comment
style, and any invented value the prompt leaves open. These were added in response to measured
over-penalisation; one early revision that required every claim to be grounded in a catalog
field taught models that a sparse catalog entry disqualified an application, and wrong-
application selections doubled.

**Versioning.** The library is versioned as a registry of **33 revisions**, each recording its
parent, a rationale, the specific rows that motivated it, and a hash of every requirement file.
Every grade row carries the rubric identifier and hash, so grades produced under different
rules can never be silently compared.

## Pre-registered knowledge dependence

Measuring what supplied context buys requires knowing which requirements become unsatisfiable
when it is withheld. Each requirement is classified as *knowledge* (satisfiable from what a
competent model already knows, 39), *supplied* (satisfiable only from injected material, 11),
or *mixed* (arguable, reported as its own column and never folded into either, 6).

This classification was fixed **before any answer was collected**, because reporting only the
all-rules number invites the objection "you deleted the queue table and then graded them on the
queue table", while reporting only the knowledge-independent subset invites "you removed the
rules that decide". Both are reported. The file also records a censoring caveat: several
deterministic checks return *not evaluated* when the fact they compare against is absent, which
occurs more often in the unaugmented condition, so a bad queue costs one violation rather than
three. Pass/fail is therefore the reported endpoint, not violation counts.
