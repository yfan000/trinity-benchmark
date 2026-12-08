#!/usr/bin/env python3
"""Export analysis.json into auditable CSV table sources.

Fractions remain in the CSV alongside integer percentages.  Paper-facing percentages use
round-half-up, so the stated rounding rule is explicit rather than inherited from a formatter.
"""
from __future__ import annotations

import argparse
import csv
import json
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def percent_int(value) -> int | None:
    if value is None:
        return None
    return int(Decimal(str(float(value) * 100)).quantize(Decimal("1"),
                                                         rounding=ROUND_HALF_UP))


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def split_cell(key: str) -> tuple[str, str, str]:
    model, arm, subtask = key.split("|", 2)
    return model, arm, subtask


def export(analysis: dict, destination: Path) -> list[Path]:
    created = []

    pass_rows = []
    for key, cell in analysis["cells"].items():
        model, arm, subtask = split_cell(key)
        pass_rows.append({
            "model": model, "arm": arm, "subtask": subtask,
            "expected_prompts": cell["expected_prompts"],
            "complete_prompts": cell["complete_prompts"],
            "raw_passes": cell["raw_passes"],
            "raw_generations": cell["raw_generations"],
            "pass_rate": cell["mean_per_generation_pass_rate"],
            "pass_percent_rounded": percent_int(cell["mean_per_generation_pass_rate"]),
            "ci_low": cell["ci_low"], "ci_high": cell["ci_high"],
            "ci_low_percent_rounded": percent_int(cell["ci_low"]),
            "ci_high_percent_rounded": percent_int(cell["ci_high"]),
            "mixed_prompts": cell["mixed_prompts"],
            "mixed_prompt_rate": cell["mixed_prompt_rate"],
            "majority_pass_rate": cell["majority_pass_rate"],
            "solve_at_1": cell["simple_retry_solve_at_k"]["1"]["solve_rate"],
            "solve_at_2": cell["simple_retry_solve_at_k"]["2"]["solve_rate"],
            "solve_at_3": cell["simple_retry_solve_at_k"]["3"]["solve_rate"],
        })
    path = destination / "pass_rates.csv"
    write_csv(path, pass_rows, list(pass_rows[0]) if pass_rows else [])
    created.append(path)

    paired_rows = []
    for key, comparison in analysis["paired_arm_differences"].items():
        model, contrast, subtask = key.split("|", 2)
        arm_a, arm_b = contrast.split("->", 1)
        paired_rows.append({
            "model": model, "arm_a": arm_a, "arm_b": arm_b, "subtask": subtask,
            **comparison,
            "difference_percent_rounded": percent_int(comparison.get("difference")),
            "ci_low_percent_rounded": percent_int(comparison.get("ci_low")),
            "ci_high_percent_rounded": percent_int(comparison.get("ci_high")),
        })
    path = destination / "paired_arm_differences.csv"
    write_csv(path, paired_rows, list(paired_rows[0]) if paired_rows else [])
    created.append(path)

    cost_rows = []
    for key, metrics in analysis["generation_metrics"].items():
        model, arm, subtask = split_cell(key)
        row = {"model": model, "arm": arm, "subtask": subtask,
               "answer_rows": metrics["answer_rows"], "grade_rows": metrics["grade_rows"],
               "passes": metrics["passes"],
               "response_present": metrics["response_present"],
               "budget_exhausted": metrics["budget_exhausted"],
               "output_tokens_mean": metrics["output_tokens"]["mean"],
               "output_tokens_median": metrics["output_tokens"]["median"],
               "total_tokens_mean": metrics["total_tokens"]["mean"],
               "generation_latency_median_s": metrics["generation_latency_s"]["median"],
               "generation_latency_p95_s": metrics["generation_latency_s"]["p95"],
               "judge_output_tokens_mean": metrics["judge_output_tokens"]["mean"],
               "judge_latency_median_s": metrics["judge_latency_s"]["median"],
               "judge_calls": metrics["judge_calls"],
               "deterministic_requirement_verdicts":
                   metrics["requirement_decision_source"].get("deterministic", 0),
               "guard_requirement_verdicts":
                   metrics["requirement_decision_source"].get("guard", 0),
               "llm_requirement_verdicts":
                   metrics["requirement_decision_source"].get("judge", 0),
               "deterministic_decision_fraction":
                   metrics["deterministic_decision_fraction"],
               "python_abstentions_mean":
                   metrics["python_abstentions_per_grade"]["mean"],
               "total_output_tokens_per_pass": metrics["total_output_tokens_per_pass"],
               "status_json": json.dumps(metrics["status"], sort_keys=True),
               "operational_failures_json": json.dumps(metrics["operational_failures"],
                                                         sort_keys=True)}
        cost_rows.append(row)
    path = destination / "generation_cost_and_failures.csv"
    write_csv(path, cost_rows, list(cost_rows[0]) if cost_rows else [])
    created.append(path)

    violation_rows = []
    for key, summary in analysis["requirement_metrics"].items():
        model, arm, subtask = split_cell(key)
        for requirement, metrics in summary["requirements"].items():
            violation_rows.append({
                "model": model, "arm": arm, "subtask": subtask,
                "requirement": requirement,
                "grade_rows": summary["grade_rows"],
                "candidate_rows": summary["candidate_rows"],
                "no_candidate_rows": summary["no_candidate_rows"],
                "present": metrics["present"], "evaluated": metrics["evaluated"],
                "violated": metrics["violated"],
                "violation_rate": metrics["violation_rate_among_evaluated"],
                "violation_percent_rounded": percent_int(
                    metrics["violation_rate_among_evaluated"]),
                "verdicts_json": json.dumps(metrics["verdicts"], sort_keys=True),
                "decided_by_json": json.dumps(metrics["decided_by"], sort_keys=True),
            })
    path = destination / "requirement_violations.csv"
    write_csv(path, violation_rows, list(violation_rows[0]) if violation_rows else [])
    created.append(path)
    return created


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--analysis", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3/analysis.json")
    parser.add_argument("--output-dir", type=Path,
                        default=ROOT / "data/corpus/ccgrid_g3/tables")
    args = parser.parse_args()
    analysis = json.loads(args.analysis.resolve().read_text())
    completeness = analysis["completeness"]
    incomplete = [key for key in ("missing_answer_cells", "unexpected_answer_cells",
                                   "missing_grade_cells", "unexpected_grade_cells")
                  if completeness.get(key)]
    if incomplete:
        raise SystemExit(f"refusing table export from incomplete analysis: {incomplete}")
    for path in export(analysis, args.output_dir.resolve()):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
