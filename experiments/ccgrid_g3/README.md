# CCGrid G=3 rerun

This is a parallel experiment implementation. It does not modify or overwrite the frozen v10
answers, grades, manifests, or table sources.

The production protocol is marked `frozen`. It was frozen before the first production
generation after:

1. the current 57-rule evaluator is versioned and frozen;
2. the generation and grading dry runs pass completeness checks;
3. model identifiers, endpoint parameters, and prompt hashes are reviewed; and
4. the protocol, implementation, prompt, and requirement hashes were captured in the
   production manifest. The working tree remains uncommitted for author review.

## Core identity

A generation is uniquely identified by:

```
(experiment_id, model, arm, sample_id, generation_id)
```

`generation_id` is 1, 2, or 3. Transport retries do not change it. A successful HTTP response
that is empty or reaches its output budget is a completed failed generation, not a transport
retry and not a dropped row.

Before sending, the runner removes trailing whitespace and records both the source-prompt hash
and the exact sent-prompt hash. This makes the intended catalog/rich null contrasts for software
and resource selection byte-identical rather than different by one final newline.

Output budgets and transport are stored per model in the new protocol rather than inherited
from the legacy runner. To match the final old answer files, Claude Opus 5 and Claude Sonnet 5
use streaming with a 65,536-token ceiling; the other ten models retain their recorded 4,096-
or 16,384-token ceilings over the ordinary response path. Applying the Claude policy to every
cell avoids the old corpus's outcome-dependent transport switch, where only capped cells were
re-run with streaming. Every answer row records the resolved budget, transport, and whether the
budget was exhausted.

## Commands

No network call is made by either command below:

```bash
python experiments/ccgrid_g3/run.py --dry-run
python experiments/ccgrid_g3/run.py --status
```

The separate smoke protocol exercises two endpoint families with 36 logical generations
(2 models x 2 prompts x 3 arms x 3 generations) and writes to its own directory:

```bash
python experiments/ccgrid_g3/run.py \
  --protocol experiments/ccgrid_g3/protocol_smoke.json --dry-run
```

`protocol_smoke.json` preserves the first 16,384-token diagnostic run. The replacement,
budget-matched smoke test writes to a new directory:

```bash
python experiments/ccgrid_g3/run.py \
  --protocol experiments/ccgrid_g3/protocol_smoke_matched.json --dry-run
```

The eventual smoke answering command is deliberately explicit:

```bash
python experiments/ccgrid_g3/run.py \
  --protocol experiments/ccgrid_g3/protocol_smoke_matched.json --answer
```

The dev-only smoke run and final-route preflight completed before the production protocol was
frozen. The full model list may be resumed safely because every logical-generation identity is
append-only and the runner rejects rows produced under a different protocol hash.

## Output

All new records are written under `data/corpus/ccgrid_g3/`. The primary files are append-only:

- `answers.jsonl`: one finalized logical-generation record per cell;
- `grades.jsonl`: one hybrid-grade record per generation;
- `manifest.json`: expected/observed counts, hashes, and failure classifications; and
- `analysis.json`: raw counts, stability distributions, and bootstrap intervals.

After a complete analysis, `export.py` writes auditable CSV sources for pass rates and
confidence intervals, paired arm differences, the simple-retry Solve@1--3 curve, generation
cost/failures, and requirement violation rates. It preserves raw fractions and also emits
round-half-up integer percentages for paper tables.

## Matched retry experiment

`retry_matched.py` keys each retry trajectory by model, sample, and original generation.  The
feedback and simple-retry treatments therefore start from the same rich-arm failure in each of
the three production generations, rather than from Generation 1 alone.  A trajectory receives
at most two additional answering-model calls; second-turn feedback is cumulative so a revision
is asked to preserve requirements repaired on its first turn.

Numerical and physical-consistency feedback is prepared and safety-audited in advance by
`prepare_numeric_feedback.py`.  Corrected feedback reruns write to a new directory.  During
analysis, pass such directories through `--replacement-dirs`; matching rows explicitly
supersede the earlier feedback rows while the original append-only files remain unchanged.

## Corrected-rubric regrade

The frozen generation corpus is reused byte-for-byte for the corrected rubric. Run
`prepare_corrected.py` first; it writes a separate corpus, copies only the unchanged Resource
selection and Batch job creation grades, and leaves Software selection and Input preparation
for rejudging. The original `ccgrid_g3` directory is never modified.

NekRS item `trin::038` is excluded from the corrected analysis because its task contract is
internally contradictory: it requires a hand-written `.map` file although that partition map
is generated from the mesh and rank layout, forbids fabricated generated data, and mixes v23
and master-only section names. The exclusion and reason are recorded in both
`protocol_corrected.json` and the generated `exclusions.json`.
