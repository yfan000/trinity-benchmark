"""Benchmark configuration: models, endpoint, auth."""
from __future__ import annotations
import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env by walking UP from this file, taking the first hit.
#
# This was a single hardcoded `parent.parent.parent / ".env"`, which resolves to the directory
# ABOVE the checkout's parent -- /Users/fany/Desktop/.env on this machine, while the real file
# sits one level lower at /Users/fany/Desktop/cluade_test/.env. load_dotenv() on a missing path
# is a silent no-op, so ALCF_INFERENCE_TOKEN stayed "" and every inference call went out as
# `Authorization: Bearer ` with nothing after it. That surfaces as
# `LocalProtocolError: Illegal header value b'Bearer '` once per answer, and the runner records
# no answer for a failed call -- so a whole arm comes back as an empty file rather than as an
# auth error. Two arms (80 answers) were lost that way before anyone looked at the log.
#
# ARGO_USER hid the breakage: it falls back to $USER, so Argo-routed calls kept working while
# every Sophia/Minerva-routed one failed. Walking up finds the file wherever the checkout sits.
for _cand in (Path(__file__).resolve().parent, *Path(__file__).resolve().parents):
    if (_cand / ".env").is_file():
        load_dotenv(_cand / ".env")
        break

_DEFAULT_SOPHIA_URL = "https://inference-api.alcf.anl.gov/resource_server/sophia/vllm/v1"
SOPHIA_URL = os.getenv("VLLM_ENDPOINT", _DEFAULT_SOPHIA_URL)
_STATIC_ALCF_TOKEN = os.getenv("ALCF_INFERENCE_TOKEN", "")


def alcf_token() -> str:
    """A FRESH inference token per call, minted by alcf-tokens; the .env value is a fallback.

    `ALCF_INFERENCE_TOKEN` in .env is a snapshot that goes stale. On 2026-10-22 the stored
    value returned `401 {"code": "unauthorized", "message": "Token is either not active or
    invalid"}` while `get_access_token(ServiceName.inference)` returned a working token for
    the same account on the same request -- so five of thirteen models looked unreachable
    when only the constant was dead. alcf-tokens handles the refresh, which is the whole
    point of it; freezing its output at import throws that away.
    """
    try:
        from alcf_tokens.auth import get_access_token, ServiceName
        return get_access_token(ServiceName.inference) or _STATIC_ALCF_TOKEN
    except Exception:
        return _STATIC_ALCF_TOKEN


# Back-compat for anything still reading the constant. Prefer alcf_token().
ALCF_TOKEN = _STATIC_ALCF_TOKEN

# Argo — ANL's gateway to closed-source commercial models (OpenAI/Anthropic/Google).
# OpenAI-compatible chat/completions, same SSE streaming shape as Sophia's vLLM endpoint.
# Auth is your ANL username, not a secret token (confirmed against the live endpoint).
_DEFAULT_ARGO_URL = "https://apps.inside.anl.gov/argoapi/v1"
ARGO_URL = os.getenv("ARGO_URL", _DEFAULT_ARGO_URL)
ARGO_USER = os.getenv("ARGO_USER", os.getenv("USER", ""))

# judge.py reaches Opus 5 by pointing the Anthropic SDK at Argo's Anthropic-shaped bridge.
# It lives in the shell environment rather than .env, so the pipeline runs on this machine and
# fails on a clean checkout with no error that names the cause. Surfaced here so it is at
# least discoverable, and so a missing value is reported rather than guessed at.
ANTHROPIC_BASE_URL = os.getenv("ANTHROPIC_BASE_URL", "")


def argo_auth() -> tuple[dict, dict]:
    """(headers, body_extras) for an Argo call — the single definition.

    Three call sites had drifted apart: client.py and probe_tools.py sent
    `Authorization: Bearer $ARGO_USER`, while trinity_run.ask() sent no header and put the
    username in the body's `user` field. Both reach the endpoint, which is why the divergence
    survived, but it means a change to how Argo identifies callers has to be made in three
    places and one of them will be missed. Send both forms: the header is what client.py has
    always used, the body field is what the Trinity runs were actually measured with.
    """
    if not ARGO_USER:
        raise RuntimeError(
            "ARGO_USER is unset and $USER is empty. Argo identifies callers by ANL username; "
            "without it requests fail in ways that look like the model returning nothing.")
    return ({"Authorization": f"Bearer {ARGO_USER}", "Content-Type": "application/json"},
            {"user": ARGO_USER})

# Minerva — ALCF's NVIDIA B200 inference cluster. The frozen v10 models were served here, but
# both unchanged model IDs now resolve on Tara instead. Keep the historical URL explicit so
# archived runs retain their serving provenance.
_DEFAULT_MINERVA_URL = "https://inference-api.alcf.anl.gov/resource_server/minerva/api/v1"
MINERVA_URL = os.getenv("MINERVA_ENDPOINT", _DEFAULT_MINERVA_URL)
MINERVA_MODELS = []

# ALCF retired Inkling-BF16's Minerva deployment and returned this Tara deployment as its
# exact replacement location on 2026-12-04. The model ID is unchanged; only the serving
# cluster moved. Tara uses the same OpenAI-compatible API and Globus bearer token.
_DEFAULT_TARA_URL = "https://inference-api.alcf.anl.gov/resource_server/tara/api/v1"
TARA_URL = os.getenv("TARA_ENDPOINT", _DEFAULT_TARA_URL)
TARA_MODELS = [
    "nemotron-3-ultra",
    "inkling-bf16",
]

# Closed-source models available via Argo, picked to span provider x capability tier.
# IDs are Argo's own "internal_id" strings (verified via GET /v1/models), not display names.
ARGO_MODELS = [
    "claudesonnet5",
    # Claude Opus 5 and 4.8. 4.8 was run first only because it was the sole Opus in this
    # list; probing Argo afterwards found claudeopus5 on the roster (claudeopus55,
    # claudesonnet55 and claudefable51 all return "Invalid model"). Sonnet 5 is a
    # current-generation model, so Opus 5 is its peer and 4.8 is a generation behind --
    # keep both, and do not compare 4.8 against Sonnet 5 as a family claim.
    "claudeopus5",
    "claudeopus48",
    "claudehaiku45",
    "gpt56terra",
    # The other two GPT-5.6 variants. Live on the roster (GET /v1/models: "GPT-5.6 Sol",
    # "GPT-5.6 Luna"); gpt56sol is also the grading judge, so answers from it are self-graded
    # and must be reported as such.
    "gpt56sol",
    "gpt56luna",
    "gpt5",
    "gpt41nano",
    "gpto3",
    "gemini25pro",
    "gemini35flash",
    # The rest of the Gemini roster, for a weak-to-strong ladder within one family.
    "gemini25flash",
    "gemini31flashlite",
]

# Models currently confirmed working on Sophia (503s excluded at runtime)
CANDIDATE_MODELS = [
    "meta-llama/Llama-4-Scout-17B-16E-Instruct",
    "meta-llama/Llama-4-Maverick-17B-128E-Instruct",
    "meta-llama/Meta-Llama-3.1-405B-Instruct",
    "meta-llama/Meta-Llama-3.1-70B-Instruct",
    "meta-llama/Meta-Llama-3.1-8B-Instruct",
    "meta-llama/Llama-3.3-70B-Instruct",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "mistralai/Mixtral-8x22B-Instruct-v0.1",
    "mistralai/Mistral-Large-Instruct-2407",
    "mistralai/Devstral-2-123B-Instruct-2512",
    "google/gemma-3-27b-it",
    "google/gemma-4-26B-A4B-it",
    "google/gemma-4-31B-it",
    "google/gemma-4-E4B-it",
    "argonne/AuroraGPT-DPO-UFB-0225",
    "argonne/AuroraGPT-IT-v4-0125",
    "argonne/AuroraGPT-Tulu3-SFT-0125",
    "allenai/Llama-3.1-Tulu-3-405B",
    "AstroMLab/AstroSage-70B-20251009",
    "nvidia/nemotron-3-super-120b",
]

# Short display name for plots
def short_name(model: str) -> str:
    return model.split("/")[-1]

# Models observed emitting a chain-of-thought preamble before (or instead of) a direct
# answer. On short-budget prompts (MCQ letter/short-numeric benchmarks), that preamble
# consumes max_tokens before the model ever reaches the answer, producing a truncated
# fragment like "We need to compute..." rather than a wrong answer — the model isn't
# failing the question, it never got to answer it. Confirmed directly on gpt-oss-120b/20b
# and Llama-4-Maverick this session (see BENCHMARK_REPORT.md finding 2); Llama-4-Scout is
# included on the strength of the same behavior documented in the original ALCF paper
# (paper/paper.tex, Section 5.2) even though it wasn't live to re-confirm this session.
REASONING_MODELS = {
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "meta-llama/Llama-4-Maverick-17B-128E-Instruct",
    "meta-llama/Llama-4-Scout-17B-16E-Instruct",
    # Argo (closed-source) models — empirically tested at max_tokens=16 on MMLU: these 7
    # returned mostly/entirely empty responses (silent, no error), while claudehaiku45 and
    # gpt41nano answered normally with no empty responses — consistent with "thinking"/
    # reasoning mode being on by default for the flagship tier and off for the cheap tier.
    "claudesonnet5",
    # Opus 5 runs adaptive thinking by default and it cannot be disabled, so it needs the
    # reasoning budget: measured 27 completion tokens for "Reply with exactly: OK" against
    # Opus 4.8's 4 on the identical request.
    "claudeopus5",
    "claudeopus48",
    "gpt5",
    "gpto3",
    "gpt56terra",
    # Classified with their sibling rather than from a probe: at max_tokens=16 all three
    # GPT-5.6 variants answered "2+2" correctly, including gpt56terra, which this list
    # already calls a reasoning model -- so that probe does not discriminate at this size.
    # Treating them like terra is both consistent and the safe direction, since the failure
    # being avoided is an empty generation from an exhausted budget.
    "gpt56sol",
    "gpt56luna",
    "gemini25pro",
    "gemini35flash",
    # Classified with their family rather than from a probe. The 2+2-at-max_tokens=16 test
    # does not discriminate at this tier (gpt56terra passes it and is still a reasoning
    # model), and the failure being avoided -- an exhausted budget emitting nothing, which
    # cost claudesonnet5 five cells -- only ever argues for the larger budget.
    "gemini25flash",
    "gemini31flashlite",
    # Minerva models — both emit a visible chain-of-thought preamble before the final
    # answer (confirmed live: inkling-bf16 got cut off mid-reasoning at max_tokens=32
    # with an empty final `text`; nemotron-3-ultra answered correctly at 32 but also
    # emits reasoning content, so the same floor is applied for harder questions).
    "nemotron-3-ultra",
    "inkling-bf16",
}


def resolve_max_tokens(model: str, default_max_tokens: int, reasoning_min: int = 1024) -> int:
    """Give REASONING_MODELS a floor high enough to get through their CoT preamble on
    short-budget benchmarks, while leaving every other model's (usually deliberately
    small, for speed/cost) max_tokens untouched."""
    if model in REASONING_MODELS:
        return max(default_max_tokens, reasoning_min)
    return default_max_tokens
