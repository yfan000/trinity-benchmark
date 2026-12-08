#!/usr/bin/env python3
"""Build content-v5 from corrected-v4 under the returned-content policy.

The generated text and requirement verdicts are unchanged.  A response that reached the
endpoint's output ceiling passes when the returned artifact still receives full correctness,
completeness, and usability scores and has no fatal error.  The frozen corrected-v4 corpus is
left intact.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.analyze import analyze  # noqa: E402
from experiments.ccgrid_g3.run import load_json, load_jsonl  # noqa: E402

SOURCE = ROOT / "data/corpus/ccgrid_g3_corrected_v4"
DESTINATION = ROOT / "data/corpus/ccgrid_g3_content_v5"
PROTOCOL = HERE / "protocol_content_v5.json"


def dump_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> int:
    protocol = load_json(PROTOCOL)
    DESTINATION.mkdir(parents=True, exist_ok=True)

    answers = load_jsonl(SOURCE / "answers.jsonl")
    grades = load_jsonl(SOURCE / "grades.jsonl")
    changed = []
    for row in answers:
        row["source_experiment_id"] = row["experiment_id"]
        row["experiment_id"] = protocol["experiment_id"]
    for row in grades:
        row["source_experiment_id"] = row["experiment_id"]
        row["experiment_id"] = protocol["experiment_id"]
        complete_capped_artifact = (
            row.get("operational_failure_class") == "output_budget_exhausted"
            and not row.get("fatal_error")
            and row.get("correctness") == 2
            and row.get("completeness") == 2
            and row.get("usability") == 2
        )
        if complete_capped_artifact:
            row["pass"] = True
            row["operational_failure"] = False
            row["operational_failure_class"] = None
            row["counting_policy_override"] = (
                "output ceiling reached; returned artifact satisfied the full rubric"
            )
            changed.append({key: row[key] for key in (
                "model", "arm", "subtask", "sample_id", "generation_id")})

    dump_jsonl(DESTINATION / "answers.jsonl", answers)
    dump_jsonl(DESTINATION / "grades.jsonl", grades)
    result = analyze(protocol, DESTINATION / "grades.jsonl",
                     answers_path=DESTINATION / "answers.jsonl")
    (DESTINATION / "analysis.json").write_text(json.dumps(result, indent=2) + "\n")
    lineage = {
        "experiment_id": protocol["experiment_id"],
        "source_experiment_id": "ccgrid_g3_corrected_v4",
        "policy": protocol["counting_policy"],
        "reclassified_cells": changed,
        "answers": len(answers),
        "grades": len(grades),
    }
    (DESTINATION / "lineage.json").write_text(json.dumps(lineage, indent=2) + "\n")
    print(f"{len(changed)} capped responses reclassified in {DESTINATION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
