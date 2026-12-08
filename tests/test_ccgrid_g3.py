#!/usr/bin/env python3
"""Offline regression tests for the parallel CCGrid G=3 experiment path."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from experiments.ccgrid_g3.analyze import (  # noqa: E402
    bootstrap_ci,
    paired_bootstrap_ci,
    summarize,
)
import experiments.ccgrid_g3.client as cc_client  # noqa: E402
from experiments.ccgrid_g3.client import (EndpointConfigurationError,  # noqa: E402
                                          classify_response)
from experiments.ccgrid_g3.grade import (no_candidate_grade,  # noqa: E402
                                         operational_failure_class)
from experiments.ccgrid_g3.export import percent_int  # noqa: E402
from experiments.ccgrid_g3.run import expected_keys, load_samples, normalize_prompt  # noqa: E402
from experiments.ccgrid_g3.retry_matched import turn_key as retry_turn_key  # noqa: E402
from experiments.ccgrid_g3.analyze_retry_matched import (  # noqa: E402
    base_key as retry_base_key,
    merged_rows as merge_retry_rows,
)
from benchmark._run_base import MODELS  # noqa: E402
from judge import critique as judge_critique  # noqa: E402
from judge.grade import render_catalog  # noqa: E402


FAIL: list[str] = []


def check(label: str, got, want) -> None:
    if got != want:
        FAIL.append(f"{label}: got {got!r}, want {want!r}")


protocol = json.loads((ROOT / "experiments/ccgrid_g3/protocol.json").read_text())
arms = load_samples(protocol)
check("held-out arm sizes", {arm: len(rows) for arm, rows in arms.items()},
      {"bare": 88, "cat": 88, "rich": 88})
check("full logical generation count", len(expected_keys(protocol, arms)), 9504)
check("retry key includes base generation",
      retry_turn_key({"model": "m", "sample_id": "s",
                      "base_generation_id": 2, "turn": 1}),
      ("m", "s", 2, 1))
check("legacy retry key defaults to generation one",
      retry_turn_key({"model": "m", "sample_id": "s", "turn": 2}),
      ("m", "s", 1, 2))
check("retry analysis base key includes generation",
      retry_base_key({"model": "m", "subtask": "t", "app": "a",
                      "system": "h", "sample_id": "s", "generation_id": 3}),
      ("m", "t", "a", "h", "s", 3))
with tempfile.TemporaryDirectory() as temp_dir:
    original_dir = Path(temp_dir) / "original"
    replacement_dir = Path(temp_dir) / "replacement"
    original_dir.mkdir()
    replacement_dir.mkdir()
    identity = {"condition": "feedback", "model": "m", "sample_id": "s",
                "base_generation_id": 2, "turn": 1}
    (original_dir / "feedback_answers.jsonl").write_text(
        json.dumps({**identity, "answer": "superseded"}) + "\n")
    (replacement_dir / "feedback_answers.jsonl").write_text(
        json.dumps({**identity, "answer": "corrected"}) + "\n" +
        json.dumps({**identity, "answer": "accidental extra sample"}) + "\n")
    replacement_merge = merge_retry_rows(
        [original_dir], "feedback_answers",
        replacement_directories=[replacement_dir])
    check("explicit retry replacement takes precedence",
          replacement_merge[("feedback", "m", "s", 2, 1)]["answer"], "corrected")
    check("first replacement row is canonical",
          replacement_merge[("feedback", "m", "s", 2, 1)]["answer"], "corrected")
check("numerical critique requires explicit values",
      judge_critique.numerical_feedback_gaps(
          "[INP.common.values_match_physical_system] The composition is inconsistent.",
          ["INP.common.values_match_physical_system"]),
      ["numerical feedback lacks explicit values: "
       "INP.common.values_match_physical_system"])
check("numerical comparison is not itself a supplied correction",
      bool(judge_critique.CORRECTIVE.search(
          "Your counts imply 0.925 M, while the prompt requests 0.15 M.")),
      False)
check("computed replacement count is rejected",
      bool(judge_critique.CORRECTIVE.search("Use 28 ion pairs.")), True)
check("paper percentage rounds half up", percent_int(0.905), 91)
check("old Opus output budget matched", protocol["max_tokens_by_model"]["claudeopus5"],
      65536)
check("old Opus transport matched", protocol["transport_by_model"]["claudeopus5"],
      "stream")
check("Inkling migrated to Tara", MODELS["inkling-bf16"][0], "tara")
check("Nemotron migrated to Tara", MODELS["nemotron-3-ultra"][0], "tara")
check("Tara temperature pinned", protocol["temperature_policy"]["tara"], 0.0)
check("software-selection judge does not see hidden version",
      'version: "stable"' in render_catalog("sirius", "lammps", "Software selection"),
      False)
check("input-preparation judge retains version context",
      'version: "stable"' in render_catalog("sirius", "lammps", "Input preparation"),
      True)
for subtask in ("Software selection", "Resource selection"):
    cat = {row["sample_id"]: normalize_prompt(protocol, row["prompt"])
           for row in arms["cat"] if row["subtask"] == subtask}
    rich = {row["sample_id"]: normalize_prompt(protocol, row["prompt"])
            for row in arms["rich"] if row["subtask"] == subtask}
    check(f"normalized null contrast {subtask}", cat, rich)

smoke_protocol = json.loads(
    (ROOT / "experiments/ccgrid_g3/protocol_smoke.json").read_text())
smoke_arms = load_samples(smoke_protocol)
check("smoke arm sizes", {arm: len(rows) for arm, rows in smoke_arms.items()},
      {"bare": 2, "cat": 2, "rich": 2})
check("smoke logical generation count",
      len(expected_keys(smoke_protocol, smoke_arms)), 36)

matched_protocol = json.loads(
    (ROOT / "experiments/ccgrid_g3/protocol_smoke_matched.json").read_text())
matched_arms = load_samples(matched_protocol)
check("budget-matched smoke logical generation count",
      len(expected_keys(matched_protocol, matched_arms)), 36)

check("ordinary completion", classify_response(text="answer", finish_reason="stop",
                                                 output_tokens=10, max_tokens=100),
      ("ok", False))
check("explicit length truncation", classify_response(text="partial", finish_reason="length",
                                                        output_tokens=99, max_tokens=100),
      ("truncated", True))
check("Argo cap detection despite stop", classify_response(text="partial", finish_reason="stop",
                                                            output_tokens=100, max_tokens=100),
      ("truncated", True))
check("empty cap response", classify_response(text="", finish_reason="stop",
                                               output_tokens=100, max_tokens=100),
      ("empty", True))


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = "",
                 lines: list[str] | None = None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text
        self._lines = lines or []

    def json(self) -> dict:
        return self._payload

    def read(self) -> bytes:
        return self.text.encode()

    def iter_lines(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def exercise_client(responses: list[FakeResponse], *, stream: bool = False) -> tuple[dict, int]:
    calls = []
    original_post = cc_client.httpx.post
    original_stream = cc_client.httpx.stream
    original_endpoint = cc_client.endpoint

    def fake_post(*args, **kwargs):
        calls.append((args, kwargs))
        return responses.pop(0)

    def fake_stream(*args, **kwargs):
        calls.append((args, kwargs))
        return responses.pop(0)

    try:
        cc_client.httpx.post = fake_post
        cc_client.httpx.stream = fake_stream
        cc_client.endpoint = lambda _kind: ("https://example.invalid/v1", {})
        result = cc_client.complete(
            "gemma-4-31b",
            [{"role": "user", "content": "probe"}],
            {"temperature_policy": {"sophia": 0.0}, "transport_attempts": 3,
             "max_tokens_by_model": {"gemma-4-31b": 100},
             "transport_backoff_seconds": [], "request_timeout_seconds": 1,
             "transport_by_model": {"gemma-4-31b": ("stream" if stream
                                                        else "non_stream")},
             "reasoning_effort": None, "system_prompt": None},
            sleep=lambda _seconds: None,
        )
    finally:
        cc_client.httpx.post = original_post
        cc_client.httpx.stream = original_stream
        cc_client.endpoint = original_endpoint
    return result, len(calls)


capped_result, capped_calls = exercise_client([FakeResponse(200, {
    "id": "cap", "usage": {"completion_tokens": 100},
    "choices": [{"finish_reason": "stop", "message": {"content": "partial"}}],
})])
check("successful capped generation is not retried", (capped_result["status"], capped_calls),
      ("truncated", 1))

retry_result, retry_calls = exercise_client([
    FakeResponse(503, text="busy"),
    FakeResponse(200, {"id": "ok", "usage": {"completion_tokens": 3},
                       "choices": [{"finish_reason": "stop",
                                    "message": {"content": "answer"}}]}),
])
check("retryable transport error is retried", (retry_result["status"], retry_calls,
                                                  retry_result["attempt_count"]),
      ("ok", 2, 2))

cloudflare_result, cloudflare_calls = exercise_client([
    FakeResponse(525, text="temporary TLS handshake failure"),
    FakeResponse(200, {"id": "ok", "usage": {"completion_tokens": 3},
                       "choices": [{"finish_reason": "stop",
                                    "message": {"content": "answer"}}]}),
])
check("Cloudflare upstream error is retried",
      (cloudflare_result["status"], cloudflare_calls, cloudflare_result["attempt_count"]),
      ("ok", 2, 2))

try:
    exercise_client([FakeResponse(401, text="expired credential")])
    FAIL.append("authentication failure did not halt collection")
except EndpointConfigurationError:
    pass

try:
    exercise_client([FakeResponse(410, text="deployment retired")])
    FAIL.append("retired deployment did not halt collection")
except EndpointConfigurationError:
    pass

stream_result, stream_calls = exercise_client([FakeResponse(200, lines=[
    'data: {"id":"s1","choices":[{"delta":{"content":"long "},'
    '"finish_reason":null}]}',
    'data: {"id":"s1","choices":[{"delta":{"content":"answer"},'
    '"finish_reason":"stop"}],"usage":{"prompt_tokens":4,'
    '"completion_tokens":2,"total_tokens":6}}',
    "data: [DONE]",
])], stream=True)
check("streaming response is assembled", (stream_result["status"], stream_result["answer"],
                                           stream_result["stream"], stream_calls),
      ("ok", "long answer", True, 1))

check("all-pass bootstrap", bootstrap_ci([[[1, 1, 1]], [[1, 1, 1]]],
                                          repetitions=100, seed=7),
      (1.0, 1.0))
paired_low, paired_high = paired_bootstrap_ci(
    [[([1, 0, 1], [1, 0, 1])], [([0, 1, 0], [0, 1, 0])]],
    repetitions=100, seed=7)
check("paired independent replicate CI contains zero",
      paired_low <= 0.0 <= paired_high, True)

summary = summarize(
    {("Input", "a", "s", "1"): [1, 1, 1],
     ("Input", "b", "s", "2"): [1, 0, 0],
     ("Input", "c", "s", "3"): [0, 0, 0]},
    expected_prompts={("Input", "a", "s", "1"),
                      ("Input", "b", "s", "2"),
                      ("Input", "c", "s", "3")},
    expected_generations=3,
    repetitions=100,
    seed=7,
    confidence=0.95,
    overall=False,
)
check("raw repeated-generation passes", (summary["raw_passes"], summary["raw_generations"]),
      (4, 9))
check("stability distribution", summary["pass_count_distribution"],
      {"0/3": 1, "1/3": 1, "2/3": 0, "3/3": 1})
check("mixed prompt count", summary["mixed_prompts"], 1)
check("per-generation passes",
      {key: value["passes"] for key, value in summary["per_generation"].items()},
      {"1": 2, "2": 1, "3": 1})
check("simple retry solve@k",
      {key: value["solved_prompts"]
       for key, value in summary["simple_retry_solve_at_k"].items()},
      {"1": 2, "2": 2, "3": 2})

empty_answer = {
    "experiment_id": "ccgrid_g3_dev", "model": "m", "arm": "bare",
    "sample_id": "s", "subtask": "Input preparation", "app": "gromacs",
    "system": "aurora", "generation_id": 1, "status": "empty",
    "budget_exhausted": True,
}
synthetic = no_candidate_grade(empty_answer, "ccgrid_g3_dev")
check("empty response stays denominator failure", (synthetic["pass"],
                                                     synthetic["operational_failure_class"]),
      (False, "output_budget_exhausted"))
check("no fabricated requirement violation", synthetic["requirements"], {})
check("partial capped response is operational failure",
      operational_failure_class({"status": "truncated", "budget_exhausted": True}),
      "output_budget_exhausted")

print(f"{len(FAIL)} failure(s)")
for failure in FAIL:
    print("  FAIL", failure)
sys.exit(1 if FAIL else 0)
