#!/usr/bin/env python3
"""Matched feedback and fresh simple-retry treatments for CCGrid G=3.

Both treatments start from the same effective rich-arm failures in the requested base
generations and allow at most two additional answering-model calls. ``feedback`` supplies
judge-derived criticism; ``simple_retry`` resends the original rich prompt without
criticism. Answers and grades are kept in separate append-only files so a judge outage can
be resumed without redrawing the answering model. Transport failures are recorded but are
not finalized as treatment turns, which lets an unavailable model be retried later while
other models continue.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.client import complete  # noqa: E402
from experiments.ccgrid_g3.grade import operational_failure_class, passed  # noqa: E402
from experiments.ccgrid_g3.run import (  # noqa: E402
    cell_key,
    load_json,
    load_jsonl,
    load_samples,
    normalize_prompt,
    text_sha256,
    validate_protocol,
)
from judge import critique as crit  # noqa: E402
from judge.client import JudgeError  # noqa: E402
from judge.grade import judge_one  # noqa: E402

CONDITIONS = ("feedback", "simple_retry")
EXPERIMENT_ID = "ccgrid_g3_matched_retry_v1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def turn_key(row: dict) -> tuple[str, str, int, int]:
    return (row["model"], row["sample_id"],
            int(row.get("base_generation_id", 1)), int(row["turn"]))


def latest_turns(path: Path) -> dict[tuple[str, str, int, int], dict]:
    return {turn_key(row): row for row in load_jsonl(path)}


def grade_revision(protocol: dict, sample: dict, answer: dict, experiment_id: str) -> dict:
    identity = {
        "experiment_id": experiment_id,
        "condition": answer["condition"],
        "model": answer["model"],
        "arm": "rich",
        "sample_id": answer["sample_id"],
        "subtask": answer["subtask"],
        "app": answer["app"],
        "system": answer["system"],
        "base_generation_id": int(answer["base_generation_id"]),
        "turn": int(answer["turn"]),
    }
    if not answer.get("response_present"):
        return {
            **identity,
            "grade_status": "no_candidate",
            "operational_failure": True,
            "operational_failure_class": operational_failure_class(answer),
            "pass": False,
            "correctness": 0,
            "completeness": 0,
            "usability": 0,
            "fatal_error": False,
            "requirements": {},
            "derivation": "no candidate artifact returned",
            "n_deterministic": 0,
            "n_judged": 0,
            "checks_unevaluated": 0,
            "graded_at": utc_now(),
        }
    result = judge_one(
        sample,
        answer["answer"],
        protocol["judge"]["model"],
        protocol["judge"]["rubric_id"],
        None,
        include_meta=True,
    )
    result = {
        **identity,
        "grade_status": "graded",
        "operational_failure": operational_failure_class(answer) is not None,
        "operational_failure_class": operational_failure_class(answer),
        **result,
        "graded_at": utc_now(),
    }
    result["pass"] = passed(result)
    return result


def feedback_for(sample: dict, answer: str, grade: dict,
                 judge: str) -> tuple[str, str, list, dict]:
    violated = [value for value in (grade.get("requirements") or {}).values()
                if value.get("verdict") == "violated"]
    if answer and violated:
        return crit.build_with_meta(sample, answer, grade, judge_id=judge)
    return "", "operational_retry", [], {"calls": []}


def base_failures(protocol: dict, effective_dir: Path,
                  requested_models: set[str] | None,
                  base_generations: set[int],
                  required_rule_ids: set[str],
                  excluded_rule_ids: set[str]) -> tuple[list[tuple[dict, dict]], list[str]]:
    answers = {cell_key(row): row for row in load_jsonl(effective_dir / "answers.jsonl")}
    grades = {cell_key(row): row for row in load_jsonl(effective_dir / "grades.jsonl")}
    arms = load_samples(protocol)
    expected_answers = (sum(len(rows) for rows in arms.values())
                        * len(protocol["models"])
                        * int(protocol["generations_per_prompt"]))
    if len(answers) != expected_answers:
        raise ValueError(
            f"effective answer corpus incomplete: {len(answers)}/{expected_answers}")

    selected = [model for model in protocol["models"]
                if requested_models is None or model in requested_models]
    unknown = sorted((requested_models or set()) - set(protocol["models"]))
    if unknown:
        raise ValueError(f"unknown model(s): {', '.join(unknown)}")

    ready: list[str] = []
    skipped: list[str] = []
    pairs: list[tuple[dict, dict]] = []
    for model in selected:
        model_answers = [row for row in answers.values()
                         if row["model"] == model and row["arm"] == "rich"
                         and int(row["generation_id"]) in base_generations]
        missing = [row for row in model_answers if cell_key(row) not in grades]
        expected = len(arms["rich"]) * len(base_generations)
        if len(model_answers) != expected or missing:
            skipped.append(model)
            continue
        ready.append(model)
        for answer in model_answers:
            grade = grades[cell_key(answer)]
            violated = {rid for rid, value in (grade.get("requirements") or {}).items()
                        if value.get("verdict") == "violated"}
            if (not grade.get("pass")
                    and (not required_rule_ids or violated & required_rule_ids)
                    and not (violated & excluded_rule_ids)):
                pairs.append((answer, grade))
    if not ready:
        generations = ", ".join(str(value) for value in sorted(base_generations))
        raise ValueError("no selected model has all effective rich grades for base "
                         f"generation(s) {generations}")
    return pairs, skipped


def run_condition(protocol: dict, effective_dir: Path, output_dir: Path, *,
                  condition: str, workers: int, requested_models: set[str] | None,
                  base_generations: set[int], experiment_id: str,
                  required_rule_ids: set[str], excluded_rule_ids: set[str],
                  cumulative_feedback: bool,
                  feedback_catalog_path: Path | None,
                  dry_run: bool) -> dict:
    if condition not in CONDITIONS:
        raise ValueError(f"unknown condition {condition!r}")
    base, skipped = base_failures(
        protocol, effective_dir, requested_models, base_generations,
        required_rule_ids, excluded_rule_ids)
    samples = {row["sample_id"]: row for row in load_samples(protocol)["rich"]}

    output_dir.mkdir(parents=True, exist_ok=True)
    answer_path = output_dir / f"{condition}_answers.jsonl"
    grade_path = output_dir / f"{condition}_grades.jsonl"
    error_path = output_dir / f"{condition}_errors.jsonl"
    prior_answers = latest_turns(answer_path)
    prior_grades = latest_turns(grade_path)
    feedback_catalog = {}
    if feedback_catalog_path is not None:
        for row in load_jsonl(feedback_catalog_path):
            key = (row["model"], row["sample_id"], int(row["base_generation_id"]))
            feedback_catalog[key] = row

    todo: list[tuple[dict, dict]] = []
    for base_answer, base_grade in base:
        generation = int(base_answer["generation_id"])
        key1 = (base_answer["model"], base_answer["sample_id"], generation, 1)
        key2 = (base_answer["model"], base_answer["sample_id"], generation, 2)
        if prior_grades.get(key1, {}).get("pass") or key2 in prior_grades:
            continue
        todo.append((base_answer, base_grade))
    random.Random(int(protocol["schedule_seed"])).shuffle(todo)

    counts = Counter(answer["model"] for answer, _grade in base)
    print(f"condition={condition}; base generations={sorted(base_generations)}; "
          f"base failures={len(base)}; trajectories to run={len(todo)}; workers={workers}")
    print("base failures by model: " + ", ".join(
        f"{model}={counts[model]}" for model in protocol["models"] if counts[model]))
    if skipped:
        print("skipping models with incomplete rich Generation-1 grades: "
              + ", ".join(skipped))
    if dry_run or not todo:
        return {"condition": condition, "base_failures": len(base), "todo": len(todo),
                "skipped_models": skipped}

    append_lock = threading.Lock()

    def append(path: Path, row: dict) -> None:
        with append_lock, path.open("a") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()

    def run_trajectory(item: tuple[dict, dict]) -> dict:
        base_answer, base_grade = item
        sample = dict(samples[base_answer["sample_id"]])
        sample["prompt"] = normalize_prompt(protocol, sample["prompt"])
        current_answer = base_answer.get("answer") or ""
        current_grade = base_grade
        initial_feedback = ""
        generated = graded = 0

        for turn in (1, 2):
            generation = int(base_answer["generation_id"])
            key = (base_answer["model"], base_answer["sample_id"], generation, turn)
            answer = prior_answers.get(key)
            grade = prior_grades.get(key)

            if answer is None:
                if condition == "feedback":
                    catalog_key = (base_answer["model"], base_answer["sample_id"], generation)
                    if turn == 1 and feedback_catalog_path is not None:
                        catalog_row = feedback_catalog.get(catalog_key)
                        if not catalog_row or not catalog_row.get("audited"):
                            append(error_path, {
                                "experiment_id": experiment_id,
                                "condition": condition,
                                "model": base_answer["model"],
                                "sample_id": base_answer["sample_id"],
                                "base_generation_id": generation,
                                "turn": turn,
                                "stage": "feedback",
                                "retryable": True,
                                "error": "audited original-failure feedback is missing",
                                "failed_at": utc_now(),
                            })
                            return {"status": "feedback_blocked", "generated": generated,
                                    "graded": graded}
                        feedback = catalog_row["feedback"]
                        path = "audited_numeric_catalog"
                        rejections = catalog_row.get("critique_rejections") or []
                        critique_meta = catalog_row.get("critique_call") or {"calls": []}
                    else:
                        feedback, path, rejections, critique_meta = feedback_for(
                            sample, current_answer, current_grade,
                            protocol["judge"]["model"])
                    if path == "numeric_rule_only":
                        append(error_path, {
                            "experiment_id": experiment_id,
                            "condition": condition,
                            "model": base_answer["model"],
                            "sample_id": base_answer["sample_id"],
                            "base_generation_id": generation,
                            "turn": turn,
                            "stage": "feedback",
                            "retryable": True,
                            "error": "numerical critique failed specificity or leakage checks",
                            "critique_rejections": rejections,
                            "critique_call": critique_meta,
                            "failed_at": utc_now(),
                        })
                        return {"status": "feedback_blocked", "generated": generated,
                                "graded": graded}
                    if turn > 1 and cumulative_feedback and initial_feedback and feedback:
                        feedback = (
                            "Preserve every requirement satisfied by the preceding response. "
                            "Before returning the final artifact, recheck the original-failure "
                            "feedback below.\n\n--- Original-failure feedback ---\n" +
                            initial_feedback +
                            "\n\n--- Remaining issues in the latest response ---\n" + feedback)
                        path = f"cumulative_{path}"
                    if path == "operational_retry":
                        messages = [{"role": "user", "content": sample["prompt"]}]
                    else:
                        messages = [
                            {"role": "user", "content": sample["prompt"]},
                            {"role": "assistant", "content": current_answer},
                            {"role": "user", "content": feedback +
                             "\n\nRevise your answer. Output the complete corrected answer, not a diff."},
                        ]
                else:
                    feedback, path, rejections, critique_meta = "", "none", [], {"calls": []}
                    messages = [{"role": "user", "content": sample["prompt"]}]

                result = complete(base_answer["model"], messages, protocol)
                if result.get("status") == "endpoint_error":
                    append(error_path, {
                        "experiment_id": experiment_id,
                        "condition": condition,
                        "model": base_answer["model"],
                        "sample_id": base_answer["sample_id"],
                        "base_generation_id": generation,
                        "turn": turn,
                        "stage": "generation",
                        "retryable": True,
                        "result": result,
                        "failed_at": utc_now(),
                    })
                    return {"status": "endpoint_blocked", "generated": generated,
                            "graded": graded}
                answer = {
                    "experiment_id": experiment_id,
                    "base_experiment_id": protocol["experiment_id"],
                    "condition": condition,
                    "model": base_answer["model"],
                    "arm": "rich",
                    "sample_id": base_answer["sample_id"],
                    "subtask": base_answer["subtask"],
                    "app": base_answer["app"],
                    "system": base_answer["system"],
                    "domain": base_answer.get("domain"),
                    "base_generation_id": generation,
                    "turn": turn,
                    "prompt_sha256": text_sha256(sample["prompt"]),
                    "message_count": len(messages),
                    "feedback": feedback,
                    "feedback_path": path,
                    "critique_rejections": rejections,
                    "critique_call": critique_meta,
                    "answer_chars": len(result.get("answer") or ""),
                    **result,
                    "completed_turn_at": utc_now(),
                }
                append(answer_path, answer)
                prior_answers[key] = answer
                generated += 1
            if turn == 1:
                initial_feedback = answer.get("feedback") or ""

            if grade is None:
                try:
                    grade = grade_revision(protocol, sample, answer, experiment_id)
                except JudgeError as exc:
                    append(error_path, {
                        "experiment_id": experiment_id,
                        "condition": condition,
                        "model": base_answer["model"],
                        "sample_id": base_answer["sample_id"],
                        "base_generation_id": generation,
                        "turn": turn,
                        "stage": "grading",
                        "retryable": True,
                        "error": str(exc),
                        "failed_at": utc_now(),
                    })
                    return {"status": "judge_blocked", "generated": generated,
                            "graded": graded}
                append(grade_path, grade)
                prior_grades[key] = grade
                graded += 1

            if grade.get("pass"):
                return {"status": "solved", "generated": generated, "graded": graded}
            current_answer = answer.get("answer") or ""
            current_grade = grade
        return {"status": "unsolved", "generated": generated, "graded": graded}

    progress = Counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(run_trajectory, item) for item in todo]
        for completed, future in enumerate(as_completed(futures), 1):
            try:
                result = future.result()
            except Exception as exc:
                result = {"status": "runner_error", "generated": 0, "graded": 0}
                append(error_path, {"experiment_id": experiment_id,
                                    "condition": condition, "stage": "runner",
                                    "retryable": True,
                                    "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                                    "failed_at": utc_now()})
            progress[result["status"]] += 1
            progress["generated"] += int(result["generated"])
            progress["graded"] += int(result["graded"])
            if completed % 10 == 0 or result["status"] not in {"solved", "unsolved"}:
                print(f"  {completed}/{len(todo)} trajectories; "
                      f"solved={progress['solved']}, unsolved={progress['unsolved']}, "
                      f"blocked={progress['endpoint_blocked'] + progress['judge_blocked'] + progress['feedback_blocked']}, "
                      f"generated={progress['generated']}, graded={progress['graded']}",
                      flush=True)
    print(f"completed condition={condition}: {dict(progress)}")
    return {"condition": condition, "base_failures": len(base), "todo": len(todo),
            "skipped_models": skipped, "progress": dict(progress)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol.json")
    parser.add_argument("--effective-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_effective")
    parser.add_argument("--output-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_retry_matched")
    parser.add_argument("--condition", choices=(*CONDITIONS, "all"), default="feedback")
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--models", help="comma-separated model subset")
    parser.add_argument(
        "--base-generations", default="1",
        help="comma-separated rich-arm generation IDs to use as retry starting points")
    parser.add_argument("--experiment-id", default=EXPERIMENT_ID)
    parser.add_argument(
        "--require-rule-ids",
        help="comma-separated violated rule IDs; only matching original failures are retried")
    parser.add_argument(
        "--exclude-rule-ids",
        help="comma-separated violated rule IDs; matching original failures are excluded")
    parser.add_argument("--cumulative-feedback", action="store_true")
    parser.add_argument("--feedback-catalog", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    requested = ({value.strip() for value in args.models.split(",") if value.strip()}
                 if args.models else None)
    try:
        base_generations = {
            int(value.strip()) for value in args.base_generations.split(",") if value.strip()
        }
    except ValueError as exc:
        parser.error(f"invalid --base-generations: {exc}")
    valid_generations = set(range(1, int(protocol["generations_per_prompt"]) + 1))
    if not base_generations or not base_generations <= valid_generations:
        parser.error(f"--base-generations must be a subset of {sorted(valid_generations)}")
    required_rule_ids = ({value.strip() for value in args.require_rule_ids.split(",")
                          if value.strip()} if args.require_rule_ids else set())
    excluded_rule_ids = ({value.strip() for value in args.exclude_rule_ids.split(",")
                          if value.strip()} if args.exclude_rule_ids else set())
    conditions = CONDITIONS if args.condition == "all" else (args.condition,)
    for condition in conditions:
        run_condition(protocol, args.effective_dir.resolve(), args.output_dir.resolve(),
                      condition=condition, workers=args.workers,
                      requested_models=requested, base_generations=base_generations,
                      experiment_id=args.experiment_id,
                      required_rule_ids=required_rule_ids,
                      excluded_rule_ids=excluded_rule_ids,
                      cumulative_feedback=args.cumulative_feedback,
                      feedback_catalog_path=(args.feedback_catalog.resolve()
                                             if args.feedback_catalog else None),
                      dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
