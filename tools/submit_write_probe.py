#!/usr/bin/env python3
"""Submit ONE real job to Polaris and follow it to its output. Run this yourself.

This is the only path in the eleven-tool baseline that has never executed. submit_job,
cancel_job and stage_to_alcf are advertised to every model in every episode and refused
before dispatch, so their execution is unverified -- and that blind spot has already hidden
two real defects: three mutating tools that had no implementation at all, and a system id
that could not be resolved. Both were invisible because the refusal fires ahead of the call.

It is also C5, the canonical chain the benchmark has never been able to run:

    submit_job  ->  get_job_state (poll)  ->  read_file (stdout)

Cost: 1 node x 5 minutes on the debug queue, about 1/12 of a node-hour against UIC-HPC.

Everything before the HTTP POST was validated separately and passes: account in
ALLOWED_ACCOUNTS, 1 <= MAX_NODES, 300s <= MAX_WALLTIME_SEC, stdout path resolves to the home
filesystem, polaris resolves to a known resource id.

    /Users/fany/miniconda3/bin/python tools/submit_write_probe.py          # submit and follow
    /Users/fany/miniconda3/bin/python tools/submit_write_probe.py --dry    # print, do nothing
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.mcp_tools import MCPExecutor                      # noqa: E402

# A FRESH OUTPUT PATH, DELIBERATELY. An earlier probe file was destroyed by reusing an
# existing file as stdout_path -- PBS truncates it -- which then made read_file look broken.
STDOUT = "/home/yuping/trinity_write_probe.out"
JOB = {"system": "polaris", "commands": "echo hello from trinity v11",
       "stdout_path": STDOUT, "nodes": 1, "queue": "debug",
       "account": "UIC-HPC", "walltime_sec": 300}
POLL_SECONDS, POLL_LIMIT = 20, 45        # 15 minutes: a 5-minute job plus debug-queue wait


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="print the call and exit")
    a = ap.parse_args()

    print("submit_job(" + ", ".join(f"{k}={v!r}" for k, v in JOB.items()) + ")\n")
    if a.dry:
        print("--dry: nothing submitted.")
        return 0

    ex = MCPExecutor(allow_mutating=True)
    try:
        r = ex.call("submit_job", JOB)
        print(f"[1/3] submit_job  ok={r.ok}\n      {json.dumps(r.content, default=str)[:300]}")
        if not r.ok:
            print("\nSubmission refused or failed. Nothing is queued.")
            return 1
        body = r.content if isinstance(r.content, dict) else {}
        job_id = body.get("id") or body.get("job_id") or ""
        if not job_id:
            print("\nSubmitted, but no job id in the response -- inspect the body above.")
            return 1
        print(f"      job id: {job_id}")

        state = ""
        for i in range(POLL_LIMIT):
            time.sleep(POLL_SECONDS)
            s = ex.call("get_job_state", {"system": "polaris", "job_id": job_id})
            state = (s.content or {}).get("status", {}).get("state", "?") if s.ok else f"ERR"
            print(f"[2/3] poll {i+1:>2}  state={state}"
                  + ("" if s.ok else f"  {json.dumps(s.content, default=str)[:120]}"))
            if state in ("completed", "failed", "cancelled"):
                break
        else:
            print(f"\nStill {state} after {POLL_SECONDS*POLL_LIMIT//60} minutes. The job is "
                  f"queued and will run; re-read {STDOUT} later.")
            return 0

        # The facility runs read_file as an async task, so give the write a moment to land.
        time.sleep(5)
        f = ex.call("read_file", {"path": STDOUT})
        print(f"[3/3] read_file   ok={f.ok}\n      {json.dumps(f.content, default=str)[:400]}")
        good = f.ok and "hello from trinity v11" in str(f.content)
        print("\n" + ("PASS -- submit_job -> get_job_state -> read_file verified end to end."
                      if good else
                      "Job finished but the expected line was not in the output; check "
                      f"{STDOUT} and its .err sibling."))
        return 0 if good else 1
    finally:
        ex.close()


if __name__ == "__main__":
    raise SystemExit(main())
