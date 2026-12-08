#!/usr/bin/env python3
"""Regrade stored matched-retry answers under the corrected rubric."""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.analyze_retry_matched import merged_rows, turn_key
from experiments.ccgrid_g3.retry_matched import grade_revision
from experiments.ccgrid_g3.run import (cell_key, load_json, load_jsonl, load_samples,
                                       normalize_prompt, validate_protocol)
from judge.client import JudgeError
from judge.skills.loader import load as load_skill

DEFAULT_EXPERIMENT_ID = "ccgrid_g3_retry_corrected_v2"
REJUDGE_SUBTASKS = {"Software selection", "Input preparation"}
BASE_RETRY_DIRS = (
    "data/corpus/ccgrid_g3_retry_matched",
    "data/corpus/ccgrid_g3_retry_matched_slow",
    "data/corpus/ccgrid_g3_retry_matched_g23",
    "data/corpus/ccgrid_g3_retry_matched_g23_slow",
)
REPLACEMENT_DIRS = (
    "data/corpus/ccgrid_g3_retry_matched_numeric_v2",
    "data/corpus/ccgrid_g3_retry_matched_numeric_v2_slow",
    "data/corpus/ccgrid_g3_retry_matched_numeric_v2_sophia",
    "data/corpus/ccgrid_g3_retry_matched_numeric_v2_inkling",
    "data/corpus/ccgrid_g3_retry_matched_g23_unaffected_sophia_v2",
    "data/corpus/ccgrid_g3_retry_matched_g23_unaffected_tara_v2",
    "data/corpus/ccgrid_g3_retry_matched_g23_simple_sophia_v2",
    "data/corpus/ccgrid_g3_retry_matched_g23_simple_tara_v2",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def append(path: Path, row: dict, lock: threading.Lock) -> None:
    with lock, path.open("a") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        stream.flush()


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def source_dirs(values: tuple[str, ...]) -> list[Path]:
    return [(ROOT / value).resolve() for value in values]


def selected_base_failures(effective_dir: Path) -> dict[tuple[str, str, int], dict]:
    grades = {cell_key(row): row for row in load_jsonl(effective_dir / "grades.jsonl")}
    return {
        (row["model"], row["sample_id"], int(row["generation_id"])): row
        for row in grades.values() if row["arm"] == "rich" and not row.get("pass")
    }


def same_candidate(left: dict | None, right: dict) -> bool:
    return left is not None and all(
        left.get(field) == right.get(field)
        for field in ("answer", "status", "response_present", "budget_exhausted")
    )


def remap_grade(grade: dict, experiment_id: str, rubric_id: str,
                source: str) -> dict:
    row = dict(grade)
    row["grade_reused_from"] = {
        "experiment_id": grade.get("experiment_id"),
        "rubric_id": grade.get("rubric_id"),
        "candidate_source": source,
    }
    row["experiment_id"] = experiment_id
    row["rubric_id"] = rubric_id
    return row


def prepare(protocol: dict, effective_dir: Path, output_dir: Path, *,
            experiment_id: str,
            previous_corrected_dir: Path | None = None) -> dict:
    failures = selected_base_failures(effective_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    summary = {"base_failures": len(failures), "conditions": {}}

    for condition in ("feedback", "simple_retry"):
        answers = merged_rows(
            source_dirs(BASE_RETRY_DIRS), f"{condition}_answers",
            replacement_directories=source_dirs(REPLACEMENT_DIRS))
        grades = merged_rows(
            source_dirs(BASE_RETRY_DIRS), f"{condition}_grades",
            replacement_directories=source_dirs(REPLACEMENT_DIRS))
        selected_answers = [
            row for row in answers.values()
            if (row["model"], row["sample_id"], int(row["base_generation_id"])) in failures
        ]
        selected_answers.sort(key=turn_key)
        previous_answers = {}
        previous_grades = {}
        if previous_corrected_dir is not None:
            previous_answer_path = previous_corrected_dir / f"{condition}_answers.jsonl"
            previous_grade_path = previous_corrected_dir / f"{condition}_grades.jsonl"
            if previous_answer_path.exists():
                previous_answers = {
                    turn_key(row): row for row in load_jsonl(previous_answer_path)
                }
            if previous_grade_path.exists():
                previous_grades = {
                    turn_key(row): row for row in load_jsonl(previous_grade_path)
                }
        reused = []
        for answer in selected_answers:
            key = turn_key(answer)
            grade = None
            source = None
            prior_answer = previous_answers.get(key)
            prior_grade = previous_grades.get(key)
            if same_candidate(prior_answer, answer) and prior_grade is not None:
                grade = prior_grade
                source = "previous_corrected"
            elif answer["subtask"] not in REJUDGE_SUBTASKS:
                grade = grades.get(key)
                source = "matched_retry"
                if grade is None:
                    raise ValueError(f"missing reusable grade for {key}")
            if grade is None:
                continue
            row = remap_grade(
                grade, experiment_id, protocol["judge"]["rubric_id"], source)
            if row.get("grade_status") == "graded":
                current = load_skill(
                    row["subtask"], row["app"], row["system"],
                    rubric_id=protocol["judge"]["rubric_id"])
                if current.rubric_sha256 != row.get("rubric_sha256"):
                    raise ValueError(
                        f"cannot reuse changed rubric for {turn_key(answer)}: "
                        f"{row.get('rubric_sha256')} != {current.rubric_sha256}")
            reused.append(row)

        answer_path = output_dir / f"{condition}_answers.jsonl"
        grade_path = output_dir / f"{condition}_grades.jsonl"
        if answer_path.exists():
            observed = {turn_key(row): row for row in load_jsonl(answer_path)}
            if set(observed) != {turn_key(row) for row in selected_answers}:
                raise ValueError(f"existing {condition} answers differ from prepared selection")
        else:
            write_jsonl(answer_path, selected_answers)
        if not grade_path.exists():
            write_jsonl(grade_path, reused)
        summary["conditions"][condition] = {
            "answers": len(selected_answers),
            "grades_reused": len(reused),
            "grades_to_rejudge": len(selected_answers) - len(reused),
        }

    (output_dir / "lineage.json").write_text(json.dumps({
        "experiment_id": experiment_id,
        "base_experiment_id": protocol["experiment_id"],
        "base_retry_directories": list(BASE_RETRY_DIRS),
        "replacement_directories": list(REPLACEMENT_DIRS),
        "previous_corrected_directory": (
            str(previous_corrected_dir.relative_to(ROOT))
            if previous_corrected_dir is not None else None
        ),
        "rejudged_subtasks": sorted(REJUDGE_SUBTASKS),
        "prepared_at": utc_now(),
    }, indent=2) + "\n")
    return summary


def grade(protocol: dict, output_dir: Path, workers: int, experiment_id: str,
          conditions: tuple[str, ...] = ("feedback", "simple_retry")) -> dict:
    samples = {row["sample_id"]: row for row in load_samples(protocol)["rich"]}
    lock = threading.Lock()
    result = {}
    for condition in conditions:
        answer_path = output_dir / f"{condition}_answers.jsonl"
        grade_path = output_dir / f"{condition}_grades.jsonl"
        error_path = output_dir / f"{condition}_errors.jsonl"
        answers = {turn_key(row): row for row in load_jsonl(answer_path)}
        grades = {turn_key(row): row for row in load_jsonl(grade_path)}
        todo = [row for key, row in sorted(answers.items()) if key not in grades]
        print(f"{condition}: {len(todo)} retry turns to grade", flush=True)

        def one(answer: dict) -> tuple[dict | None, dict | None]:
            sample = dict(samples[answer["sample_id"]])
            sample["prompt"] = normalize_prompt(protocol, sample["prompt"])
            try:
                return grade_revision(protocol, sample, answer, experiment_id), None
            except JudgeError as exc:
                return None, {
                    "condition": condition,
                    "model": answer["model"],
                    "sample_id": answer["sample_id"],
                    "base_generation_id": int(answer["base_generation_id"]),
                    "turn": int(answer["turn"]),
                    "error": str(exc),
                    "failed_at": utc_now(),
                }

        completed = failed = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(one, answer) for answer in todo]
            for future in as_completed(futures):
                row, error = future.result()
                completed += 1
                if row is not None:
                    append(grade_path, row, lock)
                else:
                    failed += 1
                    append(error_path, error, lock)
                if completed % 25 == 0 or error is not None:
                    print(f"  {condition}: {completed}/{len(todo)} ({failed} failures)",
                          flush=True)
        result[condition] = {"scheduled": len(todo), "completed": completed,
                             "failed": failed}
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol_corrected.json")
    parser.add_argument("--effective-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_corrected_v2")
    parser.add_argument("--output-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_retry_corrected_v2")
    parser.add_argument("--previous-corrected-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_retry_corrected_v1")
    parser.add_argument("--experiment-id", default=DEFAULT_EXPERIMENT_ID)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--grade", action="store_true")
    parser.add_argument("--condition", choices=("feedback", "simple_retry", "all"),
                        default="all")
    args = parser.parse_args()
    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    previous = (args.previous_corrected_dir.resolve()
                if args.previous_corrected_dir is not None else None)
    summary = prepare(protocol, args.effective_dir.resolve(), args.output_dir.resolve(),
                      experiment_id=args.experiment_id,
                      previous_corrected_dir=previous)
    print(json.dumps(summary, indent=2), flush=True)
    if args.grade:
        conditions = (("feedback", "simple_retry") if args.condition == "all"
                      else (args.condition,))
        print(json.dumps(grade(protocol, args.output_dir.resolve(), args.workers,
                               args.experiment_id,
                               conditions), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
