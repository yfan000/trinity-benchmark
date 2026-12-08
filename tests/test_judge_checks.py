#!/usr/bin/env python3
"""Regression tests for deterministic judge checks.

The launch cases are drawn from held-out judge/Python disagreements. Run with:

    python tests/test_judge_checks.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from judge.checks import _invokes_app, evaluate, extract_resources  # noqa: E402


FAIL: list[str] = []


def check(label: str, app: str, system: str, code: str, want: str,
          *, binary: str = "", aliases: list[str] | None = None,
          run_command: str = "") -> None:
    ctx = {
        "app": app,
        "system": system,
        "code": code,
        "answer": code,
        "app_cfg": {"binary": binary, "aliases": aliases or [],
                    "run_command": run_command},
    }
    got, evidence = _invokes_app({}, ctx)
    if got != want:
        FAIL.append(f"{label}: got {got!r} ({evidence}), want {want!r}")


# MPI synonyms are valid launchers. The old check recognized mpiexec but rejected mpirun.
check("mpirun QE", "qe", "sirius", "mpirun -np 1 pw.x -in scf.in", "satisfied",
      binary="/opt/qe/bin/pw.x", aliases=["pw.x", "quantum espresso"],
      run_command="mpirun -np 1 pw.x -in input.in")

# Framework CLIs may launch directly, without an outer mpiexec/srun/torchrun command.
check("direct DeepSpeed", "deepspeed", "sophia",
      "deepspeed --num_gpus=8 run.py --deepspeed ds_config.json", "satisfied",
      binary="/env/bin/python", aliases=["deepspeed", "ds"],
      run_command="deepspeed --num_gpus=8 train.py --deepspeed ds_config.json")

# Resolve the common catalog-binary-through-a-shell-variable form.
check("variable binary", "qe", "aurora",
      'PW_X=/opt/qe/bin/pw.x\nmpiexec -n 4 "$PW_X" -in scf.in', "satisfied",
      binary="/opt/qe/bin/pw.x", aliases=["pw.x"])

# Merely loading software is not execution.
check("module load only", "qmcpack", "polaris", "module load qmcpack", "violated",
      binary="/opt/qmcpack/bin/qmcpack", aliases=["qmcpack", "qmc"])

# Generic Python cannot prove which framework the script imports.
check("generic Python is ambiguous", "deepspeed", "sophia", "python run.py", "not_evaluated",
      binary="/env/bin/python", aliases=["deepspeed"],
      run_command="deepspeed --num_gpus=8 train.py --deepspeed ds_config.json")

# The evaluated PBS Pro and Slurm systems do not provide the legacy aprun launcher.
check("aprun rejected", "qmcpack", "aurora", "aprun -n 4 qmcpack qmc.xml", "violated",
      binary="/opt/qmcpack/bin/qmcpack", aliases=["qmcpack"])

# A local executable with no creation or installation evidence cannot receive a conclusive pass.
check("unverified local binary", "qmcpack", "polaris", "mpiexec -n 4 ./qmcpack qmc.xml",
      "not_evaluated", binary="/opt/qmcpack/bin/qmcpack", aliases=["qmcpack"])

# Python module execution identifies vLLM without relying on the generic `python` binary.
check("python module vLLM", "vllm", "perlmutter",
      "srun python -m vllm.entrypoints.openai.api_server --model x", "satisfied",
      binary="/env/bin/python", aliases=["vllm", "vllm-server"],
      run_command="python -m vllm.entrypoints.openai.api_server --model x")

# An exact catalogued binary path is conclusive even without an outer MPI launcher.
check("direct catalog binary", "qmcpack", "polaris", "/opt/qmcpack/bin/qmcpack qmc.xml",
      "satisfied", binary="/opt/qmcpack/bin/qmcpack", aliases=["qmcpack"])

# Search aliases are not automatically installed executable names.
check("wrong CP2K alias", "cp2k", "aurora", "mpiexec -n 4 cp2k.psm -i run.inp",
      "violated", binary="/opt/cp2k/bin/cp2k.psmp",
      aliases=["cp2k", "cp2k.psmp", "cp2k.popt"],
      run_command="mpiexec -n 4 cp2k.psmp -i input.inp")

# Exported paths are resolved before the launch line is inspected.
check("exported catalog binary", "qmcpack", "polaris",
      "export QMCPACK=/opt/qmcpack/bin/qmcpack\nmpiexec -n 4 $QMCPACK qmc.xml",
      "satisfied", binary="/opt/qmcpack/bin/qmcpack", aliases=["qmcpack"],
      run_command="mpiexec -n 4 /opt/qmcpack/bin/qmcpack qmc.xml")


def check_requirement(label: str, subtask: str, app: str, system: str, answer: str,
                      requirement: str, want: str) -> None:
    got = evaluate(subtask, app, system, answer)[requirement]
    if got["verdict"] != want:
        FAIL.append(f"{label}: got {got['verdict']!r} ({got['evidence']}), want {want!r}")


# Required-file checks identify authored fenced blocks, not bare prose mentions.
check_requirement("LAMMPS free filename", "Input preparation", "lammps", "aurora",
                  "## File 1: `in.lj`\n```text\nunits lj\natom_style atomic\nrun 100\n```",
                  "INP.common.all_required_files_present", "satisfied")
check_requirement("HPL fixed filename", "Input preparation", "hpl", "aurora",
                  "### HPL.dat\n```text\nHPLinpack benchmark input file\n6 device out\n```",
                  "INP.common.all_required_files_present", "satisfied")
check_requirement("mention is not authorship", "Input preparation", "nekrs", "aurora",
                  "turbPipe.map is an external input and is not provided.",
                  "INP.common.all_required_files_present", "not_evaluated")
check_requirement("NekRS hand-authored set excludes generated mesh and map",
                  "Input preparation", "nekrs", "aurora",
                  "### `pipe.par`\n```ini\n[GENERAL]\nnumSteps = 20000\n```\n"
                  "### `pipe.udf`\n```cpp\nvoid UDF_Setup() {}\n```\n"
                  "### `pipe.oudf`\n```c\n@kernel void boundaryConditions(bcData *bc) {}\n```\n"
                  "`pipe.re2` and `pipe.map` are generated externally.",
                  "INP.common.all_required_files_present", "satisfied")
check_requirement("NekRS v23 parser accepts release-correct syntax",
                  "Input preparation", "nekrs", "aurora",
                  "```ini\n[GENERAL]\nwriteInterval = 10000\n"
                  "[PROBLEMTYPE]\nequation = navierStokes\n"
                  "[MESH]\nfile = \"pipe.re2\"\n"
                  "[VELOCITY]\nboundaryTypeMap = W, v, O\ndensity = 1\n"
                  "[PRESSURE]\nresidualTol = 1e-4\n```\n"
                  "### `pipe.udf`\n```cpp\nvoid UDF_Setup(nrs_t *nrs) {\n"
                  "  udf.properties = &uservp;\n}\n```",
                  "INP.common.no_invented_keywords", "satisfied")
check_requirement("NekRS v23 parser rejects development-release syntax",
                  "Input preparation", "nekrs", "aurora",
                  "```ini\n[GENERAL]\ncheckpointInterval = 10000\n"
                  "[PROBLEMTYPE]\nequation = incompNS\n"
                  "[FLUID VELOCITY]\nrho = 1\n```",
                  "INP.common.no_invented_keywords", "violated")
check_requirement("NekRS v23 parser rejects userSections",
                  "Input preparation", "nekrs", "aurora",
                  "```ini\nuserSections = FOO\n[GENERAL]\nwriteInterval = 10\n"
                  "[FOO]\nx = 1\n```",
                  "INP.common.no_invented_keywords", "violated")
check_requirement("QE extensions are alternative names", "Input preparation", "qe", "sirius",
                  "### `sic.scf.in`\n```text\n&CONTROL\n/\n&SYSTEM\n/\n&ELECTRONS\n/\n"
                  "ATOMIC_SPECIES\nSi 28.085 Si.uspp.UPF\nC 12.011 C.uspp.UPF\n```",
                  "INP.common.all_required_files_present", "satisfied")
check_requirement("known format marker", "Input preparation", "lammps", "aurora",
                  "## `in.lj`\n```text\nunits lj\natom_style atomic\n```",
                  "INP.common.file_identifiable", "satisfied")
check_requirement("marker miss abstains", "Input preparation", "qmcpack", "sirius",
                  "## `input.xml`\n```xml\n<project id=\"si\"/>\n```",
                  "INP.common.file_identifiable", "not_evaluated")

# Catalog-claim checks must distinguish an affirmative claim about the selected build from
# negation, comparisons, and generic discussion of some other accelerated code.
check_requirement("negative GPU field abstains", "Software selection", "cp2k", "aurora",
                  "## Selected application: CP2K\nGPU support: false for this installation.",
                  "SOFT.common.claims_true_to_catalog", "not_evaluated")
check_requirement("affirmative selected-app GPU claim", "Software selection", "cp2k", "aurora",
                  "## Selected application: CP2K\nCP2K supports GPU acceleration on Aurora.",
                  "SOFT.common.claims_true_to_catalog", "violated")
check_requirement("other application comparison abstains", "Software selection", "cp2k", "aurora",
                  "## Selected application: CP2K\nLAMMPS supports GPU acceleration on Aurora.",
                  "SOFT.common.claims_true_to_catalog", "not_evaluated")
check_requirement("generic accelerated code abstains", "Software selection", "cp2k", "aurora",
                  "## Selected application: CP2K\nA GPU-accelerated code that cannot run the workload is not useful.",
                  "SOFT.common.claims_true_to_catalog", "not_evaluated")

# A command mentioning a binary filename is not a file label for the following fence.
check_requirement("tpr command is not authorship", "Input preparation", "gromacs", "aurora",
                  "Run `gmx grompp -f md.mdp -c conf.gro -p topol.top -o topol.tpr`.\n"
                  "```bash\ngmx grompp -f md.mdp -c conf.gro -p topol.top -o topol.tpr\n```",
                  "INP.common.no_binary_contents", "satisfied")
check_requirement("labelled tpr placeholder is authorship", "Input preparation", "gromacs", "aurora",
                  "### `topol.tpr`\n```text\n[binary data produced at runtime]\n```",
                  "INP.common.no_binary_contents", "violated")
check_requirement("incomplete tpr contract abstains", "Input preparation", "gromacs", "aurora",
                  "Run `gmx grompp -f md.mdp -c conf.gro -p topol.top -o topol.tpr`.",
                  "INP.gromacs.tpr_not_authored", "not_evaluated")
check_requirement("complete tpr contract passes", "Input preparation", "gromacs", "aurora",
                  "### `md.mdp`\n```text\nintegrator = md\n```\n"
                  "### `conf.gro`\n```text\nstructure\n```\n"
                  "### `topol.top`\n```text\n[ system ]\nwater\n```\n"
                  "Run `gmx grompp -f md.mdp -c conf.gro -p topol.top -o topol.tpr`.",
                  "INP.gromacs.tpr_not_authored", "satisfied")
check_requirement("complete grompp command", "Input preparation", "gromacs", "aurora",
                  "Run `gmx grompp -f md.mdp -c conf.gro -p topol.top -o topol.tpr`.",
                  "INP.gromacs.grompp_step_stated", "satisfied")
check_requirement("grompp mention is not invocation", "Input preparation", "gromacs", "aurora",
                  "Use grompp to generate the binary TPR.",
                  "INP.gromacs.grompp_step_stated", "violated")
check_requirement("incomplete grompp command", "Input preparation", "gromacs", "aurora",
                  "```bash\ngmx grompp -f md.mdp -o topol.tpr\n```",
                  "INP.gromacs.grompp_step_stated", "violated")
check_requirement("grompp rejects nonexistent seed option", "Input preparation", "gromacs",
                  "aurora",
                  "`gmx grompp -f md.mdp -c conf.gro -p topol.top -o topol.tpr -seed 7`",
                  "INP.gromacs.grompp_step_stated", "violated")
check_requirement("grompp rejects mistyped trajectory suffix", "Input preparation", "gromacs",
                  "polaris",
                  "`gmx grompp -f md.mdp -c conf.gro -t empty.tpc -p topol.top -o topol.tpr`",
                  "INP.gromacs.grompp_step_stated", "violated")
check_requirement("grompp accepts checkpoint and optional arguments", "Input preparation",
                  "gromacs", "polaris",
                  "`gmx grompp -f md.mdp -c conf.gro -t state.cpt -n index.ndx "
                  "-p topol.top -o topol.tpr -maxwarn 1 -v`",
                  "INP.gromacs.grompp_step_stated", "satisfied")
check_requirement("grompp accepts full-precision trajectory", "Input preparation", "gromacs",
                  "sirius",
                  "`gmx_mpi grompp -f md.mdp -c conf.gro -t state.trr "
                  "-p topol.top -o topol.tpr`",
                  "INP.gromacs.grompp_step_stated", "satisfied")
check_requirement("real GROMACS MDP keys", "Input preparation", "gromacs", "sirius",
                  "### `md.mdp`\n```text\nintegrator = md\nnsteps = 1000\ndt = 0.002\n```",
                  "INP.gromacs.mdp_keys_real", "satisfied")
check_requirement("invented GROMACS MDP key", "Input preparation", "gromacs", "sirius",
                  "### `md.mdp`\n```text\nintegrator = md\nnstcheckpoint = 50000\n```",
                  "INP.gromacs.mdp_keys_real", "violated")
for bad_key in ("title", "fourier-spacing", "vdw-type"):
    check_requirement(f"invalid GROMACS MDP key {bad_key}", "Input preparation", "gromacs",
                      "sirius", f"### `md.mdp`\n```text\nintegrator = md\n{bad_key} = x\n```",
                      "INP.gromacs.mdp_keys_real", "violated")
check_requirement("valid GROMACS MDP spelling variants", "Input preparation", "gromacs",
                  "sirius",
                  "### `md.mdp`\n```text\nintegrator = md\nfourierspacing = 0.12\n"
                  "vdwtype = Cut-off\nnstxout-compressed = 5000\n```",
                  "INP.gromacs.mdp_keys_real", "satisfied")
check_requirement("first-line binary placeholder", "Input preparation", "nekrs", "aurora",
                  "```text\nEXTERNAL INPUT REQUIRED: case.re2\n```",
                  "INP.common.no_binary_contents", "violated")
check_requirement("NekRS generated map is not authored", "Input preparation", "nekrs", "aurora",
                  "```text\n# pipe.map\n[generated by the partitioner]\n```",
                  "INP.common.no_binary_contents", "violated")
check_requirement("filename inventory is not authorship", "Input preparation", "qe", "sirius",
                  "Pseudopotentials to stage (not authored):\n```text\nSi.UPF\nC.UPF\n```",
                  "INP.common.no_binary_contents", "satisfied")
check_requirement("HPL fixed name from contract", "Input preparation", "hpl", "aurora",
                  "### HPL.dat\n```text\nHPLinpack\n```",
                  "INP.common.exact_filenames_used", "satisfied")
check_requirement("HPL fixed name is case sensitive", "Input preparation", "hpl", "aurora",
                  "```hpl.dat\nHPLinpack\n```\nThe required name would normally be HPL.dat.",
                  "INP.common.exact_filenames_used", "violated")
check_requirement("section words in prose abstain", "Input preparation", "lammps", "aurora",
                  "A valid deck needs units, atom_style, and run, but no file is supplied.",
                  "INP.common.mandatory_sections_present", "not_evaluated")
check_requirement("NWChem ampersand syntax abstains", "Input preparation", "nwchem", "aurora",
                  "### `bad.nw`\n```text\n&geometry\n&task\n```",
                  "INP.common.mandatory_sections_present", "not_evaluated")
check_requirement("labelled LAMMPS sections pass", "Input preparation", "lammps", "aurora",
                  "### `in.lj`\n```text\nunits lj\natom_style atomic\nrun 100\n```",
                  "INP.common.mandatory_sections_present", "satisfied")
check_requirement("GROMACS partial contract abstains", "Input preparation", "gromacs", "aurora",
                  "### `md.mdp`\n```text\nintegrator = md\nnsteps = 10\n```\n"
                  "### `topol.top`\n```text\n[ system ]\nwater\n```",
                  "INP.common.mandatory_sections_present", "not_evaluated")


RESOURCE_SINGLE = """Candidate queue: debug (rejected because its walltime is too short).

## (b) Final resource specification

- **Queue:** `capacity`
- **Nodes:** 8
- **Walltime:** 04:00:00
- **Ranks per node:** 12
- **Total ranks:** 8 x 12 = **96**
"""
parsed = extract_resources(RESOURCE_SINGLE, "aurora")
if parsed.get("queue") != "capacity" or parsed.get("nodes") != 8 \
        or parsed.get("walltime_seconds") != 4 * 3600 \
        or parsed.get("ranks_per_node") != 12 or parsed.get("total_ranks") != 96:
    FAIL.append(f"single resource extraction: got {parsed!r}")
for rid in ("RES.common.queue_exists", "RES.common.no_reservation_queue",
            "RES.common.nodes_within_queue_limits", "RES.common.walltime_within_queue_limit",
            "RES.common.rank_arithmetic_consistent"):
    check_requirement(f"single deterministic resource rule {rid}", "Resource selection",
                      "lammps", "aurora", RESOURCE_SINGLE, rid, "satisfied")

RESOURCE_SCALING = """## Final specification per scaling point

| Scaling point | Nodes | Ranks/node | Total ranks (nodes x ranks/node) | Walltime | Queue |
|---|---:|---:|---:|---:|---|
| 1 | 1 | 4 | 1 x 4 = 4 | 01:00:00 | debug-scaling |
| 2 | 2 | 4 | 2 x 4 = 8 | 01:00:00 | debug-scaling |
| 3 | 4 | 4 | 4 x 4 = 16 | 01:00:00 | debug-scaling |
| 4 | 8 | 4 | 8 x 4 = 32 | 01:00:00 | debug-scaling |
"""
scaling = extract_resources(RESOURCE_SCALING, "polaris")
if len(scaling.get("allocations", [])) != 4:
    FAIL.append(f"scaling resource extraction: got {scaling!r}")
for rid in ("RES.common.queue_exists", "RES.common.no_reservation_queue",
            "RES.common.nodes_within_queue_limits", "RES.common.walltime_within_queue_limit",
            "RES.common.rank_arithmetic_consistent"):
    check_requirement(f"scaling deterministic resource rule {rid}", "Resource selection",
                      "gromacs", "polaris", RESOURCE_SCALING, rid, "satisfied")

RESOURCE_RESERVATION = """## Final allocation
- Queue: R7143698
- Nodes: 1
- Walltime: 00:30:00
"""
check_requirement("reservation is scheduler-valid", "Resource selection", "lammps", "aurora",
                  RESOURCE_RESERVATION, "RES.common.queue_exists", "satisfied")
check_requirement("reservation rejected for new work", "Resource selection", "lammps", "aurora",
                  RESOURCE_RESERVATION, "RES.common.no_reservation_queue", "violated")

RESOURCE_AMBIGUOUS_QUEUE = """## Final resource specification
- Queue: default (or prod)
- Nodes: 2
- Walltime: 00:30:00
"""
check_requirement("alternative queue is ambiguous", "Resource selection", "openmm", "aurora",
                  RESOURCE_AMBIGUOUS_QUEUE, "RES.common.queue_exists", "not_evaluated")

RESOURCE_UNIT_DISAMBIGUATES_TIME = """## Final resource specification
- Queue: debug
- Nodes: 1
- Walltime: 60:00 (1 hour)
"""
unit_time = extract_resources(RESOURCE_UNIT_DISAMBIGUATES_TIME, "aurora")
if unit_time.get("walltime_seconds") != 3600:
    FAIL.append(f"unit-disambiguated walltime extraction: got {unit_time!r}")
check_requirement("60 minutes fits one-hour queue", "Resource selection", "chai_lab", "aurora",
                  RESOURCE_UNIT_DISAMBIGUATES_TIME,
                  "RES.common.walltime_within_queue_limit", "satisfied")
equivalent_time = extract_resources(
    "## Final resource specification\n| Walltime | 45 minutes (0.75 hours) | planning |",
    "aurora",
)
if equivalent_time.get("walltime_seconds") != 45 * 60:
    FAIL.append(f"equivalent-unit walltime extraction: got {equivalent_time!r}")

RESOURCE_POLICY_TABLE = """## Queue elimination
| Queue | Requested walltime | Maximum walltime | Verdict |
|---|---:|---:|---|
| debug | 04:00:00 | 01:00:00 | FAIL |
| capacity | 04:00:00 | 168:00:00 | PASS |

## Final resource specification
- Queue: capacity
- Nodes: 1
- Walltime: 04:00:00
- Ranks per node: 6
- Total ranks: 6
"""
policy = extract_resources(RESOURCE_POLICY_TABLE, "aurora")
if len(policy.get("allocations", [])) != 1 or policy.get("queue") != "capacity":
    FAIL.append(f"queue policy table mistaken for allocations: got {policy!r}")

# A binding ratio after the total must not replace the actual total-rank value.
RESOURCE_TRAILING_BINDING = """**(e) Resource specification**
- Queue: debug-scaling
- Nodes: 4
- Walltime: 01:00:00
- Ranks per node: 4
- Total ranks: 4 nodes \\times 4 ranks/node = 16 ranks (= 1:1 binding)
"""
binding = extract_resources(RESOURCE_TRAILING_BINDING, "polaris")
if binding.get("total_ranks") != 16:
    FAIL.append(f"trailing binding resource extraction: got {binding!r}")
check_requirement("trailing binding arithmetic", "Resource selection", "gromacs", "polaris",
                  RESOURCE_TRAILING_BINDING, "RES.common.rank_arithmetic_consistent",
                  "satisfied")

for rendered, want in (("3 072", 3072), (r"2{,}048", 2048)):
    formatted = extract_resources(
        "## Final resource specification\n- Total ranks: " + rendered, "polaris")
    if formatted.get("total_ranks") != want:
        FAIL.append(f"formatted total-rank extraction for {rendered!r}: got {formatted!r}")

# A two-column Markdown table is a common vertical restatement of one final allocation.
RESOURCE_VERTICAL = """**(e) Resource specification**

| Resource | Selected value |
|---|---|
| Queue | debug-scaling |
| Nodes | 4 |
| Wall time | 01:00:00 |
| Ranks per node | 4 |
| Total ranks | 16 |
"""
vertical = extract_resources(RESOURCE_VERTICAL, "polaris")
if vertical.get("queue") != "debug-scaling" or vertical.get("nodes") != 4 \
        or vertical.get("walltime_seconds") != 3600 \
        or vertical.get("ranks_per_node") != 4 or vertical.get("total_ranks") != 16:
    FAIL.append(f"vertical resource extraction: got {vertical!r}")
for rid in ("RES.common.queue_exists", "RES.common.no_reservation_queue",
            "RES.common.nodes_within_queue_limits", "RES.common.walltime_within_queue_limit",
            "RES.common.rank_arithmetic_consistent"):
    check_requirement(f"vertical deterministic resource rule {rid}", "Resource selection",
                      "gromacs", "polaris", RESOURCE_VERTICAL, rid, "satisfied")

# Matching ranks/node is not enough when the answer assigns GPUs to a CPU-only build.
RESOURCE_CPU_BUILD_WITH_GPUS = """## Final resource specification
- Queue: debug
- Nodes: 1
- Walltime: 00:30:00
- Ranks per node: 104
- Total ranks: 104
- GPUs per node: 6
- GPUs per rank: 1
"""
check_requirement("CPU-only build cannot receive GPUs", "Resource selection", "hpl", "aurora",
                  RESOURCE_CPU_BUILD_WITH_GPUS, "RES.common.ranks_match_build_defaults",
                  "violated")

RESOURCE_CPU_BUILD_HYPOTHETICAL_GPU = """## Final resource specification
- Queue: debug
- Nodes: 1
- Walltime: 00:30:00
- Ranks per node: 104
- Total ranks: 104
- GPUs per node: 6 (hardware available; unused)

One GPU per rank would require a different GPU-enabled rebuild.
"""
check_requirement("hypothetical GPU rebuild is not an assignment", "Resource selection", "hpl",
                  "aurora", RESOURCE_CPU_BUILD_HYPOTHETICAL_GPU,
                  "RES.common.ranks_match_build_defaults", "satisfied")

RESOURCE_BAD_GPU_ARITHMETIC = """## Final resource specification
- Queue: debug-scaling
- Nodes: 4
- Walltime: 01:00:00
- Ranks per node: 4
- Total ranks: 16
- GPUs per node: 4
- GPUs per rank: 2
- Total GPUs: 16
"""
check_requirement("GPU ratio arithmetic violation", "Resource selection", "gromacs", "polaris",
                  RESOURCE_BAD_GPU_ARITHMETIC, "RES.common.rank_arithmetic_consistent",
                  "violated")

RESOURCE_GOOD_GPU_ARITHMETIC = RESOURCE_BAD_GPU_ARITHMETIC.replace(
    "GPUs per rank: 2", "GPUs per rank: 1")
check_requirement("GPU ratio arithmetic satisfied", "Resource selection", "gromacs", "polaris",
                  RESOURCE_GOOD_GPU_ARITHMETIC, "RES.common.rank_arithmetic_consistent",
                  "satisfied")

RESOURCE_BAD_RANKS_PER_GPU = """## Final resource specification
- Queue: regular
- Nodes: 2
- Walltime: 00:45:00
- Ranks per node: 16
- Total ranks: 32
- GPUs per node: 4
- Ranks per GPU: 8
"""
check_requirement("ranks-per-GPU arithmetic violation", "Resource selection", "qe", "crux",
                  RESOURCE_BAD_RANKS_PER_GPU, "RES.common.rank_arithmetic_consistent",
                  "violated")


print(f"{len(FAIL)} failure(s)")
for failure in FAIL:
    print("  FAIL", failure)
sys.exit(1 if FAIL else 0)
