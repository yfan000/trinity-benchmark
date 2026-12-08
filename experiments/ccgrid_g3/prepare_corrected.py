#!/usr/bin/env python3
"""Prepare a separate corrected-rubric corpus without modifying the frozen G=3 data."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.run import (cell_key, expected_keys, load_json, load_jsonl,
                                       load_samples, validate_protocol)
from judge.skills.loader import load as load_skill

REJUDGE_SUBTASKS = {"Software selection", "Input preparation"}


def latest(rows: list[dict]) -> dict[tuple, dict]:
    return {cell_key(row): row for row in rows}


def remap(row: dict, target_experiment_id: str) -> dict:
    out = dict(row)
    out["base_experiment_id"] = row["experiment_id"]
    out["experiment_id"] = target_experiment_id
    return out


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-protocol", type=Path, default=HERE / "protocol.json")
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol_corrected.json")
    parser.add_argument("--base-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_effective")
    parser.add_argument("--previous-corrected-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_corrected_v1")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    base_protocol = load_json(args.base_protocol.resolve())
    protocol = load_json(args.protocol.resolve())
    validate_protocol(base_protocol)
    validate_protocol(protocol)
    if base_protocol["models"] != protocol["models"]:
        raise ValueError("corrected protocol must preserve the production model set")

    output_dir = (args.output_dir or ROOT / protocol["output_dir"]).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    arms = load_samples(protocol)
    expected = expected_keys(protocol, arms)
    base_answers = latest(load_jsonl(args.base_dir.resolve() / "answers.jsonl"))
    base_grades = latest(load_jsonl(args.base_dir.resolve() / "grades.jsonl"))
    previous_answers = latest(load_jsonl(
        args.previous_corrected_dir.resolve() / "answers.jsonl"))
    previous_grades = latest(load_jsonl(
        args.previous_corrected_dir.resolve() / "grades.jsonl"))

    previous_experiment_ids = {
        row["experiment_id"] for row in previous_answers.values()
    }
    if len(previous_experiment_ids) > 1:
        raise ValueError("previous corrected directory mixes experiment IDs")
    previous_experiment_id = (next(iter(previous_experiment_ids))
                              if previous_experiment_ids else None)

    answers = []
    reused_grades = []
    for target_key in sorted(expected):
        source_key = (base_protocol["experiment_id"], *target_key[1:])
        if source_key not in base_answers:
            raise ValueError(f"missing frozen answer {source_key}")
        answer = remap(base_answers[source_key], protocol["experiment_id"])
        answer["generation_reused_from"] = base_protocol["experiment_id"]
        answers.append(answer)

        grade = base_grades.get(source_key)
        reused_from_previous = False
        if answer["subtask"] in REJUDGE_SUBTASKS:
            previous_key = ((previous_experiment_id, *target_key[1:])
                            if previous_experiment_id else None)
            previous_answer = previous_answers.get(previous_key)
            same_candidate = previous_answer is not None and all(
                previous_answer.get(field) == answer.get(field)
                for field in ("answer", "status", "response_present", "budget_exhausted")
            )
            if same_candidate:
                grade = previous_grades.get(previous_key)
                reused_from_previous = grade is not None
            else:
                grade = None
        if grade is None:
            continue
        reused = remap(grade, protocol["experiment_id"])
        reused["grade_reused_from"] = {
            "experiment_id": grade.get("experiment_id"),
            "rubric_id": grade.get("rubric_id"),
            "candidate_source": ("previous_corrected" if reused_from_previous
                                 else "effective_corpus"),
        }
        reused["rubric_id"] = protocol["judge"]["rubric_id"]
        if reused.get("grade_status") == "graded":
            current = load_skill(
                reused["subtask"], reused["app"], reused["system"],
                rubric_id=protocol["judge"]["rubric_id"])
            if current.rubric_sha256 != reused.get("rubric_sha256"):
                raise ValueError(
                    f"cannot reuse changed rubric for {source_key}: "
                    f"{reused.get('rubric_sha256')} != {current.rubric_sha256}")
        reused_grades.append(reused)

    answer_path = output_dir / "answers.jsonl"
    grade_path = output_dir / "grades.jsonl"
    if answer_path.exists():
        observed = latest(load_jsonl(answer_path))
        if set(observed) != expected:
            raise ValueError("existing corrected answers do not match the corrected protocol")
    else:
        write_jsonl(answer_path, answers)

    if grade_path.exists():
        observed = latest(load_jsonl(grade_path))
        required_reused = {cell_key(row) for row in reused_grades}
        if not required_reused <= set(observed):
            raise ValueError("existing corrected grades are missing reused unaffected grades")
    else:
        write_jsonl(grade_path, reused_grades)

    (output_dir / "exclusions.json").write_text(json.dumps({
        "base_experiment_id": base_protocol["experiment_id"],
        "corrected_experiment_id": protocol["experiment_id"],
        "excluded_sample_ids": protocol.get("excluded_sample_ids", []),
        "reasons": protocol.get("exclusions", {}),
    }, indent=2) + "\n")

    print(json.dumps({
        "answers_reused": len(answers),
        "grades_reused": len(reused_grades),
        "grades_to_rejudge": len(answers) - len(reused_grades),
        "rejudge_subtasks": sorted(REJUDGE_SUBTASKS),
        "output_dir": str(output_dir),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
