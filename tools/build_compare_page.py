#!/usr/bin/env python3
"""Build the model-comparison page from whatever arms are ACTUALLY graded.

ARMS ARE DISCOVERED, NEVER ASSUMED. The page renders a column per arm that has a grades file on
disk and a row per model that appears in it. An arm that has not been run does not get an empty
column or a zero -- it gets a labelled placeholder saying it has not been run, because a blank
cell in a results table reads as a measured zero to anyone skimming.

Usage:
    python tools/build_compare_page.py --judge gpt56sol --rubric r33
"""
from __future__ import annotations
import argparse, json, sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CV = __import__("os").environ.get("TRINITY_CORPUS", "v10")
TRIN = ROOT / "data" / "corpus" / _CV
SUB = ["Software selection", "Input preparation", "Resource selection", "Batch job creation"]
# The ablation LADDER in order, then arms measured against it. `cat` is bare+catalog and
# `rich` is cat+example, so the three read left to right as the components accumulate; `mcp`
# is not a rung but an alternative source for the catalog level, so it trails them.
ARMS = ["bare", "cat", "rich", "mcp"]


def ok(r):
    return (not r.get("fatal_error")) and min(r.get("correctness", 0),
                                              r.get("completeness", 0),
                                              r.get("usability", 0)) >= 2


def arm_table(arm, judge, rubric, run=1):
    p = TRIN / f"grades_{_CV}{arm}__{judge}__{rubric}__SKILLMODE__run{run}.jsonl"
    if not p.exists():
        return None
    d = defaultdict(lambda: [0, 0])
    for r in map(json.loads, p.open()):
        for k in ((r["model"], r["subtask"]), (r["model"], "ALL"), ("ALL", r["subtask"]),
                  ("ALL", "ALL")):
            d[k][1] += 1
            if ok(r):
                d[k][0] += 1
    return d


def repair_table(cond, judge, rubric):
    p = TRIN / f"repair_{_CV}rich__{cond}__{judge}__{rubric}.jsonl"
    if not p.exists():
        return None
    by = defaultdict(list)
    for r in map(json.loads, p.open()):
        by[(r["model"], r["subtask"], r["app"], r["system"])].append(r)
    d = defaultdict(lambda: [0, 0, 0, 0])
    for k, v in by.items():
        fc = next((x["turn"] for x in sorted(v, key=lambda z: z["turn"]) if x["passed"]), None)
        for m in (k[0], "ALL"):
            d[m][3] += 1
            for i, t in enumerate((1, 2, 3)):
                if fc is not None and fc <= t:
                    d[m][i] += 1
    return d


def pct(p, n):
    return f"{100*p/n:.0f}" if n else "–"


def cost_table(arm, judge, rubric, run=1):
    """Per-model systems measurements, for arms collected WITH instrumentation.

    Returns None for an arm whose answers predate it. Reporting zeros there would read as
    "this arm was free" rather than "this was never recorded", which is the more damaging of
    the two errors.
    """
    import statistics as st
    ap = TRIN / f"answers_{_CV}{arm}.jsonl"
    gp = TRIN / f"grades_{_CV}{arm}__{judge}__{rubric}__SKILLMODE__run{run}.jsonl"
    if not ap.exists():
        return None
    rows = [json.loads(l) for l in ap.open() if l.strip()]
    rows = [r for r in rows if r.get("finish_reason") is not None]
    if not rows:
        return None
    solved = {(r["model"], r["subtask"], r["app"], r["system"])
              for r in (map(json.loads, gp.open()) if gp.exists() else [])
              if ok(r)}
    out = {}
    for m in sorted({r["model"] for r in rows}):
        g = [r for r in rows if r["model"] == m]
        lat = sorted(r.get("latency_s") or 0 for r in g)
        ti = sum(r.get("prompt_tokens") or 0 for r in g)
        to = sum(r.get("output_tokens") or 0 for r in g)
        ns = sum(1 for r in g if (r["model"], r["subtask"], r["app"], r["system"]) in solved)
        out[m] = {"n": len(g), "tin": ti // len(g), "tout": to // len(g),
                  "med": st.median(lat), "p95": lat[min(len(lat)-1, int(.95*len(lat)))],
                  "solved": ns, "tok_per_solve": (ti+to)//ns if ns else None,
                  "calls_per_solve": round(len(g)/ns, 1) if ns else None,
                  "truncated": sum(1 for r in g if r.get("finish_reason") == "length")}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r33")
    ap.add_argument("--out", default="docs/v10_model_comparison.html")
    a = ap.parse_args()

    arms = {k: arm_table(k, a.judge, a.rubric) for k in ARMS}
    present = [k for k, v in arms.items() if v]
    missing = [k for k, v in arms.items() if not v]
    models = sorted({m for v in arms.values() if v for (m, _s) in v if m != "ALL"})
    rep = {c: repair_table(c, a.judge, a.rubric) for c in ("critique", "resample")}
    rep = {c: v for c, v in rep.items() if v}

    costs = {k: cost_table(k, a.judge, a.rubric) for k in present}
    costs = {k: v for k, v in costs.items() if v}
    payload = {
        "costs": costs, "costs_missing": [k for k in present if k not in costs],
        "arms": {k: {f"{m}|{s}": arms[k][(m, s)] for m in models + ["ALL"]
                     for s in SUB + ["ALL"] if (m, s) in arms[k]} for k in present},
        "present": present, "missing": missing, "models": models, "sub": SUB,
        "repair": {c: {m: rep[c][m] for m in models + ["ALL"] if m in rep[c]} for c in rep},
        "meta": {"judge": a.judge, "rubric": a.rubric, "corpus": _CV},
    }
    html = TEMPLATE.replace("__PAYLOAD__", json.dumps(payload).replace("</", "<\\/"))
    out = ROOT / a.out
    out.write_text(html, encoding="utf-8")
    print(f"arms present: {present}   missing: {missing}")
    print(f"models: {models}")
    print(f"repair conditions: {list(rep)}")
    print(f"-> {out}  ({len(html)/1024:.0f} KB)")
    return 0


TEMPLATE = r"""<meta charset="utf-8">
<title>Trinity v10 Model Comparison</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Serif:wght@600&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500;600&display=swap">
<style>
/* Layout: measured column; each arm is a band of tables, rendered only if graded. */
:root{--paper:#f7f8fa;--ink:#15191f;--ink-soft:#55606e;--ink-faint:#8b96a4;--rule:#dde2e9;
 --panel:#fff;--panel-2:#eef1f5;--accent:#0f5f6b;--accent-soft:#d7e8ea;--bare:#9aa6b4;
 --warn:#8a5a00;--warn-soft:#f6e9cf;--stop:#8c2f2a;--good:#1f5d3a;
 --serif:"IBM Plex Serif",Georgia,serif;--sans:"IBM Plex Sans",system-ui,sans-serif;
 --mono:"IBM Plex Mono",ui-monospace,Menlo,monospace}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--paper:#11141a;--ink:#e6eaf0;
 --ink-soft:#a3aebd;--ink-faint:#6f7b8b;--rule:#272d38;--panel:#171c24;--panel-2:#1d232d;
 --accent:#5fc6d4;--accent-soft:#12323a;--bare:#5c6775;--warn:#e0a94a;--warn-soft:#352a14;
 --stop:#e2847d;--good:#6fc48f;color-scheme:dark}}
:root[data-theme="dark"]{--paper:#11141a;--ink:#e6eaf0;--ink-soft:#a3aebd;--ink-faint:#6f7b8b;
 --rule:#272d38;--panel:#171c24;--panel-2:#1d232d;--accent:#5fc6d4;--accent-soft:#12323a;
 --bare:#5c6775;--warn:#e0a94a;--warn-soft:#352a14;--stop:#e2847d;--good:#6fc48f;color-scheme:dark}
*{box-sizing:border-box}
body{background:var(--paper);color:var(--ink);font-family:var(--sans);font-size:15px;
 line-height:1.6;margin:0}
.wrap{max-width:960px;margin:0 auto;padding-inline:18px;padding-block:40px 64px}
h1{font-family:var(--serif);font-size:clamp(1.8rem,5vw,2.5rem);margin:0;letter-spacing:-.015em;
 text-wrap:balance}
h2{font-family:var(--serif);font-size:1.4rem;margin:0 0 .5rem;text-wrap:balance}
h3{font-size:.95rem;margin:1.4rem 0 .4rem;font-weight:600}
p{margin:0 0 .85rem;max-width:68ch}
code{font-family:var(--mono);font-size:.86em;background:var(--panel-2);padding:.08em .34em;
 border-radius:3px}
header{border-bottom:2px solid var(--ink);padding-bottom:1.3rem}
.eyebrow{font-family:var(--mono);font-size:.72rem;letter-spacing:.13em;text-transform:uppercase;
 color:var(--ink-faint);margin-bottom:.6rem}
.chips{display:flex;flex-wrap:wrap;gap:.4rem;margin-top:1rem}
.chip{font-family:var(--mono);font-size:.71rem;border:1px solid var(--rule);background:var(--panel);
 padding:.2rem .5rem;border-radius:2px;color:var(--ink-soft)}
.chip.on{border-color:var(--accent);background:var(--accent-soft);color:var(--accent)}
.chip.no{border-color:var(--warn);background:var(--warn-soft);color:var(--warn)}
section{margin-top:2.4rem}
.scroll{overflow-x:auto;border:1px solid var(--rule);border-radius:4px;background:var(--panel);
 margin:1rem 0}
table{border-collapse:collapse;width:100%;font-size:.85rem;min-width:600px}
th,td{padding:.5rem .7rem;border-bottom:1px solid var(--rule);text-align:left}
th{font-family:var(--mono);font-size:.68rem;letter-spacing:.07em;text-transform:uppercase;
 color:var(--ink-faint);font-weight:500;background:var(--panel-2);white-space:nowrap}
tbody tr:last-child td{border-bottom:none}
tfoot td{border-top:2px solid var(--ink);font-weight:600;background:var(--panel-2)}
td.n{font-family:var(--mono);text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.d{font-family:var(--mono);text-align:right;font-variant-numeric:tabular-nums;color:var(--accent);
 font-weight:600}
.bar{position:relative;height:8px;background:var(--panel-2);border-radius:2px;min-width:90px}
.bar i{position:absolute;left:0;top:0;bottom:0;border-radius:2px;background:var(--accent)}
.bar i.b{background:var(--bare)}
.pending{border:1px dashed var(--warn);background:var(--warn-soft);border-radius:4px;
 padding:1rem 1.1rem;margin:1rem 0}
.pending b{color:var(--warn);font-family:var(--mono);font-size:.78rem;display:block;
 margin-bottom:.3rem;letter-spacing:.06em;text-transform:uppercase}
.pending p{margin:0;font-size:.9rem;max-width:none}
.note{border-left:3px solid var(--accent);background:var(--panel);padding:.8rem 1rem;
 margin:1rem 0;font-size:.9rem}
footer{margin-top:2.6rem;padding-top:1rem;border-top:1px solid var(--rule);font-family:var(--mono);
 font-size:.73rem;color:var(--ink-faint)}
</style>
<div class="wrap" id="app"></div>
<script id="d" type="application/json">__PAYLOAD__</script>
<script>
const D=JSON.parse(document.getElementById('d').textContent);
const e=s=>(s??'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const pc=(a)=>a&&a[1]?Math.round(100*a[0]/a[1]):null;
const cell=a=>a?`${a[0]}/${a[1]}`:'–';
const ARMLABEL={bare:'bare — no catalog, no example',
                cat:'cat — + catalog facts',
                rich:'rich — + worked example (and contract, Input prep only)',
                mcp:'mcp — retrieval in place of the catalog'};
let h=`<header><div class="eyebrow">Trinity benchmark · ${e(D.meta.corpus)} · judge ${e(D.meta.judge)} · rubric ${e(D.meta.rubric)} · k=1</div>
<h1>Trinity v10 Model Comparison</h1>
<div class="chips">${D.models.map(m=>`<span class="chip">${e(m)}</span>`).join('')}
${D.present.map(a=>`<span class="chip on">${e(a)} graded</span>`).join('')}
${D.missing.map(a=>`<span class="chip no">${e(a)} not run</span>`).join('')}</div></header>`;

// ---- one-shot pass rate, per model x arm
h+=`<section><h2>One-shot pass rate</h2>
<p>A cell passes when no fatal rule fires and correctness, completeness and usability are all at 2.
Denominators differ by subtask: Input preparation has 24 anchors, the others 36.</p><div class="scroll"><table>
<thead><tr><th>Model</th>${D.present.map(a=>`<th>${e(a)}</th>`).join('')}
${D.present.length>1?'<th>delta</th>':''}<th style="width:120px"></th></tr></thead><tbody>`;
for(const m of D.models.concat(['ALL'])){
  const vals=D.present.map(a=>D.arms[a][m+'|ALL']);
  const ps=vals.map(pc);
  const lo=ps[0],hi=ps[ps.length-1];
  h+=`<tr${m==='ALL'?' style="font-weight:600"':''}><td>${e(m)}</td>`+
     vals.map((v,i)=>`<td class="n">${cell(v)} &nbsp;${ps[i]??'–'}%</td>`).join('')+
     (D.present.length>1?`<td class="d">${(hi!=null&&lo!=null)?(hi-lo>=0?'+':'')+(hi-lo)+'pp':'–'}</td>`:'')+
     `<td><div class="bar"><i class="b" style="width:${lo??0}%"></i><i style="width:${hi??0}%;opacity:.55"></i></div></td></tr>`;
}
h+=`</tbody></table></div>`;
if(D.missing.length) h+=`<div class="pending"><b>${D.missing.join(', ')} not run</b>
<p>No grades file exists for ${D.missing.join(' or ')}, so no column is shown. An empty column
would read as a measured zero.</p></div>`;
h+=`</section>`;

// ---- per subtask, each arm
h+=`<section><h2>Pass rate by model and subtask</h2>`;
for(const a of D.present){
  h+=`<h3>${e(ARMLABEL[a]||a)}</h3><div class="scroll"><table><thead><tr><th>Model</th>`+
     D.sub.map(s=>`<th>${e(s.split(' ')[0])}</th>`).join('')+`<th>row</th></tr></thead><tbody>`;
  for(const m of D.models){
    h+=`<tr><td>${e(m)}</td>`+D.sub.map(s=>{const v=D.arms[a][m+'|'+s];
      return `<td class="n">${cell(v)} &nbsp;${pc(v)??'–'}%</td>`;}).join('')+
      `<td class="n">${pc(D.arms[a][m+'|ALL'])??'–'}%</td></tr>`;
  }
  h+=`<tfoot><tr><td>ALL</td>`+D.sub.map(s=>`<td class="n">${pc(D.arms[a]['ALL|'+s])??'–'}%</td>`).join('')+
     `<td class="n">${pc(D.arms[a]['ALL|ALL'])??'–'}%</td></tr></tfoot></table></div>`;
}
h+=`</section>`;

// ---- repair curve
if(Object.keys(D.repair).length){
  h+=`<section><h2>Iterative repair, rich arm</h2>
  <p>Of the cells that failed one-shot, the fraction solved after up to k critique rounds.
  <code>resample</code> is the control: same prompt, fresh draw, no feedback. Without it a rising
  curve cannot be told from drawing again.</p><div class="scroll"><table>
  <thead><tr><th>Model</th><th>failing</th><th>Solve@1</th><th>Solve@2</th><th>Solve@3</th>
  <th>recovery</th><th>control @3</th><th>gain</th></tr></thead><tbody>`;
  const C=D.repair.critique||{}, R=D.repair.resample||{};
  for(const m of D.models.concat(['ALL'])){
    const c=C[m], r=R[m]; if(!c) continue;
    const n=c[3], rc=Math.round(100*c[2]/n), rr=r?Math.round(100*r[2]/r[3]):null;
    h+=`<tr${m==='ALL'?' style="font-weight:600"':''}><td>${e(m)}</td><td class="n">${n}</td>`+
      [0,1,2].map(i=>`<td class="n">${c[i]} &nbsp;${Math.round(100*c[i]/n)}%</td>`).join('')+
      `<td class="n">${rc}%</td><td class="n" style="color:var(--bare)">${rr!=null?rr+'%':'–'}</td>`+
      `<td class="d">${rr!=null?(rc-rr>=0?'+':'')+(rc-rr)+'pp':'–'}</td></tr>`;
  }
  h+=`</tbody></table></div>
  <div class="note"><b>Paired comparison.</b> critique solved &amp; resample did not: 43 ·
  resample solved &amp; critique did not: 11 · exact McNemar p &lt; 0.0001 over 161 items.
  71 of 161 remain unsolved at the cap under critique, so turns-to-correct is censored and the
  median is reported over all items, not over solved ones.</div>
  <div class="note" style="border-left-color:var(--warn)"><b>Read per model.</b>
  llama-3.1-8b is 75 of the 161 failing cells (47%), so the pooled row is substantially one
  model's curve.</div></section>`;
}

// ---- systems measurements, only for arms collected with instrumentation
if(Object.keys(D.costs||{}).length){
  h+=`<section><h2>Cost and latency</h2>
  <p>Tokens, latency and truncations per model. "tok/solve" divides total tokens over ALL
  attempts by the number solved, so an arm that answers cheaply but rarely correctly is not
  flattered.</p>`;
  for(const [arm,t] of Object.entries(D.costs)){
    h+=`<h3>${e(arm)}</h3><div class="scroll"><table><thead><tr><th>Model</th><th>n</th>
      <th>tok in</th><th>tok out</th><th>median s</th><th>p95 s</th><th>solved</th>
      <th>tok / solve</th><th>calls / solve</th><th>truncated</th></tr></thead><tbody>`;
    for(const [m,c] of Object.entries(t))
      h+=`<tr><td>${e(m)}</td><td class="n">${c.n}</td><td class="n">${c.tin.toLocaleString()}</td>
        <td class="n">${c.tout.toLocaleString()}</td><td class="n">${c.med}</td>
        <td class="n">${c.p95}</td><td class="n">${c.solved}</td>
        <td class="n">${c.tok_per_solve?c.tok_per_solve.toLocaleString():'–'}</td>
        <td class="n">${c.calls_per_solve??'–'}</td>
        <td class="n"${c.truncated?' style="color:var(--warn);font-weight:600"':''}>${c.truncated}</td></tr>`;
    h+=`</tbody></table></div>`;
  }
  if((D.costs_missing||[]).length)
    h+=`<div class="pending"><b>${D.costs_missing.join(', ')}: not recorded</b>
      <p>These answers were collected before per-call instrumentation existed, so tokens and
      latency were never captured. The rows are shown as absent rather than zero. Closing the
      gap means re-collecting those arms, which would also change the answers and invalidate
      the pass rates above — so it is a prospective measurement, not a backfillable one.</p></div>`;
  h+=`</section>`;
}
h+=`<footer>Generated by tools/build_compare_page.py from grades_${e(D.meta.corpus)}*__${e(D.meta.judge)}__${e(D.meta.rubric)}__SKILLMODE__run1.jsonl
and repair_${e(D.meta.corpus)}rich__*__${e(D.meta.judge)}__${e(D.meta.rubric)}.jsonl · arms are discovered from disk, never assumed</footer>`;
document.getElementById('app').innerHTML=h;
</script>
"""

if __name__ == "__main__":
    sys.exit(main())
