#!/usr/bin/env python3
"""Build a browsable page of complete iterative-repair traces.

ONE CELL, EVERY ROUND, NOTHING ABRIDGED. The aggregate curve says 56% recover; it cannot show
that a cell recovered by being walked 104 -> 4 -> 104 ranks and then passed on a rewording. That
is only visible in the full text, so this page carries the base prompt, every critique, every
revision and every verdict verbatim.

WHAT IS AND IS NOT ON FILE. `benchmark/repair.py` stores each round's per-requirement VERDICT but
not the judge's evidence string, to keep the file small. The evidence for round N is not lost in
substance: the critique shown for round N+1 was generated from exactly that grade, so it carries
the judge's reasoning in the form the model actually received. Round 0 is the exception and does
carry full evidence, because it comes from the one-shot grades file.

Usage:
    python tools/build_repair_trace.py --condition critique
"""
from __future__ import annotations
import argparse, json, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CV = __import__("os").environ.get("TRINITY_CORPUS", "v10")
TRIN = ROOT / "data" / "corpus" / _CV
REVISE = "Revise your answer. Output the complete corrected answer, not a diff."


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="rich")
    ap.add_argument("--condition", default="critique")
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r33")
    ap.add_argument("--out", default="docs/v10_repair_traces.html")
    a = ap.parse_args()

    K = ("model", "subtask", "app", "system")
    samples = {(s["subtask"], s["app"], s["system"]): s
               for s in map(json.loads, (TRIN / f"samples_{_CV}{a.arm}.jsonl").open())}
    ans0 = {tuple(r[k] for k in K): r.get("answer") or ""
            for r in map(json.loads, (TRIN / f"answers_{_CV}{a.arm}.jsonl").open())}
    g0 = {tuple(r[k] for k in K): r for r in map(json.loads,
          (TRIN / f"grades_{_CV}{a.arm}__{a.judge}__{a.rubric}__SKILLMODE__run1.jsonl").open())}

    by = defaultdict(list)
    p = TRIN / f"repair_{_CV}{a.arm}__{a.condition}__{a.judge}__{a.rubric}.jsonl"
    for r in map(json.loads, p.open()):
        by[tuple(r[k] for k in K)].append(r)

    cells = []
    for k, rounds in by.items():
        rounds.sort(key=lambda z: z["turn"])
        grade0 = g0.get(k, {})
        fc = next((x["turn"] for x in rounds if x["passed"]), None)
        # a rule that fires, clears, then fires again
        seq = [{i for i, v in (grade0.get("requirements") or {}).items()
                if v["verdict"] == "violated"}]
        seq += [{i for i, v in r["requirements"].items() if v == "violated"} for r in rounds]
        osc = False
        for rule in set().union(*seq) if seq else []:
            h = [i for i, s in enumerate(seq) if rule in s]
            if len(h) >= 2 and any(b - a2 > 1 for a2, b in zip(h, h[1:])):
                osc = True
                break
        cells.append({
            "k": list(k), "label": f"{k[2]}@{k[3]} · {k[0]} · {k[1]}",
            "prompt": samples[(k[1], k[2], k[3])]["prompt"],
            "r0_answer": ans0.get(k, ""),
            "r0_reqs": [{"id": i, "v": v["verdict"], "e": v.get("evidence", "")}
                        for i, v in (grade0.get("requirements") or {}).items()],
            "r0": {x: grade0.get(x) for x in
                   ("correctness", "completeness", "usability", "fatal_error", "derivation")},
            "rounds": [{"turn": r["turn"], "critique": r["critique"], "answer": r["answer"],
                        "path": r["critique_path"], "lat": r["latency_s"],
                        "c": r["c"], "p": r["p"], "u": r["u"], "fatal": r["fatal"],
                        "passed": r["passed"],
                        "viol": [i for i, v in r["requirements"].items() if v == "violated"]}
                       for r in rounds],
            "first_correct": fc, "osc": osc, "nrounds": len(rounds)})
    cells.sort(key=lambda c: (-c["nrounds"], not c["osc"], c["label"]))

    html = TPL.replace("__PAYLOAD__", json.dumps(
        {"cells": cells, "revise": REVISE,
         "meta": {"arm": a.arm, "cond": a.condition, "judge": a.judge, "rubric": a.rubric}}
    ).replace("</", "<\\/"))
    out = ROOT / a.out
    out.write_text(html, encoding="utf-8")
    print(f"{len(cells)} traces ({sum(c['osc'] for c in cells)} oscillating, "
          f"{sum(1 for c in cells if c['first_correct'])} solved) -> {out} "
          f"({len(html)/1048576:.1f} MB)")
    return 0


TPL = r"""<meta charset="utf-8">
<title>Trinity Repair Traces</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Serif:wght@600&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap">
<style>
/* Layout: filter bar, then one vertical transcript per round. */
:root{--paper:#f7f8fa;--ink:#15191f;--ink-soft:#55606e;--ink-faint:#8b96a4;--rule:#dde2e9;
 --panel:#fff;--panel-2:#eef1f5;--accent:#0f5f6b;--accent-soft:#d7e8ea;--bad:#8c2f2a;
 --bad-soft:#f4dedc;--good:#1f5d3a;--good-soft:#d9eadf;--warn:#8a5a00;--warn-soft:#f6e9cf;
 --user:#1d4e6b;--user-soft:#dfecf3;
 --serif:"IBM Plex Serif",Georgia,serif;--sans:"IBM Plex Sans",system-ui,sans-serif;
 --mono:"IBM Plex Mono",ui-monospace,Menlo,monospace}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--paper:#11141a;--ink:#e6eaf0;
 --ink-soft:#a3aebd;--ink-faint:#6f7b8b;--rule:#272d38;--panel:#171c24;--panel-2:#1d232d;
 --accent:#5fc6d4;--accent-soft:#12323a;--bad:#e2847d;--bad-soft:#361f1e;--good:#6fc48f;
 --good-soft:#16301f;--warn:#e0a94a;--warn-soft:#352a14;--user:#8fc4e0;--user-soft:#152934;
 color-scheme:dark}}
:root[data-theme="dark"]{--paper:#11141a;--ink:#e6eaf0;--ink-soft:#a3aebd;--ink-faint:#6f7b8b;
 --rule:#272d38;--panel:#171c24;--panel-2:#1d232d;--accent:#5fc6d4;--accent-soft:#12323a;
 --bad:#e2847d;--bad-soft:#361f1e;--good:#6fc48f;--good-soft:#16301f;--warn:#e0a94a;
 --warn-soft:#352a14;--user:#8fc4e0;--user-soft:#152934;color-scheme:dark}
*{box-sizing:border-box}
body{background:var(--paper);color:var(--ink);font-family:var(--sans);font-size:15px;
 line-height:1.6;margin:0}
.wrap{max-width:1000px;margin:0 auto;padding-inline:16px;padding-block:28px 56px}
h1{font-family:var(--serif);font-size:1.5rem;margin:0 0 .2rem}
.sub{font-family:var(--mono);font-size:.72rem;color:var(--ink-faint);letter-spacing:.06em}
.bar{border:1px solid var(--rule);background:var(--panel);border-radius:5px;padding:.9rem 1rem;
 margin:1rem 0 1.4rem}
.f{display:grid;gap:.6rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr))}
label{display:block;font-family:var(--mono);font-size:.64rem;letter-spacing:.09em;
 text-transform:uppercase;color:var(--ink-faint);margin-bottom:.25rem}
select{width:100%;font:inherit;font-size:.85rem;padding:.38rem .5rem;border:1px solid var(--rule);
 border-radius:3px;background:var(--panel-2);color:var(--ink)}
select:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.msg{border:1px solid var(--rule);border-radius:5px;margin:.7rem 0;overflow:hidden;background:var(--panel)}
.msg>.h{font-family:var(--mono);font-size:.7rem;letter-spacing:.07em;text-transform:uppercase;
 padding:.45rem .8rem;display:flex;justify-content:space-between;gap:.6rem;flex-wrap:wrap}
.msg.user>.h{background:var(--user-soft);color:var(--user)}
.msg.asst>.h{background:var(--panel-2);color:var(--ink-faint)}
.msg.jud>.h{background:var(--accent-soft);color:var(--accent)}
pre{margin:0;padding:.8rem;font-family:var(--mono);font-size:.76rem;line-height:1.55;
 white-space:pre-wrap;overflow-wrap:anywhere;max-height:420px;overflow-y:auto}
details>summary{cursor:pointer;padding:.5rem .8rem;font-family:var(--mono);font-size:.74rem;
 color:var(--ink-soft)}
.round{border-top:2px solid var(--ink);margin-top:1.8rem;padding-top:.9rem}
.round h2{font-family:var(--serif);font-size:1.15rem;margin:0 0 .5rem;display:flex;
 justify-content:space-between;gap:.8rem;flex-wrap:wrap;align-items:baseline}
.v{font-family:var(--mono);font-size:.78rem;padding:.12rem .45rem;border-radius:2px}
.v.pass{background:var(--good-soft);color:var(--good)}
.v.fail{background:var(--bad-soft);color:var(--bad)}
.req{font-family:var(--mono);font-size:.76rem;padding:.35rem .8rem;border-top:1px solid var(--rule)}
.req.violated{background:var(--bad-soft);color:var(--bad);font-weight:500}
.req .e{display:block;font-family:var(--sans);font-size:.82rem;color:var(--ink-soft);
 margin-top:.2rem;font-weight:400}
.flag{border-left:3px solid var(--warn);background:var(--warn-soft);padding:.7rem .9rem;
 margin:.8rem 0;font-size:.88rem;border-radius:0 4px 4px 0}
.note{border-left:3px solid var(--accent);background:var(--panel);padding:.7rem .9rem;
 margin:.8rem 0;font-size:.88rem}
</style>
<div class="wrap"><h1>Trinity Repair Traces</h1>
<div class="sub" id="meta"></div>
<div class="bar"><div class="f">
  <div><label for="fc">Trace</label><select id="fc"></select></div>
  <div><label for="ff">Show</label><select id="ff">
    <option value="osc">Oscillating only</option><option value="all">All</option>
    <option value="solved">Solved</option><option value="unsolved">Unsolved at cap</option>
  </select></div>
</div></div>
<div id="out"></div></div>
<script id="d" type="application/json">__PAYLOAD__</script>
<script>
const D=JSON.parse(document.getElementById('d').textContent),$=i=>document.getElementById(i);
const e=s=>(s??'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
$('meta').textContent=`arm ${D.meta.arm} · condition ${D.meta.cond} · judge ${D.meta.judge} · rubric ${D.meta.rubric}`;
function list(){const f=$('ff').value;
  return D.cells.filter(c=>f==='all'||(f==='osc'&&c.osc)||(f==='solved'&&c.first_correct)||
    (f==='unsolved'&&!c.first_correct));}
function fill(){const rows=list();
  $('fc').innerHTML=rows.map((c,i)=>`<option value="${i}">${e(c.label)} — ${c.nrounds} round${c.nrounds>1?'s':''}${c.first_correct?', solved @'+c.first_correct:', unsolved'}${c.osc?' ⟲':''}</option>`).join('');
  render();}
function render(){const c=list()[+$('fc').value]; if(!c){$('out').innerHTML='<p>No traces match.</p>';return;}
 let h='';
 if(c.osc) h+=`<div class="flag"><b>Oscillation detected.</b> A requirement fires, stops firing, then
   fires again in a later round. The loop sends only the base prompt, the previous answer and the
   current critique — earlier critiques are never carried forward, so the model cannot see it is
   being pushed back and forth.</div>`;
 h+=`<details><summary>▸ Base prompt — message 1 of every round, byte-identical each time (${c.prompt.length} chars)</summary><pre>${e(c.prompt)}</pre></details>`;
 h+=`<div class="round"><h2><span>Round 0 — original answer</span>
   <span class="v fail">c${c.r0.correctness} p${c.r0.completeness} u${c.r0.usability} · FAIL</span></h2>
   <div class="msg asst"><div class="h"><span>assistant · the one-shot answer</span><span>${c.r0_answer.length} chars</span></div>
   <pre>${e(c.r0_answer)}</pre></div>
   <div class="msg jud"><div class="h"><span>judge · ${e(c.r0.derivation||'')}</span></div>`;
 for(const r of c.r0_reqs.filter(x=>x.v==='violated'))
   h+=`<div class="req violated">${e(r.id)}<span class="e">${e(r.e)}</span></div>`;
 h+=`</div></div>`;
 for(const r of c.rounds){
  h+=`<div class="round"><h2><span>Round ${r.turn}</span>
    <span class="v ${r.passed?'pass':'fail'}">c${r.c} p${r.p} u${r.u} · ${r.passed?'PASS':'FAIL'}</span></h2>
    <div class="msg asst"><div class="h"><span>message 2 · assistant — previous answer, replayed</span></div>
      <pre>${e(r.turn===1?c.r0_answer:c.rounds[r.turn-2].answer)}</pre></div>
    <div class="msg user"><div class="h"><span>message 3 · user — critique (${e(r.path)})</span><span>${r.lat}s</span></div>
      <pre>${e(r.critique)}\n\n${e(D.revise)}</pre></div>
    <div class="msg asst"><div class="h"><span>model revision</span><span>${r.answer.length} chars</span></div>
      <pre>${e(r.answer)}</pre></div>
    <div class="msg jud"><div class="h"><span>judge verdict</span><span>${r.viol.length} violated</span></div>`;
  for(const v of r.viol) h+=`<div class="req violated">${e(v)}</div>`;
  if(!r.viol.length) h+=`<div class="req">no requirement violated</div>`;
  h+=`</div></div>`;
 }
 h+=`<div class="note"><b>Evidence note.</b> Rounds 1+ store each requirement's verdict but not the
   judge's evidence string. That reasoning is not lost: the critique shown in the NEXT round was
   generated from exactly that grade, so it carries the judge's objection in the form the model
   actually received.</div>`;
 $('out').innerHTML=h;}
$('ff').onchange=fill; $('fc').onchange=render; fill();
</script>
"""

if __name__ == "__main__":
    sys.exit(main())
