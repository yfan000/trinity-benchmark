#!/usr/bin/env python3
"""Consolidate prompt + answer + judge decision into one self-contained row per cell.

WHY THIS EXISTS. The three things you need in order to check a result -- the prompt a model
saw, the answer it gave, and the verdicts the judge reached -- live in three file families
keyed differently: samples on (subtask, app, system), answers and grades on that plus model.
Checking one cell later means a three-way join, and getting that join wrong is not
hypothetical: `judge/checks.py` records a cache keyed without the subtask, which fed one
subtask's extracted numbers into another subtask's arithmetic check and reported
`deterministic / satisfied` on rows it had never looked at.

So the join is done ONCE, here, and the result is self-contained: every row carries the full
prompt, the full answer, every requirement verdict with its evidence, the derived scores, and
the provenance needed to say which rubric and judge produced them. Prompts are duplicated
across the models that share them; that costs disk and buys the property that no row needs
another row to be understood.

Rerunnable and arm-discovering: an arm with no grades yet is archived with its answers and
`graded: false`, so a partial collection is visible rather than absent.

Usage:
    python tools/build_archive.py                      # every arm found on disk
    python tools/build_archive.py --arms bare,cat,rich
"""
from __future__ import annotations
import argparse, glob, hashlib, json, os, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CV = os.environ.get("TRINITY_CORPUS", "v10")
TRIN = ROOT / "data" / "corpus" / _CV
AK = ("subtask", "app", "system")


def jl(p: Path):
    return [json.loads(l) for l in p.open() if l.strip()] if p.exists() else []


def grade_files(arm: str) -> list[Path]:
    pat = str(TRIN / f"grades_{_CV}{arm}__*.jsonl")
    return sorted(Path(p) for p in glob.glob(pat))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", default="")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    arms = a.arms.split(",") if a.arms else sorted(
        {re.match(rf"samples_{_CV}(\w+)\.jsonl", p.name).group(1)
         for p in TRIN.glob(f"samples_{_CV}*.jsonl")
         if re.match(rf"samples_{_CV}(\w+)\.jsonl", p.name)})

    out = Path(a.out) if a.out else TRIN / f"archive_{_CV}.jsonl"
    g = lambda *x: subprocess.run(["git", *x], capture_output=True, text=True).stdout.strip()
    nrows = 0
    summary = {}

    with out.open("w") as fh:
        for arm in arms:
            samples = {tuple(r[k] for k in AK): r for r in jl(TRIN / f"samples_{_CV}{arm}.jsonl")}
            if not samples:
                continue
            answers = {(r["model"], *(r[k] for k in AK)): r
                       for r in jl(TRIN / f"answers_{_CV}{arm}.jsonl")}
            # every grading pass of this arm, keyed by its filename stamp
            grades: dict[tuple, list] = {}
            gf = grade_files(arm)
            for p in gf:
                stamp = p.name[len(f"grades_{_CV}{arm}__"):-len(".jsonl")]
                for r in jl(p):
                    grades.setdefault((r["model"], *(r[k] for k in AK)), []).append((stamp, r))
            for key, ans in sorted(answers.items()):
                s = samples.get(key[1:])
                if s is None:
                    continue
                gs = grades.get(key, [])
                row = {
                    "arm": arm, "model": key[0],
                    "subtask": key[1], "app": key[2], "system": key[3],
                    "domain": ans.get("domain"), "variation": s.get("variation"),
                    "prompt": s["prompt"],
                    "reference": s.get("reference"),
                    "grading_key": s.get("grading_key"),
                    "answer": ans.get("answer"),
                    "answer_error": ans.get("error") or None,
                    "run": {k: ans.get(k) for k in
                            ("prompt_tokens", "output_tokens", "total_tokens", "finish_reason",
                             "latency_s", "temperature", "max_tokens", "endpoint", "attempts")},
                    "graded": bool(gs),
                    "gradings": [{
                        "stamp": st, "judge": r.get("judge_model"), "rubric": r.get("rubric_id"),
                        "rubric_sha256": r.get("rubric_sha256"), "mode": r.get("mode"),
                        "correctness": r.get("correctness"), "completeness": r.get("completeness"),
                        "usability": r.get("usability"), "fatal_error": r.get("fatal_error"),
                        "passed": (not r.get("fatal_error")) and min(
                            r.get("correctness", 0), r.get("completeness", 0),
                            r.get("usability", 0)) >= 2,
                        "derivation": r.get("derivation"), "note": r.get("note"),
                        "requirements": r.get("requirements"),
                        "code_verdicts": r.get("code_verdicts"),
                    } for st, r in sorted(gs)],
                }
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                nrows += 1
            summary[arm] = {"samples": len(samples), "answers": len(answers),
                            "grade_passes": [p.name for p in gf]}

    man = {
        "corpus": _CV, "built": subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"],
                                               capture_output=True, text=True).stdout.strip(),
        "git_commit": g("rev-parse", "HEAD"), "git_dirty": bool(g("status", "--porcelain", "-uno")),
        "rows": nrows, "arms": summary,
        "sha256": hashlib.sha256(out.read_bytes()).hexdigest()[:16],
        "size_mb": round(out.stat().st_size / 1_048_576, 1),
        "schema": "one row per (arm, model, anchor); self-contained — prompt, answer, every "
                  "grading pass with per-requirement verdicts and evidence, plus run metadata",
    }
    (out.with_suffix(".manifest.json")).write_text(json.dumps(man, indent=1))
    print(f"{nrows} rows -> {out.name}  ({man['size_mb']} MB, sha {man['sha256']})")
    for arm, d in summary.items():
        print(f"  {arm:<6} samples={d['samples']:<4} answers={d['answers']:<4} "
              f"gradings={len(d['grade_passes'])}")
    print(f"manifest -> {out.with_suffix('.manifest.json').name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
