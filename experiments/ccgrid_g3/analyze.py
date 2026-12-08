#!/usr/bin/env python3
"""Raw counts, stability summaries, and hierarchical-bootstrap intervals for G=3."""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.run import (cell_key, expected_keys, load_json, load_jsonl,
                                       load_samples, normalize_prompt, validate_output_dir,
                                       validate_protocol)

PROTOCOL_PATH = HERE / "protocol.json"


def percentile(values: list[float], q: float) -> float:
    if not values:
        raise ValueError("percentile of empty sequence")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    fraction = position - low
    return ordered[low] * (1 - fraction) + ordered[high] * fraction


def bootstrap_ci(clusters: list[list[list[int]]], *, repetitions: int, seed: int,
                 confidence: float = 0.95) -> tuple[float, float]:
    """Resample top-level clusters, then generations inside each prompt.

    A cluster contains one prompt for a subtask-specific interval and all available subtasks
    for one application--system anchor for an overall interval.
    """
    if not clusters:
        raise ValueError("no clusters")
    rng = random.Random(seed)
    draws: list[float] = []
    for _ in range(repetitions):
        passed = total = 0
        for _cluster in range(len(clusters)):
            cluster = clusters[rng.randrange(len(clusters))]
            for outcomes in cluster:
                for _generation in range(len(outcomes)):
                    passed += outcomes[rng.randrange(len(outcomes))]
                    total += 1
        draws.append(passed / total)
    alpha = (1 - confidence) / 2
    return percentile(draws, alpha), percentile(draws, 1 - alpha)


def paired_bootstrap_ci(clusters: list[list[tuple[list[int], list[int]]]], *,
                        repetitions: int, seed: int,
                        confidence: float = 0.95) -> tuple[float, float]:
    """Paired arm-difference interval, preserving the same anchors and prompts.

    Replicate IDs are not paired across arms: each model call is an independent draw, with no
    common seed or shared randomness.  We therefore resample generations independently inside
    the two members of a prompt pair.
    """
    if not clusters:
        raise ValueError("no paired clusters")
    rng = random.Random(seed)
    differences: list[float] = []
    for _ in range(repetitions):
        passed_a = total_a = passed_b = total_b = 0
        for _cluster in range(len(clusters)):
            cluster = clusters[rng.randrange(len(clusters))]
            for outcomes_a, outcomes_b in cluster:
                for _generation in range(len(outcomes_a)):
                    passed_a += outcomes_a[rng.randrange(len(outcomes_a))]
                    total_a += 1
                for _generation in range(len(outcomes_b)):
                    passed_b += outcomes_b[rng.randrange(len(outcomes_b))]
                    total_b += 1
        differences.append(passed_b / total_b - passed_a / total_a)
    alpha = (1 - confidence) / 2
    return percentile(differences, alpha), percentile(differences, 1 - alpha)


def latest_grades(path: Path) -> dict[tuple, dict]:
    return {cell_key(row): row for row in load_jsonl(path)}


def numeric_summary(values: list[float | int]) -> dict:
    clean = [float(value) for value in values if value is not None]
    if not clean:
        return {"n": 0, "sum": None, "mean": None, "median": None, "p95": None,
                "min": None, "max": None}
    return {
        "n": len(clean),
        "sum": sum(clean),
        "mean": sum(clean) / len(clean),
        "median": percentile(clean, 0.5),
        "p95": percentile(clean, 0.95),
        "min": min(clean),
        "max": max(clean),
    }


def row_matches(row: dict, models: set[str], arm: str, subtask: str) -> bool:
    return (row.get("model") in models and row.get("arm") == arm
            and (subtask == "ALL" or row.get("subtask") == subtask))


def generation_summary(answers: list[dict], grades: list[dict]) -> dict:
    status = Counter(row.get("status", "unknown") for row in answers)
    failure_class = Counter()
    for row in answers:
        if row.get("budget_exhausted"):
            failure_class["output_budget_exhausted"] += 1
        elif row.get("status") != "ok":
            failure_class[str(row.get("status") or "unknown")] += 1
    passes = sum(bool(row.get("pass")) for row in grades)
    output_tokens = [row.get("output_tokens") for row in answers
                     if row.get("output_tokens") is not None]
    judge_calls = [row.get("judge_call") or {} for row in grades
                   if row.get("judge_call")]
    decision_source = Counter(
        verdict.get("decided_by", "unknown")
        for row in grades
        for verdict in (row.get("requirements") or {}).values()
    )
    decided_total = sum(decision_source.values())
    return {
        "answer_rows": len(answers),
        "grade_rows": len(grades),
        "passes": passes,
        "status": dict(sorted(status.items())),
        "operational_failures": dict(sorted(failure_class.items())),
        "response_present": sum(bool(row.get("response_present")) for row in answers),
        "budget_exhausted": sum(bool(row.get("budget_exhausted")) for row in answers),
        "prompt_chars": numeric_summary([row.get("prompt_chars") for row in answers]),
        "answer_chars": numeric_summary([row.get("answer_chars") for row in answers]),
        "prompt_tokens": numeric_summary([row.get("prompt_tokens") for row in answers]),
        "output_tokens": numeric_summary(output_tokens),
        "total_tokens": numeric_summary([row.get("total_tokens") for row in answers]),
        "generation_latency_s": numeric_summary([row.get("latency_s") for row in answers]),
        "transport_attempts": numeric_summary([row.get("attempt_count") for row in answers]),
        "judge_prompt_tokens": numeric_summary([row.get("prompt_tokens")
                                                  for row in judge_calls]),
        "judge_output_tokens": numeric_summary([row.get("output_tokens")
                                                  for row in judge_calls]),
        "judge_latency_s": numeric_summary([row.get("latency_s") for row in judge_calls]),
        "judge_calls": len(judge_calls),
        "requirement_decision_source": dict(sorted(decision_source.items())),
        "deterministic_decision_fraction": (
            decision_source["deterministic"] / decided_total if decided_total else None
        ),
        "deterministic_requirements_per_grade": numeric_summary(
            [row.get("n_deterministic") for row in grades]
        ),
        "judged_requirements_per_grade": numeric_summary(
            [row.get("n_judged") for row in grades]
        ),
        "python_abstentions_per_grade": numeric_summary(
            [row.get("checks_unevaluated") for row in grades]
        ),
        "correctness": numeric_summary([row.get("correctness") for row in grades]),
        "completeness": numeric_summary([row.get("completeness") for row in grades]),
        "usability": numeric_summary([row.get("usability") for row in grades]),
        "fatal_errors": sum(bool(row.get("fatal_error")) for row in grades),
        # This reproduces the earlier paper's cost-per-solved-item metric.  It is the token
        # spend over every attempt in the cell divided by the number of passing generations.
        "total_output_tokens_per_pass": ((sum(output_tokens) / passes)
                                         if passes and output_tokens else None),
    }


def requirement_summary(rows: list[dict]) -> dict:
    requirements: dict[str, dict] = {}
    ids = sorted({rid for row in rows for rid in (row.get("requirements") or {})})
    for rid in ids:
        verdicts = Counter()
        sources = Counter()
        present = 0
        for row in rows:
            verdict = (row.get("requirements") or {}).get(rid)
            if not verdict:
                continue
            present += 1
            verdicts[str(verdict.get("verdict") or "unknown")] += 1
            sources[str(verdict.get("decided_by") or "unknown")] += 1
        evaluated = verdicts["satisfied"] + verdicts["violated"]
        requirements[rid] = {
            "present": present,
            "evaluated": evaluated,
            "violated": verdicts["violated"],
            "violation_rate_among_evaluated": (verdicts["violated"] / evaluated
                                                if evaluated else None),
            "verdicts": dict(sorted(verdicts.items())),
            "decided_by": dict(sorted(sources.items())),
        }
    return {
        "grade_rows": len(rows),
        "candidate_rows": sum(row.get("grade_status") == "graded" for row in rows),
        "no_candidate_rows": sum(row.get("grade_status") == "no_candidate" for row in rows),
        "requirements": requirements,
    }


def prompt_groups(rows: list[dict]) -> dict[tuple, list[dict]]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        groups[(row["model"], row["arm"], row["subtask"], row["app"], row["system"],
                row["sample_id"])].append(row)
    for values in groups.values():
        values.sort(key=lambda row: int(row["generation_id"]))
    return groups


def outcomes_by_prompt(groups: dict[tuple, list[dict]], models: set[str], arm: str,
                       subtask: str | None = None) -> dict[tuple, list[int]]:
    result = {}
    for key, rows in groups.items():
        m, a, task, app, system, sample_id = key
        if m in models and a == arm and (subtask is None or task == subtask):
            result[(m, task, app, system, sample_id)] = [int(bool(row.get("pass")))
                                                         for row in rows]
    return result


def clusters_for(outcomes: dict[tuple, list[int]], *, overall: bool) -> list[list[list[int]]]:
    if not overall:
        return [[values] for values in outcomes.values()]
    by_anchor: dict[tuple[str, str, str], list[list[int]]] = defaultdict(list)
    for (model, _task, app, system, _sample_id), values in outcomes.items():
        by_anchor[(model, app, system)].append(values)
    return list(by_anchor.values())


def paired_clusters(a: dict[tuple, list[int]], b: dict[tuple, list[int]], *,
                    overall: bool) -> tuple[list[list[tuple[list[int], list[int]]]], int]:
    common = sorted(set(a) & set(b))
    if not overall:
        return [[(a[key], b[key])] for key in common], len(common)
    by_anchor: dict[tuple[str, str, str], list[tuple[list[int], list[int]]]] = defaultdict(list)
    for key in common:
        model, _task, app, system, _sample_id = key
        by_anchor[(model, app, system)].append((a[key], b[key]))
    return list(by_anchor.values()), len(common)


def summarize(outcomes: dict[tuple, list[int]], *, expected_prompts: set[tuple],
              expected_generations: int,
              repetitions: int, seed: int, confidence: float,
              overall: bool) -> dict:
    incomplete = {"|".join(map(str, key)): len(outcomes.get(key, []))
                  for key in expected_prompts
                  if len(outcomes.get(key, [])) != expected_generations}
    unexpected = sorted(set(outcomes) - expected_prompts)
    complete = {key: outcomes[key] for key in expected_prompts
                if len(outcomes.get(key, [])) == expected_generations}
    distribution = Counter(sum(values) for values in complete.values())
    raw_passes = sum(sum(values) for values in complete.values())
    raw_generations = sum(len(values) for values in complete.values())
    point = raw_passes / raw_generations if raw_generations else None
    ci = (bootstrap_ci(clusters_for(complete, overall=overall), repetitions=repetitions,
                       seed=seed, confidence=confidence) if complete else (None, None))
    n_prompts = len(complete)
    mixed = sum(distribution[k] for k in range(1, expected_generations))
    per_generation = {
        str(generation_id): {
            "passes": sum(values[generation_id - 1] for values in complete.values()),
            "prompts": n_prompts,
            "pass_rate": (sum(values[generation_id - 1] for values in complete.values())
                          / n_prompts if n_prompts else None),
        }
        for generation_id in range(1, expected_generations + 1)
    }
    solve_at_k = {
        str(k): {
            "solved_prompts": sum(any(values[:k]) for values in complete.values()),
            "prompts": n_prompts,
            "solve_rate": (sum(any(values[:k]) for values in complete.values()) / n_prompts
                           if n_prompts else None),
        }
        for k in range(1, expected_generations + 1)
    }
    return {
        "expected_prompts": len(expected_prompts),
        "observed_prompts": len(set(outcomes) & expected_prompts),
        "complete_prompts": n_prompts,
        "missing_generation_records": (len(expected_prompts) * expected_generations
                                       - sum(len(outcomes.get(key, []))
                                             for key in expected_prompts)),
        "raw_passes": raw_passes,
        "raw_generations": raw_generations,
        "mean_per_generation_pass_rate": point,
        "ci_low": ci[0],
        "ci_high": ci[1],
        "pass_count_distribution": {f"{k}/{expected_generations}": distribution[k]
                                    for k in range(expected_generations + 1)},
        "per_generation": per_generation,
        "simple_retry_solve_at_k": solve_at_k,
        "mixed_prompts": mixed,
        "mixed_prompt_rate": mixed / n_prompts if n_prompts else None,
        "majority_pass_prompts": sum(distribution[k]
                                     for k in range(expected_generations // 2 + 1,
                                                    expected_generations + 1)),
        "majority_pass_rate": (sum(distribution[k]
                                   for k in range(expected_generations // 2 + 1,
                                                  expected_generations + 1)) / n_prompts
                               if n_prompts else None),
        "pass_at_least_once_prompts": n_prompts - distribution[0],
        "pass_at_least_once_rate": ((n_prompts - distribution[0]) / n_prompts
                                    if n_prompts else None),
        "all_generations_pass_prompts": distribution[expected_generations],
        "all_generations_pass_rate": (distribution[expected_generations] / n_prompts
                                      if n_prompts else None),
        "incomplete_prompts": incomplete,
        "unexpected_prompts": ["|".join(map(str, key)) for key in unexpected],
    }


def analyze(protocol: dict, grades_path: Path, *, answers_path: Path | None = None,
            repetitions: int | None = None) -> dict:
    arms_data = load_samples(protocol)
    grades = list(latest_grades(grades_path).values())
    answers_path = answers_path or grades_path.with_name("answers.jsonl")
    answers = list({cell_key(row): row for row in load_jsonl(answers_path)}.values())
    groups = prompt_groups(grades)
    expected_g = int(protocol["generations_per_prompt"])
    stats = protocol["statistics"]
    reps = repetitions or int(stats["bootstrap_repetitions"])
    seed = int(stats["bootstrap_seed"])
    confidence = float(stats["confidence_level"])
    models = protocol["models"]
    arms = list(protocol["arms"])
    subtasks = sorted({row["subtask"] for rows in arms_data.values() for row in rows})
    expected_cells = expected_keys(protocol, arms_data)
    observed_cells = {cell_key(row) for row in grades}
    observed_answers = {cell_key(row) for row in answers}

    expected_prompts_by_arm = {
        arm: {(row["subtask"], row["app"], row["system"], row["sample_id"])
              for row in rows}
        for arm, rows in arms_data.items()
    }
    sent_prompts_by_arm = {
        arm: {
            (row["subtask"], row["app"], row["system"], row["sample_id"]):
                normalize_prompt(protocol, row["prompt"])
            for row in rows
        }
        for arm, rows in arms_data.items()
    }

    cells = {}
    model_groups = [(model, {model}) for model in models]
    model_groups.append(("ALL_MODELS", set(models)))
    for model_label, selected_models in model_groups:
        for arm in arms:
            for subtask in [*subtasks, "ALL"]:
                values = outcomes_by_prompt(groups, selected_models, arm,
                                            None if subtask == "ALL" else subtask)
                expected_base = expected_prompts_by_arm[arm]
                if subtask != "ALL":
                    expected_base = {key for key in expected_base if key[0] == subtask}
                expected_prompts = {(model, *key) for model in selected_models
                                    for key in expected_base}
                cells[f"{model_label}|{arm}|{subtask}"] = summarize(
                    values,
                    expected_prompts=expected_prompts,
                    expected_generations=expected_g,
                    repetitions=reps,
                    seed=seed + len(cells),
                    confidence=confidence,
                    overall=subtask == "ALL",
                )

    comparisons = {}
    comparison_pairs = stats.get("paired_arm_comparisons") or (("bare", "cat"),
                                                                 ("cat", "rich"))
    for model_label, selected_models in model_groups:
        for arm_a, arm_b in comparison_pairs:
            for subtask in [*subtasks, "ALL"]:
                a = outcomes_by_prompt(groups, selected_models, arm_a,
                                       None if subtask == "ALL" else subtask)
                b = outcomes_by_prompt(groups, selected_models, arm_b,
                                       None if subtask == "ALL" else subtask)
                # An arm contrast is interpretable only where the model actually received
                # different text.  In the frozen ladder, catalog and rich are byte-identical
                # for Software and Resource selection; including those independent redraws
                # would add noise to the worked-example contrast rather than evidence about
                # the example.
                base_common = (set(sent_prompts_by_arm[arm_a])
                               & set(sent_prompts_by_arm[arm_b]))
                differing_base = {
                    key for key in base_common
                    if sent_prompts_by_arm[arm_a][key] != sent_prompts_by_arm[arm_b][key]
                }
                a_before = len(a)
                b_before = len(b)
                a = {key: value for key, value in a.items() if key[1:] in differing_base}
                b = {key: value for key, value in b.items() if key[1:] in differing_base}
                # The primary comparison requires all G generations in both arms.
                a = {key: value for key, value in a.items() if len(value) == expected_g}
                b = {key: value for key, value in b.items() if len(value) == expected_g}
                clusters, n_prompts = paired_clusters(a, b, overall=subtask == "ALL")
                key = f"{model_label}|{arm_a}->{arm_b}|{subtask}"
                if not clusters:
                    comparisons[key] = {"prompts": 0, "difference": None,
                                        "ci_low": None, "ci_high": None,
                                        "identical_sent_prompts_excluded": min(a_before,
                                                                                b_before)}
                    continue
                rate_a = sum(map(sum, (a[k] for k in set(a) & set(b)))) / (n_prompts * expected_g)
                rate_b = sum(map(sum, (b[k] for k in set(a) & set(b)))) / (n_prompts * expected_g)
                deltas = [sum(b[k]) - sum(a[k]) for k in set(a) & set(b)]
                low, high = paired_bootstrap_ci(
                    clusters,
                    repetitions=reps,
                    seed=seed + 10000 + len(comparisons),
                    confidence=confidence,
                )
                comparisons[key] = {"prompts": n_prompts, "rate_a": rate_a,
                                    "rate_b": rate_b, "difference": rate_b - rate_a,
                                    "ci_low": low, "ci_high": high,
                                    "identical_sent_prompts_excluded": (
                                        min(a_before, b_before) - n_prompts),
                                    "prompts_improved": sum(delta > 0 for delta in deltas),
                                    "prompts_regressed": sum(delta < 0 for delta in deltas),
                                    "prompts_tied": sum(delta == 0 for delta in deltas)}

    generation_metrics = {}
    for model_label, selected_models in model_groups:
        for arm in arms:
            for subtask in [*subtasks, "ALL"]:
                selected_answers = [row for row in answers
                                    if row_matches(row, selected_models, arm, subtask)]
                selected_grades = [row for row in grades
                                   if row_matches(row, selected_models, arm, subtask)]
                generation_metrics[f"{model_label}|{arm}|{subtask}"] = generation_summary(
                    selected_answers, selected_grades)

    # Failure-pattern tables pool models by arm and subtask. Model-specific overall summaries
    # are also retained so a family or outlier can be inspected without rerunning analysis.
    requirement_metrics = {}
    all_models = set(models)
    for arm in arms:
        for subtask in [*subtasks, "ALL"]:
            selected_grades = [row for row in grades
                               if row_matches(row, all_models, arm, subtask)]
            requirement_metrics[f"ALL_MODELS|{arm}|{subtask}"] = requirement_summary(
                selected_grades)
    for model in models:
        for arm in arms:
            selected_grades = [row for row in grades
                               if row_matches(row, {model}, arm, "ALL")]
            requirement_metrics[f"{model}|{arm}|ALL"] = requirement_summary(selected_grades)

    return {
        "experiment_id": protocol["experiment_id"],
        "grades": len(grades),
        "completeness": {
            "expected_answer_cells": len(expected_cells),
            "observed_answer_cells": len(observed_answers),
            "missing_answer_cells": len(expected_cells - observed_answers),
            "unexpected_answer_cells": len(observed_answers - expected_cells),
            "expected_grade_cells": len(expected_cells),
            "observed_grade_cells": len(observed_cells),
            "missing_grade_cells": len(expected_cells - observed_cells),
            "unexpected_grade_cells": len(observed_cells - expected_cells),
        },
        "bootstrap": {"repetitions": reps, "seed": seed, "confidence": confidence,
                      "top_level": ("model-prompt within subtask; "
                                    "model/application-system anchor overall"),
                      "nested_level": ("independent generation draws within prompt; "
                                       "arms paired at prompt, not replicate, level")},
        "cells": cells,
        "paired_arm_differences": comparisons,
        "generation_metrics": generation_metrics,
        "requirement_metrics": requirement_metrics,
        "provenance_observed": {
            "answer_model_ids": sorted({str(row.get("model_id")) for row in answers
                                        if row.get("model_id")}),
            "answer_endpoints": sorted({str(row.get("endpoint")) for row in answers
                                         if row.get("endpoint")}),
            "rubric_ids": sorted({str(row.get("rubric_id")) for row in grades
                                   if row.get("rubric_id")}),
            "rubric_sha256": sorted({str(row.get("rubric_sha256")) for row in grades
                                      if row.get("rubric_sha256")}),
            "judge_models": sorted({str(row.get("judge_model")) for row in grades
                                     if row.get("judge_model")}),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=PROTOCOL_PATH)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--repetitions", type=int,
                        help="override 10,000 for a fast smoke test")
    parser.add_argument("--allow-incomplete", action="store_true")
    args = parser.parse_args()

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    output_dir = (args.output_dir or (ROOT / protocol["output_dir"])).resolve()
    validate_output_dir(protocol, output_dir)
    result = analyze(protocol, output_dir / "grades.jsonl",
                     answers_path=output_dir / "answers.jsonl",
                     repetitions=args.repetitions)
    incomplete = sum(bool(cell["incomplete_prompts"] or cell["unexpected_prompts"])
                     for cell in result["cells"].values())
    completeness = result["completeness"]
    if ((incomplete or completeness["missing_answer_cells"]
         or completeness["unexpected_answer_cells"]
         or completeness["missing_grade_cells"]
         or completeness["unexpected_grade_cells"]) and not args.allow_incomplete):
        raise SystemExit(
            "refusing final analysis: "
            f"{completeness['missing_answer_cells']} answer and "
            f"{completeness['missing_grade_cells']} grade cells missing, "
            f"{completeness['unexpected_answer_cells']} answer and "
            f"{completeness['unexpected_grade_cells']} grade cells unexpected, "
            f"{incomplete} summary cells incomplete"
        )
    (output_dir / "analysis.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"{result['grades']} grades -> {output_dir / 'analysis.json'}")
    print(f"bootstrap: {result['bootstrap']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
