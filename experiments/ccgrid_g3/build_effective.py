#!/usr/bin/env python3
"""Build an auditable retry-adjusted corpus without changing the primary G=3 files."""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.run import (cell_key, expected_keys, load_json, load_jsonl,
                                       load_samples, validate_protocol)  # noqa: E402


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol.json")
    parser.add_argument("--primary-dir", type=Path)
    parser.add_argument("--effective-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3_effective")
    args = parser.parse_args()

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    primary = (args.primary_dir or (ROOT / protocol["output_dir"])).resolve()
    effective = args.effective_dir.resolve()
    answers_raw = load_jsonl(primary / "answers.jsonl")
    grades_raw = load_jsonl(primary / "grades.jsonl")
    retries = load_jsonl(primary / "empty_retries.jsonl")
    answers = {cell_key(row): row for row in answers_raw}
    grades = {cell_key(row): row for row in grades_raw}
    expected = expected_keys(protocol, load_samples(protocol))
    if set(answers) != expected or set(grades) != expected:
        raise SystemExit(
            "primary corpus incomplete or unexpected: "
            f"{len(answers)}/{len(expected)} answers, {len(grades)}/{len(expected)} grades, "
            f"answer missing={len(expected - set(answers))}, "
            f"answer unexpected={len(set(answers) - expected)}, "
            f"grade missing={len(expected - set(grades))}, "
            f"grade unexpected={len(set(grades) - expected)}")

    retries_by_cell: dict[tuple, list[dict]] = defaultdict(list)
    for row in retries:
        retries_by_cell[cell_key(row)].append(row)
    replacements = {}
    for key, rows in retries_by_cell.items():
        for row in sorted(rows, key=lambda item: int(item["recovery_attempt"])):
            if row.get("response_present"):
                replacements[key] = row
                break

    effective_answers = []
    seen = set()
    for original in answers_raw:
        key = cell_key(original)
        if key in seen:
            continue
        seen.add(key)
        replacement = replacements.get(key)
        if replacement is None:
            effective_answers.append({**original, "effective_source": "primary"})
        else:
            effective_answers.append({
                **replacement,
                "effective_source": "empty_retry",
                "primary_status": original.get("status"),
                "primary_completed_at": original.get("completed_at"),
                "primary_response_id": original.get("response_id"),
            })

    # Existing primary grades remain valid only for cells whose answer did not change.
    effective_grades = [row for row in grades_raw if cell_key(row) not in replacements]
    write_jsonl(effective / "answers.jsonl", effective_answers)
    write_jsonl(effective / "grades.jsonl", effective_grades)
    manifest = {
        "experiment_id": protocol["experiment_id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "primary_dir": str(primary.relative_to(ROOT)),
        "effective_dir": str(effective.relative_to(ROOT)),
        "selection_rule": "first retry with response_present=true; otherwise primary response",
        "primary_answers": len(answers),
        "primary_grades": len(grades),
        "retry_records": len(retries),
        "replaced_cells": len(replacements),
        "retained_primary_cells": len(answers) - len(replacements),
        "grades_copied": len(effective_grades),
        "grades_to_recompute": len(replacements),
        "replacement_status": dict(sorted(
            (status, sum(row.get("status") == status for row in replacements.values()))
            for status in {row.get("status") for row in replacements.values()}
        )),
    }
    (effective / "effective_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
