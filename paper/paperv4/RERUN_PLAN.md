# Trinity re-run plan

Status: PLAN, written 2026-10-01. No data collected under it yet.
Operationalises `EXPERIMENT_CHECKLIST.md`. Every number quoted below was measured on
2026-09-30/10-01 and is cited where it appears.

---

## 1. Why re-run

The v10 results are sound as far as they go — bare 82/528 (16%), rich 367/528 (70%), +54pp,
0 judge failures — but three structural problems stop them carrying a paper:

1. **The arms are historical accretion, not a design.** `rich` differs from `base` on only
   24 of 132 anchors, so the headline "bare → rich" is, for 82% of the corpus, "bare → base".
   Components were never separated.
2. **No dev/test split exists.** Every rubric version r1–r33 was developed by reading answers.
3. **k=1 on a judge with no validation history.** `gpt56sol` graded this benchmark for the
   first time on 2026-09-30.

---

## 2. Prerequisites — must land before any data collection

| # | Item | Evidence it is needed |
|---|---|---|
| P1 | Thread `usage` + wall-clock through `ask_messages` into the answer row | Every metric in §6 is currently uncapturable; `ask()` discards `usage` |
| P2 | Unify the four model registries, or assert agreement at startup | Cost two runs: 528 judge failures (`unknown judge 'gpt56sol'`), and inkling silently at 4096 instead of 16384 |
| P3 | Per-run manifest: expected vs actual count; fail loudly on a short arm | inkling lost 7 cells to 504s with only a log line recording it; a GROMACS timeout hid behind `except Exception: pass` across two corpus versions |
| P4 | Resolve the `ranks_match_build_defaults` rule conflict → **r34** | 20 alternating rule pairs across 35 of 161 repair cells; see §3.1 for the citation constraint |
| P5 | Send `temperature` explicitly for Sophia/Minerva; omit for Argo | Measured as honoured but currently an unrecorded server default |

P1–P3 and P5 are mechanical. **P4 changes grading and must precede the freeze.**

Monetary cost is NOT measured (decided 2026-10-01). ALCF on-prem serving carries no per-token
charge and several models have no public rate card, so a `$` figure would be a fabricated
proxy. Tokens, calls and latency are the reported currency.

---

## 3. Dataset split — Option A, anchor-level

```
DEV    11 anchors   SUBSET(10) + qmcpack@perlmutter
TEST   25 anchors   Software 25 · Input prep 13 · Resource 25 · Batch 25 = 88 anchor-prompts
```

**Justification, verified not assumed.** Of 9 anchors cited anywhere in `registry.json`'s
rationales, 8 are the designated SUBSET. The single exception is `qmcpack@perlmutter`, cited
once in r33's two-rows record, which therefore joins dev.

**Option B (app-level, test only on the 8 never-tuned applications) was rejected**: it yields
0 Input-preparation test anchors, because those apps have no format contract or vendored
grammar — which is exactly why they were never Input-prep anchors. It would delete the subtask
carrying the most interesting finding.

**Known residual contamination, stated rather than hidden.** Worked examples, format contracts
and vendored grammars are curated per APPLICATION, not per anchor, so an anchor outside SUBSET
that uses a SUBSET application inherits tuned supplied material. This inflates absolute scores
on those anchors but is identical across arms, so it does not bias the BETWEEN-ARM contrast,
which is what every claim rests on. Report the headline on test and on all 36 as a sensitivity
check; if the deltas agree, the argument is supported empirically.

**Today's harness fixes do not contaminate test.** The generation timeout, the self-inflicted
leak, the resume guard and the unbound-placeholder rule were applied by uniform rules to all
anchors, not tuned to particular answers. They were found by reading v10 data, so record them
as instrument repair, not as rubric development.

### 3.1 Citation constraint on P4

The rule conflict was first noticed on `hpl@aurora`, which is a TEST anchor. If r34's rationale
cites that trace, the anchor has influenced the rubric and must move to dev (test drops to 24).

It does not need to. The same conflict is demonstrable from dev anchors alone — 6 of 20
alternations, including `allocation_matches_scaling_notes ↔ ranks_match_build_defaults` (2) and
`nodes_within_queue_limits ↔ sizing_not_absurd` (2) on SUBSET anchors. **r34's rationale must
cite those and not HPL.**

---

## 4. Arms

A three-rung ladder, plus the contract layer reported separately.

```
bare     no catalog, no example                        exists, answered
cat      rich − worked example                         derive with strip.py --src rich
rich     catalog + contract + example                  exists, answered
```
(`base` is unused: it differs from `rich` only by the contract, which is not a rung.)

**This is a ladder, not a factorial.** The fourth cell (example without catalog) is omitted, so
the interaction is unidentified: the catalog effect is measured without an example present, and
the example effect with a catalog present. Do not later describe it as factorial.

**The ladder's top rung is `rich`, and `cat` is derived FROM `rich` (decided 2026-10-01).**
The contract layer exists only on Input preparation — 13 test anchors — too thin to carry a
component claim, so it is not measured as a rung (§12). It still has to sit somewhere: `bare`
has no contract and `rich` does, so one rung absorbs it.

It is pushed into `bare → cat`, not `cat → rich`, deliberately:
  - the catalog effect is large and robust (bare→rich is +54pp overall); a small contract
    contribution cannot change its sign or significance
  - the example effect is small and rests on 38 anchor-prompts; contaminating it would be worse
  - the contract is itself catalog-derived material (`format_contracts.yaml` is curated from
    the catalog), so bundling it with "catalog facts" is conceptually defensible

Verified: deriving `cat` from `rich` cuts only the worked example and its dangling references,
and loses zero `System context` or `FILE REQUIREMENTS` blocks, because `System context` is in
`strip.py`'s `HEADS` and terminates the example section.

`base` therefore drops out of the plan entirely and needs no answers.

### Which rungs are live where — measured, not assumed

| subtask | bare→cat | cat→base | base→rich |
|---|---|---|---|
| Software selection (36) | installed-software listing | **identical** | **identical** |
| Input preparation (24) | required-files inventory | worked example | contract + system context |
| Resource selection (36) | queue table + build defaults | **identical** | **identical** |
| Batch job creation (36) | module lines + site conventions | worked example | **identical** |

`cat` ≡ `base` on Software and Resource because those subtasks have no worked example
(verified: 0/36 carry one). `base` ≡ `rich` on everything except Input prep (verified: differs
on 24/24 Input prep, 0/108 elsewhere).

`cat` removes the example AND the instruction clauses referencing it AND renumbers the
surviving enumerated items — 37 clause removals and 106 relabels across Batch. Without that the
arm would test a dangling reference rather than an absent demonstration.

---

## 5. Inference required

Far less than a full re-run: existing answers stay valid, because the split is a fact about
rubric history and no test-anchor answer was ever used to tune anything.

```
bare    already answered                                           0
rich    already answered                                           0
cat     all 132 anchors x 5 models                                660
                                                     NEW ANSWERS  660

re-grade bare, cat and rich fully under r34, J=1          1,980 judge calls (NOT free)
```

**Two corrections to an earlier version of this plan, both found during execution.**

*`cat` is answered on all 132 anchors, not the 60 where it differs from `rich`.* Reusing
`rich`'s answers on the 72 identical-prompt anchors looked free, but those answers carry a
different collection date and -- after the decoding work in P5 -- potentially a different
decoding, and reusing a single draw makes `cat` and `rich` perfectly correlated on those cells,
which understates variance. 360 extra answers buys independent draws throughout.

*Re-grading is NOT "no new inference".* `audit/matrix.py:replay` re-derives scores from stored
per-requirement verdicts and handles rules being added (`introduced_in`), removed, or
re-graded in severity (`demote`). It does NOT handle a rule whose CLAIM changed: it would reuse
an r33 verdict for a question r34 asks differently. All three r34 edits are claim rescopings,
so Resource selection must be genuinely re-judged. Grading all three arms fully under r34 --
rather than only Resource selection and mixing rubrics inside one file -- costs 960 extra
judge calls and buys one coherent rubric per grade file.

Both endpoints of the ladder are already collected; only the middle rung needs inference.

---

## 6. Metrics, per cell

None are captured today — this is P1.

```
prompt_tokens  output_tokens  total_tokens
latency_s      median and p95 per model per arm   (p95 is where 504s and retries surface)
finish_reason  max_tokens  temperature  endpoint  (distinguishes a wrong answer from a
                                                   budget-exhausted empty)
tokens per correct     total tokens over ALL items ÷ solved items
calls  per correct     same denominator
(no monetary figure — see §2)
```

Record the RESOLVED token budget per model per run, not the nominal one. inkling ran at 4096
while its Minerva sibling ran at 16384, and nothing in the output said so.

---

## 7. Ablation protocol

Pair on `(anchor, model)`; compare adjacent rungs only.

```
bare → cat     catalog effect (+ contract on Input prep)   88 test anchor-prompts
cat  → rich    worked-example effect, clean                 38 (Input prep 13 + Batch 25)
```

There is no `base` rung and no separately-measured contract effect; see §4 and §12.

Only adjacent comparisons are interpretable as component value. `bare → rich` is the sum and
must not be decomposed by subtraction.

**Statistics**: exact McNemar on paired pass/fail (`audit/ab.py:138`), Wilcoxon on
violation-count deltas as secondary (`audit/ab.py:report`). Report per rung, per subtask, per
model; pool only with a dominance note.

**Power check before claiming anything from the thin rung.** McNemar needs ≥6 one-directional
flips for p<.05 (`audit/ab.py:145`). The example rung is 38 anchor-prompts × 5 models = 190
cells; check the flip count before attaching a claim.

**Prior for the example rung**: `prompt.py:267` records the worked example as "the only prompt
component measured to matter (removing it costs 8 passes, p=0.009)" from the v8 10-anchor arm.
This re-measures it at 38 test anchor-prompts.

---

## 8. Repair sub-experiment

On the `base`/`rich` arm, all models, R=3 revision rounds. Built and validated on 2026-09-30;
`benchmark/repair.py`, `judge/critique.py`, `audit/repair_curve.py`.

**Metrics**: Solve@1 · Solve@R · conditional recovery · turns-to-correct (median over ALL
attempted items with unsolved censored beyond the cap, censored count always shown) ·
end-to-end latency · tokens per correct and calls per correct (total over all items INCLUDING
unsolved ÷ solved items).

**Four controls, each measured as necessary on 2026-09-30:**

- **`resample` is mandatory**, not optional. Measured: resampling alone recovered 58/161 (36%)
  of failures with no feedback. Without it, most of the apparent repair is redraw.
- **Feedback must be leak-screened.** Raw judge evidence is 41% corrective phrasing and 9%
  states a literal correct value; some leaks grading-key facts the model never saw. The gate in
  `judge/critique.py` rejects on leak terms, corrective phrasing, grading-key scalars absent
  from the prompt, and backticked identifiers absent from both prompt and answer. Validated
  7/7 leaking strings rejected, 0/10 safe wrongly rejected. Report the fallback rate (measured
  91% clean / 6% retry / 3% rule-only).
- **Declare the memory policy.** The loop is memoryless by design — three messages per round,
  prior critiques dropped — which is what permits the measured 104 → 4 → 104 oscillation.
- **Screen solves against rubric conflict.** 35 of 161 cells oscillate; 7 of those eventually
  "solved". `hpl@aurora` passed at round 3 on a rewording with identical numbers.

**Disambiguate the three k's**: `R` revision rounds, `J` judge replicates, `G` independent
generations.

**Headline measured under r33**: critique Solve@3 56% vs resample 36%; 43 vs 11 discordant
pairs, exact McNemar p<0.0001.

---

## 9. Baselines (checklist §7)

| Baseline | Method | Cost |
|---|---|---|
| Pure deterministic checker | Score from `code_verdicts`, already stored on every row | **free, replay only** |
| Generic LLM judge | Same answers, judge prompt with no rubric — measures what the library buys | 1 judge pass |
| Strong frontier model | `gpt56terra` / `claudeopus48` as ANSWERING models | 88 × arms × 1 |
| Catalog + template | Non-LLM generator filling a template from the catalog; feasible for Resource and Batch | dev time, no inference |
| Human expert | stratified ~20 cells, two blinded annotators | open |

The deterministic replay is free and should run first. The template baseline is the most
interesting: if it scores well on Resource selection, that is a result about the task.

---

## 10. Retrieval — deferred, and how it re-enters

Not a separate factor. It is a third LEVEL of the catalog factor: *none / retrieved / curated*.

Measured on 2026-09-30 from `bare`: +5pp pooled against curation's +54pp — retrieval recovers
about a tenth. Per subtask: Software **−4pp**, Input prep −1pp, Resource **+13pp**, Batch +8pp.

Two findings that shape how it returns:

- **A length confound exists and is large.** MCP prompts average 14,456 chars against rich's
  4,569 and bare's 2,106. Software selection going backwards is as consistent with 12k chars of
  noise as with bad information. A `shuffled` control — each anchor's retrieved block spliced
  into a DIFFERENT anchor, same length, same register, same `«UNTRUSTED_CONTENT»` framing — is
  required before any retrieval claim. The cache is on disk so deriving it is free.
- **`rich + retrieval` has almost no headroom.** Of 161 failing rich cells, 7 have violations
  documentation could plausibly fix; ceiling is 70% → 71%. Run it as a declared null or not at
  all.

The sharper framing when it returns: `−catalog + retrieval` against `−catalog` and `full` —
can doc search replace a maintained catalog block, rather than all curation at once.

---

## 11. Execution order

1. P1, P2, P3, P5 — instrumentation and registry hygiene
2. P4 — rubric conflict fix, rationale citing DEV anchors only → tag **r34**
3. **FREEZE** rubric, severities, scoring, prompt templates, corpus commit
4. Generate `cat`; answer `cat` (300) and `base`'s 24 Input-prep anchors (120)
5. Grade all arms under r34 at **G=1, J=1** (decided 2026-10-01). Neither variance component is
   averaged out; both are reported as limitations with their measured magnitudes (§12)
6. Repair sub-experiment, R=3, with the `resample` control
7. Baselines — deterministic replay first, it is free
8. Statistics: per-rung McNemar + Wilcoxon, per subtask and per model, power-checked
9. Retrieval re-enters with its `shuffled` control
10. Freeze the artifact; regenerate every table from frozen results

---

## 12. Threats to validity specific to this design

- **Ladder, not factorial** — the catalog × example interaction is unidentified.
- **Component definitions differ by subtask.** "Catalog facts" is the software listing on
  Software, the queue table on Resource, module lines on Batch. Report per subtask; a pooled
  "catalog effect" averages different treatments.
- **Thin rungs.** The contract effect rests on 13 test anchors; the example effect on 38.
- **App-level curation leaks across systems** (§3) — mitigated by reporting test and full-corpus
  deltas side by side.
- **Deterministic decoding is unavailable.** Measured: judge refuses `temperature` outright;
  `temperature=0` reproduces only for the one non-reasoning model. The "3–5 independent
  generations" branch of checklist §3 is therefore the only one open, and v10 was G=1/J=1.
- **Token budgets differ across models** and are not recorded in the answer rows.
  `_run_base.py:79` already warns "Do not pool the two" for gpt-oss at 4096 vs 16384.
- **G=1, J=1 — neither variance component is averaged out.** Both were measured and both are
  material:
    - model sampling: 58 of 161 failing cells flipped to PASS on a plain redraw with no
      feedback = 11% of all 528 cells, and that is ONE direction only (pass→fail unmeasured)
    - judge repeat: 2.1pp pass-rate movement, 12 of 141 verdicts flipped, on a DIFFERENT judge
  A single generation and a single judgement therefore carry roughly ±10% of cell-level noise.
  Report every per-cell and per-model-per-subtask figure as descriptive. Only pooled,
  paired, between-arm contrasts with ≥6 discordant pairs support an inferential claim.
- **The contract layer is not evaluated separately.** It is present in both upper rungs and
  absent from `bare`, so it is bundled into the measured `bare → cat` catalog effect on Input
  preparation. The catalog effect on that subtask is therefore "catalog facts + format
  contract", and must be labelled as such rather than as catalog facts alone.
- **Judge instability is unmeasured for `gpt56sol`, and this is accepted** (decided
  2026-10-01). At J=1 there is no repeat-disagreement figure for the judge actually used; the
  2.1pp figure comes from an earlier judge. Checklist §10 asks for it; state plainly that it
  was not collected.
- **Execution validation is entirely absent** (checklist §5). `audit/grammar_check` parses 3 of
  10 applications. Use "rule-conformant", never "executable".

---

## 13. Decisions taken and questions remaining

**Resolved 2026-10-01**

| | |
|---|---|
| G and J | **G=1, J=1.** G = independent generations per prompt; J = judge replicates per answer; R = repair revision rounds |
| Models | **Five**, inkling included despite ~4.5× wall-clock |
| `cat` arm | **Keep.** Derived and `--verify` REVERSIBLE; differs from `base` in content on exactly 60 anchors (72 of the 132 raw diffs are trailing-whitespace normalisation only) |
| Monetary cost | **Not measured.** Tokens, calls, latency instead |
| Contract rung | **Folded into a limitation.** Not analysed as a component |

**Resolved 2026-10-01, second pass**

| | |
|---|---|
| Ladder top rung | **`rich`**, with `cat` derived from `rich` so the example rung stays clean and the contract rides with the catalog rung |
| Repair sub-experiment | **Stays on `rich`** — already run there, 161 cells, 733 rows |
| Judge instability | **Accepted as unmeasured**; stated as a limitation |
| `audit/matrix.py` replay under r34 | **Confirm before relying on it** — see below |

**Resolved during execution**

`audit/matrix.py replay()` CANNOT replay r34. It re-derives scores from stored verdicts and
handles added, removed and re-severitied rules, but not a rule whose claim changed -- it would
reuse an r33 verdict for a differently-posed question. All three r34 edits are claim
rescopings and all three are `RES.common.*`, so Resource selection needs real re-judging and
the other three subtasks are unaffected. §5 is corrected accordingly.
