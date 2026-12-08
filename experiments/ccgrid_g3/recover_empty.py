#!/usr/bin/env python3
"""Retry no-text generations without mutating the primary answer log.

The primary G=3 records remain append-only.  Each empty generation may receive a configured
number of additional logical attempts with the same prompt, model, endpoint, and output budget. Every retry is
written to ``empty_retries.jsonl``; a later audited merge may select the first retry that
returns text as the effective answer.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.client import complete  # noqa: E402
from experiments.ccgrid_g3.run import (  # noqa: E402
    cell_key,
    load_json,
    load_jsonl,
    load_samples,
    normalize_prompt,
    validate_output_dir,
    validate_protocol,
)

PROTOCOL_PATH = HERE / "protocol.json"


def retry_key(row: dict) -> tuple:
    return (*cell_key(row), int(row["recovery_attempt"]))


def recover(protocol: dict, output_dir: Path, *, excluded_models: set[str],
            workers: int, max_total_attempts: int, dry_run: bool) -> None:
    answers = {cell_key(row): row for row in load_jsonl(output_dir / "answers.jsonl")}
    samples = {(arm, row["sample_id"]): row
               for arm, rows in load_samples(protocol).items() for row in rows}
    destination = output_dir / "empty_retries.jsonl"
    prior_rows = load_jsonl(destination)
    prior = {retry_key(row): row for row in prior_rows}

    jobs = []
    for key, original in sorted(answers.items()):
        if original.get("status") != "empty" or original["model"] in excluded_models:
            continue
        earlier = [row for row in prior_rows if cell_key(row) == key]
        if any(row.get("response_present") for row in earlier):
            continue
        for recovery_attempt in range(2, max_total_attempts + 1):
            if (*key, recovery_attempt) not in prior:
                jobs.append((original, recovery_attempt))

    # Keep retries for one logical cell sequential: attempt 3 is sent only if attempt 2 still
    # has no text. Different cells may run concurrently.
    by_cell: dict[tuple, list[tuple[dict, int]]] = {}
    for original, attempt in jobs:
        by_cell.setdefault(cell_key(original), []).append((original, attempt))
    print(f"{len(by_cell)} empty generations eligible for recovery; "
          f"{len(jobs)} retry calls available")
    if dry_run or not jobs:
        return

    lock = threading.Lock()

    def one_cell(cell_jobs: list[tuple[dict, int]]) -> list[dict]:
        written = []
        for original, recovery_attempt in sorted(cell_jobs, key=lambda item: item[1]):
            sample = samples[(original["arm"], original["sample_id"])]
            prompt = normalize_prompt(protocol, sample["prompt"])
            result = complete(
                original["model"], [{"role": "user", "content": prompt}], protocol
            )
            row = {
                **{name: original[name] for name in (
                    "experiment_id", "model", "arm", "sample_id", "subtask", "app",
                    "system", "domain", "generation_id", "generation_protocol_sha256",
                    "source_prompt_sha256", "prompt_sha256", "prompt_normalization",
                    "prompt_chars", "sample_arm_sha",
                )},
                "recovery_attempt": recovery_attempt,
                "recovery_policy": (
                    f"first_text_within_{max_total_attempts}_total_logical_attempts"
                ),
                "recovery_of_status": original["status"],
                "answer_chars": len(result.get("answer") or ""),
                **result,
            }
            written.append(row)
            if row.get("response_present"):
                break
        return written

    with destination.open("a") as stream, ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(one_cell, cell_jobs) for cell_jobs in by_cell.values()]
        completed = 0
        for future in as_completed(futures):
            for row in future.result():
                with lock:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    stream.flush()
                completed += 1
                print(f"  {row['model']} {row['arm']} {row['sample_id']} "
                      f"g{row['generation_id']} attempt{row['recovery_attempt']}: "
                      f"{row['status']}", flush=True)
        print(f"wrote {completed} retry records -> {destination}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=PROTOCOL_PATH)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--exclude-model", action="append", default=[])
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--max-total-attempts", type=int, default=3,
                        help="original call plus retries; 6 means five retries total")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    if args.max_total_attempts < 2:
        parser.error("--max-total-attempts must be at least 2")

    protocol = load_json(args.protocol.resolve())
    validate_protocol(protocol)
    output_dir = (args.output_dir or (ROOT / protocol["output_dir"])).resolve()
    validate_output_dir(protocol, output_dir)
    recover(protocol, output_dir, excluded_models=set(args.exclude_model),
            workers=args.workers, max_total_attempts=args.max_total_attempts,
            dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
