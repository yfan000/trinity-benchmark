#!/usr/bin/env python3
"""Build the complete corrected-v3 corpus from corrected-v2 plus repaired NekRS cells.

The source corpora remain append-only.  Every row is copied into a new experiment namespace,
and its immediate source is recorded so the 108 regenerated ``trin::038`` cells can be
distinguished from the 9,396 unchanged cells.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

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
from judge.skills.loader import load as load_skill  # noqa: E402

REPLACED_SAMPLE_ID = "trin::038"


def latest(path: Path) -> dict[tuple, dict]:
    return {cell_key(row): row for row in load_jsonl(path)}


def source_key(experiment_id: str, target_key: tuple) -> tuple:
    return (experiment_id, *target_key[1:])


def remap(row: dict, target_experiment_id: str, source_label: str) -> dict:
    out = dict(row)
    out["source_experiment_id"] = row["experiment_id"]
    out["experiment_id"] = target_experiment_id
    out["corrected_v3_source"] = source_label
    return out


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path,
                        default=HERE / "protocol_corrected_v3.json")
    parser.add_argument("--previous-protocol", type=Path,
                        default=HERE / "protocol_corrected.json")
    parser.add_argument("--previous-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_corrected_v2")
    parser.add_argument("--replacement-protocol", type=Path,
                        default=HERE / "protocol_nekrs_fixed.json")
    parser.add_argument("--replacement-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_nekrs_fixed_v1")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    protocol = load_json(args.protocol.resolve())
    previous_protocol = load_json(args.previous_protocol.resolve())
    replacement_protocol = load_json(args.replacement_protocol.resolve())
    for item in (protocol, previous_protocol, replacement_protocol):
        validate_protocol(item)
    if not (protocol["models"] == previous_protocol["models"]
            == replacement_protocol["models"]):
        raise ValueError("all protocols must use the same ordered model set")
    if replacement_protocol.get("sample_ids") != [REPLACED_SAMPLE_ID]:
        raise ValueError("replacement protocol must contain only trin::038")
    if protocol["judge"]["rubric_id"] != replacement_protocol["judge"]["rubric_id"]:
        raise ValueError("replacement and target protocols must use the same rubric")

    output_dir = (args.output_dir or ROOT / protocol["output_dir"]).resolve()
    validate_output_dir(protocol, output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    answer_path = output_dir / "answers.jsonl"
    grade_path = output_dir / "grades.jsonl"
    if answer_path.exists() or grade_path.exists():
        raise ValueError(f"refusing to overwrite existing corrected-v3 files in {output_dir}")

    samples = load_samples(protocol)
    sample_by_arm = {
        arm: {row["sample_id"]: row for row in rows}
        for arm, rows in samples.items()
    }
    expected = expected_keys(protocol, samples)
    previous_answers = latest(args.previous_dir.resolve() / "answers.jsonl")
    previous_grades = latest(args.previous_dir.resolve() / "grades.jsonl")
    replacement_answers = latest(args.replacement_dir.resolve() / "answers.jsonl")
    replacement_grades = latest(args.replacement_dir.resolve() / "grades.jsonl")

    previous_id = previous_protocol["experiment_id"]
    replacement_id = replacement_protocol["experiment_id"]
    answers: list[dict] = []
    grades: list[dict] = []
    counts = {"unchanged": 0, "repaired_nekrs": 0}
    for target_key in sorted(expected):
        _target_id, _model, arm, sample_id, _generation_id = target_key
        use_replacement = sample_id == REPLACED_SAMPLE_ID
        source_id = replacement_id if use_replacement else previous_id
        source_answers = replacement_answers if use_replacement else previous_answers
        source_grades = replacement_grades if use_replacement else previous_grades
        label = "repaired_nekrs" if use_replacement else "unchanged"
        key = source_key(source_id, target_key)
        if key not in source_answers:
            raise ValueError(f"missing {label} answer {key}")
        if key not in source_grades:
            raise ValueError(f"missing {label} grade {key}")

        answer = remap(source_answers[key], protocol["experiment_id"], label)
        expected_hash = text_sha256(normalize_prompt(
            protocol, sample_by_arm[arm][sample_id]["prompt"]))
        if answer.get("prompt_sha256") != expected_hash:
            raise ValueError(f"prompt hash mismatch after merge for {target_key}")
        answers.append(answer)

        grade = remap(source_grades[key], protocol["experiment_id"], label)
        grade["source_rubric_id"] = grade.get("rubric_id")
        grade["rubric_id"] = protocol["judge"]["rubric_id"]
        if grade.get("grade_status") == "graded":
            skill = load_skill(grade["subtask"], grade["app"], grade["system"],
                               rubric_id=protocol["judge"]["rubric_id"])
            if grade.get("rubric_sha256") != skill.rubric_sha256:
                raise ValueError(
                    f"rubric hash mismatch; cannot reuse grade for {target_key}: "
                    f"{grade.get('rubric_sha256')} != {skill.rubric_sha256}")
        grades.append(grade)
        counts[label] += 1

    if {cell_key(row) for row in answers} != expected:
        raise ValueError("merged answers do not exactly match corrected-v3 protocol")
    if {cell_key(row) for row in grades} != expected:
        raise ValueError("merged grades do not exactly match corrected-v3 protocol")
    write_jsonl(answer_path, answers)
    write_jsonl(grade_path, grades)
    lineage = {
        "experiment_id": protocol["experiment_id"],
        "previous_experiment_id": previous_id,
        "replacement_experiment_id": replacement_id,
        "replaced_sample_id": REPLACED_SAMPLE_ID,
        "rows": counts,
        "answers": len(answers),
        "grades": len(grades),
    }
    (output_dir / "lineage.json").write_text(json.dumps(lineage, indent=2) + "\n")
    print(json.dumps(lineage, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
