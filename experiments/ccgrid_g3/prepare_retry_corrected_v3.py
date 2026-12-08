#!/usr/bin/env python3
"""Seed corrected-v3 retry files with the unchanged corrected-v2 trajectories.

After this step, ``retry_matched.py`` sees the existing trajectories as complete and issues
new calls only for rich-arm failures introduced by the repaired NekRS prompt.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.run import load_json, load_jsonl, validate_protocol  # noqa: E402
from experiments.ccgrid_g3.retry_matched import turn_key  # noqa: E402
from judge.skills.loader import load as load_skill  # noqa: E402

TARGET_EXPERIMENT_ID = "ccgrid_g3_retry_corrected_v3"


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path,
                        default=HERE / "protocol_corrected_v3.json")
    parser.add_argument("--previous-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_retry_corrected_v2")
    parser.add_argument("--output-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_retry_corrected_v3")
    parser.add_argument("--experiment-id", default=TARGET_EXPERIMENT_ID)
    args = parser.parse_args()

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    source = args.previous_dir.resolve()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    summary = {}
    for condition in ("feedback", "simple_retry"):
        destination_answers = output / f"{condition}_answers.jsonl"
        destination_grades = output / f"{condition}_grades.jsonl"
        if destination_answers.exists() or destination_grades.exists():
            raise ValueError(f"refusing to overwrite existing {condition} retry files")
        answers = load_jsonl(source / f"{condition}_answers.jsonl")
        grades = load_jsonl(source / f"{condition}_grades.jsonl")
        if any(row.get("sample_id") == "trin::038" for row in [*answers, *grades]):
            raise ValueError("corrected-v2 retry seed unexpectedly contains trin::038")
        if len({turn_key(row) for row in answers}) != len(answers):
            raise ValueError(f"duplicate {condition} answer keys in corrected-v2 seed")
        if len({turn_key(row) for row in grades}) != len(grades):
            raise ValueError(f"duplicate {condition} grade keys in corrected-v2 seed")

        remapped_answers = []
        for row in answers:
            out = dict(row)
            out["source_experiment_id"] = row.get("experiment_id")
            out["experiment_id"] = args.experiment_id
            out["retry_v3_source"] = "corrected_v2"
            remapped_answers.append(out)

        remapped_grades = []
        for row in grades:
            out = dict(row)
            out["source_experiment_id"] = row.get("experiment_id")
            out["source_rubric_id"] = row.get("rubric_id")
            out["experiment_id"] = args.experiment_id
            out["rubric_id"] = protocol["judge"]["rubric_id"]
            out["retry_v3_source"] = "corrected_v2"
            if out.get("grade_status") == "graded":
                skill = load_skill(out["subtask"], out["app"], out["system"],
                                   rubric_id=protocol["judge"]["rubric_id"])
                if out.get("rubric_sha256") != skill.rubric_sha256:
                    raise ValueError(
                        f"cannot reuse changed grade for {turn_key(out)}: "
                        f"{out.get('rubric_sha256')} != {skill.rubric_sha256}")
            remapped_grades.append(out)

        write_jsonl(destination_answers, remapped_answers)
        write_jsonl(destination_grades, remapped_grades)
        summary[condition] = {
            "answers_reused": len(remapped_answers),
            "grades_reused": len(remapped_grades),
        }

    lineage = {
        "experiment_id": args.experiment_id,
        "base_experiment_id": protocol["experiment_id"],
        "source_retry_directory": str(source.relative_to(ROOT)),
        "source_scope": "all corrected-v2 failures; excludes repaired trin::038",
        "prepared_at": datetime.now(timezone.utc).isoformat(),
        "conditions": summary,
    }
    (output / "lineage.json").write_text(json.dumps(lineage, indent=2) + "\n")
    print(json.dumps(lineage, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
