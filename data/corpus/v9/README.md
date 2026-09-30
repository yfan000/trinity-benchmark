# v9 — restructured Input preparation, 36/36/36/26 anchors

v8 is left intact: it is the corpus the paper's numbers come from, and nothing here
regenerates it. Select this one with `TRINITY_CORPUS=v9`.

What differs from v8, and why none of it is comparable across the two:

  anchors        36 / 36 / 36 / 26 = 134 samples, up from 10 per subtask = 40.
                 Input preparation needs a format contract AND declared input files, plus the
                 two SUBSET placebo anchors (pytorch@sophia, vllm@perlmutter) admitted
                 unconditionally -- their sparseness is the property they were chosen for.
  structure      Input-prep prompts are normalised after generation (benchmark.arm_restruct):
                 one section skeleton for every anchor, per-file requirements instead of the
                 ambiguous "Every file you write must contain the sections named under Input
                 file format", an explicit bulk-data clause, and the worked example demoted to
                 illustrative. `--no-restructure` emits the generator's raw order.
  worked example data/worked_examples/gromacs.txt repaired: ns_type and weight_equil_wl_delta
                 removed, vdw_type -> vdwtype, lmc_move -> lmc-mc-move, underscores normalised
                 to the documented spelling. Five of six stale tokens in v8 answers appeared
                 ONLY when this example was present.
  judge          render_catalog now carries application/version/documentation and, for
                 separator-insensitive formats, a syntax_note. In v8 the judge was shown
                 nothing about the environment on Input preparation.

MEASURED ON v8, AND THE REASON FOR v9: of five prompt interventions only removing the worked
example changed anything significant (pass 12/40 -> 4/40, p=0.009). The rest were null at
20-37 treated cells, which cannot clear McNemar's six-flip threshold. v9 exists to give those
questions enough cells to answer, not because any of them showed promise.

## Dropped samples

These could not be generated cleanly after 4 attempts and were removed rather
than hand-authored. A prompt that leaks its own answer is worse than a smaller
corpus.

  - Input preparation / qmcpack@aurora: ['<empty>']
  - Resource selection / gromacs@polaris: ['1 rank per GPU']
  - Resource selection / qmcpack@perlmutter: ['use all 256 cores']
