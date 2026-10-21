#!/usr/bin/env python3
"""Build a self-contained HTML inspector for one graded corpus.

WHY A GENERATOR AND NOT A HAND-WRITTEN PAGE. The thing worth looking at is the pairing --
the prompt a model saw, the answer it gave, and the requirement the judge fired on -- and
that pairing only exists across three files keyed by (subtask, app, system[, model]).
Assembling it by hand is how a browser comes to show an answer next to a different cell's
verdict, which is the defect `judge/checks.py` records under `cache_key`.

PROMPTS ARE STORED ONCE PER ANCHOR, NOT PER CELL. All four models see byte-identical prompts,
so keying them by (arm, subtask, app, system) rather than by cell removes three redundant
copies of every prompt -- about a quarter of the payload.

Usage:
    python tools/build_inspector.py --corpus v10 --judge gpt56sol --rubric r33 --run 1
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Default to the arms the published ladder used. Overridable, because the held-out
# single-model runs live under their own `_ho` tags (samples_v10bare_ho.jsonl and friends)
# and the pairing this page exists to show is identical for them.
ARMS = ("bare", "rich")


def key(r: dict) -> str:
    return f"{r['subtask']}|{r['app']}|{r['system']}"


def load(p: Path) -> list[dict]:
    if not p.exists():
        sys.exit(f"missing: {p}")
    return [json.loads(l) for l in p.open() if l.strip()]


def build(corpus: str, judge: str, rubric: str, run: int, arms=ARMS) -> dict:
    trin = ROOT / "data" / "corpus" / corpus
    prompts: dict[str, str] = {}
    refs: dict[str, str] = {}
    cells: list[dict] = []

    for arm in arms:
        for s in load(trin / f"samples_{corpus}{arm}.jsonl"):
            prompts[f"{arm}|{key(s)}"] = s["prompt"]
            refs[f"{arm}|{key(s)}"] = s.get("reference") or ""

        ans = {f"{a['model']}|{key(a)}": a.get("answer") or ""
               for a in load(trin / f"answers_{corpus}{arm}.jsonl")}

        gp = trin / f"grades_{corpus}{arm}__{judge}__{rubric}__SKILLMODE__run{run}.jsonl"
        for g in load(gp):
            reqs = []
            for rid, v in (g.get("requirements") or {}).items():
                reqs.append({"id": rid, "v": v.get("verdict", "?"),
                             "e": (v.get("evidence") or "")[:900],
                             "by": v.get("decided_by", "")})
            # violated first, so the reason a cell failed is the first thing on screen
            order = {"violated": 0, "not_evaluated": 1, "satisfied": 2, "not_applicable": 3}
            reqs.sort(key=lambda x: (order.get(x["v"], 9), x["id"]))
            c, p, u = g.get("correctness", 0), g.get("completeness", 0), g.get("usability", 0)
            cells.append({
                "arm": arm, "st": g["subtask"], "app": g["app"], "sys": g["system"],
                "m": g["model"], "c": c, "p": p, "u": u,
                "fatal": bool(g.get("fatal_error")),
                "pass": (not g.get("fatal_error")) and min(c, p, u) >= 2,
                "deriv": g.get("derivation") or "", "note": (g.get("note") or "")[:1200],
                "a": ans.get(f"{g['model']}|{key(g)}", ""),
                "nv": sum(1 for x in reqs if x["v"] == "violated"),
                "reqs": reqs,
            })
    return {"prompts": prompts, "refs": refs, "cells": cells,
            "meta": {"corpus": corpus, "judge": judge, "rubric": rubric, "run": run}}


HTML = """<meta charset="utf-8">
<title>Trinity {corpus} Inspector</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500;600&display=swap">
<style>
/* Layout: filter bar over a two-pane browser; list left, detail right; one column on phones. */
:root{{
  --paper:#f7f8fa; --ink:#15191f; --ink-soft:#55606e; --ink-faint:#8b96a4;
  --rule:#dde2e9; --panel:#ffffff; --panel-2:#eef1f5; --sel:#e3eff1;
  --accent:#0f5f6b; --accent-soft:#d7e8ea;
  --bad:#8c2f2a; --bad-soft:#f4dedc; --good:#1f5d3a; --good-soft:#d9eadf;
  --warn:#8a5a00; --warn-soft:#f6e9cf;
  --sans:"IBM Plex Sans",system-ui,-apple-system,sans-serif;
  --mono:"IBM Plex Mono",ui-monospace,Menlo,monospace;
}}
@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{
  --paper:#11141a; --ink:#e6eaf0; --ink-soft:#a3aebd; --ink-faint:#6f7b8b;
  --rule:#272d38; --panel:#171c24; --panel-2:#1d232d; --sel:#14313a;
  --accent:#5fc6d4; --accent-soft:#12323a;
  --bad:#e2847d; --bad-soft:#361f1e; --good:#6fc48f; --good-soft:#16301f;
  --warn:#e0a94a; --warn-soft:#352a14;
  color-scheme:dark;
}}}}
:root[data-theme="dark"]{{
  --paper:#11141a; --ink:#e6eaf0; --ink-soft:#a3aebd; --ink-faint:#6f7b8b;
  --rule:#272d38; --panel:#171c24; --panel-2:#1d232d; --sel:#14313a;
  --accent:#5fc6d4; --accent-soft:#12323a;
  --bad:#e2847d; --bad-soft:#361f1e; --good:#6fc48f; --good-soft:#16301f;
  --warn:#e0a94a; --warn-soft:#352a14;
  color-scheme:dark;
}}
*{{box-sizing:border-box}}
body{{background:var(--paper);color:var(--ink);font-family:var(--sans);font-size:15px;
  line-height:1.55;margin:0}}
.wrap{{max-width:1340px;margin:0 auto;padding-inline:16px;padding-block:20px 40px}}

.bar{{border:1px solid var(--rule);background:var(--panel);border-radius:5px;
  padding:.85rem 1rem;margin-bottom:1rem}}
.title{{display:flex;align-items:baseline;gap:.7rem;flex-wrap:wrap;margin-bottom:.85rem}}
.title h1{{font-size:1.1rem;margin:0;font-weight:600}}
.title .meta{{font-family:var(--mono);font-size:.72rem;color:var(--ink-faint)}}
.filters{{display:grid;gap:.6rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,150px),1fr))}}
.f{{min-width:0}}
.f label{{display:block;font-family:var(--mono);font-size:.64rem;letter-spacing:.09em;
  text-transform:uppercase;color:var(--ink-faint);margin-bottom:.25rem}}
select,input[type=search]{{width:100%;font:inherit;font-size:.86rem;padding:.38rem .5rem;
  border:1px solid var(--rule);border-radius:3px;background:var(--panel-2);color:var(--ink)}}
select:focus-visible,input:focus-visible{{outline:2px solid var(--accent);outline-offset:1px}}
.count{{margin-top:.7rem;font-family:var(--mono);font-size:.76rem;color:var(--ink-soft)}}
.count b{{color:var(--accent)}}

.panes{{display:grid;gap:1rem;grid-template-columns:330px minmax(0,1fr);align-items:start}}
@media (max-width:860px){{.panes{{grid-template-columns:minmax(0,1fr)}}}}

.list{{border:1px solid var(--rule);background:var(--panel);border-radius:5px;overflow:hidden;
  max-height:76vh;overflow-y:auto;min-width:0}}
.item{{display:block;width:100%;text-align:left;border:0;border-bottom:1px solid var(--rule);
  background:transparent;color:inherit;font:inherit;padding:.55rem .7rem;cursor:pointer}}
.item:hover{{background:var(--panel-2)}}
.item[aria-current=true]{{background:var(--sel);box-shadow:inset 3px 0 0 var(--accent)}}
.item:focus-visible{{outline:2px solid var(--accent);outline-offset:-2px}}
.item .l1{{display:flex;justify-content:space-between;gap:.5rem;align-items:baseline}}
.item .nm{{font-family:var(--mono);font-size:.8rem;font-weight:500;overflow-wrap:anywhere}}
.item .l2{{font-size:.74rem;color:var(--ink-faint);margin-top:.15rem;
  display:flex;gap:.45rem;flex-wrap:wrap;align-items:center}}
.pill{{font-family:var(--mono);font-size:.64rem;padding:.08rem .34rem;border-radius:2px;
  white-space:nowrap}}
.pill.fail{{background:var(--bad-soft);color:var(--bad)}}
.pill.ok{{background:var(--good-soft);color:var(--good)}}
.pill.fat{{background:var(--bad);color:var(--panel)}}
.pill.arm{{background:var(--panel-2);color:var(--ink-soft);border:1px solid var(--rule)}}

.detail{{min-width:0;display:grid;gap:1rem}}
.card{{border:1px solid var(--rule);background:var(--panel);border-radius:5px;min-width:0}}
.card>h2{{font-size:.76rem;font-family:var(--mono);letter-spacing:.09em;text-transform:uppercase;
  color:var(--ink-faint);margin:0;padding:.6rem .9rem;border-bottom:1px solid var(--rule);
  background:var(--panel-2);display:flex;justify-content:space-between;gap:.6rem;flex-wrap:wrap}}
.card .body{{padding:.9rem}}
pre{{margin:0;font-family:var(--mono);font-size:.78rem;line-height:1.55;white-space:pre-wrap;
  overflow-wrap:anywhere;max-height:46vh;overflow-y:auto;color:var(--ink)}}

.scores{{display:flex;gap:.5rem;flex-wrap:wrap;padding:.9rem;border-bottom:1px solid var(--rule)}}
.score{{border:1px solid var(--rule);border-radius:3px;padding:.3rem .55rem;min-width:0}}
.score .k{{font-family:var(--mono);font-size:.62rem;letter-spacing:.08em;text-transform:uppercase;
  color:var(--ink-faint)}}
.score .v{{font-family:var(--mono);font-size:1rem;font-weight:600}}
.score.s0 .v{{color:var(--bad)}} .score.s1 .v{{color:var(--warn)}} .score.s2 .v{{color:var(--good)}}
.deriv{{padding:0 .9rem .7rem;font-size:.82rem;color:var(--ink-soft)}}
.note{{padding:.7rem .9rem;border-top:1px solid var(--rule);font-size:.84rem;color:var(--ink-soft)}}

.req{{border-top:1px solid var(--rule);padding:.6rem .9rem}}
.req:first-of-type{{border-top:0}}
.req .h{{display:flex;gap:.5rem;align-items:baseline;flex-wrap:wrap}}
.req .id{{font-family:var(--mono);font-size:.76rem;overflow-wrap:anywhere}}
.req .ev{{font-size:.82rem;color:var(--ink-soft);margin-top:.25rem;overflow-wrap:anywhere}}
.req.violated{{background:var(--bad-soft)}}
.req.violated .id{{color:var(--bad);font-weight:600}}
.v-violated{{background:var(--bad);color:var(--panel)}}
.v-satisfied{{background:var(--good-soft);color:var(--good)}}
.v-not_evaluated{{background:var(--warn-soft);color:var(--warn)}}
.v-not_applicable{{background:var(--panel-2);color:var(--ink-faint)}}
.empty{{padding:2rem .9rem;text-align:center;color:var(--ink-faint);font-size:.9rem}}
@media (prefers-reduced-motion:reduce){{*{{animation:none!important;transition:none!important}}}}
</style>

<div class="wrap">
  <div class="bar">
    <div class="title">
      <h1>Trinity {corpus} Inspector</h1>
      <span class="meta">judge {judge} &middot; rubric {rubric} &middot; run {run} &middot; k=1</span>
    </div>
    <div class="filters">
      <div class="f"><label for="f-out">Outcome</label><select id="f-out">
        <option value="fail">Failed only</option><option value="all">All</option>
        <option value="pass">Passed only</option><option value="fatal">Fatal only</option>
      </select></div>
      <div class="f"><label for="f-st">Subtask</label><select id="f-st"></select></div>
      <div class="f"><label for="f-arm">Arm</label><select id="f-arm"></select></div>
      <div class="f"><label for="f-m">Model</label><select id="f-m"></select></div>
      <div class="f"><label for="f-rule">Violated rule</label><select id="f-rule"></select></div>
      <div class="f"><label for="f-q">Find app or system</label>
        <input id="f-q" type="search" placeholder="gromacs, polaris&hellip;" autocomplete="off"></div>
    </div>
    <div class="count" id="count"></div>
  </div>

  <div class="panes">
    <div class="list" id="list"></div>
    <div class="detail" id="detail"></div>
  </div>
</div>

<script id="data" type="application/json">{payload}</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
const $ = id => document.getElementById(id);
const esc = s => (s??'').replace(/[&<>]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;'}}[c]));
const uniq = (a) => [...new Set(a)].sort();

function fill(sel, vals, allLabel) {{
  sel.innerHTML = `<option value="">${{allLabel}}</option>` +
    vals.map(v => `<option value="${{esc(v)}}">${{esc(v)}}</option>`).join('');
}}
fill($('f-st'), uniq(D.cells.map(c => c.st)), 'All subtasks');
fill($('f-arm'), uniq(D.cells.map(c => c.arm)), 'Both arms');
fill($('f-m'), uniq(D.cells.map(c => c.m)), 'All models');
fill($('f-rule'), uniq(D.cells.flatMap(c => c.reqs.filter(r => r.v === 'violated').map(r => r.id))),
     'Any rule');

let sel = null;

function matches() {{
  const out = $('f-out').value, st = $('f-st').value, arm = $('f-arm').value,
        m = $('f-m').value, rule = $('f-rule').value, q = $('f-q').value.trim().toLowerCase();
  return D.cells.filter(c => {{
    if (out === 'fail' && c.pass) return false;
    if (out === 'pass' && !c.pass) return false;
    if (out === 'fatal' && !c.fatal) return false;
    if (st && c.st !== st) return false;
    if (arm && c.arm !== arm) return false;
    if (m && c.m !== m) return false;
    if (rule && !c.reqs.some(r => r.v === 'violated' && r.id === rule)) return false;
    if (q && !(`${{c.app}} ${{c.sys}} ${{c.m}}`.toLowerCase().includes(q))) return false;
    return true;
  }});
}}

function renderList() {{
  const rows = matches();
  const tot = D.cells.length;
  $('count').innerHTML = `<b>${{rows.length}}</b> of ${{tot}} cells`;
  if (!rows.length) {{
    $('list').innerHTML = '<div class="empty">No cells match these filters.</div>';
    $('detail').innerHTML = '<div class="card"><div class="empty">Nothing selected.</div></div>';
    sel = null; return;
  }}
  if (!sel || !rows.includes(sel)) sel = rows[0];
  $('list').innerHTML = rows.map((c, i) => `
    <button class="item" data-i="${{i}}" aria-current="${{c === sel}}">
      <div class="l1"><span class="nm">${{esc(c.app)}}@${{esc(c.sys)}}</span>
        <span class="pill ${{c.fatal ? 'fat' : (c.pass ? 'ok' : 'fail')}}">${{
          c.fatal ? 'FATAL' : (c.pass ? 'pass' : c.nv + ' viol')}}</span></div>
      <div class="l2"><span class="pill arm">${{esc(c.arm)}}</span>
        <span>${{esc(c.m)}}</span><span>&middot;</span><span>${{esc(c.st.split(' ')[0])}}</span></div>
    </button>`).join('');
  [...$('list').children].forEach(b => b.onclick = () => {{
    sel = rows[+b.dataset.i]; renderList(); renderDetail();
  }});
}}

function renderDetail() {{
  if (!sel) return;
  const c = sel, pk = `${{c.arm}}|${{c.st}}|${{c.app}}|${{c.sys}}`;
  const sc = (k, v) => `<div class="score s${{v}}"><div class="k">${{k}}</div><div class="v">${{v}}</div></div>`;
  $('detail').innerHTML = `
    <div class="card">
      <h2><span>Judge decision</span><span>${{esc(c.app)}}@${{esc(c.sys)}} &middot; ${{esc(c.m)}} &middot; ${{esc(c.arm)}}</span></h2>
      <div class="scores">
        ${{sc('correctness', c.c)}}${{sc('completeness', c.p)}}${{sc('usability', c.u)}}
        <div class="score"><div class="k">verdict</div>
          <div class="v" style="color:var(--${{c.pass ? 'good' : 'bad'}})">${{c.fatal ? 'FATAL' : (c.pass ? 'PASS' : 'FAIL')}}</div></div>
      </div>
      <div class="deriv">${{esc(c.deriv)}}</div>
      ${{c.reqs.map(r => `
        <div class="req ${{r.v}}">
          <div class="h"><span class="pill v-${{r.v}}">${{r.v}}</span>
            <span class="id">${{esc(r.id)}}</span>
            <span style="font-size:.7rem;color:var(--ink-faint)">${{esc(r.by)}}</span></div>
          ${{r.e ? `<div class="ev">${{esc(r.e)}}</div>` : ''}}
        </div>`).join('')}}
      ${{c.note ? `<div class="note"><b>Judge note.</b> ${{esc(c.note)}}</div>` : ''}}
    </div>
    <div class="card"><h2><span>Answer</span><span>${{esc(c.m)}}</span></h2>
      <div class="body"><pre>${{esc(c.a) || '(empty)'}}</pre></div></div>
    <div class="card"><h2><span>Prompt</span><span>${{esc(c.arm)}} arm</span></h2>
      <div class="body"><pre>${{esc(D.prompts[pk]) || '(not found)'}}</pre></div></div>
    <div class="card"><h2><span>Reference answer</span><span>shared across arms</span></h2>
      <div class="body"><pre>${{esc(D.refs[pk]) || '(none recorded)'}}</pre></div></div>`;
}}

['f-out','f-st','f-arm','f-m','f-rule'].forEach(id =>
  $(id).onchange = () => {{ sel = null; renderList(); renderDetail(); }});
$('f-q').oninput = () => {{ sel = null; renderList(); renderDetail(); }};
renderList(); renderDetail();
</script>
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="v10")
    ap.add_argument("--judge", default="gpt56sol")
    ap.add_argument("--rubric", default="r33")
    ap.add_argument("--run", type=int, default=1)
    ap.add_argument("--arms", default=",".join(ARMS),
                    help="comma-separated arm tags, e.g. bare_ho,cat_ho,rich_ho")
    ap.add_argument("--out", default="docs/v10_inspector.html")
    a = ap.parse_args()

    data = build(a.corpus, a.judge, a.rubric, a.run, tuple(a.arms.split(",")))
    # `</script>` inside any string would close the data block early and silently truncate
    # every cell after it.
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = HTML.format(corpus=a.corpus, judge=a.judge, rubric=a.rubric, run=a.run,
                       payload=payload)
    out = ROOT / a.out
    out.write_text(html, encoding="utf-8")
    n = len(data["cells"])
    print(f"{n} cells, {len(data['prompts'])} prompts -> {out} "
          f"({len(html)/1_048_576:.1f} MB)")
    fails = sum(1 for c in data["cells"] if not c["pass"])
    print(f"  {fails} failing cells, default view opens on those")
    return 0


if __name__ == "__main__":
    sys.exit(main())
