#!/usr/bin/env python3
"""Matched judge-guided revision arm for the CCGrid G=3 rich prompts.

Generation 1 is the shared starting point.  Existing generations 2 and 3 form the simple-retry
control.  This treatment gives each generation-1 failure at most two judge-guided revisions,
so both conditions have the same three model-call budget.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import threading
from collections import defaultdict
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
    validate_protocol,
)
from judge import critique as crit  # noqa: E402
from judge.grade import judge_one  # noqa: E402


def trajectory_key(row: dict) -> tuple:
    return row["model"], row["sample_id"]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def grade_revision(protocol: dict, sample: dict, row: dict) -> dict:
    if not row.get("response_present"):
        return {
            "grade_status": "no_candidate",
            "operational_failure": True,
            "operational_failure_class": operational_failure_class(row),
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
        }
    grade = judge_one(
        sample,
        row["answer"],
        protocol["judge"]["model"],
        protocol["judge"]["rubric_id"],
        None,
        include_meta=True,
    )
    grade.update({
        "grade_status": "graded",
        "operational_failure": operational_failure_class(row) is not None,
        "operational_failure_class": operational_failure_class(row),
    })
    grade["pass"] = passed(grade)
    return grade


def feedback_for(sample: dict, answer: str, grade: dict, judge: str) -> tuple[str, str, list, dict]:
    violated = [value for value in (grade.get("requirements") or {}).values()
                if value.get("verdict") == "violated"]
    if answer and violated:
        return crit.build_with_meta(sample, answer, grade, judge_id=judge)
    return ("", "operational_retry", [], {"calls": []})


def run(protocol: dict, effective_dir: Path, output_dir: Path, *, workers: int,
        models: set[str] | None, dry_run: bool) -> None:
    answers = {cell_key(row): row for row in load_jsonl(effective_dir / "answers.jsonl")}
    grades = {cell_key(row): row for row in load_jsonl(effective_dir / "grades.jsonl")}
    if len(answers) != 9504 or len(grades) != 9504:
        raise ValueError(f"effective corpus incomplete: {len(answers)} answers, {len(grades)} grades")
    samples = {row["sample_id"]: row for row in load_samples(protocol)["rich"]}
    base = []
    for key, grade in grades.items():
        _experiment, model, arm, _sample_id, generation_id = key
        if arm != "rich" or int(generation_id) != 1 or grade.get("pass"):
            continue
        if models and model not in models:
            continue
        base.append((answers[key], grade))

    destination = output_dir / "judge_augmented.jsonl"
    existing_rows = load_jsonl(destination)
    existing: dict[tuple, list[dict]] = defaultdict(list)
    for row in existing_rows:
        existing[trajectory_key(row)].append(row)

    todo = []
    for answer, grade in base:
        prior = sorted(existing.get((answer["model"], answer["sample_id"]), []),
                       key=lambda row: int(row["turn"]))
        if prior and (any(row.get("pass") for row in prior) or int(prior[-1]["turn"]) >= 2):
            continue
        todo.append((answer, grade, prior))
    random.Random(int(protocol["schedule_seed"])).shuffle(todo)
    print(f"rich generation-1 failures: {len(base)}; trajectories to run: {len(todo)}; "
          f"max revisions: 2")
    if dry_run or not todo:
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()

    def one(item: tuple[dict, dict, list[dict]]) -> list[dict]:
        base_answer, base_grade, prior = item
        sample = dict(samples[base_answer["sample_id"]])
        sample["prompt"] = normalize_prompt(protocol, sample["prompt"])
        current_answer, current_grade = base_answer.get("answer") or "", base_grade
        start_turn = 1
        if prior:
            start_turn = int(prior[-1]["turn"]) + 1
            usable = [row for row in prior if row.get("response_present")]
            if usable:
                current_answer = usable[-1]["answer"]
                current_grade = usable[-1]
        rows = []
        for turn in range(start_turn, 3):
            feedback, path, rejections, critique_meta = feedback_for(
                sample, current_answer, current_grade, protocol["judge"]["model"])
            if path == "operational_retry":
                messages = [{"role": "user", "content": sample["prompt"]}]
            else:
                messages = [
                    {"role": "user", "content": sample["prompt"]},
                    {"role": "assistant", "content": current_answer},
                    {"role": "user", "content": feedback +
                     "\n\nRevise your answer. Output the complete corrected answer, not a diff."},
                ]
            result = complete(base_answer["model"], messages, protocol)
            generated = {
                "experiment_id": "ccgrid_g3_judge_aug_v1",
                "base_experiment_id": protocol["experiment_id"],
                "model": base_answer["model"],
                "arm": "rich",
                "sample_id": base_answer["sample_id"],
                "subtask": base_answer["subtask"],
                "app": base_answer["app"],
                "system": base_answer["system"],
                "domain": base_answer.get("domain"),
                "base_generation_id": 1,
                "turn": turn,
                "feedback": feedback,
                "feedback_path": path,
                "critique_rejections": rejections,
                "critique_call": critique_meta,
                "answer_chars": len(result.get("answer") or ""),
                **result,
            }
            try:
                grade = grade_revision(protocol, sample, generated)
                judge_error = ""
            except Exception as exc:
                grade = {"grade_status": "judge_error", "pass": False}
                judge_error = f"{type(exc).__name__}: {str(exc)[:240]}"
            row = {**generated, **grade, "judge_error": judge_error,
                   "completed_turn_at": utc_now()}
            rows.append(row)
            if judge_error or row.get("pass"):
                break
            if row.get("response_present"):
                current_answer, current_grade = row["answer"], row
        return rows

    with destination.open("a") as stream, ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(one, item) for item in todo]
        completed = failures = 0
        for future in as_completed(futures):
            rows = future.result()
            with lock:
                for row in rows:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                stream.flush()
            completed += 1
            failures += sum(bool(row.get("judge_error")) for row in rows)
            if completed % 10 == 0 or failures:
                print(f"  {completed}/{len(todo)} trajectories; "
                      f"{failures} judge failures", flush=True)
    print(f"wrote treatment trajectories -> {destination}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol.json")
    parser.add_argument("--effective-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_effective")
    parser.add_argument("--output-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_judge_aug")
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--models", help="comma-separated model subset")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    models = {value.strip() for value in args.models.split(",")} if args.models else None
    run(protocol, args.effective_dir.resolve(), args.output_dir.resolve(),
        workers=args.workers, models=models, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
