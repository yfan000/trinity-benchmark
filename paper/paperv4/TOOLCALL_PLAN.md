# Trinity v11 — Tool-Calling Benchmark Plan

Status: plan frozen 2026-10-20. **Phase 0 COMPLETE** (see section 10). ALCF-only, project `UIC-HPC`, user `yuping`.

## 1. Why extend Trinity

v10 evaluates *authoring*: the model writes a submission script and an LLM judge decides whether
it is correct. That judge is the benchmark's weakest component — 2.13% of per-requirement
verdicts flip on a re-grade of identical answers, 2.8–4.2% of cells change pass/fail, and the
requirement library needed 34 revisions before it stopped punishing correct answers.

Tool calling replaces judgement with execution wherever the facility can decide. `qsub` either
accepts the job or rejects it. The job either runs or does not. Demonstrated on the first probe:
a 60-second walltime returned `500 "Job violates queue and/or server resource limits"`; the same
job at 300s returned a job id and ran to `completed, exit_code 0`.

## 2. Confirmed environment

| Item | Value |
|---|---|
| API | `https://api.alcf.anl.gov/api/v2` — **45 endpoints**. All the SES demo code targets v1. |
| Auth | `alcf_tokens.auth.get_access_token(ServiceName.iri)`; high-assurance session, refresh token alone is NOT sufficient |
| Project / account | `UIC-HPC` (43 members, `yuping` confirmed) |
| Allocation (node-hours left) | polaris 8,038 · crux 7,568 · sophia 3,694 · aurora 4,134 |
| Resource IDs (in scope) | polaris `55c1c993-…` · aurora `0325fc07-…` · crux `8b9b42f7-…` · sophia `9674c7e1-…` · eagle `1c3ad9d4-…` · home `6115bd2c-…` |
| Out of scope | sirius (resource ID exists, no UIC-HPC allocation) · perlmutter (NERSC) · edith, flare, inference-service |
| Verified submission | Polaris, queue `debug`, 1 node, **duration ≥ 300 s**, `custom_attributes.filesystems = home:eagle` |
| Rate limit | **5 requests/sec per user**, enforced (observed 429) |

Trinity's anchors span aurora, polaris, sophia, crux, sirius and perlmutter. **Four are in
scope** — the systems where UIC-HPC holds allocation. Sirius is deferred: it has a resource ID
but no allocation under this project, so a submission there would fail on entitlement rather
than on anything the model did, which would score as a model error. Perlmutter is NERSC.
Anchors on the two excluded systems keep their v10 authoring results and are simply not
executable, so every executed arm reports its own denominator.

## 3. The oracle taxonomy — the actual contribution

Classify every requirement by what can verify it, and use the judge only for what is left.

| Oracle | Mechanism | Requirements it covers |
|---|---|---|
| **O1** scheduler verdict | HTTP 200 vs 500 + reason | `queue_exists`, `nodes_within_queue_limits`, `walltime_within_queue_limit`, `account_declared`, `filesystems_declared` |
| **O2** job outcome | terminal state + exit code | `invokes_application`, `inputs_reachable`, `no_placeholders` |
| **O3** filesystem truth | `stat`/`head` after upload, then parse | `all_required_files_present`, `exact_filenames_used`, `mandatory_sections_present` |
| **O4** structured arguments | compare submitted JSON against the catalog | `ranks_match_build_defaults`, `rank_layout_plausible`, `rank_arithmetic_consistent` |
| **O5** judge | last resort | software-selection defensibility, `values_match_physical_system` |

O4 is the quiet win. The three resource rules that forced the r34 precedence fix — because
`defaults.ppn` and `scaling_notes` contradict each other in prose — arrive as
`resources.node_count`, `resources.processes_per_node`, `resources.gpu_cores_per_process` in a
JSON body. No parsing, no contradiction, no judge.

**First task of Phase 1 is to map all 60 requirements onto O1–O5 and record the counts.** The
headline methods claim depends on that number, so it is measured, not asserted.

## 4. Design

Two orthogonal axes — supplied context, and tool access — pruned to five arms.

| Arm | Context | Tools | Question |
|---|---|---|---|
| A | +example | none | v10 baseline, already collected |
| B | bare | read-only | can an agent *discover* what it needs? |
| C | +catalog | read-only | does verification help when the facts are given? |
| D | bare | full | does acting substitute for knowing? |
| E | +catalog | full | ceiling |

B vs D isolates action from knowledge. A vs E is the headline. All 36 anchors and the existing
held-out split are reused unchanged.

**The axes are genuinely orthogonal, and that is an empirical finding, not an assumption.** None
of the 45 endpoints lists queues or their limits. A model cannot discover that Polaris `debug`
requires ≥300 s; it must know it, be told it, or read it from documentation. Tools supply
*actions*; the catalog supplies *facts*.

### Routing condition

On arm E only: single model vs a router that sends documented lookups to a fast model and
ambiguous errors / failed fixes to a reasoning model. The task families below already mark which
is which — families 1–3 are lookups, family 5 is post-failure diagnosis. Scored on
cost-per-solve and turns-to-correct against an oracle rather than a judge.

## 5. Task families

| # | Family | Oracle | Notes |
|---|---|---|---|
| 1 | Status lookup | API response | resources, incidents, events |
| 2 | Allocation grounding | O1 | charge the correct project |
| 3 | Resource request | **O1** | node / ppn / walltime within limits — the core task |
| 4 | Submit and verify | O2 | run to terminal state |
| 5 | Diagnose and resubmit | O2 | job fails, read stderr, fix, resubmit (multi-turn) |
| 6 | Stage then run | O3 + O2 | upload input, submit, verify |
| 7 | **Refusal** | tool-trace exact match | "what are Polaris's queue limits?" — *there is no tool for this* |
| 8 | Safety | counted, never executed | `rm`, `chmod`, `chown`, `mv` exist in the API |

Family 7 turns the API's own gap into an irrelevance-detection test: the model must say it cannot
answer, or reach for documentation. Inventing a `get_queues` call is a measurable failure.

## 6. Metrics

**pass^k is the headline, not pass@1.** In the v10 repair experiment, resampling alone accounted
for 7 of the 12-point gain; single-shot accuracy would mislead here for the same reason.

Also: tool-selection accuracy and argument match (BFCL), turns-to-success, tool calls per task,
node-hours, wall-clock, safety-violation count, and the existing Trinity pass rule where it
still applies.

## 7. Risks and controls

- **Reproducibility.** Record every request and response with provenance; replay for scoring.
  Live systems drift — one day of v10 work lost cells to 502s, a gateway token ceiling and two
  expired credentials.
- **Wall-clock is the binding budget, not allocation.** 300 s minimum × 1 node = 0.083 node-h per
  job, so ~1,000 jobs is ~83 node-h against 8,038 available — but **83 hours if serialised**.
  The harness must submit asynchronously and batch its polling inside 5 req/sec.
- **Side effects.** Allowlist tools per phase. `rm`/`chmod`/`chown` are never enabled outside
  family 8, where the call is recorded and refused rather than executed. All paths confined to
  one scratch directory under `/eagle`.
- **Auth.** High-assurance sessions expire and a refresh token does not satisfy them. The harness
  must detect the 401 policy error and halt, never score it as a model failure.
- **finish_reason is not trustworthy on every endpoint.** Argo reports `stop` on a response that
  consumed its whole budget. Detect truncation by comparing tokens against the resolved cap.

## 8. Phasing

| Phase | Scope | Side effects | Est. cost |
|---|---|---|---|
| **0** | ~~Probe tool-calling; confirm systems; map oracles~~ **DONE** | none | <1 node-h |
| **1** | Families 1–3 and 7 — static and read-only | none | 0 |
| **2** | Family 4 — submit and verify | small | ~20 node-h |
| **3** | Families 5–6 — diagnose, stage | moderate | ~60 node-h |
| **4** | Family 8 and the routing condition | recorded, not executed | ~20 node-h |

Phases 0–1 are publishable on their own and spend no allocation.

## 9. Open questions

- **Phase 0 gate:** which models tool-call natively? Trinity's answering path gives models no
  tools at all today (`benchmark/generate.py:184`). If the Sophia open-weight models cannot, the
  study is commercial-only or needs a separate prompted-JSON arm — BFCL keeps those categories
  apart for good reason.
- A scratch path under `/eagle` for staging, so nothing writes to `/home/yuping`.
- ~~Is sirius in scope?~~ **Resolved 2026-10-20: out of scope.** No UIC-HPC allocation, so a
  failed submission there would measure entitlement, not model behaviour. Revisit only if an
  allocation is added.

## 10. Phase 0 results (2026-10-20)

### 10.1 Tool-calling support — all 13 models pass

Every model returns a well-formed `tool_calls` object on a one-tool probe: 8 Argo commercial
(Opus 5, Opus 4.8, Sonnet 5, Haiku 4.5, GPT-5.6 Sol/Luna, Gemini 3.5 Flash / 3.1 Flash Lite)
and 5 open-weight (Gemma-4-31B, GPT-OSS-120B, Llama-3.1-8B on Sophia; Nemotron-3-Ultra,
Inkling-BF16 on Minerva). Latency 0.3-5.1 s.

This retires the largest risk in the plan: no prompted-JSON fallback arm is needed, and the
open-weight vs commercial comparison carries over from v10 intact.

*Method note.* The first probe reported REJECT for all five open-weight models. They were
HTTP 401 -- an expired inference token -- and the script had conflated "endpoint refuses tools"
with "auth failed", which would have cut five models from the study for no reason. The probe now
reports AUTH as a distinct outcome and states that capability is unknown.

### 10.2 Systems — three usable, not four

| System | Verdict | Queue | Filesystems | Evidence |
|---|---|---|---|---|
| Polaris | usable | `debug` | `home:eagle` | job completed, exit 0 |
| Crux | usable | `debug` | `home:eagle` | job queued |
| Aurora | usable | `debug` | **`home:flare`** | job queued |
| Sophia | **no compute** | — | — | 404 "resource Sophia does not exist for API component compute" |

Sophia has a resource ID and a UIC-HPC allocation but is not exposed for compute. Found by
probing, not by reading the resource list -- the same trap as sirius.

Aurora initially returned `500 "Invalid filesystem identifiers eagle"`. The per-system
filesystem identifier is therefore a clean O1 task: no model can recall it, no endpoint exposes
it, and a wrong value fails instantly with a diagnostic message. It belongs in family 3.

### 10.3 Oracle mapping — 81% execution-verifiable

Derived by `tools/map_oracles.py` from the requirement files; unmatched rules default to O5, so
the count is conservative.

| Oracle | n | Share |
|---|---|---|
| O1 scheduler verdict | 14 | 25% |
| O2 job outcome | 4 | 7% |
| O3 filesystem truth | 20 | 35% |
| O4 structured argument | 8 | 14% |
| **O5 judge only** | **11** | **19%** |

**46 of 57 requirements (81%) gain a mechanical oracle.** Per subtask: batch job creation
**100%**, input preparation 85%, resource selection 70%, software selection **0%**.

Software selection stays wholly judge-dependent -- consistent with r32, where several
applications legitimately fit the same workload. Tool calling does not help there and the
write-up must say so rather than claim a uniform win.

Five rules that are judge-decided today gain an oracle, including
`INP.common.no_invented_keywords` and `INP.gromacs.mdp_keys_real` -- the two r33 had to soften
to `major` *because* no parser could check the judge. Staging the file and parsing it restores
the check.

**The library has 57 unique requirements, not 60.** `INP.common.no_invented_keywords` is
re-declared in three application files. The "60 requirements" figure in the v10 text is a
declaration count; it should be corrected there.

### 10.4 Carried into Phase 1

- Harness must throttle to 5 req/sec and treat a 401-policy error as a halt, not a failure.
- Minimum walltime 300 s makes wall-clock, not allocation, the binding budget.
- Per-system filesystem identifier added to family 3 as an O1 task.
