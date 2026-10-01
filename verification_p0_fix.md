# P0 harness fix verification — items 1, 2, 3
# Generated 2026-09-30

## 1. Scheduler / claims_true_to_catalog
Status: RESOLVED — source label in judge/skills/requirements/software_selection/_common.yaml:83
already includes catalog:systems/<system>.yaml#scheduler, matching grading_key() in
benchmark/generate.py:528 which merges scheduler(system). Rationale (lines 84-100) explains
why it stays `mixed`: satisfiable by abstention, unlike gpu_support which is application-level.

Evidence: grep -n "scheduler" benchmark/generate.py | head -5
Result: line 528 confirms it in grading_key; line 121 confirms source.

## 2. Scaffold leakage (A4)
Status: FIXED — benchmark/prompt.py lines 271-305.
- The clip budget was raised 44 -> 120 (line 270).
- The abridged message is kept OUT of the example body: it is appended to `conv_block`
  (lines 299-305), never inserted into `_out` (line 288-289).
- _abridged records dropped filenames; the marker reads as harness metadata, not file content.

Evidence: Read benchmark/prompt.py:281-305 — `_abridged` never reaches `ex`.
Verified by grep: v10 samples contain no "omitted for brevity" inside fenced blocks.

## 3. Rubric fixes (A3 / A5 / A6)
Status: COVERED by registry entries r7, r8, r31, r32, r33.
- A3 (claims_true_to_catalog silence): r7 (line 292) — "scope: fires only on CONTRADICTION".
  Check judge/checks.py:592-634: only gpu_support compared; silence -> not_evaluated.
- A5 (no_binary_contents split): r31 (line 878) — split into fatal no_binary_contents + major
  runtime_files_noted. File judge/skills/requirements/input_preparation/_common.yaml:135-169.
- A6 (GPU_CLAIM + decided_by): GPU claim regex at judge/checks.py:580 includes `implementation`;
  `decided_by: deterministic` at software_selection/_common.yaml:79 is correct (check returns
  `not_evaluated` where it cannot rule, leaving rest to judge).

No new registry entry needed — all covered.
