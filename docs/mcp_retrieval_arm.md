# An MCP retrieval arm: what it would test, and why it is not a change to `rich`

Status: PROPOSAL, written 2026-09-30, before any answer is collected.
Probe results below were measured against the live service on that date.

---

## Why this is a new arm and not a prompt fix

Two places in this repo state that retrieval is deliberately out of scope:

  `benchmark/generate.py:157`  "The version STRING is a fact the catalog holds; what changed
                               between versions is knowledge, and supplying it is retrieval."
  `benchmark/generate.py:184`  "Retrieval is what AskHPC does and what this benchmark
                               deliberately does not, so treat this as a cue, not a lookup."

That exclusion is load-bearing. Every arm so far differs from its sibling by a block of text
spliced in at a fixed anchor (`benchmark/arm.py`) or deleted from one (`benchmark/strip.py`),
and `--verify` proves the difference is exactly that block. An arm that lets a model *fetch*
breaks the property that licenses the comparison: two runs would no longer differ by a known
string, and the delta would no longer be attributable.

So retrieval cannot be folded into `rich`. It is a fifth arm, measured against the existing
four, and it answers a question the current corpus cannot: **the taxonomy's Class C2 names
"retrieval of real documentation" as the untested intervention for invented syntax** — 11 rich
`no_invented_keywords` violations, nekRS `[STATISTICS]`, QMCPACK `targetWalkers`, GROMACS
`vdw-type`. Nothing in the corpus prices it.

---

## What the service actually is

`https://ask.alcf.anl.gov/mcp` — a Model Context Protocol server ALCF already runs. No token,
no account, no install beyond a client. Reference client:
`argonne-lcf/Service_Enabled_Science/05_Agentic_Workflows/00_ask_alcf_docs.py`.

```
transport   streamable HTTP   fastmcp Client(url)   (fastmcp 4.0.10 already in this env)
tools       exactly one
  retrieve_alcf_docs(query, top_k, include_images)
    "Search HPC documentation across multiple facilities and return relevant contexts."
returns     ranked chunks, each carrying `score:`, `Source:` and an «UNTRUSTED_CONTENT» marker
```

---

## Probe results, 2026-09-30

Measured, not assumed. Three questions, `top_k=3`:

| query | chars | ~tokens | facility mentions | limit figures found |
|---|---|---|---|---|
| Polaris debug queue max walltime + node limits | 12,861 | 3,215 | polaris 10, **frontier 13** | none (only a tutorial example) |
| Polaris production queue limits **table** walltime | 13,266 | 3,316 | polaris 21, aurora 4 | `1`, `3`, `24` |
| What modules to load for GROMACS on Polaris | 8,541 | 2,135 | polaris 12, **perlmutter 9** | — |
| Aurora max walltime for prod queue | 13,981 | 3,495 | aurora 32, polaris 2 | `24` |

Four things follow, and all four shape the design.

**1. It does not reliably return the fact.** On the canonical question — the one the service's
own demo ships as `DEFAULT_QUESTION` — 12.8k characters of retrieval contained no policy limit
for the Polaris debug queue. The only "1 hour" present was a tutorial example, "requests 1 node
for a period of 1 hour in the debug queue". Our catalog records `max_walltime: 3600`, so a model
reading that example would reach the right number by the wrong route. The queue table itself came
back as prose *describing the table's columns* ("Key columns are Queue Name (text), Node Min and
Node Max...") rather than its rows.

**2. Phrasing dominates.** Naming the artifact ("production queue limits **table**") surfaced
`1/24/3`; asking the natural question did not. Any arm built on this must fix query construction
deterministically, or it measures prompt-phrasing luck.

**3. It mixes facilities, which is a defect we already track.** A Polaris-only question returned
more Frontier text than Polaris text. A GROMACS-on-Polaris question returned 9 Perlmutter
mentions. Taxonomy **C6 is "Cross-facility contamination"** — a Sirius script carrying
`#PBS -l select=1:system=polaris`. Retrieval would *introduce* that failure rather than merely
fail to prevent it, and `BATCH.common.correct_dialect` is the rule that would eat it.

**4. Retrieved text is explicitly untrusted.** Six `«UNTRUSTED_CONTENT»` markers in one response;
the reference client's closing comment says retrieved text is "data, not instructions". Splicing
it into a graded prompt opens a prompt-injection surface the benchmark does not currently have.

---

## Design

### Primary: `mcpctx` — retrieved context, injected deterministically

Models in this benchmark have no tools (`generate.py:184`). Giving them live tool access is a
substantial harness change *and* introduces per-model variance in how many calls each makes,
which is a second uncontrolled variable. So the first arm pre-retrieves and splices, exactly as
`rich` splices the format contract:

```
for each anchor:  query = deterministic template from (app, system, subtask)
                  chunks = retrieve_alcf_docs(query, top_k=3, include_images=False)
                  splice chunks at a fixed anchor, fenced and labelled as retrieved, untrusted
```

This keeps every property the methodology rests on: paired prompts, a known inserted string, and
a `--verify` that strips it back to the base byte for byte. It is honest about what it is — this
tests **retrieved context**, not **agentic retrieval**. Say so in the write-up.

**Derive from `bare`, not from `rich`.** This is the sharper experiment and the cheaper one to
interpret. `bare` withholds the queue table, the module lines and the file inventory;
`knowledge_dependence.yaml` classes those rules `supplied` precisely because "Queue tables are
not recallable". So:

```
bare            floor      curated context withheld
bare + mcpctx   TREATMENT  curated context withheld, retrieval supplied instead
rich            ceiling    curated context supplied
```

If `bare+mcpctx` approaches `rich`, retrieval substitutes for curation — a strong, publishable
result. If it sits at `bare`, retrieval does not work for this task, which is equally worth
knowing and is what probe finding (1) predicts for the queue rules.

### Follow-up: `mcpagent` — live tool access

Only worth building if `mcpctx` moves anything. Tests agency: whether a model asks the right
question, not whether it can read an answer handed to it.

---

## Pre-registered endpoints

Fixed before any answer exists, per this repo's own convention
(`knowledge_dependence.yaml`: "it has to exist BEFORE the answers do").

- **Primary** — `INP.common.no_invented_keywords` pass rate on the 3 anchors with a vendored
  grammar (gromacs, qe, nekrs), where `audit/grammar_check` can check the judge independently.
  This is the rule Class C2 predicts retrieval should move.
- **Guard rail** — `BATCH.common.correct_dialect` and `SOFT.common.correct_application` must not
  regress. Probe finding (3) says cross-facility contamination is the live risk; this is where it
  would land.
- **Secondary** — `RES.common.queue_exists`, `nodes_within_queue_limits`,
  `walltime_within_queue_limit`: does retrieval recover the queue facts `bare` withholds?
- **Report pass/fail, not violation counts**, per `knowledge_dependence.yaml`'s censoring caveat.

### Two precedents that say "expect this to backfire"

Both are in this repo, both measured, and both are the same shape as adding retrieved text:

- **The v3 regression** (`task_spec.py:313-321`): instructing a model to ground every claim in
  supplied material taught it that a sparse entry disqualifies a code. Wrong-application picks
  went 2/30 → 6/28.
- **Closing a list relocates invention** (`audit/promptfix_ab.py`, `audit/grammar_check.py`): the
  nekRS closed section list moved `no_invented_keywords` 3 → 4 violated.

Retrieved documentation is a larger, noisier version of "more supplied material". Neither
precedent forbids the experiment; both say the guard rails are mandatory, not optional.

---

## Cost

```
corpus          132 anchors x 4 models                        = 528 answers per arm
retrieval       132 queries x ~3.2k tokens                    ~ 0.4M tokens of prompt growth
grading         528 cells x k                                   (k=3 for a measurement; k=1 is a look)
```

Prompt growth is the real cost: ~3.2k tokens per anchor is comparable to the entire current
Input-prep prompt. Worth measuring whether `top_k=1` or `top_k=2` retains the signal — probe
finding (1) suggests chunk ranking is not reliable enough to cut blindly.

---

## What would make this not worth doing

Stated now, so the answer is not rationalised later:

- If the deterministic query template cannot surface queue limits on more than half the anchors,
  the secondary endpoint is dead on arrival and only the C2 question remains.
- If `correct_dialect` regresses, retrieval is importing C6 and the arm costs more than it buys.
- If retrieved chunks routinely exceed the prompt budget that made GROMACS Input-prep time out at
  60s (see `prompt.py:GEN_TIMEOUT_S`), the arm is expensive in wall-clock as well as tokens.

---

## Next step

Do not build this until the v10 bare/rich numbers land. They are the control this arm is measured
against, and they are being collected now.
