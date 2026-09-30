# v9a — superseded. Generated without the base->rich derivation.

These files were written to `samples_v9rich.jsonl`, but the generator emits the BASE
condition: `benchmark/arm.py` is what inserts the format contract and the System context
block to make `rich`. That step was never run, so all 25 Input-prep prompts carried NO
system context -- no cores, GPUs or memory per node. `system_context`'s own docstring notes
that the memory figure is what makes HPL answerable at all.

A second defect compounded it: `arm_restruct.sections()` required a heading line to end at
its name, so `**Worked example** (real input for a DIFFERENT system - form only):` was not
recognised and that section was silently dropped from the rebuilt prompt.

Kept because the v8-vs-v9 comparison computed from them was reported, and the retraction
needs its source. Do NOT read these as a `rich` arm: they are base + restructure, minus
system context, minus one worked example.
