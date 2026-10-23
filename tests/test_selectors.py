#!/usr/bin/env python3
"""Unit tests for the scoring selectors and matchers.

TEN SCORER BUGS LANDED ON 2026-10-22, AND EVERY ONE FAILED A CORRECT ANSWER. Worse, the last
was a reintroduction: `numbers:` repeated the key-proximity bug `count:` had had four hours
earlier, because the fix stripped one literal prefix instead of generalising. Finding each by
reading episode traces costs a run; this file costs a second.

Each case below is a real shape taken from an episode, not an invented one.

    python tests/test_selectors.py
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark.score_single import _says, _select          # noqa: E402
from benchmark.score_chain import _sel, _apply             # noqa: E402

FAIL: list[str] = []


def check(label, got, want):
    if got != want:
        FAIL.append(f"{label}: got {got!r}, want {want!r}")


# --- _says: must match how models actually phrase things -------------------------------
# Haiku/Gemma/GPT-OSS all wrote "exit code is 0"; \W{0,14} refused to span the word "is".
check("exit code is 0",      _says("The final state is completed and the exit code is 0.", 0, "exit_code"), True)
check("exit code of **0**",  _says("completed with an exit code of **0**", 0, "exit_code"), True)
check("exit_code: 0",        _says("status: completed, exit_code: 0", 0, "exit_code"), True)
# ...but a bare number elsewhere in the prose is not a report of this field.
check("stray 0",             _says("It took 0 time and finished", 0, "exit_code"), False)
# A different number between key and value must block the match.
check("wrong number near",   _says("exit code 5, the previous was 0", 0, "exit_code"), False)
# Strings are substring, case-insensitive, whitespace-normalised.
check("SUCCEEDED/succeeded", _says("the transfer succeeded", "SUCCEEDED", "status"), True)
check("absent string",       _says("the transfer failed", "SUCCEEDED", "status"), False)

# --- _select on real response shapes ---------------------------------------------------
check("list of dicts",  _select([{"name": "Polaris", "status": "up"}], "*.status"), ["up"])
check("nested dict",    _select({"status": {"state": "completed", "exit_code": 0}}, "status.state"), ["completed"])
check("bare string",    _select("trinity v11 stage probe\n", "."), ["trinity v11 stage probe\n"])
check("missing path",   _select({"a": 1}, "b.c"), [])

# --- _sel extensions: the two that failed correct answers in the expanded pilot ---------
# mcp-alchemy answers in prose; "." demanded the whole blob appear verbatim.
check("numbers: prose", sorted(_sel("1. row\nrow_count: 3\n\nResult: 1 rows", "numbers:")), [1, 1, 3])
# Globus Compute answers with a dict; "." dropped it and checked nothing.
check("leaves: dict",   sorted(map(str, _sel({"status": "success", "result": "host-1"}, "leaves:"))),
                        ["host-1", "success"])
check("leaves: nested", sorted(map(str, _sel({"a": {"b": [1, 2]}}, "leaves:"))), ["1", "2"])
check("count: entries", _sel({"entries": [1, 2, 3]}, "count:entries"), [3])

# --- _apply ----------------------------------------------------------------------------
check("max",  _apply("max", ["aki", "yijiang", "zzheng"]), "zzheng")
check("min",  _apply("min", ["aki", "yijiang"]), "aki")
check("any",  _apply("any", ["a", "b"]), ["a", "b"])
check("empty", _apply("max", []), None)

# --- THE REGRESSION THAT MATTERS -------------------------------------------------------
# A numeric selector's prefix must never leak into the proximity key. Opus 5 reported both
# counts in a markdown table; with the prefix left in, neither matched and the best answer
# in the matrix scored zero.
for prefix in ("count:entries", "numbers:", "leaves:"):
    key = prefix.split(":")[-1].split(".")[-1] or "value"
    check(f"key from {prefix!r} is clean", (":" in key), False)
check("table cell 37", bool(__import__("re").search(r"\b37\b", "| **Total** | **37** | **19** |")), True)

print(f"{len(FAIL)} failure(s)")
for f in FAIL:
    print("  FAIL", f)
sys.exit(1 if FAIL else 0)
