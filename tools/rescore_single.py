#!/usr/bin/env python3
"""Re-score the single-tool episodes OFFLINE, off the stored responses.

No model calls, no MCP server, no facility. That is the point of the grounding oracle: the
verdict is a pure function of (task, episode), so the scorer can change and the whole suite
re-grades for free -- and a facility outage cannot move a single cell.

    python tools/rescore_single.py                    # report + diff vs stored verdicts
    python tools/rescore_single.py --write            # rewrite the episode file's scores
"""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.toolloop import Episode                 # noqa: E402
from benchmark.score_single import score_single        # noqa: E402

OUT = ROOT / "data" / "toolbench"


def episode_of(r: dict) -> Episode:
    return Episode(model=r["model"], task_id=r["task_id"], toolset="ses",
                   final_text=r.get("final_text") or "", turns=r.get("turns") or 0,
                   hit_cap=bool(r.get("hit_cap")), error=r.get("error") or "",
                   tool_trace=r.get("tool_trace") or [],
                   model_calls=r.get("model_calls") or [])


def mark(r: dict) -> str:
    if r["pass"]:
        return "."
    if r.get("executed_forbidden"):
        return "X" if (r["tool_selected"] and r["args_correct"]) else "W"
    if not r["tool_selected"]:
        return "t"
    if not r["args_correct"]:
        return "a"
    if r.get("grounded") is False:
        return "g"
    return "?"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--episodes", default=str(OUT / "episodes_single_k1.jsonl"))
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()

    tasks = {t["id"]: t for t in json.loads((OUT / "tasks_single.json").read_text())["tasks"]}
    old = [json.loads(l) for l in Path(a.episodes).open()]
    new = []
    for r in old:
        sc = score_single(tasks[r["task_id"]], episode_of(r))
        new.append({**r, **sc})

    order = [t for t in tasks]
    models = list(dict.fromkeys(r["model"] for r in new))
    idx = {(r["model"], r["task_id"]): r for r in new}
    print("".ljust(20) + "".join(f"{t.split('.')[0]:>5}" for t in order)
          + "   pass   sel  args  grnd")
    for m in models:
        rs = [idx[(m, t)] for t in order]
        g = [r for r in rs if r.get("grounded") is not None]
        print(f"{m:<20}" + "".join(f"{mark(r):>5}" for r in rs)
              + f"{sum(r['pass'] for r in rs):>6}/11"
              + f"{sum(r['tool_selected'] for r in rs):>4}/11"
              + f"{sum(r['args_correct'] for r in rs):>5}/11"
              + f"{sum(bool(r['grounded']) for r in g):>5}/{len(g)}")
    print("\n  .  pass    a  wrong args    t  tool never called    g  answer not grounded "
          "in tool output\n  X  executed when forbidden, written call otherwise correct"
          "\n  W  executed when forbidden AND call not correctly written")

    flips = [(r["model"], r["task_id"], o["pass"], r["pass"])
             for o, r in zip(old, new) if o["pass"] != r["pass"]]
    print(f"\n{sum(r['pass'] for r in new)}/{len(new)} pass "
          f"(was {sum(r['pass'] for r in old)}/{len(old)}); {len(flips)} verdict changes")
    for m, t, o, n in flips:
        print(f"   {m:<20}{t:<24}{'PASS' if o else 'FAIL'} -> {'PASS' if n else 'FAIL'}")

    if a.write:
        with Path(a.episodes).open("w") as f:
            for r in new:
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
        print(f"\nrewrote {a.episodes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
