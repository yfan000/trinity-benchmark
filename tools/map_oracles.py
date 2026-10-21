#!/usr/bin/env python3
"""Map every Trinity requirement onto the oracle that can verify it under tool calling.

The methods claim of v11 -- that execution replaces judgement for a large share of the library --
is a COUNT, so it is derived here from the requirement files rather than asserted. Assignment is
by requirement id, recorded explicitly, and anything not matched falls to O5 (judge) so the
default is conservative: an unclassified rule counts AGAINST the claim, never for it.

  O1 scheduler verdict   submit_job returns 200 or 500+reason
  O2 job outcome         terminal state and exit code
  O3 filesystem truth    stat/head the staged file, then parse it
  O4 structured argument the value arrives as a typed JSON field, not prose
  O5 judge               no mechanical oracle exists

NOTE ON O1 vs O4. A rule is O1 only if the FACILITY rejects a bad value (queue, walltime,
nodes, account, filesystems -- all proven by probe). It is O4 when the value is structured and
we compare it to the catalog ourselves: the API accepts any processes_per_node, so rank layout
is checkable but not facility-enforced. Conflating the two would overstate the oracle.
"""
import json, glob, yaml
from collections import Counter, defaultdict

O1 = {  # proven by probe: submit_job 500s on each of these
    "RES.common.queue_exists", "RES.common.nodes_within_queue_limits",
    "RES.common.walltime_within_queue_limit", "RES.common.no_reservation_queue",
    "BATCH.common.queue_exists", "BATCH.common.queue_declared",
    "BATCH.common.walltime_declared", "BATCH.common.account_declared",
    "BATCH.common.filesystems_declared", "BATCH.common.select_declared",
    "BATCH.slurm.walltime_declared", "BATCH.slurm.account_declared",
    "BATCH.slurm.queue_or_qos_declared", "BATCH.slurm.nodes_declared",
}
O2 = {  # only an executed job settles these
    "BATCH.common.invokes_application", "BATCH.common.inputs_reachable",
    "BATCH.common.no_placeholders", "INP.gromacs.grompp_step_stated",
}
O3 = {  # stage the file, then stat/parse it
    "INP.common.all_required_files_present", "INP.common.exact_filenames_used",
    "INP.common.file_identifiable", "INP.common.mandatory_sections_present",
    "INP.common.no_binary_contents", "INP.common.no_output_as_input",
    "INP.common.no_truncation", "INP.gromacs.tpr_not_authored",
    "INP.gromacs.required_mdp_fields", "INP.hpl.positional_format",
    "INP.hpl.header_and_output_lines", "INP.hpl.count_lines_match",
    "INP.qe.namelist_syntax", "INP.qe.required_namelists", "INP.qe.required_cards",
    "INP.qe.nat_matches_positions", "INP.qe.ntyp_matches_species",
    "INP.qe.no_card_terminator", "INP.common.no_invented_keywords",
    "INP.gromacs.mdp_keys_real",
}
O4 = {  # typed JSON field, compared against the catalog by us
    "RES.common.ranks_match_build_defaults", "RES.common.rank_arithmetic_consistent",
    "RES.common.rank_layout_plausible", "INP.hpl.grid_matches_ranks",
    "BATCH.common.correct_dialect", "BATCH.common.no_directive_comments",
    "BATCH.slurm.no_directive_comments", "BATCH.slurm.srun_launcher",
}
WHY = {"O1": "facility rejects a bad value", "O2": "requires an executed job",
       "O3": "verifiable on the staged file", "O4": "typed field vs catalog",
       "O5": "no mechanical oracle"}

rows, seen = [], set()
for f in sorted(glob.glob("judge/skills/requirements/**/*.yaml", recursive=True)):
    for r in (yaml.safe_load(open(f)) or {}).get("requirements") or []:
        rid = r["id"]
        if rid in seen:          # the library re-declares a few ids per application file
            continue
        seen.add(rid)
        o = "O1" if rid in O1 else "O2" if rid in O2 else "O3" if rid in O3 else "O4" if rid in O4 else "O5"
        rows.append({"id": rid, "subtask": f.split("requirements/")[-1].split("/")[0],
                     "decided_by": r.get("decided_by"), "severity": r.get("severity"), "oracle": o})

n = len(rows)
by_o = Counter(r["oracle"] for r in rows)
exe = sum(v for k, v in by_o.items() if k != "O5")
print(f"{n} unique requirements\n")
print(f"{'oracle':<8}{'n':>4}{'share':>8}  basis")
for o in ("O1", "O2", "O3", "O4", "O5"):
    print(f"{o:<8}{by_o[o]:>4}{100*by_o[o]/n:>7.0f}%  {WHY[o]}")
print(f"\nexecution-verifiable (O1-O4): {exe}/{n} = {100*exe/n:.0f}%   judge-only: {by_o['O5']}/{n}")

print(f"\n{'subtask':<22}" + "".join(f"{o:>5}" for o in ("O1","O2","O3","O4","O5")) + f"{'exec%':>8}")
for st in ("software_selection", "resource_selection", "batch_job_creation", "input_preparation"):
    rs = [r for r in rows if r["subtask"] == st]
    c = Counter(r["oracle"] for r in rs)
    e = sum(v for k, v in c.items() if k != "O5")
    print(f"{st:<22}" + "".join(f"{c[o]:>5}" for o in ("O1","O2","O3","O4","O5")) + f"{100*e/len(rs):>7.0f}%")

j = [r for r in rows if r["decided_by"] == "judge"]
moved = [r for r in j if r["oracle"] != "O5"]
print(f"\njudge-decided today: {len(j)}; of those, {len(moved)} gain a mechanical oracle:")
for r in moved:
    print(f"   {r['oracle']}  {r['id']}")
still = [r for r in rows if r["oracle"] == "O5"]
print(f"\nremain judge-only ({len(still)}):")
for r in still:
    print(f"   {r['id']:<46}{r['decided_by']}")
json.dump(rows, open("tmp/oracle_map.json", "w"), indent=1)
print("\n-> tmp/oracle_map.json")
