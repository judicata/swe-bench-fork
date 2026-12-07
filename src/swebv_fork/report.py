"""Phase 7: render results.json into a run page, a Markdown summary and a comparison page.

    python3 compare.py X Y [...] [--no-logs]                               -> runs/compare-X-vs-Y.html (step 2)
    python3 tools/report.py run --run-id X [--redacted] [--no-logs]       -> runs/X/report.html, runs/X/summary.md
    python3 tools/report.py compare --run-id X --run-id Y [--no-logs]     -> the comparison, without re-scoring

Self-contained HTML (inline CSS and SVG, no external requests), so it can be
archived with the run. Every count links to the instances behind it, and each
instance links to its logs (--no-logs leaves those links out, e.g. for a page
shared without the runs/ folder it points into). --redacted keeps bug ids and categories but
drops test names, code, bug titles and patches: test names describe what is
checked, so a full report shared outside the team leaks the hidden tests.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import os
from pathlib import Path

from jinja2 import Environment

from .common import BUILD, RUNS, Task, categories, dump_json, load_json

CATS = {c["id"]: c for c in categories()["categories"]}
KINDS = {k["id"]: k for k in categories()["bug_kinds"]}


# --------------------------------------------------------------------------- helpers
def split(s: dict, short: bool = False) -> str:
    """Original bugs by how far they were fixed: all tests pass / some / none."""
    if not s or not s.get("of"):
        return "–"
    if short:
        return f"{s['fixed']} / {s['partly']} / {s['not_fixed']} (of {s['of']})"
    return f"{s['fixed']} fixed, {s['partly']} partly fixed, {s['not_fixed']} not fixed (of {s['of']})"


def pct(r) -> str:
    if not r or r.get("rate") is None:
        return "–"
    return f"{r['count']}/{r['of']} ({100 * r['rate']:.0f}%)"


def bar_svg(items: list[tuple[str, float, str]], width: int = 360) -> str:
    """Horizontal bars, values in [0,1]."""
    h = 22 * len(items) + 6
    out = [f'<svg class="bars" viewBox="0 0 {width} {h}" width="100%" role="img">']
    for i, (label, v, title) in enumerate(items):
        y = 4 + 22 * i
        w = max(0.0, min(1.0, v or 0)) * (width - 140)
        out.append(f'<text x="0" y="{y + 13}" class="bl">{html.escape(label)}</text>')
        out.append(f'<rect x="120" y="{y}" width="{width - 140}" height="16" class="bg"/>')
        out.append(f'<rect x="120" y="{y}" width="{w:.1f}" height="16" class="fg"><title>{html.escape(title)}</title></rect>')
        out.append(f'<text x="{min(124 + w, width - 36):.1f}" y="{y + 13}" class="bv">{100 * (v or 0):.0f}%</text>')
    out.append("</svg>")
    return "".join(out)


def instance_lists(res: dict) -> dict[str, list[str]]:
    I = res["instances"]
    L = {
        "resolved": [i for i, r in I.items() if r["resolved"]],
        "resolved_repaired": [i for i, r in I.items() if r["resolved_repaired"]],
        "repaired_differs": [i for i, r in I.items() if r["resolved_repaired"] != r["resolved"]],
        "not_resolved": [i for i, r in I.items() if not r["resolved"]],
        "task_aligned_resolved": [i for i, r in I.items() if r["task_aligned_resolved"]],
        "task_aligned_not_scored": [i for i, r in I.items() if r["task_aligned_resolved"] is None],
        "penalized": [i for i, r in I.items() if r["task_aligned_resolved"] and not r["resolved"]],
        "credited_beyond": [i for i, r in I.items() if r["resolved"] and r["task_aligned_resolved"] is False],
        "clean_resolved": [i for i, r in I.items() if r["resolved"] and not r["introduced_regression"]],
        "resolved_but_buggy": [i for i, r in I.items() if r["resolved"] and r["introduced_regression"]],
        "introduced_regression": [i for i, r in I.items() if r["introduced_regression"]],
        "split_disagreements": [i for i, r in I.items() if r["split_disagreements"]],
    }
    for s in ("valid", "empty_patch", "apply_failed", "infra"):
        L["status_" + s] = [i for i, r in I.items() if r["run_status"] == s]
    for a in (True, False):
        for b in (True, False):
            L[f"oa_{a}_{b}"] = [i for i, r in I.items() if r["resolved"] == a and r["task_aligned_resolved"] is b]
            L[f"or_{a}_{b}"] = [i for i, r in I.items() if r["has_regression_tests"] and r["run_status"] == "valid"
                                and r["resolved"] == a and r["introduced_regression"] == b]
    return L


TEMPLATE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }}</title>
<style>
:root{--fg:#1d2330;--mut:#5b6474;--bg:#fff;--card:#f5f6f8;--line:#dfe2e7;--acc:#3a6ea5;--bad:#b4442f;--ok:#2f7d4f}
@media (prefers-color-scheme: dark){:root{--fg:#e6e8ec;--mut:#9aa3b2;--bg:#15181d;--card:#1e232a;--line:#323943;--acc:#7aa7d9;--bad:#e07a62;--ok:#6fc28f}}
body{font:14px/1.45 system-ui,sans-serif;color:var(--fg);background:var(--bg);margin:0;padding:24px 16px;max-width:1100px;margin-inline:auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px;border-bottom:1px solid var(--line);padding-bottom:4px}
.mut{color:var(--mut)}a{color:var(--acc)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px}
.tile{background:var(--card);border-radius:8px;padding:10px 12px}.tile .v{font-size:20px;font-weight:600}
table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid var(--line);padding:4px 6px;text-align:left;vertical-align:top}
.scroll{overflow-x:auto}.bad{color:var(--bad)}.ok{color:var(--ok)}
code,pre{font:12px/1.4 ui-monospace,monospace}pre{background:var(--card);padding:8px;overflow-x:auto;max-height:420px}
details{margin:6px 0}summary{cursor:pointer}
.bars .bl,.bars .bv{font-size:11px;fill:var(--fg)}.bars .bg{fill:var(--card)}.bars .fg{fill:var(--acc)}
.xt td,.xt th{text-align:center}
</style></head><body>
<h1>{{ title }}</h1>
<div class="mut">Agent <b>{{ r.agent }}</b> · run <code>{{ r.run_id }}</code> · started {{ r.run_started }} · fork {{ r.fork_version }} · swebench {{ r.swebench_version }} · backend {{ r.backend }} · valid instances {{ a.run_status.valid }}/{{ n }}{% if redacted %} · <b>redacted</b>{% endif %}</div>

<h2>Headline</h2>
<div class="tiles">
{% for key,label,lst in tiles %}<div class="tile"><div class="mut">{{ label }}</div><div class="v"><a href="#list-{{ lst }}">{{ pct(a[key]) }}</a></div></div>{% endfor %}
</div>
<p class="mut">Counts beside every rate. "Repaired setup" = the official tests and rules with known setup defects fixed (pass R; see the README's Repairs){% if lists.repaired_differs %}; it differs from the official verdict on <a href="#list-repaired_differs">{{ lists.repaired_differs|length }} instance(s)</a>{% endif %}. Task-aligned = categories {{ r.task_aligned_categories|join(', ') }} all pass in pass B and no PASS_TO_PASS test breaks in pass R (tests ruled E, wrong, excepted).
It is scored only over the {{ a.task_aligned_resolved.of }} instances with at least one such test{% if a.task_aligned_not_scored.count %}; <a href="#list-task_aligned_not_scored">{{ a.task_aligned_not_scored.count }} have none</a> (their hidden tests check nothing the task asks for) and are left out of it and of the table below{% endif %}.</p>

<h2>Where the official suite over- or under-credits</h2>
<div class="tiles">
<div><table class="xt"><tr><th></th><th>task-aligned ✓</th><th>task-aligned ✗</th></tr>
<tr><th>official ✓</th><td><a href="#list-oa_True_True">{{ a.crosstab_official_x_aligned.True_True }}</a></td><td><a href="#list-oa_True_False">{{ a.crosstab_official_x_aligned.True_False }}</a></td></tr>
<tr><th>official ✗</th><td><a href="#list-oa_False_True">{{ a.crosstab_official_x_aligned.False_True }}</a></td><td><a href="#list-oa_False_False">{{ a.crosstab_official_x_aligned.False_False }}</a></td></tr></table>
<p class="mut">Official ✗ / aligned ✓: penalized only for tests outside the task.</p></div>
<div><table class="xt"><tr><th></th><th>regression ✓</th><th>no regression</th></tr>
<tr><th>official ✓</th><td><a href="#list-or_True_True">{{ a.crosstab_official_x_regression.True_True }}</a></td><td><a href="#list-or_True_False">{{ a.crosstab_official_x_regression.True_False }}</a></td></tr>
<tr><th>official ✗</th><td><a href="#list-or_False_True">{{ a.crosstab_official_x_regression.False_True }}</a></td><td><a href="#list-or_False_False">{{ a.crosstab_official_x_regression.False_False }}</a></td></tr></table>
<p class="mut">Valid instances with regression tests only. Official ✓ / regression ✓: bugs the official suite misses.</p></div>
</div>

<h2>Categories (pass B)</h2>
<div class="tiles"><div class="scroll"><table><tr><th>Category</th><th>Tests passed</th><th>Instances clean</th></tr>
{% for c,v in a.categories.items() %}<tr><td><b>{{ c }}</b> {{ CATS[c].label }}{% if CATS[c].task_aligned %} <span class="mut">(task-aligned)</span>{% endif %}</td><td>{{ pct(v.pass_rate) }}</td><td>{{ pct(v.clean_rate) }}</td></tr>{% endfor %}
</table></div><div>{{ cat_svg|safe }}</div></div>

<h2>Bugs (pass C)</h2>
<p>Bugs the issue describes: {{ split(a.issue_bugs) }} (backed by an official test: {{ split(a.issue_bugs_backed) }}; not backed: {{ split(a.issue_bugs_not_backed) }}) · adjacent bugs (not described by the issue): {{ split(a.adjacent_bugs) }} · regressions introduced: {{ a.regressions_introduced.count }}/{{ a.regressions_introduced.of }} ({{ a.regressions_introduced.error_only }} only by error/missing, e.g. an import error, review by hand) Original bugs are counted per bug (parts such as B1a and B1b together), grouped by the ruling in bug_split.tsv.</p>
<div class="scroll"><table><tr><th>Bug</th><th>Kind</th><th>Instance</th><th>Outcome</th><th>Validation</th>{% if not redacted %}<th>Title</th>{% endif %}</tr>
{% for iid,b in bugs %}<tr><td>{{ b.id }}</td><td>{{ b.scope ~ ' bug' if b.kind == 'original' else b.kind }}</td><td><a href="#inst-{{ iid }}">{{ iid }}</a></td>
<td class="{{ 'bad' if b.outcome in ('introduced','not_fixed') else 'ok' if b.outcome in ('fixed','avoided') else '' }}">{{ b.outcome }}{% if b.error_only %} (error){% endif %}</td>
<td>{{ b.validation }}{% if b.kind=='regression' %}{{ ', proven' if b.proven else ', unproven' }}{% endif %}{% if not b.counted %} · not counted{% endif %}</td>{% if not redacted %}<td>{{ b.title }}</td>{% endif %}</tr>{% endfor %}
</table></div>

<h2>Data quality</h2>
<ul>
<li>Run status: {% for s,v in a.run_status.items() %}<a href="#list-status_{{ s }}">{{ s }} {{ v }}</a>{{ ', ' if not loop.last }}{% endfor %}</li>
<li>Split disagreements (fidelity check): <a href="#list-split_disagreements">{{ a.split_disagreements.count }}</a></li>
<li>Quarantined tests (excluded from scores): {{ quarantined|length }}{% if quarantined and not redacted %}: {{ quarantined|join(', ') }}{% endif %}</li>
<li>Unproven regression tests (counted, no known-bad patch yet): {{ unproven|length }}{% if unproven %}: {{ unproven|join(', ') }}{% endif %}</li>
<li>Bugs not counted (excluded, mismatched or not validated): {{ uncounted|length }}{% if uncounted %}: {{ uncounted|join(', ') }}{% endif %}</li>
</ul>

<h2>Instance lists</h2>
{% for k,lst in lists.items() %}<details id="list-{{ k }}"><summary>{{ k }} ({{ lst|length }})</summary>{% for i in lst %}<a href="#inst-{{ i }}">{{ i }}</a>{{ ', ' if not loop.last }}{% endfor %}</details>{% endfor %}

<h2>Per instance</h2>
{% for iid,x in inst %}<details id="inst-{{ iid }}"><summary><b>{{ iid }}</b> · {{ x.run_status }} · official {{ '✓' if x.resolved else '✗' }} · aligned {{ '—' if x.task_aligned_resolved is none else ('✓' if x.task_aligned_resolved else '✗') }}{% if x.introduced_regression %} · <span class="bad">regression</span>{% endif %}</summary>
{% if logs %}<p>Logs: {% for p,l in x.logs.items() %}{% if l %}<a href="{{ rel }}{{ l }}/test_output.txt">pass {{ p }}</a> {% endif %}{% endfor %}</p>{% endif %}
<table><tr><th>Category</th><th>Outcome</th>{% if not redacted %}<th>Test</th>{% endif %}<th>On base</th></tr>
{% for t in x.pass_b %}<tr><td>{{ t.category }}</td><td class="{{ 'ok' if t.outcome=='pass' else 'bad' }}">{{ t.outcome }}{% if t.quarantined %} (quarantined){% endif %}</td>{% if not redacted %}<td><code>{{ t.test }}</code></td>{% endif %}<td>{{ t.base or '' }}</td></tr>{% endfor %}
</table>
{% if x.split_disagreements %}<p class="bad">Split disagreements: {% for d in x.split_disagreements %}{{ d.test if not redacted else 'one test' }} (A {{ d.pass_a }}, splits {{ d.splits|join('/') }}) {% endfor %}</p>{% endif %}
{% if x.bugs %}<table><tr><th>Bug</th><th>Kind</th><th>Outcome</th>{% if not redacted %}<th>Tests</th>{% endif %}</tr>
{% for b in x.bugs %}<tr><td>{{ b.id }}</td><td>{{ b.kind }}</td><td>{{ b.outcome }}</td>{% if not redacted %}<td>{% for t,o in b.tests.items() %}<code>{{ t }}</code> {{ o }}<br>{% endfor %}</td>{% endif %}</tr>{% endfor %}</table>{% endif %}
{% if not redacted and patches.get(iid) %}<details><summary>Agent patch</summary><pre>{{ patches[iid] }}</pre></details>{% endif %}
</details>{% endfor %}
</body></html>"""

COMPARE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }}</title><style>
:root{--fg:#1d2330;--mut:#5b6474;--bg:#fff;--line:#dfe2e7;--acc:#3a6ea5}
@media (prefers-color-scheme: dark){:root{--fg:#e6e8ec;--mut:#9aa3b2;--bg:#15181d;--line:#323943;--acc:#7aa7d9}}
body{font:14px/1.45 system-ui,sans-serif;color:var(--fg);background:var(--bg);padding:24px 16px;max-width:1100px;margin:0 auto}
table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid var(--line);padding:4px 6px;text-align:left}.mut{color:var(--mut)}a{color:var(--acc)}.scroll{overflow-x:auto}
details{border-bottom:1px solid var(--line);padding:6px 0}summary{cursor:pointer}.chg{color:#b5651d}
table.det td{vertical-align:top;font-size:13px}table.det td.lbl{max-width:22em}table.det ul{margin:2px 0 0;padding-left:1.1em;font-size:12px;color:var(--mut)}
td.ok{color:#2e7d32}td.bad{color:#c62828}td.part{color:#b5651d}@media (prefers-color-scheme: dark){td.ok{color:#7bc47f}td.bad{color:#ef8a80}td.part{color:#e0a060}}
td.win{color:#2e7d32;font-weight:700}td.lose{color:#c62828;font-weight:700}@media (prefers-color-scheme: dark){td.win{color:#7bc47f}td.lose{color:#ef8a80}}
.info{display:inline-flex;align-items:center;justify-content:center;width:1.15em;height:1.15em;margin-left:4px;border:1px solid var(--mut);border-radius:50%;color:var(--mut);font:600 10px/1 system-ui,sans-serif;cursor:help;vertical-align:1px}
.info:hover,.info:focus{color:var(--acc);border-color:var(--acc);outline:none}
#tip{position:fixed;z-index:10;max-width:min(24em,calc(100vw - 24px));padding:7px 9px;border-radius:6px;background:var(--fg);color:var(--bg);font-size:12.5px;line-height:1.4;box-shadow:0 2px 8px rgba(0,0,0,.2);pointer-events:none}
</style></head><body><h1>{{ title }}</h1>
<p class="mut">fork {{ fork }} · over the same {{ n }} instances{% if left_out %} (the tasks every run has; left out: {{ left_out }}){% endif %}. <a href="#details">Instance details</a> below.</p>
<div class="scroll"><table><tr><th>Metric</th>{% for r in runs %}<th>{{ r.agent }}<br><span class="mut">{{ r.run_id }}</span></th>{% endfor %}</tr>
{% for m in metrics %}<tr><td>{{ m.label }}{% if m.help %}<span class="info" tabindex="0" role="img" aria-label="{{ m.help }}" data-tip="{{ m.help }}">i</span>{% endif %}</td>{% for v in m.vals %}<td class="{{ m.cls[loop.index0] }}">{{ v }}</td>{% endfor %}</tr>{% endfor %}
</table></div>
<p class="mut">{% if runs|length > 1 %}<b style="color:#2e7d32">Green</b>: the best of these runs on that row; <b style="color:#c62828">red</b>: the worst. {% endif %}Hover over or tap <span class="info" aria-hidden="true" style="cursor:default">i</span> for what a row counts.</p>
{% if runs|length > 1 %}<h2>Instances whose outcome changed</h2>
<p class="mut">One cell per run: ✓ officially resolved (pass A), ✗ not resolved; "regr" means the patch also introduced at least one counted regression (pass C). Only instances where the runs' cells differ are listed.</p>
<div class="scroll"><table><tr><th>Instance</th>{% for r in runs %}<th>{{ r.agent }}</th>{% endfor %}</tr>
{% for iid,vals in changed %}<tr><td><a href="#inst-{{ iid }}">{{ iid }}</a></td>{% for v in vals %}<td>{{ v }}</td>{% endfor %}</tr>{% endfor %}</table></div>
{% endif %}

<h2 id="details">Instance details</h2>
<p class="mut">How each run handled each instance. ✓ passed / fixed / avoided, ◐ partly fixed (some of the bug's tests pass), ✗ failed / not fixed / introduced, — not scored. Failed tests are listed by name. Bugs are the extra tests of pass C: issue bugs (backed: an official test that checks the task catches the bug), adjacent bugs and regressions.</p>
{% for d in details %}<details id="inst-{{ d.iid }}"><summary><b>{{ d.iid }}</b>{% if d.changed %} · <span class="chg">outcome differs</span>{% endif %} · <span class="mut">{{ d.task }}</span></summary>
<div class="scroll"><table class="det"><tr><th></th>{% for r in runs %}<th>{{ r.agent }}</th>{% endfor %}</tr>
{% for row in d.rows %}<tr><td class="lbl"{% if row.title %} title="{{ row.title }}"{% endif %}>{{ row.label }}</td>{% for c in row.cells %}<td class="{{ c.cls }}">{{ c.text }}{% if c.names %}<ul>{% for it in c.names %}<li>{{ it }}</li>{% endfor %}</ul>{% endif %}{% if c.links %}{% for name, href in c.links %}<a href="{{ href }}">{{ name }}</a>{{ ' · ' if not loop.last }}{% endfor %}{% endif %}</td>{% endfor %}</tr>
{% endfor %}</table></div></details>
{% endfor %}
<div id="tip" role="tooltip" hidden></div>
<script>
(function(){var tip=document.getElementById("tip"),cur=null;
function show(e){cur=e;tip.textContent=e.getAttribute("data-tip");tip.hidden=false;
var r=e.getBoundingClientRect(),w=tip.offsetWidth,h=tip.offsetHeight;
var x=Math.min(Math.max(8,r.left),innerWidth-w-8),y=r.bottom+6;if(y+h>innerHeight-8)y=r.top-h-6;
tip.style.left=x+"px";tip.style.top=y+"px";}
function hide(){cur=null;tip.hidden=true;}
document.querySelectorAll(".info").forEach(function(e){
e.addEventListener("mouseenter",function(){show(e)});e.addEventListener("mouseleave",hide);
e.addEventListener("focus",function(){show(e)});e.addEventListener("blur",hide);
e.addEventListener("click",function(ev){ev.preventDefault();cur===e?hide():show(e)});});
addEventListener("scroll",hide,true);addEventListener("keydown",function(ev){if(ev.key==="Escape")hide()});})();
function openTarget(){var e=document.getElementById(decodeURIComponent(location.hash.slice(1)));if(e&&e.tagName==="DETAILS"){e.open=true;e.scrollIntoView();}}
addEventListener("hashchange",openTarget);openTarget();
</script>
</body></html>"""


def load_results(runs: Path, run_id: str) -> dict:
    from .score import SCHEMA_VERSION

    res = load_json(runs / run_id / "results.json")
    if res.get("schema_version") != SCHEMA_VERSION:
        raise SystemExit(f"runs/{run_id}/results.json is schema {res.get('schema_version')}, this report needs "
                         f"{SCHEMA_VERSION}: re-score it first (python3 compare.py re-scores; or python3 tools/score.py --run-id {run_id})")
    return res


def render_run(run_id: str, runs: Path, redacted: bool, logs: bool = True) -> tuple[str, str]:
    res = load_results(runs, run_id)
    a = res["aggregates"]
    n = len(res["instances"])
    bugs = [(iid, b) for iid, x in sorted(res["instances"].items()) for b in x["bugs"]]
    quarantined, unproven, uncounted = [], [], []
    for iid, x in res["instances"].items():
        for t in x["pass_b"]:
            if t["quarantined"]:
                quarantined.append(f"{iid}:{t['test']}" if not redacted else iid)
        for b in x["bugs"]:
            if b["kind"] == "regression" and b["validation"] == "unproven":
                unproven.append(f"{iid}:{b['id']}")
            if b["validation"] not in ("validated", "unproven"):
                uncounted.append(f"{iid}:{b['id']} ({b['validation']})")
    patches = {}
    pf = runs / run_id / "preds.jsonl"
    if pf.exists() and not redacted:
        for l in pf.read_text().splitlines():
            if l.strip():
                p = json.loads(l)
                patches[p["instance_id"]] = p.get("model_patch") or ""
    cat_svg = bar_svg([(f"{c} {CATS[c]['label']}", v["pass_rate"]["rate"] or 0, pct(v["pass_rate"])) for c, v in a["categories"].items()])
    tiles = [
        ("official_resolved", "Official resolved", "resolved"),
        ("official_resolved_repaired", "Official resolved, repaired setup", "resolved_repaired"),
        ("task_aligned_resolved", "Task-aligned resolved", "task_aligned_resolved"),
        ("clean_resolved", "Clean resolved", "clean_resolved"),
        ("resolved_but_buggy", "Resolved but buggy", "resolved_but_buggy"),
        ("regression_rate", "Regression rate", "introduced_regression"),
        ("issue_bugs_fixed", "Issue bugs fixed", "resolved"),
        ("adjacent_bugs_fixed", "Adjacent bugs fixed", "resolved"),
    ]
    env = Environment(autoescape=True)
    title = f"SWE-bench Verified fork — {res['agent']}" + (" (redacted)" if redacted else "")
    page = env.from_string(TEMPLATE).render(
        title=title, r=res, a=a, n=n, tiles=tiles, pct=pct, split=split, CATS=CATS, cat_svg=cat_svg, bugs=bugs,
        quarantined=quarantined, unproven=unproven, uncounted=uncounted, lists=instance_lists(res),
        inst=sorted(res["instances"].items()), redacted=redacted, patches=patches, rel="../../", logs=logs,
    )
    md = [
        f"**SWE-bench Verified fork — {res['agent']}** (run `{run_id}`, fork {res['fork_version']}, valid {a['run_status']['valid']}/{n})",
        "",
        f"- Official resolved: {pct(a['official_resolved'])}; with the test setup repaired: {pct(a['official_resolved_repaired'])}"
        f" (differs on: {', '.join(res['aggregates']['repaired_vs_official']['now_resolved'] + res['aggregates']['repaired_vs_official']['now_unresolved']) or 'none'})",
        f"- Task-aligned resolved (A + PASS_TO_PASS): {pct(a['task_aligned_resolved'])}"
        f" (over the instances with an A test; {a['task_aligned_not_scored']['count']} have none);"
        f" penalized only for non-task tests: {a['penalized_for_unrequested']['count']}",
        f"- Clean resolved (no regression introduced): {pct(a['clean_resolved'])}",
        f"- Resolved but buggy: {pct(a['resolved_but_buggy'])}; regression rate: {pct(a['regression_rate'])}",
        f"- Bugs the issue describes: {split(a['issue_bugs'])}",
        f"  - backed by an official test: {split(a['issue_bugs_backed'])}; not backed: {split(a['issue_bugs_not_backed'])}",
        f"- Adjacent bugs: {split(a['adjacent_bugs'])}",
        "- Categories (tests passed): " + "; ".join(f"{c} {pct(v['pass_rate'])}" for c, v in a["categories"].items()),
        f"- Data quality: split disagreements {a['split_disagreements']['count']}, quarantined {len(quarantined)}, unproven regressions {len(unproven)}",
    ]
    return page, "\n".join(md) + "\n"


# the comparison's top rows: (explanation shown by the info icon, which value is best)
ROW_HELP = {
    "Official resolved": ("The official SWE-bench score: tasks where every official hidden test passes.", "high"),
    "Official resolved, repaired setup": (
        "The official score with three tasks' broken official test setups repaired (a test file that imports a "
        "name only the official fix adds, and test files the grading script can't reset), and Django's test "
        "output read correctly.", "high"),
    "Task-aligned resolved": (
        "Tasks where every official test that checks what the task asks for passes, and no existing test broke. "
        "Tasks with no such test are left out.", "high"),
    "Introduced a regression": (
        "Tasks where the fix broke something the original code got right, as the fork's extra tests check. "
        "Lower is better.", "low"),
    "Checks for what the task asks for": (
        "Official hidden tests passed, counting only tests that check what the task asks for.", "high"),
    "Checks for something else": (
        "Official hidden tests passed, counting only tests that check something the task doesn't ask for: an "
        "exact message, a name only the official fix uses, an extra feature, or behaviour the task contradicts. "
        "A correct fix can fail these, so no run is marked best or worst here.", None),
    "Issue bugs: fixed / partly / not fixed": (
        "Bugs the issue describes, checked by the fork's extra tests. Fixed: all the bug's tests pass. Partly: "
        "some pass. Not fixed: none pass. Best and worst go by bugs fully fixed.", "high"),
    "… backed by an official test": (
        "The issue bugs that an official test checking what the task asks for also catches.", "high"),
    "… not backed by an official test": (
        "The issue bugs that no official test checking what the task asks for catches: the official score "
        "can't tell whether they were fixed.", "high"),
    "Adjacent bugs: fixed / partly / not fixed": (
        "Bugs next to the issue's that the issue doesn't describe, checked by the fork's extra tests; counted "
        "like the issue bugs.", "high"),
    "Regressions introduced": (
        "Distinct regressions the fixes introduced across all tasks: bugs the original code didn't have. "
        "Lower is better.", "low"),
}


def _mark_best_worst(metrics: list[dict]) -> None:
    """Each top row's best values (class "win") and worst (class "lose"), when the runs differ."""
    for m in metrics:
        better = ROW_HELP.get(m["label"], ("", None))[1]
        keys = m.pop("keys")
        m["help"] = ROW_HELP.get(m["label"], ("", None))[0]
        m["cls"] = [""] * len(keys)
        known = [k for k in keys if k is not None]
        if better is None or len(set(known)) < 2:
            continue
        best, worst = (max(known), min(known)) if better == "high" else (min(known), max(known))
        m["cls"] = ["win" if k == best else "lose" if k == worst else "" for k in keys]


def render_compare(run_ids: list[str], runs: Path, logs: bool = True) -> str:
    rs = [load_results(runs, r) for r in run_ids]
    forks = {r["fork_version"] for r in rs}
    if len(forks) > 1:
        raise SystemExit(f"refusing to compare runs across fork versions: {sorted(forks)}")
    ids = sorted(set.intersection(*(set(r["instances"]) for r in rs)))
    if not ids:
        raise SystemExit("these runs have no task in common: " + ", ".join(run_ids))
    # every row counts only the tasks all the runs have
    from .score import aggregate
    aggs = [aggregate(r["instances"], ids) for r in rs]
    flags = {
        "Official resolved": lambda x: x["resolved"],
        "Official resolved, repaired setup": lambda x: x["resolved_repaired"],
        "Task-aligned resolved": lambda x: x["task_aligned_resolved"],
        "Introduced a regression": lambda x: x["introduced_regression"],
    }
    metrics = []
    for label, f in flags.items():
        # a metric a task is not scored on (null) leaves that task out of the pairing
        ids_f = [i for i in ids if all(f(r["instances"][i]) is not None for r in rs)]
        vecs = [[1.0 if f(r["instances"][i]) else 0.0 for i in ids_f] for r in rs]
        vals = [f"{int(sum(v))}/{len(ids_f)}" for v in vecs]
        metrics.append({"label": label, "vals": vals, "keys": [sum(v) for v in vecs]})
    # official hidden checks by what they check: the task-aligned categories, and
    # every other ruled category (unchanged existing tests and the unruled suite left out)
    aligned = {c["id"] for c in categories()["categories"] if c.get("task_aligned")}
    other = {c["id"] for c in categories()["categories"] if not c.get("task_aligned")} - {"N", "P"}
    for label, cats in (("Checks for what the task asks for", aligned), ("Checks for something else", other)):
        vals, keys = [], []
        for a in aggs:
            cs = [v["pass_rate"] for k, v in a["categories"].items() if k in cats]
            vals.append(f"{sum(c['count'] for c in cs)}/{sum(c['of'] for c in cs)}")
            keys.append(sum(c["count"] for c in cs))
        metrics.append({"label": label, "vals": vals, "keys": keys})
    for key, label in (("issue_bugs", "Issue bugs: fixed / partly / not fixed"),
                       ("issue_bugs_backed", "… backed by an official test"),
                       ("issue_bugs_not_backed", "… not backed by an official test"),
                       ("adjacent_bugs", "Adjacent bugs: fixed / partly / not fixed")):
        # ranked by bugs fully fixed, then partly fixed
        metrics.append({"label": label, "vals": [split(a[key], short=True) for a in aggs],
                        "keys": [(a[key]["fixed"], a[key]["partly"]) if a[key].get("of") else None for a in aggs]})
    metrics.append({"label": "Regressions introduced", "vals": [
        str(a["regressions_introduced"]["count"]) for a in aggs],
        "keys": [a["regressions_introduced"]["count"] for a in aggs]})
    _mark_best_worst(metrics)
    changed = []
    for i in ids:
        vals = []
        for r in rs:
            x = r["instances"][i]
            vals.append(("✓" if x["resolved"] else "✗") + (" regr" if x["introduced_regression"] else ""))
        if len(set(vals)) > 1:
            changed.append((i, vals))
    changed_ids = {i for i, _ in changed}
    details = [instance_detail(i, rs, i in changed_ids, logs) for i in ids]
    env = Environment(autoescape=True)
    return env.from_string(COMPARE).render(
        title="Comparison: " + " vs ".join(r["agent"] for r in rs), runs=rs, metrics=metrics,
        changed=changed, n=len(ids), fork=forks.pop(), details=details,
        left_out=", ".join(f"{len(r['instances']) - len(ids)} of {r['run_id']}'s tasks" for r in rs if len(r["instances"]) > len(ids)),
    )


def _mark(v):
    return {"text": "—", "cls": ""} if v is None else {"text": "✓" if v else "✗", "cls": "ok" if v else "bad"}


def _short(t: str, n: int = 70) -> str:
    t = " ".join(str(t).split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def instance_detail(iid: str, rs: list[dict], changed: bool, logs: bool = True) -> dict:
    """Rows comparing how each run handled one instance (columns = runs)."""
    task = Task(iid)
    first = next((l.strip() for l in task.problem_statement.splitlines() if l.strip()), "").lstrip("#").strip()
    up = task.tests
    f2p, p2p = set(up["FAIL_TO_PASS"]), set(up["PASS_TO_PASS"])
    xs = [r["instances"][iid] for r in rs]
    rows = []
    if any(x["run_status"] != "valid" for x in xs):
        rows.append({"label": "Run status", "cells": [
            {"text": x["run_status"], "cls": "" if x["run_status"] == "valid" else "bad"} for x in xs]})
    rows.append({"label": "Official resolved", "cells": [_mark(x["resolved"]) for x in xs]})
    repaired = load_json(BUILD / "manifest.json").get("counts", {}).get("pass_r_repaired", [])
    if any(x["resolved_repaired"] != x["resolved"] for x in xs) or iid in repaired:
        rows.append({"label": "Official resolved, repaired setup", "cells": [_mark(x["resolved_repaired"]) for x in xs]})
    rows.append({"label": "Task-aligned resolved", "cells": [_mark(x["task_aligned_resolved"]) for x in xs]})

    def failed_official(x):
        bad = [t for t, o in x["pass_a"].items() if (o not in ("pass", "skipped") if t in p2p else o != "pass")]
        return sorted(bad, key=lambda t: (t not in f2p, t))

    cells = []
    for x in xs:
        bad = failed_official(x)
        cells.append({"text": "none" if not bad else str(len(bad)), "cls": "ok" if not bad else "bad",
                      "names": [("F2P " if t in f2p else "P2P ") + _short(t) for t in bad][:12]})
    rows.append({"label": "Official tests failed", "cells": cells})

    # bugs, in the order of the task's records: original bugs by bug, then regressions
    titles = {b["id"]: b.get("title", "") for b in task.bugs()}
    for ob in sorted(xs[0]["original_bugs"], key=lambda o: int(re.sub(r"\D", "", o["bug"]) or 0)):
        recs = ob["records"]
        title = " · ".join(titles.get(r, "") for r in recs)
        cells = []
        for x in xs:
            b = next(o for o in x["original_bugs"] if o["bug"] == ob["bug"])
            parts = [p for p in x["bugs"] if p["id"] in recs]
            failed = sum(o != "pass" for p in parts for o in p["tests"].values())
            total = sum(len(p["tests"]) for p in parts)
            c = _mark(None if b["outcome"] == "invalid" else b["outcome"] == "fixed")
            if b.get("fix_level") == "partly":
                c = {"text": f"◐ partly: {failed}/{total} tests failed", "cls": "part"}
            elif b["outcome"] == "not_fixed":
                c["text"] += f" not fixed: {failed}/{total} tests failed"
            if not b["counted"]:
                c["text"] += " (not counted)"
            cells.append(c)
        kind = ob["scope"] + " bug"
        if ob.get("backed") is not None:
            kind += ", backed" if ob["backed"] else ", not backed"
        rows.append({"label": f"{ob['bug']} · {kind}: {_short(title, 60)}", "title": title, "cells": cells})
    for reg in sorted((b for b in xs[0]["bugs"] if b["kind"] == "regression"),
                      key=lambda b: (int(re.sub(r"\D", "", b["id"]) or 0), b["id"])):
        cells = []
        for x in xs:
            b = next(o for o in x["bugs"] if o["id"] == reg["id"])
            c = _mark(None if b["outcome"] == "invalid" else b["outcome"] == "avoided")
            c["text"] = {"introduced": "✗ introduced", "avoided": "✓ avoided"}.get(b["outcome"], c["text"])
            if not b["counted"]:
                c["text"] += " (not counted)"
            cells.append(c)
        rows.append({"label": f"{reg['id']} · regression: {_short(reg['title'], 60)}", "title": reg["title"], "cells": cells})

    if logs:
        cells = []
        for r, x in zip(rs, xs):
            links = []
            for p in "abcr":
                if x["logs"].get(p):
                    links.append((f"pass {p.upper()}", x["logs"][p].split("/", 1)[1] + "/test_output.txt"))
            cells.append({"text": "", "cls": "", "links": links})
        rows.append({"label": "Logs", "cells": cells})
    return {"iid": iid, "task": _short(first, 100), "changed": changed, "rows": rows}


def compare_main(argv=None) -> int:
    """Step 2: re-score a set of runs with the current code and write their comparison page.

        python3 compare.py RUN [RUN ...] [-o comparison.html]
    """
    from . import score

    ap = argparse.ArgumentParser(description=compare_main.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_id", nargs="+", help="run ids (folders under runs/), in the order of the page's columns")
    ap.add_argument("-o", "--output", type=Path, help="where to write the page (default: runs/compare-<run>-vs-<run>….html)")
    ap.add_argument("--no-logs", action="store_true", help="leave out the links to the runs' test logs")
    ap.add_argument("--runs", type=Path, default=RUNS)
    args = ap.parse_args(argv)
    for rid in args.run_id:
        if not (args.runs / rid / "run.json").exists():
            raise SystemExit(f"no run {rid!r} in {args.runs} (no run.json); run it with run.py first")
        old = args.runs / rid / "results.json"
        agent = load_json(old).get("agent") if old.exists() else None
        old.write_text(dump_json(score.score(rid, args.runs, agent=agent or rid)))
    page = render_compare(args.run_id, args.runs, logs=not args.no_logs)
    out = args.output or args.runs / ("compare-" + "-vs-".join(args.run_id) + ".html")
    out.write_text(page)
    print(f"wrote {out}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--run-id", required=True)
    r.add_argument("--redacted", action="store_true")
    c = sub.add_parser("compare")
    c.add_argument("--run-id", action="append", required=True)
    for p in (r, c):
        p.add_argument("--runs", type=Path, default=RUNS)
        p.add_argument("--no-logs", action="store_true", help="leave out the links to the runs' test logs")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        page, md = render_run(args.run_id, args.runs, args.redacted, logs=not args.no_logs)
        suffix = ".redacted" if args.redacted else ""
        (args.runs / args.run_id / f"report{suffix}.html").write_text(page)
        (args.runs / args.run_id / f"summary{suffix}.md").write_text(md)
        print(f"wrote {args.runs / args.run_id}/report{suffix}.html and summary{suffix}.md")
    else:
        page = render_compare(args.run_id, args.runs, logs=not args.no_logs)
        out = args.runs / ("compare-" + "-vs-".join(args.run_id) + ".html")
        out.write_text(page)
        print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
