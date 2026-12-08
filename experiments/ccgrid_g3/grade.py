#!/usr/bin/env python3
"""Hybrid-grade every CCGrid G=3 generation without modifying legacy grade files."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from judge.client import JudgeError  # noqa: E402
from judge.grade import judge_one  # noqa: E402
from judge.skills.loader import load as load_skill  # noqa: E402

from experiments.ccgrid_g3.run import (  # noqa: E402
    cell_key,
    expected_keys,
    load_json,
    load_jsonl,
    load_samples,
    normalize_prompt,
    text_sha256,
    validate_output_dir,
    validate_protocol,
)

PROTOCOL_PATH = HERE / "protocol.json"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def passed(row: dict) -> bool:
    return (not row.get("fatal_error") and row.get("correctness") == 2
            and row.get("completeness") == 2 and row.get("usability") == 2
            and row.get("operational_failure_class") in (None, "output_budget_exhausted"))


def base_identity(answer: dict) -> dict:
    return {key: answer[key] for key in (
        "experiment_id", "model", "arm", "sample_id", "subtask", "app", "system",
        "generation_id")}


def operational_failure_class(answer: dict) -> str | None:
    if answer.get("budget_exhausted"):
        return "output_budget_exhausted"
    if answer.get("status") != "ok":
        return str(answer.get("status") or "unknown_generation_failure")
    return None


def no_candidate_grade(answer: dict, rubric_id: str) -> dict:
    """A fixed-denominator failure with no artifact to send to the judge.

    This is not represented as a fabricated requirement violation. The operational failure is
    explicit and the empty requirement mapping keeps failure-pattern analyses honest.
    """
    return {
        **base_identity(answer),
        "grade_status": "no_candidate",
        "generation_status": answer["status"],
        "operational_failure": True,
        "operational_failure_class": operational_failure_class(answer),
        "pass": False,
        "correctness": 0,
        "completeness": 0,
        "usability": 0,
        "fatal_error": False,
        "requirements": {},
        "derivation": "no candidate artifact was returned; fixed-denominator operational failure",
        "rubric_id": rubric_id,
        "rubric_sha256": None,
        "n_deterministic": 0,
        "n_judged": 0,
        "checks_unevaluated": 0,
        "graded_at": utc_now(),
    }


def latest_by_key(rows: list[dict]) -> dict[tuple, dict]:
    return {cell_key(row): row for row in rows}


def write_grade_manifest(protocol: dict, output_dir: Path) -> dict:
    arms = load_samples(protocol)
    expected = expected_keys(protocol, arms)
    answers = latest_by_key(load_jsonl(output_dir / "answers.jsonl"))
    grades_raw = load_jsonl(output_dir / "grades.jsonl")
    grades = latest_by_key(grades_raw)
    state = Counter(row.get("grade_status", "unknown") for row in grades.values())
    route = Counter()
    for row in grades.values():
        for verdict in (row.get("requirements") or {}).values():
            route[verdict.get("decided_by", "unknown")] += 1
    manifest = {
        "experiment_id": protocol["experiment_id"],
        "updated_at": utc_now(),
        "logical_cells_expected": len(expected),
        "answers_available": len(answers),
        "answers_missing": len(expected - set(answers)),
        "unexpected_answers": len(set(answers) - expected),
        "grades_expected": len(expected),
        "grades_observed": len(grades),
        "grades_waiting_on_available_answers": len(set(answers) - set(grades)),
        "grades_missing_total": len(expected - set(grades)),
        "unexpected_grades": len(set(grades) - expected),
        "append_rows": len(grades_raw),
        "duplicate_append_rows": len(grades_raw) - len(grades),
        "grade_status": dict(sorted(state.items())),
        "requirement_decision_source": dict(sorted(route.items())),
        "passes": sum(bool(row.get("pass")) for row in grades.values()),
        "judge": protocol["judge"],
    }
    (output_dir / "grade_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def grade(protocol: dict, output_dir: Path, workers: int, limit: int | None) -> None:
    if protocol["judge"].get("mode") != "hybrid":
        raise ValueError("ccgrid_g3 grader currently implements only hybrid mode")
    if int(protocol["judge"].get("replicates_primary", 1)) != 1:
        raise ValueError("judge replicates must be implemented before setting them above one")
    arms = load_samples(protocol)
    samples = {(arm, row["sample_id"]): row for arm, rows in arms.items() for row in rows}
    answers = latest_by_key(load_jsonl(output_dir / "answers.jsonl"))
    existing = latest_by_key(load_jsonl(output_dir / "grades.jsonl"))
    for answer in answers.values():
        sample = samples.get((answer.get("arm"), answer.get("sample_id")))
        if sample is None:
            raise ValueError(f"answer has no source sample: {cell_key(answer)}")
        expected_prompt_hash = text_sha256(normalize_prompt(protocol, sample["prompt"]))
        if answer.get("prompt_sha256") != expected_prompt_hash:
            raise ValueError(f"sent-prompt hash mismatch for {cell_key(answer)}")
    for existing_grade in existing.values():
        answer = answers.get(cell_key(existing_grade))
        if answer is None:
            raise ValueError(f"grade has no matching answer: {cell_key(existing_grade)}")
        if existing_grade.get("rubric_id") != protocol["judge"]["rubric_id"]:
            raise ValueError(f"mixed rubric IDs at {cell_key(existing_grade)}")
        if existing_grade.get("grade_status") == "graded":
            sample = samples[(answer["arm"], answer["sample_id"])]
            skill = load_skill(sample["subtask"], sample["app"], sample["system"],
                               rubric_id=protocol["judge"]["rubric_id"])
            if existing_grade.get("rubric_sha256") != skill.rubric_sha256:
                raise ValueError(f"rubric changed since grading {cell_key(existing_grade)}")
            if existing_grade.get("judge_model") != protocol["judge"]["model"]:
                raise ValueError(f"mixed judge models at {cell_key(existing_grade)}")
    todo = [row for key, row in sorted(answers.items()) if key not in existing]
    if limit:
        todo = todo[:limit]
    print(f"{len(todo)} generations to grade with {protocol['judge']['model']} "
          f"in {protocol['judge']['mode']} mode")
    if not todo:
        write_grade_manifest(protocol, output_dir)
        return

    destination = output_dir / "grades.jsonl"
    error_path = output_dir / "judge_errors.jsonl"
    lock = threading.Lock()

    def one(answer: dict) -> tuple[dict | None, dict | None]:
        if not answer.get("response_present"):
            return no_candidate_grade(answer, protocol["judge"]["rubric_id"]), None
        sample = dict(samples[(answer["arm"], answer["sample_id"])])
        sample["prompt"] = normalize_prompt(protocol, sample["prompt"])
        try:
            result = judge_one(
                sample,
                answer["answer"],
                protocol["judge"]["model"],
                protocol["judge"]["rubric_id"],
                None,
                include_meta=True,
            )
        except JudgeError as exc:
            return None, {**base_identity(answer), "error": str(exc), "failed_at": utc_now()}
        result = {
            **base_identity(answer),
            "grade_status": "graded",
            "generation_status": answer["status"],
            "operational_failure": operational_failure_class(answer) is not None,
            "operational_failure_class": operational_failure_class(answer),
            **result,
            "graded_at": utc_now(),
        }
        result["pass"] = passed(result)
        return result, None

    completed = failed = 0
    with destination.open("a") as grade_stream, error_path.open("a") as error_stream, \
            ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(one, answer) for answer in todo]
        for future in as_completed(futures):
            result, error = future.result()
            with lock:
                completed += 1
                if result is not None:
                    grade_stream.write(json.dumps(result, ensure_ascii=False) + "\n")
                    grade_stream.flush()
                else:
                    failed += 1
                    error_stream.write(json.dumps(error, ensure_ascii=False) + "\n")
                    error_stream.flush()
                if completed % 25 == 0 or error is not None:
                    print(f"  {completed}/{len(todo)} ({failed} judge failures)", flush=True)
    write_grade_manifest(protocol, output_dir)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=PROTOCOL_PATH)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--grade", action="store_true")
    parser.add_argument("--follow", action="store_true",
                        help="grade newly available answers until the experiment is complete")
    parser.add_argument("--poll-seconds", type=float, default=30.0)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()

    if args.grade and args.follow:
        parser.error("use only one of --grade and --follow")
    if args.follow and args.limit:
        parser.error("--limit is not supported with --follow")
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be positive")

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    output_dir = (args.output_dir or (ROOT / protocol["output_dir"])).resolve()
    validate_output_dir(protocol, output_dir)
    answers = latest_by_key(load_jsonl(output_dir / "answers.jsonl"))
    grades = latest_by_key(load_jsonl(output_dir / "grades.jsonl"))
    if args.dry_run:
        print(f"answers available: {len(answers)}")
        print(f"grades present: {len(grades)}")
        print(f"grades to run: {len(set(answers) - set(grades))}")
        print(f"judge: {protocol['judge']}")
        return 0
    if args.follow:
        while True:
            grade(protocol, output_dir, args.workers, None)
            manifest = write_grade_manifest(protocol, output_dir)
            if manifest["grades_observed"] >= manifest["logical_cells_expected"]:
                print("all expected generations graded")
                break
            waiting = manifest["answers_available"] - manifest["grades_observed"]
            print(f"waiting for generation: {manifest['grades_observed']}/"
                  f"{manifest['logical_cells_expected']} grades; "
                  f"{waiting} available answers ungraded", flush=True)
            time.sleep(args.poll_seconds)
    elif args.grade:
        grade(protocol, output_dir, args.workers, args.limit)
    if args.status or not (args.grade or args.follow):
        manifest = write_grade_manifest(protocol, output_dir)
        print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
