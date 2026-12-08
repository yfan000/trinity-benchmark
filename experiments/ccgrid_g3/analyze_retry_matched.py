#!/usr/bin/env python3
"""Analyze the matched feedback and fresh simple-retry treatments."""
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

from experiments.ccgrid_g3.analyze import numeric_summary, percentile  # noqa: E402
from experiments.ccgrid_g3.run import (cell_key, load_json, load_jsonl,  # noqa: E402
                                       load_samples)

CONDITIONS = ("feedback", "simple_retry")


def turn_key(row: dict) -> tuple[str, str, str, int, int]:
    return (row["condition"], row["model"], row["sample_id"],
            int(row.get("base_generation_id", 1)), int(row["turn"]))


def merged_rows(directories: list[Path], stem: str, *,
                replacement_directories: list[Path] | None = None) -> dict[tuple, dict]:
    """Merge append-only retry rows, then apply explicit versioned replacements.

    Ordinary retry directories remain conflict-strict.  A row from a replacement directory
    intentionally supersedes the same trajectory/turn key from the earlier experiment; this is
    how feedback-corrected numerical trajectories replace their superseded counterparts without
    modifying either source corpus.  Within a replacement directory the first physical row for
    a logical key is canonical, so an accidental duplicate call after an interrupted resume is
    never treated as another experimental sample.
    """
    rows: dict[tuple, dict] = {}
    for directory in directories:
        for row in load_jsonl(directory / f"{stem}.jsonl"):
            key = turn_key(row)
            if key in rows and rows[key] != row:
                raise ValueError(f"conflicting duplicate retry row: {key}")
            rows[key] = row
    for directory in replacement_directories or []:
        replacement_rows: dict[tuple, dict] = {}
        for row in load_jsonl(directory / f"{stem}.jsonl"):
            key = turn_key(row)
            # A process interrupted while worker threads were finishing can be resumed before
            # those threads have fully exited, producing a second physical row for one logical
            # turn.  The first successfully appended row is the protocol call; later rows are
            # accidental extra samples and must not change the reported result.
            if key not in replacement_rows:
                replacement_rows[key] = row
        rows.update(replacement_rows)
    return rows


def cluster_bootstrap(outcomes: dict[tuple, int], *, repetitions: int, seed: int,
                      confidence: float) -> tuple[float | None, float | None]:
    if not outcomes:
        return None, None
    clustered: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for (model, _subtask, app, system, _sample_id, _generation_id), value in outcomes.items():
        clustered[(model, app, system)].append(value)
    clusters = list(clustered.values())
    rng = random.Random(seed)
    draws: list[float] = []
    for _ in range(repetitions):
        passed = total = 0
        for _cluster in clusters:
            values = clusters[rng.randrange(len(clusters))]
            passed += sum(values)
            total += len(values)
        draws.append(passed / total)
    alpha = (1 - confidence) / 2
    return percentile(draws, alpha), percentile(draws, 1 - alpha)


def paired_cluster_bootstrap(a: dict[tuple, int], b: dict[tuple, int], *,
                             repetitions: int, seed: int,
                             confidence: float) -> tuple[float | None, float | None]:
    common = set(a) & set(b)
    if not common:
        return None, None
    clustered: dict[tuple[str, str, str], list[tuple[int, int]]] = defaultdict(list)
    for key in sorted(common):
        model, _subtask, app, system, _sample_id, _generation_id = key
        clustered[(model, app, system)].append((a[key], b[key]))
    clusters = list(clustered.values())
    rng = random.Random(seed)
    draws: list[float] = []
    for _ in range(repetitions):
        passed_a = passed_b = total = 0
        for _cluster in clusters:
            values = clusters[rng.randrange(len(clusters))]
            passed_a += sum(x for x, _y in values)
            passed_b += sum(y for _x, y in values)
            total += len(values)
        draws.append(passed_b / total - passed_a / total)
    alpha = (1 - confidence) / 2
    return percentile(draws, alpha), percentile(draws, 1 - alpha)


def base_key(row: dict) -> tuple[str, str, str, str, str, int]:
    return (row["model"], row["subtask"], row["app"], row["system"],
            row["sample_id"], int(row["generation_id"]))


def treatment_outcomes(base: list[dict], condition: str,
                       grades: dict[tuple, dict]) -> tuple[dict[tuple, dict], dict[tuple, int]]:
    records: dict[tuple, dict] = {}
    complete_outcomes: dict[tuple, int] = {}
    for row in base:
        key = base_key(row)
        generation = int(row["generation_id"])
        g1 = grades.get((condition, row["model"], row["sample_id"], generation, 1))
        g2 = grades.get((condition, row["model"], row["sample_id"], generation, 2))
        solved1 = bool(g1 and g1.get("pass"))
        complete = solved1 or g2 is not None
        solved2 = solved1 or bool(g2 and g2.get("pass"))
        records[key] = {
            "turn1_graded": g1 is not None,
            "turn2_graded": g2 is not None,
            "complete": complete,
            "solved_after_turn1": solved1,
            "solved_after_turn2": solved2,
        }
        if complete:
            complete_outcomes[key] = int(solved2)
    return records, complete_outcomes


def summarize_subset(base: list[dict], records: dict[tuple, dict], *,
                     repetitions: int, seed: int, confidence: float) -> dict:
    selected = {base_key(row): row for row in base}
    status = [records[key] for key in selected]
    complete = {key: int(records[key]["solved_after_turn2"])
                for key in selected if records[key]["complete"]}
    solved1 = sum(record["solved_after_turn1"] for record in status)
    solved2 = sum(record["solved_after_turn2"] for record in status)
    ci = cluster_bootstrap(complete, repetitions=repetitions, seed=seed,
                           confidence=confidence)
    return {
        "initial_failures": len(selected),
        "turn1_graded": sum(record["turn1_graded"] for record in status),
        "turn2_graded": sum(record["turn2_graded"] for record in status),
        "trajectories_complete": sum(record["complete"] for record in status),
        "recovered_after_turn1": solved1,
        "remaining_after_turn1": len(selected) - solved1,
        "recovered_after_turn2": solved2,
        "remaining_after_turn2": len(selected) - solved2,
        "final_recovery_rate": (solved2 / len(selected)
                                if selected and len(complete) == len(selected) else None),
        "complete_trajectory_recovery_rate": (sum(complete.values()) / len(complete)
                                               if complete else None),
        "ci_low": ci[0],
        "ci_high": ci[1],
    }


def analyze(protocol: dict, effective_dir: Path, retry_dirs: list[Path],
            replacement_dirs: list[Path] | None = None,
            repetitions: int | None = None) -> dict:
    effective = {cell_key(row): row for row in load_jsonl(effective_dir / "grades.jsonl")}
    rich_all = [row for row in effective.values() if row["arm"] == "rich"]
    expected_rich = (len(load_samples(protocol)["rich"]) * len(protocol["models"])
                     * int(protocol["generations_per_prompt"]))
    if len(rich_all) != expected_rich:
        raise ValueError(f"expected {expected_rich:,} rich grades, found {len(rich_all)}")
    base = [row for row in rich_all if not row.get("pass")]

    answers = {}
    grades = {}
    for condition in CONDITIONS:
        answers.update(merged_rows(
            retry_dirs, f"{condition}_answers",
            replacement_directories=replacement_dirs))
        grades.update(merged_rows(
            retry_dirs, f"{condition}_grades",
            replacement_directories=replacement_dirs))

    stats = protocol["statistics"]
    reps = repetitions or int(stats["bootstrap_repetitions"])
    seed = int(stats["bootstrap_seed"])
    confidence = float(stats["confidence_level"])
    subtasks = sorted({row["subtask"] for row in rich_all})

    treatment_records: dict[str, dict] = {}
    complete_outcomes: dict[str, dict] = {}
    treatment_summaries: dict[str, dict] = {}
    for condition in CONDITIONS:
        records, outcomes = treatment_outcomes(base, condition, grades)
        treatment_records[condition] = records
        complete_outcomes[condition] = outcomes
        by_model = {}
        for model in protocol["models"]:
            model_base = [row for row in base if row["model"] == model]
            model_summary = summarize_subset(
                model_base, records, repetitions=reps, seed=seed, confidence=confidence)
            by_subtask = {}
            for subtask in subtasks:
                original_rows = [row for row in rich_all
                                 if row["model"] == model and row["subtask"] == subtask]
                failed_rows = [row for row in model_base if row["subtask"] == subtask]
                failed_summary = summarize_subset(
                    failed_rows, records, repetitions=reps, seed=seed,
                    confidence=confidence)
                recovered = failed_summary["recovered_after_turn2"]
                complete = failed_summary["trajectories_complete"] == len(failed_rows)
                initial_passes = sum(bool(row.get("pass")) for row in original_rows)
                by_subtask[subtask] = {
                    **failed_summary,
                    "prompts": len(original_rows),
                    "initial_passes": initial_passes,
                    "final_passes": initial_passes + recovered,
                    "final_pass_rate": ((initial_passes + recovered) / len(original_rows)
                                        if original_rows and complete else None),
                }
            original_rows = [row for row in rich_all if row["model"] == model]
            recovered = model_summary["recovered_after_turn2"]
            initial_passes = sum(bool(row.get("pass")) for row in original_rows)
            model_summary.update({
                "prompts": len(original_rows),
                "initial_passes": initial_passes,
                "final_passes": initial_passes + recovered,
                "final_pass_rate": ((initial_passes + recovered) / len(original_rows)
                                    if model_summary["trajectories_complete"] == len(model_base)
                                    else None),
                "by_subtask": by_subtask,
            })
            by_model[model] = model_summary
        treatment_summaries[condition] = {
            "overall": summarize_subset(
                base, records, repetitions=reps, seed=seed, confidence=confidence),
            "by_model": by_model,
        }

    feedback = complete_outcomes["feedback"]
    simple = complete_outcomes["simple_retry"]
    common = sorted(set(feedback) & set(simple))
    paired_ci = paired_cluster_bootstrap(
        simple, feedback, repetitions=reps, seed=seed, confidence=confidence)
    comparison = {
        "complete_in_both": len(common),
        "feedback_recovered": sum(feedback[key] for key in common),
        "simple_retry_recovered": sum(simple[key] for key in common),
        "both_recovered": sum(feedback[key] and simple[key] for key in common),
        "feedback_only": sum(feedback[key] and not simple[key] for key in common),
        "simple_retry_only": sum(simple[key] and not feedback[key] for key in common),
        "neither_recovered": sum(not feedback[key] and not simple[key] for key in common),
        "feedback_minus_simple_retry": ((sum(feedback[key] for key in common)
                                          - sum(simple[key] for key in common)) / len(common)
                                         if common else None),
        "ci_low": paired_ci[0],
        "ci_high": paired_ci[1],
    }

    cost = {}
    for condition in CONDITIONS:
        answer_rows = [row for key, row in answers.items() if key[0] == condition]
        grade_rows = [row for key, row in grades.items() if key[0] == condition]
        critique_calls = [call for row in answer_rows
                          for call in (row.get("critique_call") or {}).get("calls", [])]
        cost[condition] = {
            "answer_calls": len(answer_rows),
            "grade_calls": sum(bool(row.get("judge_call")) for row in grade_rows),
            "output_tokens": numeric_summary(
                [row.get("output_tokens") for row in answer_rows]),
            "latency_s": numeric_summary([row.get("latency_s") for row in answer_rows]),
            "feedback_paths": dict(sorted(Counter(
                row.get("feedback_path", "unknown") for row in answer_rows).items())),
            "critique_calls": len(critique_calls),
            "critique_output_tokens": numeric_summary(
                [row.get("output_tokens") for row in critique_calls]),
        }

    return {
        "experiment_id": f"{protocol['experiment_id']}_matched_retry",
        "base_rich_generations_1_to_3": {
            "generations": len(rich_all),
            "passes": sum(bool(row.get("pass")) for row in rich_all),
            "failures": len(base),
        },
        "bootstrap": {"repetitions": reps, "seed": seed, "confidence": confidence,
                      "cluster": "model-application-system anchor"},
        "treatments": treatment_summaries,
        "paired_comparison": comparison,
        "cost": cost,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol.json")
    parser.add_argument("--effective-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_effective")
    parser.add_argument("--retry-dirs", default=(
        "data/corpus/ccgrid_g3_retry_matched,"
        "data/corpus/ccgrid_g3_retry_matched_slow,"
        "data/corpus/ccgrid_g3_retry_matched_g23,"
        "data/corpus/ccgrid_g3_retry_matched_g23_slow"))
    parser.add_argument(
        "--replacement-dirs", default="",
        help="comma-separated versioned directories whose rows supersede matching retry keys")
    parser.add_argument("--output", type=Path,
                        default=(ROOT / "data/corpus/ccgrid_g3_retry_matched_g23" /
                                 "analysis_g123.json"))
    parser.add_argument("--bootstrap-repetitions", type=int)
    args = parser.parse_args()
    protocol = load_json(args.protocol.resolve())
    directories = [(ROOT / value.strip()).resolve()
                   for value in args.retry_dirs.split(",") if value.strip()]
    replacement_directories = [
        (ROOT / value.strip()).resolve()
        for value in args.replacement_dirs.split(",") if value.strip()
    ]
    result = analyze(protocol, args.effective_dir.resolve(), directories,
                     replacement_dirs=replacement_directories,
                     repetitions=args.bootstrap_repetitions)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "base": result["base_rich_generations_1_to_3"],
        "feedback": result["treatments"]["feedback"]["overall"],
        "simple_retry": result["treatments"]["simple_retry"]["overall"],
        "paired": result["paired_comparison"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
