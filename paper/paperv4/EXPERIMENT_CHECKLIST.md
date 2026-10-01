# IPDPS Experiment Checklist

Use this checklist while refining the benchmark and collecting the final data. Keep development runs separate from the frozen evaluation reported in the paper.

## 1. Freeze the final protocol

- [ ] Assign a version or commit to the benchmark corpus.
- [ ] Freeze the development/test split before final evaluation.
- [ ] Freeze judging rules, severities, and scoring logic.
- [ ] Freeze unaugmented and augmented prompt templates.
- [ ] Record exact model and judge identifiers, serving endpoints, and access dates.
- [ ] Record decoding parameters, seeds, context limits, and token budgets.
- [ ] Define the experimental units consistently: 40 unique cases, prompt conditions, model responses, and judge calls.
- [ ] Generate every reported table automatically from the frozen results.

## 2. Prevent evaluation leakage

- [ ] Use development cases to refine prompts, rules, and augmentation.
- [ ] Do not modify the protocol after examining final test results.
- [ ] Evaluate on untouched applications, systems, or preferably a held-out facility.
- [ ] Document which cases influenced rubric and augmentation development.

## 3. Separate the two types of iteration

- [ ] Run 3–5 independent generations for each fixed final condition, or document deterministic decoding.
- [ ] Treat prompt/rule modifications as development—not repeated trials.
- [ ] If studying feedback and retry, report the retry number and feedback supplied at each step.
- [ ] Report independent-generation variability separately from iterative-agent improvement.

## 4. Validate the judge

- [ ] Obtain labels from at least two blinded domain experts on a stratified sample.
- [ ] Include passing outputs, genuine failures, valid alternatives, and minimally corrupted outputs.
- [ ] Report pass/fail accuracy and violation-level precision/recall.
- [ ] Report expert agreement and the adjudication procedure.
- [ ] Report false-fatal decisions and judge instability across repeated judgments.
- [ ] Reconcile whether deterministic checks or the LLM judge are authoritative.

## 5. Add execution-oriented validation

- [ ] Check that generated inputs parse with the relevant application or parser.
- [ ] Validate scheduler syntax and resource requests.
- [ ] Submit representative cases to debug/test queues when possible.
- [ ] Record whether the application launches, completes, and produces plausible output.
- [ ] Report an outcome ladder: rule-conformant → parses → scheduler accepted → launched → completed → scientifically plausible.
- [ ] Use “rule-conformant” instead of “executable” when execution was not tested.

## 6. Evaluate augmentation components

- [ ] Original prompt baseline.
- [ ] Facility/catalog facts only.
- [ ] Procedural rules or guidance.
- [ ] Worked examples.
- [ ] Retrieval or validation tools.
- [ ] Judge/expert feedback plus retry.
- [ ] Consider an irrelevant-context control to separate useful information from prompt-length effects.

## 7. Add comparison baselines

- [ ] Strong frontier model.
- [ ] Retrieval from current facility documentation.
- [ ] Catalog lookup plus deterministic/template generation.
- [ ] Generic LLM judge.
- [ ] Pure deterministic checker.
- [ ] Human expert baseline with time/cost, if feasible.

## 8. Measure stage composition if making coupling claims

- [ ] Compare oracle artifacts passed between stages with model-generated artifacts passed between stages.
- [ ] Measure error propagation, recovery, and final workload success.
- [ ] Otherwise describe the four stages as independently evaluated tasks with related constraints.

## 9. Capture systems measurements during every run

- [ ] Input and output tokens.
- [ ] Model-generation latency.
- [ ] Judge latency and number of judge calls.
- [ ] Retries, timeouts, truncations, and failed requests.
- [ ] Inference hardware and software/serving configuration.
- [ ] Estimated compute or monetary cost.

## 10. Statistical analysis and reporting

- [ ] Report paired augmented/unaugmented transitions.
- [ ] Add confidence intervals and effect sizes.
- [ ] Use an exact McNemar test for paired pass/fail comparisons where appropriate.
- [ ] Treat per-model, per-stage results with n=10 as descriptive.
- [ ] Report per-requirement compliance and fatal-error rates.
- [ ] Account for unequal rubric sizes across stages.
- [ ] Report judge-repeat disagreement and consensus rules.
- [ ] Perform sensitivity analysis for plausible severity changes.

## 11. Audit facts and reproducibility

- [ ] Resolve conflicts in system and application catalogs, including the Sirius GPU-count conflict.
- [ ] Require authoritative documentation or execution evidence for every fatal/major rule.
- [ ] Record source URLs and retrieval dates for facility facts.
- [ ] Preserve exact prompts, outputs, judgments, and human labels.
- [ ] Save corpus, rubric, model, and analysis versions with the final results.

## 12. Threats to validity to report

- [ ] Internal validity: judge bias, rule/test reuse, and severity choices.
- [ ] Construct validity: rule compliance may not imply executable or scientifically correct output.
- [ ] External validity: limited applications, systems, facilities, and workloads.
- [ ] Statistical validity: small samples, stochastic generation, and unequal rubric sizes.
- [ ] Temporal validity: changing facility software, hardware, queues, and policies.
- [ ] State the mitigation used for each limitation.

## Recommended execution order

1. Reconcile the existing data, model identities, judging implementation, and catalog facts.
2. Freeze the development/test protocol and add run logging.
3. Validate the judge with domain experts.
4. Run execution-oriented checks on representative outputs.
5. Run the held-out final evaluation with repeated generations.
6. Run augmentation ablations and comparison baselines.
7. Perform statistical and sensitivity analyses.
8. Freeze the final artifact and regenerate all paper tables.
