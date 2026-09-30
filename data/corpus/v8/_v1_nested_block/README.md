# targetenv v1 — the block spliced INSIDE "## System context" (superseded 2026-09-28)

v1 emitted its own "Target Environment" title plus a "Requirements" sub-heading, spliced them
under "## System context", and ran the hardware lines on with no blank line. That placed a
second instruction header two lines above the prompt's real "## Instructions".

Measured: ZERO uncertainty statements across 40 answers of the abstention arm (whose entire
point was an uncertainty instruction), and FEWER version mentions than the untreated control
(4/40 vs 7/40) — the models did not read the block. Violations still rose 68 -> 75 -> 85, so
it perturbed output without informing it.

Kept because the control -> facts and control -> both contrasts from this run are the evidence
for that conclusion. They do NOT measure whether stating the version helps; v2 does.
