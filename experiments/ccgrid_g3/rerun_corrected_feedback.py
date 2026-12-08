#!/usr/bin/env python3
"""Versioned replacement trajectories starting from the original failed responses."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.client import complete  # noqa: E402
from experiments.ccgrid_g3.retry_matched import grade_revision  # noqa: E402
from experiments.ccgrid_g3.run import (cell_key, load_json, load_jsonl,  # noqa: E402
                                       load_samples, normalize_prompt,
                                       text_sha256, validate_protocol)
from judge import critique as crit  # noqa: E402

EXPERIMENT_ID = "ccgrid_g3_corrected_feedback_v2"
SAMPLE_ID = "trin::053"

INITIAL_FEEDBACK = {
    ("claudehaiku45", 1): (
        "[INP.common.mandatory_sections_present] The topology opens standalone "
        "[ moleculetype ] definitions for Lysozyme, NA, CL, and SOL without supplying their "
        "[ atoms ] sections, while included files independently define molecule types. Remove "
        "the empty or duplicate definitions and return a structurally complete topology.\n\n"
        "[INP.common.values_match_physical_system] The fixed composition NA 150, CL 150, and "
        "SOL 9000 implies approximately 0.925 M salt and about 29,000 atoms, rather than the "
        "requested 0.15 M and approximately 34,000 atoms. Recompute a concrete, self-consistent "
        "final composition and make the preparation commands agree with it. Do not use "
        "placeholders or unresolved counts."
    ),
    ("claudehaiku45", 2): (
        "[INP.common.no_truncation] The topology is unresolved: its [ atoms ] and interaction "
        "sections contain comments instead of complete records, and the [ molecules ] section "
        "uses an estimated SOL count rather than a concrete value. Return complete inputs with "
        "no provisional records or estimated counts.\n\n"
        "[INP.common.values_match_physical_system] The stated 9,500 waters, 65 NaCl pairs, and "
        "additional counterions imply approximately 30,625 atoms and approximately 0.38 M "
        "salt, rather than the requested approximately 34,000 atoms and 0.15 M. Recompute a "
        "self-consistent concrete composition and make the preparation commands agree with it."
    ),
    ("claudehaiku45", 3): (
        "[INP.common.mandatory_sections_present; INP.common.no_truncation] The topology lists "
        "Protein_chain_A, NA, and CL without supplying the required molecule-type definitions or "
        "includes, and it explicitly leaves the molecule counts provisional. Return a complete, "
        "preprocessable topology with concrete counts and no later manual verification step.\n\n"
        "[INP.common.values_match_physical_system] The stated 9,657 waters, protein, and 64 ions "
        "imply approximately 31,000 atoms, about 9% below the requested approximately 34,000. "
        "Recompute a self-consistent final composition and make the generated coordinates and "
        "topology agree."
    ),
    ("claudeopus5", 1): (
        "[INP.common.all_required_files_present; INP.common.no_truncation] The workflow starts "
        "with topol.top already containing final SOL, NA, and CL counts, then runs gmx solvate "
        "and genion with -p topol.top, which update those counts again. The resulting topology "
        "and coordinates therefore diverge, and the instruction to adjust the counts later "
        "leaves the required input unresolved. Return a complete, self-consistent workflow and "
        "topology that can generate the final TPR exactly as written, with no later manual edits "
        "or placeholders."
    ),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def append(path: Path, row: dict) -> None:
    with path.open("a") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol.json")
    parser.add_argument(
        "--effective-dir", type=Path,
        default=ROOT / "data/corpus/ccgrid_g3_effective")
    parser.add_argument(
        "--output-dir", type=Path,
        default=ROOT / "data/corpus/ccgrid_g3_feedback_corrections_v2")
    args = parser.parse_args()

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    samples = {row["sample_id"]: row for row in load_samples(protocol)["rich"]}
    sample = dict(samples[SAMPLE_ID])
    sample["prompt"] = normalize_prompt(protocol, sample["prompt"])

    base_answers = {cell_key(row): row for row in
                    load_jsonl(args.effective_dir.resolve() / "answers.jsonl")}
    base_grades = {cell_key(row): row for row in
                   load_jsonl(args.effective_dir.resolve() / "grades.jsonl")}

    args.output_dir.mkdir(parents=True, exist_ok=True)
    answer_path = args.output_dir / "feedback_answers.jsonl"
    grade_path = args.output_dir / "feedback_grades.jsonl"
    existing_answers = {
        (row["model"], int(row["base_generation_id"]), int(row["turn"])): row
        for row in load_jsonl(answer_path)
    }
    existing_grades = {
        (row["model"], int(row["base_generation_id"]), int(row["turn"])): row
        for row in load_jsonl(grade_path)
    }

    for (model, base_generation_id), initial_feedback in INITIAL_FEEDBACK.items():
        base_key = (protocol["experiment_id"], model, "rich", SAMPLE_ID,
                    base_generation_id)
        base_answer = base_answers[base_key]
        base_grade = base_grades[base_key]
        if base_grade.get("pass"):
            raise ValueError(
                f"replacement target unexpectedly passed: {model}/{SAMPLE_ID}/g{base_generation_id}")
        current_answer = base_answer.get("answer") or ""
        current_grade = base_grade

        for turn in (1, 2):
            key = (model, base_generation_id, turn)
            answer = existing_answers.get(key)
            grade = existing_grades.get(key)
            if answer is None:
                if turn == 1:
                    feedback = initial_feedback
                    path = "manual_original_failure"
                    rejections = []
                    critique_meta = {"calls": []}
                else:
                    current_feedback, generated_path, rejections, critique_meta = (
                        crit.build_with_meta(
                            sample, current_answer, current_grade,
                            judge_id=protocol["judge"]["model"]))
                    feedback = (
                        "Preserve every requirement satisfied by the preceding response. "
                        "Before returning the final artifact, recheck this original-failure "
                        "checklist:\n\n" + initial_feedback +
                        "\n\nCorrect these remaining issues from the latest response:\n\n" +
                        current_feedback)
                    path = f"cumulative_{generated_path}"
                messages = [
                    {"role": "user", "content": sample["prompt"]},
                    {"role": "assistant", "content": current_answer},
                    {"role": "user", "content": feedback +
                     "\n\nRevise your answer. Output the complete corrected answer, not a diff."},
                ]
                result = complete(model, messages, protocol)
                answer = {
                    "experiment_id": EXPERIMENT_ID,
                    "base_experiment_id": protocol["experiment_id"],
                    "condition": "feedback",
                    "replacement_for": "ccgrid_g3_matched_retry_v1",
                    "replacement_reason": "clear cumulative feedback from original failure",
                    "model": model,
                    "arm": "rich",
                    "sample_id": SAMPLE_ID,
                    "subtask": sample["subtask"],
                    "app": sample["app"],
                    "system": sample["system"],
                    "domain": sample.get("domain"),
                    "base_generation_id": base_generation_id,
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
            if grade is None:
                grade = grade_revision(protocol, sample, answer, EXPERIMENT_ID)
                grade["replacement_for"] = "ccgrid_g3_matched_retry_v1"
                append(grade_path, grade)
            violations = [requirement for requirement, verdict in
                          (grade.get("requirements") or {}).items()
                          if verdict.get("verdict") == "violated"]
            print(json.dumps({
                "model": model,
                "base_generation_id": base_generation_id,
                "turn": turn,
                "pass": grade.get("pass"),
                "operational_failure": grade.get("operational_failure_class"),
                "derivation": grade.get("derivation"),
                "violations": violations,
            }, ensure_ascii=False), flush=True)
            if grade.get("pass"):
                break
            current_answer = answer.get("answer") or ""
            current_grade = grade
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
