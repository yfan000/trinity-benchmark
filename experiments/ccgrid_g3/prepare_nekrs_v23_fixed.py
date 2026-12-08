#!/usr/bin/env python3
"""Create a second, source-verified repair of the held-out NekRS v23 item.

The first repair correctly stopped treating ``.map`` as hand-authored, but it retained a
worked example and reference containing syntax from a different NekRS release.  This script
starts from that preserved repair and changes only ``trin::038``.  The v23 section list,
worked example, and reference below were checked against the v23.0 tag's ``parHelp.txt``,
``src/setup/parReader.cpp``, and shipped examples.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "data/corpus/v10_nekrs_fixed"
OUTPUT = ROOT / "data/corpus/v10_nekrs_v23_fixed"
SAMPLE_ID = "trin::038"
ARMS = {
    "bare": "samples_v10bare_ho.jsonl",
    "cat": "samples_v10cat_ho.jsonl",
    "rich": "samples_v10rich_ho.jsonl",
}

OLD_SECTIONS = """Complete set of sections in NekRS v23 — Apart from any section declared with `userSections = NAME`, which permits `[NAME]`, a section not in this list does not exist: [OCCA], [GENERAL], [NEKNEK], [PROBLEMTYPE], [MESH], [PRESSURE], [VELOCITY], [SCALAR], [CVODE], [SCALAR <name>], [<field> BOOMERAMG], [ELLIPTIC <field>], [AMGX], [BOOMERAMG], [SCALAR01], [SCALAR02], [TEMPERATURE]. Include ONLY the sections this case requires; the list is permitted syntax, not a list of required sections."""

V23_SECTIONS = """Complete set of documented NekRS v23 sections: [OCCA], [GENERAL], [NEKNEK], [PROBLEMTYPE], [MESH], [PRESSURE], [VELOCITY], [TEMPERATURE], [SCALAR] and numbered [SCALARnn] sections, [BOOMERAMG], [AMGX], [CVODE], and [CASEDATA]. Include ONLY the sections this case requires; the list is permitted syntax, not a list of required sections. Keys inside [CASEDATA] are case-specific values read explicitly by the UDF, not NekRS configuration keywords."""

V23_WORKED_EXAMPLE = r'''## WORKED EXAMPLE
Provided ONLY to illustrate structural organisation. It is not an authoritative keyword list, and its values describe a different system.
The following is the channel example shipped with the NekRS v23.0 tag. It demonstrates block names, keyword spellings, and the v23 UDF API only. Its numerical values, geometry, and case-specific code describe a different problem and must not be carried over.

```
# ===== channel.par =====
# source: Nek5000/nekRS v23.0, examples/channel/channel.par

[GENERAL]
polynomialOrder = 7
#startFrom = "restart.fld"
numSteps = 100
dt = 1e-03
timeStepper = tombo2
writeInterval = 0

[PROBLEMTYPE]
equation = Stokes+variableViscosity

[PRESSURE]
residualTol = 1e-08

[VELOCITY]
boundaryTypeMap = sym
residualTol = 1e-12
density = 1.0
viscosity = 0.1

[CASEDATA]
p_rot = 0.7853981633974483

# ===== channel.udf =====
# source: Nek5000/nekRS v23.0, examples/channel/channel.udf

#include "udf.hpp"

static occa::memory o_nekFU;
static occa::memory o_nekMue;
static dfloat P_ROT;

#ifdef __okl__
#include "channel.oudf"
#endif

void userf(nrs_t *nrs, dfloat time, occa::memory o_U, occa::memory o_FU)
{
  o_FU.copyFrom(o_nekFU, nrs->NVfields * nrs->fieldOffset * sizeof(dfloat));
}

void UDF_Setup0(MPI_Comm comm, setupAide &options)
{
  platform->par->extract("casedata", "p_rot", P_ROT);
}

void UDF_Setup(nrs_t *nrs)
{
  udf.uEqnSource = &userf;
}

void UDF_ExecuteStep(nrs_t *nrs, dfloat time, int tstep)
{
  if (nrs->isOutputStep) {
    nek::ocopyToNek(time, tstep);
    nek::userchk();
  }
}
```
'''

V23_REFERENCE = r'''## Reference Answer

This is one valid periodic-pipe construction using the NekRS v23 API. The mesh geometry,
time step, forcing strategy, and equivalent boundary-condition aliases are free choices when
they are internally consistent with the requested workload.

### Files to write (3 hand-authored files)

#### `pipe.par`
```ini
[GENERAL]
polynomialOrder = 7
numSteps = 20000
dt = 6.0e-3
timeStepper = tombo2
writeInterval = 10000

[PROBLEMTYPE]
equation = navierStokes

[PRESSURE]
residualTol = 1e-4

[VELOCITY]
boundaryTypeMap = wall
density = 1.0
viscosity = -19000
residualTol = 1e-6

[CASEDATA]
Re_tau = 550
zLength = 6
```
- `polynomialOrder` and `numSteps` encode the stated discretisation and duration. The
  periodic-pipe viscosity and forcing convention follows the v23 turbulent-pipe example;
  the 32,000-element count is carried by the external mesh rather than invented in the deck.

#### `pipe.udf`
```cpp
#include "udf.hpp"
#include "plugins/tavg.hpp"

static dfloat Re_tau;
static dfloat zLength;

void userf(nrs_t *nrs, dfloat time, occa::memory o_U, occa::memory o_FU)
{
  mesh_t *mesh = nrs->meshV;
  dfloat mue, rho;
  platform->options.getArgs("VISCOSITY", mue);
  platform->options.getArgs("DENSITY", rho);
  const dfloat Re_b = rho / mue;
  const dfloat dpdz = 4 * (2 * Re_tau / Re_b) * (2 * Re_tau / Re_b);
  occa::memory o_FUz = o_FU + 2 * nrs->fieldOffset * sizeof(dfloat);
  platform->linAlg->fill(mesh->Nlocal, dpdz, o_FUz);
}

void UDF_Setup0(MPI_Comm comm, setupAide &options)
{
  platform->par->extract("casedata", "re_tau", Re_tau);
  platform->par->extract("casedata", "zlength", zLength);
}

void UDF_Setup(nrs_t *nrs)
{
  udf.uEqnSource = &userf;
  tavg::setup(nrs);
}

void UDF_ExecuteStep(nrs_t *nrs, dfloat time, int tstep)
{
  if (tstep > 10000) {
    tavg::run(time);
    if (nrs->isOutputStep) tavg::outfld();
  }
}
```
- The v23 host-side hooks apply the periodic-pipe forcing and call NekRS's time-averaging
  plugin only for steps 10,001 through 20,000.

#### `pipe.oudf`
```c
// No user-defined device boundary kernel is needed for this periodic wall-only case.
```
- NekRS v23 still expects the case `.oudf`; this complete file is intentionally empty of
  kernels because the periodic wall boundary uses a built-in boundary type.

### External or generated files that must not be hand-written
- **`pipe.re2`** contains the coordinates and connectivity for the requested 32,000 spectral
  elements. It must be supplied by a mesh generator or converter.
- **`pipe.map`** is generated from that mesh for the selected MPI-rank count; its records
  depend on the mesh and run layout and are not fabricated here.

### Runtime-produced outputs (do not create)
- `*.fld`, `*.log`, and `*.his` are produced by the solver at runtime.
'''


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open() if line.strip()]


def repair_prompt(prompt: str, arm: str) -> str:
    out = prompt
    if arm in {"cat", "rich"}:
        if out.count(OLD_SECTIONS) != 1:
            raise ValueError(f"{arm}: expected first-repair section contract exactly once")
        out = out.replace(OLD_SECTIONS, V23_SECTIONS, 1)
    if arm == "rich":
        out, count = re.subn(
            r"## WORKED EXAMPLE\n.*?(?=\n## System context)",
            V23_WORKED_EXAMPLE.rstrip(),
            out,
            count=1,
            flags=re.S,
        )
        if count != 1:
            raise ValueError("rich: expected one worked-example block")
    return out


def validate(row: dict, arm: str) -> None:
    prompt, reference = row["prompt"], row["reference"]
    assert "Files to write (3 hand-authored files)" in reference
    assert "equation = navierStokes" in reference
    assert "equation = incompNS" not in reference
    assert "checkpointInterval" not in reference
    assert "[FLUID VELOCITY]" not in reference
    assert "[FLUID PRESSURE]" not in reference
    assert "pipe.map`** is generated" in reference
    if arm in {"cat", "rich"}:
        assert V23_SECTIONS in prompt
        assert "userSections = NAME" not in prompt
        assert "[ELLIPTIC <field>]" not in prompt
    if arm == "rich":
        assert "writeInterval = 0" in prompt
        assert "void UDF_Setup(nrs_t *nrs)" in prompt
        assert "static deviceMemory" not in prompt
        assert "checkpointInterval = 0" not in prompt


def main() -> int:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    summary = {}
    for arm, filename in ARMS.items():
        rows = read_jsonl(SOURCE / filename)
        repaired = []
        changed = 0
        for row in rows:
            out = dict(row)
            if row.get("sample_id") == SAMPLE_ID:
                out["prompt"] = repair_prompt(row["prompt"], arm)
                out["reference"] = V23_REFERENCE
                out["arm_sha"] = f"nekrs-v23-fixed-v2-{arm}"
                validate(out, arm)
                changed += out != row
            repaired.append(out)
        destination = OUTPUT / filename
        destination.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in repaired)
        )
        summary[arm] = {"rows": len(rows), "changed": changed, "path": str(destination)}
    (OUTPUT / "repair_manifest.json").write_text(json.dumps({
        "sample_id": SAMPLE_ID,
        "source": str(SOURCE.relative_to(ROOT)),
        "basis": [
            "Nek5000/nekRS v23.0 doc/parHelp.txt",
            "Nek5000/nekRS v23.0 src/setup/parReader.cpp",
            "Nek5000/nekRS v23.0 shipped examples/channel and examples/turbPipePeriodic",
        ],
        "arms": summary,
    }, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
