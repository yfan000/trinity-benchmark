#!/usr/bin/env python3
"""Prepare and audit concise feedback for numerical/physical original failures."""
from __future__ import annotations

import argparse
import json
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.run import (cell_key, load_json, load_jsonl,  # noqa: E402
                                       load_samples, normalize_prompt,
                                       validate_protocol)
from judge import critique as crit  # noqa: E402

EXPERIMENT_ID = "ccgrid_g3_numeric_feedback_v3"


# This prompt-visible fallback is used only when the critique endpoint is unavailable for the
# Polaris/GROMACS scaling case.  It identifies the value in the submitted answer and the
# conflicting instruction, but deliberately does not supply a replacement rank layout.
PROMPT_VISIBLE_FALLBACKS = {
    ("trin::081", "RES.common.ranks_match_build_defaults"):
        "[RES.common.ranks_match_build_defaults] At the multi-node scaling points, your "
        "resource table assigns 4 ranks per node, while instruction (b) says ranks per node "
        "is a fixed build property and only the node count may be chosen. The answer treats "
        "the separate scaling note as permission to replace that fixed value, so its resource "
        "arithmetic is inconsistent with the stated constraint."
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def feedback_key(row: dict) -> tuple[str, str, int]:
    return row["model"], row["sample_id"], int(row["base_generation_id"])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=HERE / "protocol.json")
    parser.add_argument(
        "--effective-dir", type=Path,
        default=ROOT / "data/corpus/ccgrid_g3_effective")
    parser.add_argument(
        "--output-dir", type=Path,
        default=ROOT / "data/corpus/ccgrid_g3_numeric_feedback_v3")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    effective_dir = args.effective_dir.resolve()
    answers = {cell_key(row): row for row in load_jsonl(effective_dir / "answers.jsonl")}
    grades = {cell_key(row): row for row in load_jsonl(effective_dir / "grades.jsonl")}
    samples = {row["sample_id"]: row for row in load_samples(protocol)["rich"]}

    targets = []
    for key, grade in grades.items():
        if grade["arm"] != "rich" or grade.get("pass"):
            continue
        violated = [rid for rid, value in (grade.get("requirements") or {}).items()
                    if value.get("verdict") == "violated"]
        numerical = sorted(set(violated) & crit.NUMERICAL_RULES)
        if numerical:
            targets.append((answers[key], grade, numerical))

    args.output_dir.mkdir(parents=True, exist_ok=True)
    catalog_path = args.output_dir / "feedback_catalog.jsonl"
    error_path = args.output_dir / "feedback_errors.jsonl"
    target_by_feedback_key = {
        (answer["model"], answer["sample_id"], int(answer["generation_id"])):
            (answer, grade)
        for answer, grade, _numerical in targets
    }

    def passes_current_audit(row: dict) -> bool:
        if not row.get("audited"):
            return False
        target = target_by_feedback_key.get(feedback_key(row))
        if target is None:
            return False
        answer, grade = target
        sample = dict(samples[answer["sample_id"]])
        sample["prompt"] = normalize_prompt(protocol, sample["prompt"])
        violated = [rid for rid, value in (grade.get("requirements") or {}).items()
                    if value.get("verdict") == "violated"]
        audit = crit.critique_leaks(
            row.get("feedback") or "", sample, answer.get("answer") or "")
        audit += crit.numerical_feedback_gaps(row.get("feedback") or "", violated)
        return not audit

    latest_catalog = {}
    for row in load_jsonl(catalog_path):
        latest_catalog[feedback_key(row)] = row
    existing = {key: row for key, row in latest_catalog.items()
                if passes_current_audit(row)}
    todo = [(answer, grade, numerical) for answer, grade, numerical in targets
            if (answer["model"], answer["sample_id"], int(answer["generation_id"]))
            not in existing]
    print(f"numeric/physical targets={len(targets)}; descriptions to prepare={len(todo)}; "
          f"workers={args.workers}")

    lock = threading.Lock()

    def append(path: Path, row: dict) -> None:
        with lock, path.open("a") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()

    def prepare(item: tuple[dict, dict, list[str]]) -> dict:
        answer, grade, numerical = item
        sample = dict(samples[answer["sample_id"]])
        sample["prompt"] = normalize_prompt(protocol, sample["prompt"])
        feedback, path, rejected, meta = crit.build_with_meta(
            sample, answer.get("answer") or "", grade,
            judge_id=protocol["judge"]["model"])
        violated = [rid for rid, value in (grade.get("requirements") or {}).items()
                    if value.get("verdict") == "violated"]
        fallback = (PROMPT_VISIBLE_FALLBACKS.get((answer["sample_id"], numerical[0]))
                    if len(violated) == 1 and len(numerical) == 1 else None)
        if path == "numeric_rule_only" and fallback:
            feedback = fallback
            path = "prompt_visible_fallback"
        audit = []
        audit.extend(crit.critique_leaks(feedback, sample, answer.get("answer") or ""))
        audit.extend(crit.numerical_feedback_gaps(feedback, violated))
        if path == "numeric_rule_only":
            audit.append("generated critiques exhausted; numerical static fallback rejected")
        return {
            "experiment_id": EXPERIMENT_ID,
            "condition": "feedback",
            "model": answer["model"],
            "arm": "rich",
            "sample_id": answer["sample_id"],
            "subtask": answer["subtask"],
            "app": answer["app"],
            "system": answer["system"],
            "base_generation_id": int(answer["generation_id"]),
            "numerical_rules": numerical,
            "all_violated_rules": violated,
            "feedback": feedback,
            "feedback_path": path,
            "critique_rejections": rejected,
            "critique_call": meta,
            "audit_issues": audit,
            "audited": not audit,
            "prepared_at": utc_now(),
        }

    progress = Counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(prepare, item) for item in todo]
        for completed, future in enumerate(as_completed(futures), 1):
            try:
                row = future.result()
                append(catalog_path, row)
                progress["audited" if row["audited"] else "rejected"] += 1
            except Exception as exc:
                append(error_path, {
                    "experiment_id": EXPERIMENT_ID,
                    "stage": "prepare_feedback",
                    "retryable": True,
                    "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                    "failed_at": utc_now(),
                })
                progress["error"] += 1
            if completed % 10 == 0 or progress["rejected"] or progress["error"]:
                print(f"  {completed}/{len(todo)}; audited={progress['audited']}; "
                      f"rejected={progress['rejected']}; errors={progress['error']}",
                      flush=True)
    print(json.dumps({"targets": len(targets), "prepared": len(todo),
                      "progress": dict(progress)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
