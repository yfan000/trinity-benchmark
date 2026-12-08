#!/usr/bin/env python3
"""Create a versioned v10 corpus with the held-out NekRS prompt repaired.

Only ``trin::038`` changes.  The repair removes the generated ``.map`` file from the
hand-authored deliverables and makes the prompt, worked example, and reference consistently
use the NekRS v23 section vocabulary declared by the task.  The original v10 files are never
modified.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "data/corpus/v10"
OUTPUT = ROOT / "data/corpus/v10_nekrs_fixed"
SAMPLE_ID = "trin::038"
ARMS = {
    "bare": "samples_v10bare_ho.jsonl",
    "cat": "samples_v10cat_ho.jsonl",
    "rich": "samples_v10rich_ho.jsonl",
}

OLD_FILES = """WRITE these 4 files, one fenced code block each, filenames are yours to choose:
- `.par` — solver configuration (time-stepping, polynomial order, boundary conditions, statistics windows)
- `.udf` — C++ user-defined functions called by the solver at setup and each step
- `.oudf` — OKL (OCCA kernel language) device functions and boundary condition kernels
- `.map` — element-to-rank partition map

DO NOT write contents for:
- `.re2` — bulk mesh coordinate/connectivity data; it is produced by a mesh preprocessor (e.g., `nekrs --setup casename.par --re2 ...` or `exo2nek` / `rea2nek`), not written by hand. Provide the appropriate generation command instead.
- `*.fld`, `*.log`, `*.his` — produced at runtime by the solver.
"""

NEW_FILES = """WRITE these 3 hand-authored files, one fenced code block each, filenames are yours to choose:
- `.par` — solver configuration (time-stepping, polynomial order, boundary conditions, statistics windows)
- `.udf` — C++ user-defined functions called by the solver at setup and each step
- `.oudf` — OKL (OCCA kernel language) device functions and boundary condition kernels

DO NOT write contents for these external or generated dependencies:
- `.re2` — bulk mesh coordinate/connectivity data produced by a mesh preprocessor (for example, `exo2nek` or `rea2nek`). Identify the required mesh as an external input and, if appropriate, give a generation command.
- `.map` — element-to-rank partition data generated from the `.re2` mesh for the chosen MPI-rank count by NekRS's partitioning workflow. Identify it as generated; do not fabricate or hand-author its records.
- `*.fld`, `*.log`, `*.his` — produced at runtime by the solver.
"""

OLD_SECTIONS = """Complete set of sections this format defines — Apart from any section you declare yourself with `userSections = NAME`, which is legal and then permits `[NAME]`, there are NO others and a section not in this list does not exist: [OCCA], [GENERAL], [NEKNEK], [PROBLEMTYPE], [MESH], [SCALAR], [CVODE], [SCALAR <name>], [<field> BOOMERAMG], [ELLIPTIC <field>], [AMGX], [BOOMERAMG], [SCALAR01], [SCALAR02], [TEMPERATURE], [VELOCITY]. Include ONLY the ones this case actually requires; the list is what is permitted, not what is expected."""

NEW_SECTIONS = """Complete set of sections in NekRS v23 — Apart from any section declared with `userSections = NAME`, which permits `[NAME]`, a section not in this list does not exist: [OCCA], [GENERAL], [NEKNEK], [PROBLEMTYPE], [MESH], [PRESSURE], [VELOCITY], [SCALAR], [CVODE], [SCALAR <name>], [<field> BOOMERAMG], [ELLIPTIC <field>], [AMGX], [BOOMERAMG], [SCALAR01], [SCALAR02], [TEMPERATURE]. Include ONLY the sections this case requires; the list is permitted syntax, not a list of required sections."""


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open() if line.strip()]


def repair_prompt(prompt: str, arm: str) -> str:
    out = prompt
    if arm in {"cat", "rich"}:
        if out.count(OLD_FILES) != 1 or out.count(OLD_SECTIONS) != 1:
            raise ValueError(f"{arm}: expected NekRS contract text not found exactly once")
        out = out.replace(OLD_FILES, NEW_FILES, 1)
        out = out.replace(OLD_SECTIONS, NEW_SECTIONS, 1)
    if arm == "rich":
        replacements = {
            "taken from the NekRS repository": "taken from the NekRS v23 repository",
            "Nek5000/nekRS/master/examples/channel/channel.par":
                "Nek5000/nekRS/v23.0/examples/channel/channel.par",
            "Nek5000/nekRS/master/examples/channel/channel.udf":
                "Nek5000/nekRS/v23.0/examples/channel/channel.udf",
            "[FLUID VELOCITY]": "[VELOCITY]",
            "[FLUID PRESSURE]": "[PRESSURE]",
        }
        for old, new in replacements.items():
            if old not in out:
                raise ValueError(f"rich: expected worked-example text missing: {old}")
            out = out.replace(old, new)
    return out


def repair_reference(reference: str) -> str:
    out = reference.replace(
        "### Files to write (4 hand-authored files)",
        "### Files to write (3 hand-authored files)",
        1,
    )
    out = out.replace("[FLUID VELOCITY]", "[VELOCITY]")
    out = out.replace("[FLUID PRESSURE]", "[PRESSURE]")
    out = out.replace("writeInterval = 10000\n", "")
    out, count = re.subn(
        r"\n#### `pipe\.map`\n.*?(?=\n### File that must NOT be hand-written)",
        "",
        out,
        count=1,
        flags=re.S,
    )
    if count != 1:
        raise ValueError("reference: expected pipe.map authored-file block not found")
    old_external = """### File that must NOT be hand-written
- **`pipe.re2`** — the binary mesh file containing coordinates and connectivity for 32 000 spectral elements of the pipe geometry. Generate it with:
  ```
  exo2nek pipe.exo   # if starting from an Exodus II mesh
  # or
  rea2nek pipe.rea   # if starting from a legacy Nek5000 .rea file
  ```
  Then verify with `nekrs --setup pipe.par --build-only`.
"""
    new_external = """### External or generated files that must NOT be hand-written
- **`pipe.re2`** — the binary mesh file containing coordinates and connectivity for 32 000 spectral elements of the pipe geometry. Generate it with:
  ```
  exo2nek pipe.exo   # if starting from an Exodus II mesh
  # or
  rea2nek pipe.rea   # if starting from a legacy Nek5000 .rea file
  ```
- **`pipe.map`** — the element-to-rank partition generated from `pipe.re2` for the selected MPI-rank count by the NekRS partitioning workflow. Its records depend on the generated mesh and run layout and are not supplied or fabricated here.

Verify the generated dependencies with `nekrs --setup pipe.par --build-only`.
"""
    if out.count(old_external) != 1:
        raise ValueError("reference: expected external mesh block not found")
    out = out.replace(old_external, new_external, 1)
    return out


def validate(row: dict, arm: str) -> None:
    prompt = row["prompt"]
    reference = row["reference"]
    if row["sample_id"] != SAMPLE_ID or row["app"] != "nekrs":
        raise ValueError("unexpected repaired row identity")
    if arm in {"cat", "rich"}:
        assert "WRITE these 3 hand-authored files" in prompt
        assert "- `.map` — element-to-rank partition data generated" in prompt
        assert "[PRESSURE]" in prompt and "[VELOCITY]" in prompt
    if arm == "rich":
        assert "[FLUID VELOCITY]" not in prompt
        assert "[FLUID PRESSURE]" not in prompt
        assert "nekRS/v23.0/examples/channel/channel.par" in prompt
    assert "Files to write (3 hand-authored files)" in reference
    assert "#### `pipe.map`" not in reference
    assert "**`pipe.map`**" in reference
    assert "[FLUID VELOCITY]" not in reference
    assert "[FLUID PRESSURE]" not in reference


def main() -> int:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    summary = {}
    for arm, filename in ARMS.items():
        rows = read_jsonl(SOURCE / filename)
        matches = [row for row in rows if row.get("sample_id") == SAMPLE_ID]
        if len(matches) != 1:
            raise ValueError(f"{arm}: expected one {SAMPLE_ID} row, found {len(matches)}")
        repaired = []
        for row in rows:
            out = dict(row)
            if row.get("sample_id") == SAMPLE_ID:
                out["prompt"] = repair_prompt(row["prompt"], arm)
                out["reference"] = repair_reference(row["reference"])
                out["arm_sha"] = f"nekrs-fixed-v1-{arm}"
                validate(out, arm)
            repaired.append(out)
        destination = OUTPUT / filename
        destination.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in repaired)
        )
        changed = sum(left != right for left, right in zip(rows, repaired))
        summary[arm] = {"rows": len(rows), "changed": changed, "path": str(destination)}
    (OUTPUT / "repair_manifest.json").write_text(
        json.dumps({"sample_id": SAMPLE_ID, "arms": summary}, indent=2) + "\n"
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
