# Quarantined: bare answers generated before the strip.py fixes of 2026-09-30

424 of 512 answers, produced from `samples_v10bare.jsonl` as it stood before three defects in
`benchmark/strip.py` were fixed. 57 of the 128 bare prompts changed, so these answers are not
answers to the prompts now in the corpus. Kept only as provenance; do not grade them.

The three defects, all pre-existing and all found by following up a `dangling reference`
warning on one Batch row:

1. `clause_spans` split enumerated items on `(a)` but not on `1.`, so on an Instructions body
   carrying both, the numbered items were in no clause span at all — and a `(a)` item whose
   sub-items mentioned a stripped topic was dropped WHOLE. Every bare Resource-selection prompt
   in v9 (36/36) and v10 (35/35) therefore lost the entire "CHOOSE A LEGAL QUEUE" instruction
   and was left asking only for a restatement of numbers. Median 789 chars (v9) / 1456 (v10).
2. `head_of` accepted a bare word plus arguments as a heading, so NWChem's own
   `task dft gradient` and PyTorch's `output = self.model(source)` — both inside worked
   examples — read as section headings. The worked example "ended" there and the bare arm left
   the rest of it in the prompt.
3. `strip` keyed on the pre-restructure section names. Since `generate.py` began applying
   `arm_restruct.build` at generation time, the required-input-files list lives inside
   `FILE REQUIREMENTS`, so all 21 bare Input-prep prompts kept the file list the arm exists to
   withhold.
