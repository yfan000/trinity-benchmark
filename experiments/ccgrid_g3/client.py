#!/usr/bin/env python3
"""Generation client for the CCGrid G=3 rerun.

This is deliberately separate from ``benchmark._run_base.ask_messages``. The legacy client
retries empty and length-limited completions and returns only the last attempt. That behaviour
was useful for completing old arms, but it selects away precisely the stochastic failures the
G=3 experiment is intended to measure.

Here a transport failure may be retried under a fixed policy. A successful HTTP response is
always one completed generation, including an empty or budget-exhausted response.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

import httpx

import config
from benchmark._run_base import MODELS, endpoint


# Standard transient statuses plus Cloudflare's gateway/origin 52x family.  The ALCF
# inference routes can surface a temporary upstream failure as 520/525 rather than 502/504;
# those are transport failures and must exhaust the same retry policy before a logical call is
# considered unavailable.
RETRYABLE_HTTP = {408, 409, 425, 429, 500, 502, 503, 504,
                  520, 521, 522, 523, 524, 525, 526, 527, 530}
FATAL_CONFIGURATION_HTTP = {400, 401, 403, 404, 405, 410, 422}


class EndpointConfigurationError(RuntimeError):
    """The request cannot measure the model until credentials/configuration are repaired."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def classify_response(*, text: str, finish_reason: str | None,
                      output_tokens: int | None, max_tokens: int | None) -> tuple[str, bool]:
    """Return ``(status, budget_exhausted)`` for a successful HTTP response."""
    exhausted = finish_reason == "length" or bool(
        max_tokens is not None and output_tokens is not None and output_tokens >= max_tokens
    )
    if not text:
        return "empty", exhausted
    return ("truncated" if exhausted else "ok"), exhausted


def stream_for(protocol: dict, model: str) -> bool:
    """Resolve a model's transport while retaining old protocol compatibility."""
    by_model = protocol.get("transport_by_model")
    if by_model is not None:
        mode = by_model.get(model)
        if mode not in {"non_stream", "stream"}:
            raise ValueError(f"protocol has no valid transport for {model!r}")
        return mode == "stream"
    return bool(protocol.get("stream", False))


def _stream_payload(response) -> dict:
    """Collect an OpenAI-compatible SSE response into the ordinary response shape."""
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    usage: dict = {}
    finish_reason = None
    response_id = None
    for line in response.iter_lines():
        if isinstance(line, bytes):
            line = line.decode(errors="replace")
        if not line.startswith("data: "):
            continue
        encoded = line[6:].strip()
        if encoded == "[DONE]":
            break
        try:
            chunk = json.loads(encoded)
        except json.JSONDecodeError:
            continue
        response_id = chunk.get("id") or response_id
        if chunk.get("usage"):
            usage = chunk["usage"]
        choice = (chunk.get("choices") or [{}])[0]
        delta = choice.get("delta") or choice.get("message") or {}
        content = delta.get("content")
        reasoning = delta.get("reasoning_content")
        if isinstance(content, str):
            content_parts.append(content)
        if isinstance(reasoning, str):
            reasoning_parts.append(reasoning)
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
    return {
        "id": response_id,
        "usage": usage,
        "choices": [{
            "finish_reason": finish_reason,
            "message": {"content": "".join(content_parts),
                        "reasoning_content": "".join(reasoning_parts)},
        }],
    }


def complete(model: str, messages: list[dict[str, str]], protocol: dict,
             *, sleep=time.sleep) -> dict[str, Any]:
    """Execute one logical generation and retain every transport attempt.

    The return object is ready to merge into an answer row. It never raises for an endpoint
    failure; exhausting the declared transport policy produces ``status=endpoint_error``.
    Configuration/programming errors still raise before a request is made.
    """
    if model not in MODELS:
        raise ValueError(f"unknown model {model!r}; have {sorted(MODELS)}")
    kind, full_model = MODELS[model]
    url, headers = endpoint(kind)
    configured_budgets = protocol.get("max_tokens_by_model") or {}
    if model not in configured_budgets:
        raise ValueError(f"protocol has no fixed output budget for {model!r}")
    max_tokens = configured_budgets[model]
    temperature = (protocol.get("temperature_policy") or {}).get(kind)
    max_attempts = int(protocol.get("transport_attempts", 3))
    backoff = list(protocol.get("transport_backoff_seconds") or [0, 5, 10])
    use_stream = stream_for(protocol, model)
    timeout = float(protocol.get("stream_request_timeout_seconds", 1800)
                    if use_stream else protocol.get("request_timeout_seconds", 600))

    body: dict[str, Any] = {"model": full_model, "messages": messages,
                            "stream": use_stream}
    if use_stream:
        body["stream_options"] = {"include_usage": True}
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if kind == "argo":
        body["user"] = config.ARGO_USER
    elif temperature is not None:
        body["temperature"] = temperature

    attempts: list[dict[str, Any]] = []
    logical_start = time.perf_counter()
    last_error = "transport attempts exhausted"
    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            delay = backoff[min(attempt - 1, len(backoff) - 1)] if backoff else 0
            if delay:
                sleep(delay)
        started_at = utc_now()
        t0 = time.perf_counter()
        try:
            request_url = url.rstrip("/") + "/chat/completions"
            request_headers = {**headers, "Content-Type": "application/json"}
            if use_stream:
                with httpx.stream("POST", request_url, headers=request_headers,
                                  json=body, timeout=timeout) as response:
                    response_status = response.status_code
                    if response_status == 200:
                        payload = _stream_payload(response)
                        response_error = ""
                    else:
                        raw_error = response.read()
                        response_error = raw_error.decode(errors="replace") \
                            if isinstance(raw_error, bytes) else str(raw_error)
            else:
                response = httpx.post(request_url, headers=request_headers, json=body,
                                      timeout=timeout)
                response_status = response.status_code
                response_error = response.text
                payload = response.json() if response_status == 200 else {}
            elapsed = round(time.perf_counter() - t0, 3)
            attempt_row: dict[str, Any] = {
                "attempt": attempt,
                "started_at": started_at,
                "latency_s": elapsed,
                "http_status": response_status,
                "retryable": response_status in RETRYABLE_HTTP,
                "error": "",
            }
            if response_status != 200:
                last_error = f"HTTP {response_status}: {response_error[:240]}"
                attempt_row["error"] = last_error
                attempts.append(attempt_row)
                if response_status in FATAL_CONFIGURATION_HTTP:
                    raise EndpointConfigurationError(
                        f"{model} via {kind} cannot run: {last_error}")
                if response_status in RETRYABLE_HTTP and attempt < max_attempts:
                    continue
                break

            usage = payload.get("usage") or {}
            choice = (payload.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            content = message.get("content") or ""
            reasoning = message.get("reasoning_content") or ""
            text = (content or reasoning).strip()
            response_field = "content" if content else ("reasoning_content" if reasoning else None)
            finish_reason = choice.get("finish_reason")
            output_tokens = usage.get("completion_tokens")
            status, exhausted = classify_response(
                text=text,
                finish_reason=finish_reason,
                output_tokens=output_tokens,
                max_tokens=max_tokens,
            )
            attempts.append(attempt_row)
            return {
                "status": status,
                "answer": text,
                "error": "" if text else "empty generation",
                "response_present": bool(text),
                "budget_exhausted": exhausted,
                "response_field": response_field,
                "response_id": payload.get("id"),
                "endpoint": kind,
                "model_id": full_model,
                "max_tokens": max_tokens,
                "temperature": body.get("temperature"),
                "reasoning_effort": protocol.get("reasoning_effort"),
                "system_prompt": protocol.get("system_prompt"),
                "stream": body["stream"],
                "finish_reason": finish_reason,
                "prompt_tokens": usage.get("prompt_tokens"),
                "output_tokens": output_tokens,
                "total_tokens": usage.get("total_tokens"),
                "attempt_count": attempt,
                "attempt_log": attempts,
                "latency_s": round(time.perf_counter() - logical_start, 3),
                "completed_at": utc_now(),
            }
        except EndpointConfigurationError:
            raise
        except Exception as exc:  # transport/JSON errors are part of the operational record
            elapsed = round(time.perf_counter() - t0, 3)
            last_error = f"{type(exc).__name__}: {str(exc)[:240]}"
            attempts.append({
                "attempt": attempt,
                "started_at": started_at,
                "latency_s": elapsed,
                "http_status": None,
                "retryable": True,
                "error": last_error,
            })
            if attempt < max_attempts:
                continue

    return {
        "status": "endpoint_error",
        "answer": "",
        "error": last_error,
        "response_present": False,
        "budget_exhausted": False,
        "response_field": None,
        "response_id": None,
        "endpoint": kind,
        "model_id": full_model,
        "max_tokens": max_tokens,
        "temperature": body.get("temperature"),
        "reasoning_effort": protocol.get("reasoning_effort"),
        "system_prompt": protocol.get("system_prompt"),
        "stream": body["stream"],
        "finish_reason": None,
        "prompt_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "attempt_count": len(attempts),
        "attempt_log": attempts,
        "latency_s": round(time.perf_counter() - logical_start, 3),
        "completed_at": utc_now(),
    }
