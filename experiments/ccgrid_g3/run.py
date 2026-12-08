#!/usr/bin/env python3
"""Plan, execute, resume, and audit the CCGrid G=3 answer collection.

This runner reads the frozen held-out v10 prompt arms but writes only to the new experiment
directory. Legacy answer files are never opened for writing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from benchmark._run_base import MODELS  # noqa: E402
from experiments.ccgrid_g3.client import complete, stream_for  # noqa: E402

PROTOCOL_PATH = HERE / "protocol.json"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text())


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.open() if line.strip()]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def normalize_prompt(protocol: dict, prompt: str) -> str:
    mode = protocol.get("prompt_normalization", "none")
    if mode == "none":
        return prompt
    if mode == "rstrip":
        return prompt.rstrip()
    raise ValueError(f"unsupported prompt_normalization {mode!r}")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def cell_key(row: dict) -> tuple:
    return (row["experiment_id"], row["model"], row["arm"], row["sample_id"],
            int(row["generation_id"]))


def sample_identity(row: dict) -> tuple:
    return row["sample_id"], row["subtask"], row["app"], row["system"]


def validate_protocol(protocol: dict) -> None:
    required = {"experiment_id", "status", "source_corpus", "output_dir", "arms",
                "models", "max_tokens_by_model", "generations_per_prompt",
                "counting_policy"}
    missing = sorted(required - set(protocol))
    if missing:
        raise ValueError(f"protocol is missing required fields: {missing}")
    if set(protocol["arms"]) != {"bare", "cat", "rich"}:
        raise ValueError("protocol arms must be exactly bare, cat, and rich")
    if len(protocol["models"]) != len(set(protocol["models"])):
        raise ValueError("protocol contains duplicate model names")
    if set(protocol["max_tokens_by_model"]) != set(protocol["models"]):
        raise ValueError("max_tokens_by_model keys must exactly match protocol models")
    if any(value is not None and int(value) < 1
           for value in protocol["max_tokens_by_model"].values()):
        raise ValueError("per-model output budgets must be positive or null")
    if "transport_by_model" in protocol:
        if set(protocol["transport_by_model"]) != set(protocol["models"]):
            raise ValueError("transport_by_model keys must exactly match protocol models")
        bad_transports = sorted({value for value in protocol["transport_by_model"].values()
                                 if value not in {"non_stream", "stream"}})
        if bad_transports:
            raise ValueError(f"unsupported model transports: {bad_transports}")
    if int(protocol["generations_per_prompt"]) < 1:
        raise ValueError("generations_per_prompt must be positive")
    if protocol.get("prompt_normalization", "none") not in {"none", "rstrip"}:
        raise ValueError("prompt_normalization must be 'none' or 'rstrip'")
    policy = protocol["counting_policy"]
    if policy.get("drop_rows") is not False:
        raise ValueError("fixed-denominator protocol requires counting_policy.drop_rows=false")


def validate_output_dir(protocol: dict, output_dir: Path) -> None:
    """Keep the parallel experiment from ever writing into its frozen source corpus."""
    source = (ROOT / protocol["source_corpus"]).resolve()
    output = output_dir.resolve()
    if output == source or source in output.parents:
        raise ValueError(f"refusing to write new experiment output inside source corpus {source}")


def load_samples(protocol: dict) -> dict[str, list[dict]]:
    source = ROOT / protocol["source_corpus"]
    limit = protocol.get("sample_limit_per_arm")
    selected_ids = protocol.get("sample_ids")
    excluded_ids = protocol.get("excluded_sample_ids")
    if sum(value is not None for value in (limit, selected_ids, excluded_ids)) > 1:
        raise ValueError(
            "use only one of sample_limit_per_arm, sample_ids, and excluded_sample_ids")
    if limit is not None and int(limit) < 1:
        raise ValueError("sample_limit_per_arm must be positive when present")
    arms = {}
    for arm, filename in protocol["arms"].items():
        rows = load_jsonl(source / filename)
        if selected_ids is not None:
            wanted = set(selected_ids)
            rows = [row for row in rows if row["sample_id"] in wanted]
            present = {row["sample_id"] for row in rows}
            if present != wanted:
                raise ValueError(f"{arm}: requested sample IDs not found: {sorted(wanted - present)}")
        elif excluded_ids is not None:
            excluded = set(excluded_ids)
            present = {row["sample_id"] for row in rows}
            unknown = excluded - present
            if unknown:
                raise ValueError(f"{arm}: excluded sample IDs not found: {sorted(unknown)}")
            rows = [row for row in rows if row["sample_id"] not in excluded]
        elif limit is not None:
            rows = rows[:int(limit)]
        arms[arm] = rows
    expected = None
    for arm, rows in arms.items():
        identities = {sample_identity(row) for row in rows}
        if len(identities) != len(rows):
            raise ValueError(f"{arm}: duplicate sample identity")
        if expected is None:
            expected = identities
        elif identities != expected:
            missing = sorted(expected - identities)[:5]
            extra = sorted(identities - expected)[:5]
            raise ValueError(f"{arm}: sample set differs; missing={missing}, extra={extra}")
    return arms


def git_state() -> dict:
    def run(*args: str) -> str:
        try:
            return subprocess.check_output(args, cwd=ROOT, text=True).strip()
        except Exception:
            return "unknown"
    status = run("git", "status", "--short")
    return {"commit": run("git", "rev-parse", "HEAD"),
            "branch": run("git", "branch", "--show-current"),
            "dirty": bool(status), "status": status.splitlines()}


def expected_keys(protocol: dict, arms: dict[str, list[dict]]) -> set[tuple]:
    return {
        (protocol["experiment_id"], model, arm, sample["sample_id"], generation_id)
        for model in protocol["models"]
        for arm, samples in arms.items()
        for sample in samples
        for generation_id in range(1, int(protocol["generations_per_prompt"]) + 1)
    }


def prompt_contrasts(protocol: dict, arms: dict[str, list[dict]]) -> dict:
    by_arm = {arm: {sample_identity(row): row for row in rows}
              for arm, rows in arms.items()}
    result = {}
    subtasks = sorted({row["subtask"] for row in arms["bare"]})
    for subtask in subtasks:
        identities = [key for key in by_arm["bare"] if key[1] == subtask]
        result[subtask] = {
            "prompts": len(identities),
            "bare_equals_cat_sent": sum(
                normalize_prompt(protocol, by_arm["bare"][key]["prompt"])
                == normalize_prompt(protocol, by_arm["cat"][key]["prompt"])
                for key in identities),
            "cat_equals_rich_source": sum(
                by_arm["cat"][key]["prompt"] == by_arm["rich"][key]["prompt"]
                for key in identities),
            "cat_equals_rich_sent": sum(
                normalize_prompt(protocol, by_arm["cat"][key]["prompt"])
                == normalize_prompt(protocol, by_arm["rich"][key]["prompt"])
                for key in identities),
        }
    return result


def write_manifest(protocol: dict, arms: dict[str, list[dict]], output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = load_jsonl(output_dir / "answers.jsonl")
    latest = {cell_key(row): row for row in rows}
    expected = expected_keys(protocol, arms)
    status = Counter(row.get("status", "unknown") for row in latest.values())
    by_model_arm = Counter((row["model"], row["arm"]) for row in latest.values())
    by_subtask_status = Counter((row["subtask"], row.get("status", "unknown"))
                                for row in latest.values())
    source = ROOT / protocol["source_corpus"]
    requirement_files = sorted((ROOT / "judge/skills/requirements").rglob("*.yaml"))
    manifest = {
        "experiment_id": protocol["experiment_id"],
        "protocol_status": protocol["status"],
        "updated_at": utc_now(),
        "protocol_path": str(PROTOCOL_PATH.relative_to(ROOT)),
        "protocol_sha256": sha256(PROTOCOL_PATH),
        "git": git_state(),
        "source_samples": {
            arm: {"path": str((source / filename).relative_to(ROOT)),
                  "sha256": sha256(source / filename), "rows": len(arms[arm])}
            for arm, filename in protocol["arms"].items()
        },
        "prompt_normalization": protocol.get("prompt_normalization", "none"),
        "prompt_contrasts": prompt_contrasts(protocol, arms),
        "implementation": {
            "run.py": sha256(HERE / "run.py"),
            "client.py": sha256(HERE / "client.py"),
        },
        "observed_generation_protocol_sha256": sorted(
            {str(row.get("generation_protocol_sha256")) for row in latest.values()
             if row.get("generation_protocol_sha256")}),
        "requirements": {str(path.relative_to(ROOT)): sha256(path)
                         for path in requirement_files},
        "resolved_max_tokens": dict(protocol["max_tokens_by_model"]),
        "resolved_transport": {model: ("stream" if stream_for(protocol, model)
                                        else "non_stream")
                               for model in protocol["models"]},
        "expected_cells": len(expected),
        "observed_unique_cells": len(latest),
        "append_rows": len(rows),
        "duplicate_append_rows": len(rows) - len(latest),
        "missing_cells": len(expected - set(latest)),
        "unexpected_cells": len(set(latest) - expected),
        "status": dict(sorted(status.items())),
        "by_model_arm": {f"{model}|{arm}": n
                         for (model, arm), n in sorted(by_model_arm.items())},
        "by_subtask_status": {f"{subtask}|{state}": n
                              for (subtask, state), n in sorted(by_subtask_status.items())},
        "counting_policy": protocol["counting_policy"],
    }
    (output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def selected(value: str | None, allowed: list[str]) -> list[str]:
    if not value:
        return list(allowed)
    result = [item.strip() for item in value.split(",") if item.strip()]
    bad = sorted(set(result) - set(allowed))
    if bad:
        raise ValueError(f"unknown selection {bad}; allowed={allowed}")
    return result


def plan_jobs(protocol: dict, arms: dict[str, list[dict]], rows: list[dict],
              *, models: list[str], arm_names: list[str], limit: int | None) -> list[dict]:
    done = {cell_key(row) for row in rows}
    jobs = []
    for model in models:
        for arm in arm_names:
            samples = arms[arm][:limit] if limit else arms[arm]
            for sample in samples:
                for generation_id in range(1, int(protocol["generations_per_prompt"]) + 1):
                    key = (protocol["experiment_id"], model, arm, sample["sample_id"],
                           generation_id)
                    if key not in done:
                        jobs.append({"model": model, "arm": arm, "sample": sample,
                                     "generation_id": generation_id})
    random.Random(int(protocol["schedule_seed"])).shuffle(jobs)
    return jobs


def validate_existing_answers(protocol: dict, arms: dict[str, list[dict]],
                              rows: list[dict]) -> None:
    """Refuse to resume if already-written rows came from a different generation protocol."""
    if not rows:
        return
    expected = expected_keys(protocol, arms)
    protocol_hash = sha256(PROTOCOL_PATH)
    sample_map = {(arm, row["sample_id"]): row
                  for arm, samples in arms.items() for row in samples}
    problems = []
    for row in rows:
        key = cell_key(row)
        if key not in expected:
            problems.append(f"unexpected cell {key}")
            continue
        model = row["model"]
        endpoint_kind, model_id = MODELS[model]
        sample = sample_map[(row["arm"], row["sample_id"])]
        expected_values = {
            "generation_protocol_sha256": protocol_hash,
            "prompt_sha256": text_sha256(normalize_prompt(protocol, sample["prompt"])),
            "max_tokens": protocol["max_tokens_by_model"][model],
            "endpoint": endpoint_kind,
            "model_id": model_id,
            "temperature": (protocol.get("temperature_policy") or {}).get(endpoint_kind),
            "reasoning_effort": protocol.get("reasoning_effort"),
            "system_prompt": protocol.get("system_prompt"),
            "stream": stream_for(protocol, model),
        }
        mismatch = {name: (row.get(name), value) for name, value in expected_values.items()
                    if row.get(name) != value}
        if mismatch:
            problems.append(f"{key}: {mismatch}")
        if len(problems) >= 5:
            break
    if problems:
        raise ValueError("refusing mixed-protocol resume; " + "; ".join(problems))


def answer(protocol: dict, arms: dict[str, list[dict]], output_dir: Path,
           *, models: list[str], arm_names: list[str], limit: int | None,
           workers_override: int | None, parallel_models: int = 1) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "answers.jsonl"
    existing = load_jsonl(destination)
    validate_existing_answers(protocol, arms, existing)
    jobs = plan_jobs(protocol, arms, existing, models=models, arm_names=arm_names, limit=limit)
    print(f"{len(jobs)} logical generations to collect -> {destination}")
    if not jobs:
        write_manifest(protocol, arms, output_dir)
        return

    # Each model keeps its own worker pool, so a slow endpoint cannot consume another model's
    # slots. Multiple model pools may run concurrently when requested; all writes still pass
    # through one lock and one append stream.
    lock = threading.Lock()
    with destination.open("a") as stream:

      def run_model(model: str) -> None:
        model_jobs = [job for job in jobs if job["model"] == model]
        if not model_jobs:
            return
        workers = workers_override or int(
            (protocol.get("workers_by_model") or {}).get(model,
                                                         protocol["workers_default"]))
        print(f"{model}: {len(model_jobs)} generations, {workers} workers", flush=True)

        def one(job: dict) -> dict:
            sample = job["sample"]
            prompt = normalize_prompt(protocol, sample["prompt"])
            result = complete(model, [{"role": "user", "content": prompt}], protocol)
            return {
                "experiment_id": protocol["experiment_id"],
                "model": model,
                "arm": job["arm"],
                "sample_id": sample["sample_id"],
                "subtask": sample["subtask"],
                "app": sample["app"],
                "system": sample["system"],
                "domain": sample.get("domain"),
                "generation_id": job["generation_id"],
                "generation_protocol_sha256": sha256(PROTOCOL_PATH),
                "source_prompt_sha256": text_sha256(sample["prompt"]),
                "prompt_sha256": text_sha256(prompt),
                "prompt_normalization": protocol.get("prompt_normalization", "none"),
                "prompt_chars": len(prompt),
                "sample_arm_sha": sample.get("arm_sha"),
                "answer_chars": len(result.get("answer") or ""),
                **result,
            }

        completed = 0
        pool = ThreadPoolExecutor(max_workers=workers)
        futures = [pool.submit(one, job) for job in model_jobs]
        run_error = None
        try:
            for future in as_completed(futures):
                row = future.result()
                with lock:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    stream.flush()
                    completed += 1
                    if completed % 25 == 0 or row["status"] != "ok":
                        print(f"  {model} {completed}/{len(model_jobs)} {row['status']} "
                              f"{row['arm']} {row['subtask']} {row['app']}@{row['system']} "
                              f"g{row['generation_id']}", flush=True)
        except Exception as exc:
            run_error = exc
            for pending in futures:
                pending.cancel()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        if run_error is not None:
            raise run_error

      if parallel_models == 1:
          for model in models:
              run_model(model)
              with lock:
                  write_manifest(protocol, arms, output_dir)
      else:
          model_pool = ThreadPoolExecutor(max_workers=parallel_models)
          model_futures = {model_pool.submit(run_model, model): model for model in models}
          run_error = None
          try:
              for future in as_completed(model_futures):
                  future.result()
                  with lock:
                      write_manifest(protocol, arms, output_dir)
          except Exception as exc:
              run_error = exc
              for pending in model_futures:
                  pending.cancel()
          finally:
              model_pool.shutdown(wait=True, cancel_futures=True)
          if run_error is not None:
              raise run_error


def print_status(manifest: dict) -> None:
    print(f"experiment: {manifest['experiment_id']} ({manifest['protocol_status']})")
    print(f"cells: {manifest['observed_unique_cells']}/{manifest['expected_cells']} "
          f"({manifest['missing_cells']} missing, {manifest['unexpected_cells']} unexpected)")
    print("status:", manifest["status"])
    for key, count in manifest["by_model_arm"].items():
        print(f"  {key:<35}{count:>5}")


def main() -> int:
    global PROTOCOL_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", type=Path, default=PROTOCOL_PATH)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--models", help="comma-separated subset")
    parser.add_argument("--arms", help="comma-separated subset")
    parser.add_argument("--limit", type=int, help="first N prompts per selected arm")
    parser.add_argument("--workers", type=int, help="override safe per-model worker count")
    parser.add_argument("--parallel-models", type=int, default=1,
                        help="number of model-specific worker pools to run concurrently")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--answer", action="store_true")
    args = parser.parse_args()
    if args.parallel_models < 1:
        parser.error("--parallel-models must be positive")

    protocol_path = args.protocol.resolve()
    protocol = load_json(protocol_path)
    validate_protocol(protocol)
    PROTOCOL_PATH = protocol_path
    arms = load_samples(protocol)
    output_dir = (args.output_dir or (ROOT / protocol["output_dir"])).resolve()
    validate_output_dir(protocol, output_dir)
    models = selected(args.models, protocol["models"])
    arm_names = selected(args.arms, list(protocol["arms"]))
    unknown_models = sorted(set(protocol["models"]) - set(MODELS))
    if unknown_models:
        raise SystemExit(f"protocol models missing from answering registry: {unknown_models}")

    if args.dry_run:
        existing = load_jsonl(output_dir / "answers.jsonl")
        jobs = plan_jobs(protocol, arms, existing, models=models, arm_names=arm_names,
                         limit=args.limit)
        print(f"protocol {protocol['experiment_id']} ({protocol['status']})")
        print(f"arms: {', '.join(f'{arm}={len(arms[arm])}' for arm in arm_names)}")
        print(f"models: {len(models)}; generations/prompt: {protocol['generations_per_prompt']}")
        print(f"planned logical generations: {len(jobs)}")
        for subtask, contrast in prompt_contrasts(protocol, arms).items():
            print(f"  cat==rich after normalization, {subtask}: "
                  f"{contrast['cat_equals_rich_sent']}/{contrast['prompts']}")
        print(f"output: {output_dir}")
        return 0
    if args.answer:
        answer(protocol, arms, output_dir, models=models, arm_names=arm_names,
               limit=args.limit, workers_override=args.workers,
               parallel_models=args.parallel_models)
    if args.status or not args.answer:
        manifest = write_manifest(protocol, arms, output_dir)
        print_status(manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
