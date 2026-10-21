#!/usr/bin/env python3
"""Emit the application--system anchor table from the corpus, not from memory.

The hand-written table in main.tex listed vLLM on Frontier -- a machine this benchmark does
not contain -- and claimed ten applications and seven systems across three facilities. The
corpus holds 18 applications on 6 systems across 2 facilities, in 36 anchors. A table that is
typed cannot be re-checked; this one is derived, so a corpus change moves it.

Usage:
    python tools/build_instances_table.py                       # -> paper/paperv4/table_instances.tex
    python tools/build_instances_table.py --per-anchor          # one row per anchor, 36 rows
"""
from __future__ import annotations
import argparse, json, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TRIN = ROOT / "data" / "corpus" / "v10"

# Display names. The corpus keys are lowercase identifiers; these are how each project spells
# itself (nekRS and Chai-1 are not capitalisation accidents).
NAME = {"qe": "Quantum ESPRESSO", "hpl": "HPL", "nwchem": "NWChem", "lammps": "LAMMPS",
        "nekrs": "nekRS", "nek5000": "Nek5000", "qmcpack": "QMCPACK", "gromacs": "GROMACS",
        "alphafold": "AlphaFold", "vllm": "vLLM", "pytorch": "PyTorch", "hacc": "HACC",
        "moose": "MOOSE", "namd": "NAMD", "openmm": "OpenMM", "cp2k": "CP2K",
        "deepspeed": "DeepSpeed", "chai_lab": "Chai-1"}
SYS = {"aurora": "Aurora", "crux": "Crux", "perlmutter": "Perlmutter", "polaris": "Polaris",
       "sirius": "Sirius", "sophia": "Sophia"}


def tex_escape(s: str) -> str:
    return s.replace("&", r"\&").replace("_", r"\_").replace("%", r"\%")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="rich")
    ap.add_argument("--per-anchor", action="store_true", help="36 rows instead of 18")
    ap.add_argument("--out", default="paper/paperv4/table_instances.tex")
    a = ap.parse_args()

    S = [json.loads(l) for l in (TRIN / f"samples_v10{a.arm}.jsonl").open()]
    dev = set(json.loads((ROOT / "paper/paperv4/FREEZE.json").read_text())["split"]["dev"])

    systems, domain, subtasks = defaultdict(set), {}, defaultdict(set)
    for s in S:
        systems[s["app"]].add(s["system"])
        domain.setdefault(s["app"], s.get("domain", ""))
        subtasks[(s["app"], s["system"])].add(s["subtask"])

    anchors = [(app, sy) for app in systems for sy in systems[app]]
    n_dev = sum(1 for app, sy in anchors if f"{app}@{sy}" in dev)
    # A development anchor is marked, not omitted: the split is a property of the benchmark and
    # a reader checking a held-out number needs to see which rows it excludes.
    mark = lambda app, sy: SYS[sy] + (r"$^{\dagger}$" if f"{app}@{sy}" in dev else "")

    L = [r"\begin{table}[t]", r"\centering",
         r"\caption{Application--system anchors in the benchmark. "
         f"{len(systems)} applications on {len({sy for _, sy in anchors})} systems at two "
         f"facilities (ALCF; Perlmutter at NERSC), {len(anchors)} anchors in all, yielding "
         f"{len(S)} prompts per arm. $^{{\\dagger}}$ marks the {n_dev} development anchors; "
         f"the remaining {len(anchors) - n_dev} are held out.}}",
         r"\label{tab:instances}"]

    if a.per_anchor:
        L += [r"\begin{tabular}{llll}", r"\toprule",
              r"\textbf{Application} & \textbf{Domain} & \textbf{System} & \textbf{Subtasks} \\",
              r"\midrule"]
        for app, sy in sorted(anchors, key=lambda x: (NAME[x[0]].lower(), SYS[x[1]])):
            L.append(f"{tex_escape(NAME[app])} & {tex_escape(domain[app])} & "
                     f"{mark(app, sy)} & {len(subtasks[(app, sy)])} \\\\")
    else:
        L += [r"\begin{tabular}{lll}", r"\toprule",
              r"\textbf{Application} & \textbf{Domain} & \textbf{Systems} \\", r"\midrule"]
        for app in sorted(systems, key=lambda x: NAME[x].lower()):
            L.append(f"{tex_escape(NAME[app])} & {tex_escape(domain[app])} & "
                     + ", ".join(mark(app, sy) for sy in sorted(systems[app])) + r" \\")

    L += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    out = ROOT / a.out
    out.write_text("\n".join(L) + "\n")
    print(f"{len(systems)} apps, {len(anchors)} anchors ({n_dev} dev), {len(S)} prompts "
          f"-> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
