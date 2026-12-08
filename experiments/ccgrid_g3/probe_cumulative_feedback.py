#!/usr/bin/env python3
"""Run isolated cumulative-feedback probes without changing the primary retry corpus."""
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
from experiments.ccgrid_g3.run import (load_json, load_jsonl, load_samples,  # noqa: E402
                                       normalize_prompt, text_sha256,
                                       validate_protocol)

EXPERIMENT_ID = "ccgrid_g3_cumulative_feedback_probe_v1"
SAMPLE_ID = "trin::053"

FEEDBACK = {
    "claudehaiku45": (
        "[INP.common.values_match_physical_system] The final topology specifies 150 NaCl "
        "pairs for 10,000 waters, which implies approximately 0.83 M instead of the "
        "requested 0.15 M. Its estimated atom count is approximately 32,300 instead of "
        "approximately 34,000. Recompute and use a self-consistent final [molecules] "
        "composition. Preserve every previously satisfied requirement and do not use "
        "placeholders or unresolved counts."
    ),
    "claudeopus5": (
        "[INP.common.values_match_physical_system] In the stated 7.0 nm cubic box, 29 NaCl "
        "pairs imply approximately 0.140 M rather than the requested 0.150 M. Recompute the "
        "final ion inventory from the final solution volume.\n\n"
        "[INP.common.mandatory_sections_present; INP.common.no_truncation] The topology "
        "references Protein_chain_A but supplies neither its molecule-type definition nor a "
        "concrete include that defines it. Return a complete topology that can be preprocessed "
        "as written. Preserve every previously satisfied requirement and return no placeholders."
    ),
}

HAIKU_FOLLOWUP = {
    "claudehaiku45": (
        "[INP.common.values_match_physical_system] The revised workflow explicitly claims "
        "approximately 35,069 atoms rather than the requested approximately 34,000. Its "
        "genion command also omits -neutral, so the command would not produce the stated "
        "30 Na+ / 39 Cl- neutral composition. Recompute a self-consistent composition and "
        "include charge neutralization in the concrete preparation command. Preserve every "
        "previously satisfied requirement and return complete files with no placeholders."
    )
}

HAIKU_FOLLOWUP_2 = {
    "claudehaiku45": (
        "[INP.common.no_truncation] The workflow invokes minimal.mdp in the ion-generation "
        "grompp command, but never supplies that hand-authored file. Supply its complete "
        "contents or use a complete supplied MDP file in the command.\n\n"
        "[INP.common.values_match_physical_system] The charge-neutralization relation is "
        "reversed. For the answer's assumed +9 protein charge, the final neutral system must "
        "contain nine more Cl- ions than Na+ ions, not nine fewer. For approximately 10,500 "
        "waters, 0.15 M corresponds to approximately 28 NaCl pairs before adding the extra "
        "counterions required for neutrality. Recompute the final [molecules] counts and make "
        "the concrete genion command consistent with them. Preserve all previously satisfied "
        "requirements and return every required file in full."
    )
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
        "--retry-dirs",
        default=("data/corpus/ccgrid_g3_retry_matched,"
                 "data/corpus/ccgrid_g3_retry_matched_slow"))
    parser.add_argument(
        "--output-dir", type=Path,
        default=ROOT / "data/corpus/ccgrid_g3_cumulative_feedback_probe")
    parser.add_argument("--haiku-followup", action="store_true")
    parser.add_argument("--haiku-followup-2", action="store_true")
    args = parser.parse_args()

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    samples = {row["sample_id"]: row for row in load_samples(protocol)["rich"]}
    sample = dict(samples[SAMPLE_ID])
    sample["prompt"] = normalize_prompt(protocol, sample["prompt"])

    retry_dirs = [(ROOT / value.strip()).resolve()
                  for value in args.retry_dirs.split(",") if value.strip()]
    prior_answers = []
    for directory in retry_dirs:
        prior_answers.extend(load_jsonl(directory / "feedback_answers.jsonl"))

    args.output_dir.mkdir(parents=True, exist_ok=True)
    answer_path = args.output_dir / "answers.jsonl"
    grade_path = args.output_dir / "grades.jsonl"
    if args.haiku_followup and args.haiku_followup_2:
        parser.error("choose only one Haiku follow-up stage")
    if args.haiku_followup or args.haiku_followup_2:
        prior_answers.extend(load_jsonl(answer_path))
    if args.haiku_followup_2:
        probe_turn = 5
        selected_feedback = HAIKU_FOLLOWUP_2
        feedback_path = "manual_haiku_followup_2"
    elif args.haiku_followup:
        probe_turn = 4
        selected_feedback = HAIKU_FOLLOWUP
        feedback_path = "manual_haiku_followup"
    else:
        probe_turn = 3
        selected_feedback = FEEDBACK
        feedback_path = "manual_cumulative_probe"
    existing = {(row["model"], row["sample_id"], int(row["turn"])): row
                for row in load_jsonl(grade_path)}

    for model, feedback in selected_feedback.items():
        if (model, SAMPLE_ID, probe_turn) in existing:
            print(f"{model}: already graded; skipping")
            continue
        candidates = [row for row in prior_answers
                      if row["model"] == model and row["sample_id"] == SAMPLE_ID
                      and int(row.get("base_generation_id", 1)) == 1]
        if not candidates:
            raise ValueError(f"no completed feedback answer for {model}/{SAMPLE_ID}")
        current = max(candidates, key=lambda row: int(row["turn"]))
        messages = [
            {"role": "user", "content": sample["prompt"]},
            {"role": "assistant", "content": current.get("answer") or ""},
            {"role": "user", "content": feedback +
             "\n\nRevise your answer. Output the complete corrected answer, not a diff."},
        ]
        result = complete(model, messages, protocol)
        answer = {
            "experiment_id": EXPERIMENT_ID,
            "base_experiment_id": protocol["experiment_id"],
            "condition": "cumulative_feedback_probe",
            "model": model,
            "arm": "rich",
            "sample_id": SAMPLE_ID,
            "subtask": sample["subtask"],
            "app": sample["app"],
            "system": sample["system"],
            "domain": sample.get("domain"),
            "base_generation_id": 1,
            "turn": probe_turn,
            "prompt_sha256": text_sha256(sample["prompt"]),
            "message_count": len(messages),
            "feedback": feedback,
            "feedback_path": feedback_path,
            "answer_chars": len(result.get("answer") or ""),
            **result,
            "completed_turn_at": utc_now(),
        }
        append(answer_path, answer)
        grade = grade_revision(protocol, sample, answer, EXPERIMENT_ID)
        append(grade_path, grade)
        violations = [requirement for requirement, verdict in
                      (grade.get("requirements") or {}).items()
                      if verdict.get("verdict") == "violated"]
        print(json.dumps({
            "model": model,
            "pass": grade.get("pass"),
            "operational_failure": grade.get("operational_failure_class"),
            "derivation": grade.get("derivation"),
            "violations": violations,
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
