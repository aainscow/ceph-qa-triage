"""The library's index: a small web site of every problem record, for people to
browse, as GitHub Pages serves it.

Its home page, index.html, shows each suite whose runs the records were seen in
(rados, fs, rbd, ...) as a card: how many records it has of each kind, how many are
fixed, when one was last seen, and where in the tree most of them hang. A card leads
to the suite's own page, which lists its records by kind (product, test, infra) and
then by the first part of their place in the tree (crash, workunit, ...), with a box
to filter them. A record's suite is the one most of its example jobs ran; it is
listed there once, with the other suites it was seen in."""

import datetime
import html
import json
import os
import re
from collections import Counter, defaultdict

from . import db, score
from .baseline import WHEN

NO_SUITE = 'no example'
KIND_TITLES = {'product': 'Product: a bug in Ceph',
               'test': 'Test: a bug in the test',
               'infra': 'Infra: the lab or the test machinery'}
KIND_COLOURS = {'product': '#cf222e', 'test': '#9a6700', 'infra': '#0969da'}
NO_TREE = 'not in the tree'
# Where people read a record's file: the library on GitHub.
SOURCE = 'https://github.com/aainscow/qa-triage/blob/main/library/problems'


def suites(problem):
    """Counter of the suites the record's example jobs ran, from their runs' names."""
    return Counter(score.suite_of(example.split('/')[0]) for example in problem.examples)


def suite(problem):
    """The suite most of the record's example jobs ran (the first by name of those
    tied), or NO_SUITE."""
    found = suites(problem)
    if not found:
        return NO_SUITE
    return min(found, key=lambda name: (-found[name], name))


def branch(problem):
    """The first part of the record's first place in the tree, such as crash, or
    NO_TREE."""
    return problem.trees[0].split('/')[0] if problem.trees else NO_TREE


def last_seen(problem):
    """The day of the newest example job, from its run's name, or ''."""
    days = [m.group(1)[:10] for m in map(WHEN.search, problem.examples) if m]
    return max(days, default='')


def page_of(name):
    """The file of a suite's page."""
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') + '.html'


def group(problems):
    """{suite: {kind: {branch: [records, the newest seen first]}}}, and the suites in
    the order the home page shows them: the most records first, NO_SUITE last."""
    grouped = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for problem in problems:
        grouped[suite(problem)][problem.kind][branch(problem)].append(problem)
    for kinds in grouped.values():
        for branches in kinds.values():
            for found in branches.values():
                found.sort(key=lambda p: (last_seen(p), p.id), reverse=True)
    order = sorted(grouped, key=lambda name: (name == NO_SUITE, -count(grouped[name]), name))
    return grouped, order


def count(kinds):
    return sum(len(found) for branches in kinds.values() for found in branches.values())


def _records(kinds):
    return [p for branches in kinds.values() for found in branches.values() for p in found]


def _e(text):
    return html.escape(str(text), quote=True)


def _pattern(regex):
    """A fact's regex as people read it: without anchors and escapes."""
    return re.sub(r'\\(.)', r'\1', regex.pattern.strip('^$'))


STYLE = """
:root{--fg:#1f2328;--muted:#59636e;--line:#d1d9e0;--bg:#f6f8fa;--link:#0969da}
*{box-sizing:border-box}
body{margin:0;font:14px/1.5 -apple-system,"Segoe UI",Helvetica,Arial,sans-serif;color:var(--fg)}
header{color:#fff}header a{color:#fff}
.topbar{display:flex;align-items:center;gap:28px;padding:0 32px;height:52px;background:linear-gradient(90deg,#0b1f3a,#123a63)}
.brand{display:flex;align-items:center;gap:9px;font-weight:700;font-size:17px;letter-spacing:.2px}
.brand:hover{text-decoration:none}.brand svg{flex:none}
.tabs{display:flex;height:100%}.tabs a{display:flex;align-items:center;gap:6px;padding:0 16px;color:#b9c8dc;
  border-bottom:3px solid transparent;font-weight:500}.tabs a:hover{color:#fff;text-decoration:none;background:rgba(255,255,255,.05)}
.tabs a.on{color:#fff;border-bottom-color:#4cc2ff}
.tabs .count{background:#4cc2ff;color:#0b1f3a;border-radius:9px;padding:0 7px;font-size:11px;font-weight:700}
.titlebar{background:#eef3f9;color:var(--fg);padding:16px 32px;border-bottom:1px solid var(--line)}
.titlebar a{color:var(--link)}header h1{margin:0;font-size:20px}header p{margin:2px 0 0;color:var(--muted)}
main{max-width:1500px;margin:0 auto;padding:24px 32px}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
.btn{--glow:rgba(31,35,40,.12);display:inline-flex;align-items:center;justify-content:center;gap:7px;
  padding:7px 16px;border:1px solid var(--line);border-radius:8px;background:#fff;color:var(--fg);
  font:600 14px/1.25 inherit;font-family:inherit;white-space:nowrap;vertical-align:middle;cursor:pointer;
  box-shadow:0 1px 0 rgba(31,35,40,.04);transition:transform .12s,box-shadow .12s,filter .12s,background-color .12s,
  border-color .12s,color .12s;-webkit-user-select:none;user-select:none}
.btn:hover{background:#f3f4f6;border-color:#afb8c1;color:var(--fg);text-decoration:none}
.btn:active{transform:translateY(1px)}.btn svg{flex:none}
.btn:disabled,.btn.busy{opacity:.7;cursor:not-allowed;transform:none;filter:saturate(.7)}.btn.busy{cursor:wait}
.btn.blue,.btn.green,.btn.purple,.btn.red{border:0;padding:8px 17px;color:#fff;
  box-shadow:0 1px 2px rgba(31,35,40,.15),0 3px 10px -2px var(--glow)}
.btn.blue:hover,.btn.green:hover,.btn.purple:hover,.btn.red:hover{color:#fff;transform:translateY(-1px);
  filter:brightness(1.08);box-shadow:0 2px 4px rgba(31,35,40,.18),0 6px 16px -3px var(--glow)}
.btn.blue:active,.btn.green:active,.btn.purple:active,.btn.red:active{transform:translateY(1px)}
.btn.blue{background:linear-gradient(135deg,#2f81f7,#0550ae);--glow:rgba(9,105,218,.55)}
.btn.green{background:linear-gradient(135deg,#2da44e,#116329);--glow:rgba(26,127,55,.5)}
.btn.purple{background:linear-gradient(135deg,#a371f7,#6639ba);--glow:rgba(130,80,223,.5)}
.btn.red{background:linear-gradient(135deg,#f85149,#a40e26);--glow:rgba(207,34,46,.5)}
.btn.danger{color:#cf222e;border-color:rgba(207,34,46,.45)}
.btn.danger:hover{background:#cf222e;border-color:#cf222e;color:#fff}
.btn.ghost{border-color:transparent;background:none;box-shadow:none;color:var(--link)}
.btn.ghost:hover{background:#ddf4ff;border-color:transparent;color:#0550ae}
.btn.dashed{border-style:dashed;color:var(--link);background:none;box-shadow:none}
.btn.dashed:hover{border-color:var(--link);background:#f1f8ff;color:var(--link)}
.btn.sm{padding:4px 11px;font-size:12px;gap:5px;border-radius:7px}.btn.sm.blue,.btn.sm.green{padding:5px 12px}
.btn.lg{padding:10px 22px;font-size:15px;border-radius:9px}
.btn.pill{border-radius:999px}
.btn:focus-visible,.act-btn:focus-visible,.iconbtn:focus-visible,.markbtn:focus-visible{outline:none;
  box-shadow:0 0 0 3px #fff,0 0 0 5px #0969da}
.btn.busy svg,.act-btn:disabled svg{display:none}
.btn.busy:before,.act-btn:disabled:before{content:'';width:13px;height:13px;flex:none;border-radius:50%;
  border:2px solid currentColor;border-right-color:transparent;animation:btnspin .7s linear infinite}
@keyframes btnspin{to{transform:rotate(360deg)}}
.btn-group{display:inline-flex}.btn-group .btn{border-radius:0;margin-left:-1px}
.btn-group .btn:first-child{border-radius:7px 0 0 7px;margin-left:0}.btn-group .btn:last-child{border-radius:0 7px 7px 0}
.btn-group .btn:hover{position:relative;z-index:1}
.iconbtn{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;flex:none;padding:0;
  border:1px solid transparent;border-radius:50%;background:none;color:var(--muted);cursor:pointer;transition:all .12s}
.iconbtn:hover{background:#ffebe9;border-color:rgba(207,34,46,.3);color:#cf222e}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:18px 0}
.actions .end{margin-left:auto}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}
.card{display:block;border:1px solid var(--line);border-radius:8px;padding:16px;color:var(--fg)}
.card:hover{border-color:var(--link);box-shadow:0 2px 8px rgba(0,0,0,.08);text-decoration:none}
.card h2{margin:0 0 4px;font-size:20px;color:var(--link)}
.big{font-size:28px;font-weight:600}.muted{color:var(--muted)}
.bar{display:flex;height:8px;border-radius:4px;overflow:hidden;background:var(--bg);margin:10px 0}
.legend span{margin-right:12px;white-space:nowrap}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:4px}
.card ul{margin:8px 0 0;padding-left:18px;color:var(--muted)}
.totals{display:flex;gap:32px;margin:0 0 24px}
nav.toc{border:1px solid var(--line);border-radius:8px;padding:8px 16px;margin-bottom:16px;background:var(--bg)}
nav.toc a{margin-right:14px;white-space:nowrap;line-height:2}
input#filter{width:100%;padding:8px 12px;font-size:14px;border:1px solid var(--line);border-radius:6px;margin-bottom:8px}
h2.kind{border-bottom:1px solid var(--line);padding-bottom:4px;margin-top:32px}
h3{margin:24px 0 8px;font-size:16px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border:1px solid var(--line);padding:5px 8px;text-align:left;vertical-align:top}
th{background:var(--bg)}td.n{text-align:right;white-space:nowrap}td.nowrap{white-space:nowrap}
details summary{cursor:pointer}details pre{white-space:pre-wrap;font-size:12px;background:var(--bg);padding:8px;border-radius:6px}
code{font-size:12px}footer{color:var(--muted);font-size:12px;margin:32px 0}
form.bar-form{display:flex;gap:8px;margin-bottom:12px}
form.bar-form input{flex:1;padding:10px 14px;font-size:16px;border:1px solid var(--line);border-radius:6px}
form.bar-form .btn{min-width:150px}
.boxes h2{font-size:16px;margin:16px 0 6px}#triage-note{color:var(--muted);margin:-4px 0 12px}
table.runs td{vertical-align:middle}
.sbar-mini{display:inline-flex;width:160px;height:8px;border-radius:4px;overflow:hidden;vertical-align:middle;margin-right:8px}
tr.live td{background:#f6f8fa}
table.runs td.act{width:210px;text-align:center;white-space:nowrap}
.act-btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;min-width:170px;padding:8px 16px;
  border:0;border-radius:8px;font:600 14px/1.2 inherit;font-family:inherit;color:#fff;cursor:pointer;
  box-shadow:0 1px 2px rgba(31,35,40,.15),0 3px 10px -2px var(--glow);transition:transform .12s,box-shadow .12s,filter .12s}
.act-btn:hover{transform:translateY(-1px);filter:brightness(1.08);box-shadow:0 2px 4px rgba(31,35,40,.18),0 6px 16px -3px var(--glow);
  text-decoration:none;color:#fff}
.act-btn:active{transform:translateY(1px);box-shadow:0 1px 2px rgba(31,35,40,.2)}
.act-btn:disabled{opacity:.7;cursor:wait;transform:none;filter:saturate(.7)}
.act-btn svg{flex:none}
.act-btn.deep{background:linear-gradient(135deg,#2f81f7,#0550ae);--glow:rgba(9,105,218,.55)}
.act-btn.sync{background:linear-gradient(135deg,#e3a008,#bc4c00);--glow:rgba(188,76,0,.5)}
.act-btn.again{background:linear-gradient(135deg,#a371f7,#6639ba);--glow:rgba(130,80,223,.5)}
.act-btn.retry{background:linear-gradient(135deg,#f85149,#a40e26);--glow:rgba(207,34,46,.5)}
.done-pill{display:inline-flex;align-items:center;gap:5px;margin-bottom:7px;padding:2px 10px;border-radius:12px;
  background:#dafbe1;color:#116329;border:1px solid #4ac26b;font-size:12px;font-weight:600}
.act .hint{display:block;color:var(--muted);font-size:12px;margin-top:5px}
.act .btn.ghost{margin-top:6px}
.proposal{border:1px solid #0550ae;border-radius:10px;padding:12px 16px;margin:0 0 16px;background:#f1f8ff}
.phead{display:flex;align-items:center;gap:12px}.pcount{font-size:26px;font-weight:700;color:#0550ae;min-width:32px;text-align:center}
.phead .btn{margin-left:auto}.psaid{margin-top:8px;font-size:13px}.psaid.warn{padding:6px 10px;border-radius:6px;background:#fff8c5;border:1px solid #d4a72c}
.plist{margin:8px 0 4px;padding-left:18px;font-size:13px}.done-mark{color:#1a7f37;font-size:12px;margin-left:6px}
.done-mark:before{content:'\\2713 '}.mini{display:inline-block;width:160px;height:8px;background:#d1d9e0;border-radius:4px;
  overflow:hidden;vertical-align:middle;margin:0 8px}.mini span{display:block;height:100%;background:#0969da;transition:width .6s}
.spin{display:inline-block;width:10px;height:10px;border:2px solid #0969da;border-right-color:transparent;border-radius:50%;
  animation:spin .8s linear infinite;margin-right:6px;vertical-align:middle}@keyframes spin{to{transform:rotate(360deg)}}
.fail-badge{display:inline-flex;align-items:center;gap:4px;border:1px solid #d1d9e0;border-radius:12px;
  padding:1px 10px 1px 6px;font-size:12px;background:#fff;cursor:help;vertical-align:middle}.small-btn{font-size:12px;padding:1px 8px;border-radius:5px;border:1px solid #d1d9e0;
  background:#fff;cursor:pointer;margin-left:6px}.chip{display:inline-block;color:#fff;border-radius:10px;padding:0 8px;margin-right:4px;font-size:12px}
#results p.count{color:var(--muted);margin:0 0 8px}
.snippet{color:var(--muted);font-size:12px;margin-top:2px}
mark{background:#fff8c5;padding:0 1px}
tr:target td{background:#fff8c5}
/* Known problems: the home page's tiles and suite cards, and a suite's page. */
.searchbox{position:relative;flex:1;display:flex}
.searchbox svg{position:absolute;left:14px;top:50%;transform:translateY(-50%);color:var(--muted);pointer-events:none}
form.bar-form .searchbox input{padding-left:42px;width:100%}
form.bar-form input:focus,input#filter:focus{outline:none;border-color:#0969da;box-shadow:0 0 0 3px rgba(9,105,218,.18)}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:14px;margin:6px 0 22px}
.kpi{position:relative;display:flex;align-items:center;gap:14px;padding:14px 16px;border:1px solid var(--line);
  border-radius:12px;background:#fff;overflow:hidden;box-shadow:0 1px 2px rgba(31,35,40,.05)}
.kpi:before{content:'';position:absolute;left:0;top:0;bottom:0;width:4px;background:var(--k)}
.kpi .ic{display:flex;align-items:center;justify-content:center;width:42px;height:42px;border-radius:11px;flex:none;
  color:var(--k);background:color-mix(in srgb,var(--k) 12%,#fff)}
.kpi .num{font-size:26px;font-weight:700;line-height:1.1;color:var(--fg)}
.kpi .lbl{color:var(--muted);font-size:13px}.kpi .pct{color:var(--k);font-weight:600;font-size:12px;margin-left:4px}
.cards{gap:18px}
.card.suite{position:relative;padding:18px 18px 14px;border-radius:14px;background:#fff;border:1px solid var(--line);
  box-shadow:0 1px 2px rgba(31,35,40,.05);transition:transform .15s,box-shadow .15s,border-color .15s;overflow:hidden}
.card.suite:before{content:'';position:absolute;left:0;right:0;top:0;height:4px;background:var(--k)}
.card.suite:hover{transform:translateY(-2px);border-color:var(--k);box-shadow:0 10px 24px -8px rgba(31,35,40,.25)}
.sc-head{display:flex;align-items:center;gap:10px;margin-bottom:10px}
.sc-badge{display:flex;align-items:center;justify-content:center;width:36px;height:36px;border-radius:10px;
  background:var(--k);color:#fff;font-weight:700;font-size:16px;text-transform:uppercase;flex:none}
.card.suite h2{margin:0;font-size:19px;color:var(--fg)}
.sc-go{margin-left:auto;color:var(--muted);font-size:18px;transition:transform .15s}
.card.suite:hover .sc-go{transform:translateX(3px);color:var(--k)}
.sc-main{display:flex;align-items:center;justify-content:space-between}
.sc-main .big{font-size:34px;font-weight:700;line-height:1}
.ring{display:flex;align-items:center;gap:8px;color:var(--muted);font-size:12px;text-align:right;line-height:1.25}
.ring b{display:block;color:#1a7f37;font-size:14px}
.card.suite .bar{height:10px;border-radius:5px;gap:2px;background:transparent;margin:14px 0 10px}
.card.suite .bar span{border-radius:3px}
.kchips{display:flex;flex-wrap:wrap;gap:6px}
.kchip{display:inline-flex;align-items:center;gap:5px;padding:1px 9px;border-radius:10px;font-size:12px;
  background:color-mix(in srgb,var(--k) 10%,#fff);color:var(--k);font-weight:600}
.kchip i{width:7px;height:7px;border-radius:50%;background:var(--k)}
.sc-foot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:12px;padding-top:10px;
  border-top:1px dashed var(--line);font-size:12px}
.areas{display:flex;flex-wrap:wrap;gap:5px}
.area{display:inline-block;padding:1px 8px;border-radius:6px;background:var(--bg);border:1px solid var(--line);
  color:var(--fg);font-size:12px;white-space:nowrap}
.area b{color:var(--muted);font-weight:600;margin-left:3px}
.seen{display:inline-flex;align-items:center;gap:4px;white-space:nowrap;color:var(--muted)}
.age-new{color:#1a7f37}.age-mid{color:#9a6700}.age-old{color:var(--muted)}
.seen-at{display:block;font-size:11px}
/* A suite's page */
.suite-sum{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:14px;margin:4px 0 16px}
nav.toc{display:grid;gap:10px;padding:14px 16px;border-radius:12px;background:#fff;box-shadow:0 1px 2px rgba(31,35,40,.05)}
nav.toc .krow{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
nav.toc a{margin:0;line-height:1.6}
nav.toc .kname{display:inline-flex;align-items:center;gap:6px;min-width:120px;padding:2px 12px;border-radius:12px;
  color:#fff;background:var(--k);font-weight:600}
nav.toc .kname:hover{text-decoration:none;filter:brightness(1.1)}
nav.toc .area:hover{border-color:var(--k);color:var(--k);text-decoration:none}
.filterbox{position:relative;margin:0 0 6px}
.filterbox svg{position:absolute;left:12px;top:50%;transform:translateY(-50%);color:var(--muted)}
input#filter{padding:10px 12px 10px 38px;border-radius:8px;margin:0}
h2.kind{display:flex;align-items:center;gap:10px;margin-top:36px;padding:10px 16px;border:0;border-radius:10px;
  background:color-mix(in srgb,var(--k) 9%,#fff);border-left:5px solid var(--k);font-size:19px}
h2.kind .n{margin-left:auto;background:var(--k);color:#fff;border-radius:12px;padding:0 10px;font-size:13px}
section.branch h3{display:flex;align-items:center;gap:8px;margin:22px 0 8px;font-size:15px}
section.branch h3:before{content:'';width:8px;height:8px;border-radius:2px;background:var(--k)}
.tbl{border:1px solid var(--line);border-radius:10px;overflow:auto;box-shadow:0 1px 2px rgba(31,35,40,.04)}
.tbl table{border:0}.tbl th,.tbl td{border:0;border-bottom:1px solid #eaeef2;padding:8px 10px}
.tbl thead th{position:sticky;top:0;background:#f6f8fa;font-size:12px;text-transform:uppercase;letter-spacing:.3px;
  color:var(--muted);border-bottom:1px solid var(--line);z-index:1}
.tbl tbody tr:nth-child(even) td{background:#fbfcfd}.tbl tbody tr:hover td{background:#f1f8ff}
.tbl tbody tr:last-child td{border-bottom:0}
.rec{display:inline-block;padding:1px 9px;border-radius:12px;background:#ddf4ff;color:#0550ae;font-weight:600;
  white-space:nowrap}.rec:hover{text-decoration:none;background:#b6e3ff}
.yaml{display:inline-block;margin-top:4px;font-size:11px;color:var(--muted);border:1px solid var(--line);
  border-radius:5px;padding:0 6px}.yaml:hover{text-decoration:none;color:var(--link);border-color:var(--link)}
.tbl details summary{list-style:none}.tbl details summary::-webkit-details-marker{display:none}
.tbl details summary:before{content:'\\25b8';display:inline-block;width:14px;color:var(--muted);transition:transform .15s}
.tbl details[open] summary:before{transform:rotate(90deg)}
.tree{display:inline-block;max-width:100%;margin:0 4px 3px 0;padding:1px 7px;border-radius:5px;
  background:#f6f8fa;border:1px solid #eaeef2;font-size:11.5px;word-break:break-all;white-space:normal}
.tbl table{table-layout:fixed}.tbl th:nth-child(1){width:110px}.tbl th:nth-child(2){width:36%}
.tbl th:nth-child(4){width:80px}.tbl th:nth-child(5){width:150px}.tbl th:nth-child(6){width:80px}
.tbl th:nth-child(7){width:110px}#results .tbl th:nth-child(3){width:120px}#results .tbl th:nth-child(5){width:80px}
#results .tbl th:nth-child(6){width:100px}#results .tbl th:nth-child(4){width:auto}
.ver{word-break:break-all;white-space:normal}td.nowrap .ver{white-space:normal}
.kpi .num.small{font-size:18px}
.suite-sum+.bar{height:10px;gap:2px;background:transparent}.suite-sum+.bar span{border-radius:3px}
.daemon{display:inline-block;padding:0 8px;border-radius:10px;background:#fbefff;color:#8250df;font-weight:600;font-size:12px}
.fix{display:inline-block;margin:0 0 3px;padding:0 8px;border-radius:10px;background:#dafbe1;color:#116329;
  font-weight:600;font-size:12px}.fix:hover{text-decoration:none;background:#aceebb}
.ver{display:block;font-size:11px;color:var(--muted);margin-bottom:4px}
.jobs{display:inline-flex;min-width:26px;justify-content:center;padding:0 7px;border-radius:10px;
  background:var(--bg);border:1px solid var(--line);font-weight:600}
.also{display:block;font-size:11px;color:var(--muted);margin-top:3px}
/* Motion: the page rises in, its tiles and cards one after another, numbers count up and bars grow. */
@keyframes rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
@keyframes fadein{from{opacity:0}to{opacity:1}}
@keyframes grow{from{transform:scaleX(0)}to{transform:scaleX(1)}}
@keyframes sheen{0%{background-position:0 0}100%{background-position:200% 0}}
@keyframes livebg{0%,100%{background:#f6f8fa}50%{background:#eaf4ff}}
@keyframes shake{10%,90%{transform:translateX(-1px)}20%,80%{transform:translateX(2px)}30%,50%,70%{transform:translateX(-4px)}40%,60%{transform:translateX(4px)}}
@keyframes stripes{to{background-position:28px 0}}
@keyframes pop{0%{transform:scale(.6);opacity:0}70%{transform:scale(1.08)}100%{transform:scale(1);opacity:1}}
.titlebar{animation:fadein .35s ease-out both}
main{animation:rise .4s ease-out both}
.topbar{overflow:hidden}
.topbar:after{content:'';position:absolute;inset:0;pointer-events:none;background:linear-gradient(110deg,transparent 30%,
  rgba(255,255,255,.07) 45%,transparent 60%) 0 0/200% 100%;animation:sheen 9s linear infinite}
.brand svg{transition:transform .4s cubic-bezier(.3,1.6,.5,1)}.brand:hover svg{transform:rotate(-12deg) scale(1.1)}
.tabs a{position:relative;transition:color .15s,background-color .15s}
.tabs .count{animation:pop .4s ease-out both}
.kpis>*,.cards>*,.charts>*,.timeline>*,.choices>*{animation:rise .45s ease-out both}
.kpis>:nth-child(2),.cards>:nth-child(2),.charts>:nth-child(2),.timeline>:nth-child(2),.choices>:nth-child(2){animation-delay:.05s}
.kpis>:nth-child(3),.cards>:nth-child(3),.timeline>:nth-child(3),.choices>:nth-child(3){animation-delay:.1s}
.kpis>:nth-child(4),.cards>:nth-child(4),.timeline>:nth-child(4){animation-delay:.15s}
.kpis>:nth-child(5),.cards>:nth-child(5),.timeline>:nth-child(5){animation-delay:.2s}
.kpis>:nth-child(6),.cards>:nth-child(6){animation-delay:.25s}.cards>:nth-child(7){animation-delay:.3s}
.cards>:nth-child(8){animation-delay:.35s}.cards>:nth-child(n+9){animation-delay:.4s}
.kpi{transition:transform .15s,box-shadow .15s,border-color .15s}
.kpi:hover{transform:translateY(-2px);border-color:var(--k);box-shadow:0 8px 20px -8px rgba(31,35,40,.25)}
.kpi .ic{transition:transform .25s}.kpi:hover .ic{transform:scale(1.08) rotate(-4deg)}
.bar>span,.sbar>span,.sbar-mini>span{transform-origin:left;animation:grow .7s cubic-bezier(.2,.8,.2,1) both}
.ring circle{transition:stroke-dasharray .8s ease-out}
.chart,.commit,details.group{transition:box-shadow .15s,border-color .15s}
.chart:hover,.commit:hover{box-shadow:0 6px 18px -8px rgba(31,35,40,.25)}
tbody tr{transition:background-color .12s}tbody tr:hover td{background:#f6faff}
tr.live td{animation:livebg 2.4s ease-in-out infinite}
details[open]>:not(summary){animation:fadein .25s ease-out}
.reveal{opacity:0;transform:translateY(14px);transition:opacity .5s ease-out,transform .5s ease-out}
.reveal.in{opacity:1;transform:none}
.shake{animation:shake .45s both}
.done-pill{animation:pop .35s ease-out both}
.progress div{background-image:linear-gradient(45deg,rgba(255,255,255,.18) 25%,transparent 25%,transparent 50%,
  rgba(255,255,255,.18) 50%,rgba(255,255,255,.18) 75%,transparent 75%);background-size:28px 28px;
  animation:stripes 1s linear infinite}
#totop{position:fixed;right:24px;bottom:24px;z-index:20;width:42px;height:42px;border-radius:50%;border:0;color:#fff;
  background:linear-gradient(135deg,#2f81f7,#0550ae);box-shadow:0 6px 16px -4px rgba(9,105,218,.6);cursor:pointer;
  display:flex;align-items:center;justify-content:center;opacity:0;transform:translateY(12px) scale(.9);
  pointer-events:none;transition:opacity .2s,transform .2s}
#totop.on{opacity:1;transform:none;pointer-events:auto}#totop:hover{transform:translateY(-2px)}
header{display:contents}.topbar{position:sticky;top:0;z-index:10}
body.scrolled .topbar{box-shadow:0 4px 14px rgba(11,31,58,.35)}
@media (prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;transition:none!important}
  .reveal{opacity:1;transform:none}}
"""

FILTER = """
document.getElementById('filter').addEventListener('input', function () {
  var words = this.value.toLowerCase().split(/\\s+/).filter(Boolean);
  document.querySelectorAll('section.branch').forEach(function (section) {
    var shown = 0;
    section.querySelectorAll('tbody tr').forEach(function (row) {
      var text = row.textContent.toLowerCase();
      var hit = words.every(function (w) { return text.indexOf(w) >= 0; });
      row.style.display = hit ? '' : 'none';
      if (hit) shown++;
    });
    section.style.display = shown ? '' : 'none';
  });
});
"""

# The home page's search, over every record (RECORDS, from records.js): each word must
# be found in the record, in its id, title, notes, tree, daemon, fixes, suite, kind or
# example jobs. The records whose id or title hold the words come first, then the
# newest seen. The words are kept in the page's address (?q=), to share a search.
SEARCH = """
(function () {
  var box = document.getElementById('search'), out = document.getElementById('results'),
      cards = document.getElementById('overview');
  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; });
  }
  function mark(text, words) {
    if (!words.length) return esc(text);
    var re = new RegExp('(' + words.map(function (w) {
      return w.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&'); }).join('|') + ')', 'ig');
    return String(text).split(re).map(function (part, i) {
      return i % 2 ? '<mark>' + esc(part) + '</mark>' : esc(part); }).join('');
  }
  function snippet(notes, words) {
    var low = notes.toLowerCase(), at = -1;
    words.some(function (w) { at = low.indexOf(w); return at >= 0; });
    if (at < 0) return '';
    var from = Math.max(0, at - 80), text = notes.slice(from, at + 160).replace(/\\s+/g, ' ');
    return (from ? '... ' : '') + text + ' ...';
  }
  function run() {
    var q = box.value.trim(), words = q.toLowerCase().split(/\\s+/).filter(Boolean);
    history.replaceState(null, '', q ? '?q=' + encodeURIComponent(q) : location.pathname);
    if (!words.length) { out.innerHTML = ''; cards.style.display = ''; return; }
    cards.style.display = 'none';
    var found = [];
    RECORDS.forEach(function (r) {
      var head = (r.label + ' ' + r.id + ' ' + r.title).toLowerCase();
      if (!words.every(function (w) { return r.text.indexOf(w) >= 0; })) return;
      var score = words.filter(function (w) { return head.indexOf(w) >= 0; }).length;
      found.push([score, r]);
    });
    found.sort(function (a, b) {
      return b[0] - a[0] || (b[1].last > a[1].last ? 1 : b[1].last < a[1].last ? -1 : 0);
    });
    var rows = found.slice(0, 300).map(function (f) {
      var r = f[1], head = (r.label + ' ' + r.title).toLowerCase();
      var more = words.every(function (w) { return head.indexOf(w) >= 0; }) ? '' :
          '<div class="snippet">' + mark(snippet(r.notes, words), words) + '</div>';
      return '<tr><td class="nowrap"><a class="rec" href="' + esc(r.page) + '">' +
          esc(r.label) + '</a><br><a class="yaml" href="' + esc(r.link) + '">tracker</a></td>' +
          '<td>' + mark(r.title, words) + more + '</td><td class="nowrap"><a href="' +
          esc(r.page.split('#')[0]) + '">' + esc(r.suite) + '</a> / ' + esc(r.kind) +
          '</td><td>' + r.tree.map(function (t) {
            return '<code class="tree">' + mark(t, words) + '</code>'; }).join('') +
          '</td><td>' + (r.daemon ? '<span class="daemon">' + esc(r.daemon) + '</span>' : '') +
          '</td><td class="nowrap">' + esc(r.last) + '</td></tr>';
    });
    out.innerHTML = '<p class="count">' + found.length + ' of ' + RECORDS.length +
        ' records' + (found.length > 300 ? ', the first 300 shown' : '') + '</p>' +
        (rows.length ? '<div class="tbl"><table><thead><tr><th>Record</th><th>Title</th><th>Suite</th>' +
         '<th>In the tree</th><th>Daemon</th><th>Last seen</th></tr></thead><tbody>' +
         rows.join('') + '</tbody></table></div>' : '');
  }
  RECORDS.forEach(function (r) {
    r.text = [r.label, r.title, r.notes, r.suite, r.kind, r.daemon].concat(r.tree, r.more)
        .join(' ').toLowerCase();
  });
  box.addEventListener('input', run);
  document.getElementById('searchform').addEventListener('submit', function (e) {
    e.preventDefault(); run();
  });
  var q = new URLSearchParams(location.search).get('q');
  if (q) { box.value = q; run(); }
})();
"""

# The triage box where GitHub Actions triages a run: the run's link is copied, and the
# workflow's page opens, to paste it into its "Run workflow" form.
TRIAGE_ACTIONS = """
document.getElementById('triageform').addEventListener('submit', function (e) {
  e.preventDefault();
  var run = document.getElementById('run').value.trim(), note = document.getElementById('triage-note');
  if (!run) return;
  var open = function () { window.open(document.getElementById('triageform').action, '_blank'); };
  (navigator.clipboard ? navigator.clipboard.writeText(run) : Promise.reject()).then(function () {
    note.textContent = 'The link is copied. On the page that opened, choose "Run workflow", ' +
        'paste it as the run, and run it: the run appears below when it is triaged.';
    open();
  }, function () {
    note.textContent = 'Copy the link, then on the page that opened choose "Run workflow" ' +
        'and paste it as the run.';
    open();
  });
});
"""

# The triage box where qa_triage serve triages a run: the run joins the table of runs
# triaged at once, and its row shows how its triage goes, without leaving the page.
TRIAGE_LOCAL = """
(function () {
  var body = document.getElementById('runs-body'), count = document.getElementById('runs-count');
  var colours = {duplicate: '#1a7f37', 'probable-duplicate': '#1a7f37', 'seen-after-fix': '#8250df',
                 ambiguous: '#bf8700', 'new': '#e16f24'};
  var names = {duplicate: 'known', 'probable-duplicate': 'known (judge)',
               'seen-after-fix': 'after fix', ambiguous: 'ambiguous', 'new': 'new'};
  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; });
  }
  function row(t) {
    // One row a run: the task's, or the run's row the page came with.
    var rows = body.querySelectorAll('tr'), tr = null;
    for (var i = 0; i < rows.length && !tr; i++) {
      if (rows[i].dataset.task == t.number || (t.run && rows[i].dataset.run === t.run))
        tr = rows[i];
    }
    if (!tr) {
      tr = document.createElement('tr');
      body.insertBefore(tr, body.firstChild);
    }
    tr.dataset.task = t.number;
    if (t.run) {
      // A row of the same run made before its name was known goes.
      for (var j = 0; j < rows.length; j++) {
        if (rows[j] !== tr && rows[j].dataset.run === t.run) rows[j].remove();
      }
      tr.dataset.run = t.run;
    }
    count.textContent = body.querySelectorAll('tr').length;
    return tr;
  }
  function chips(counts) {
    return Object.keys(counts).map(function (k) {
      return '<span class="chip" style="background:' + (colours[k] || '#8c959f') + '">' +
          counts[k] + ' ' + (names[k] || k) + '</span>';
    }).join('');
  }
  // The passed jobs' green, named first: a colour, which secret scanners take for a
  // password when it is written as the value of "pass".
  var green = '#1a7f37';
  var statusColours = {pass: green, fail: '#cf222e', dead: '#6e7781', running: '#0969da',
                       queued: '#bf8700', waiting: '#bf8700'};
  function statuses(st) {
    if (!st) return '';
    var total = 0; Object.keys(st).forEach(function (k) { total += st[k]; });
    return '<span class="sbar-mini">' + Object.keys(st).map(function (k) {
      return '<span title="' + k + ' ' + st[k] + '" style="flex:' + st[k] + ';background:' +
          (statusColours[k] || '#8c959f') + '"></span>'; }).join('') + '</span>' +
        '<span class="muted">' + total + ' jobs: ' + Object.keys(st).map(function (k) {
          return st[k] + ' ' + k; }).join(', ') + '</span><br>';
  }
  function sections(sec) {
    return SECTIONS.filter(function (s) { return sec[s[0]]; }).map(function (s) {
      return '<span class="chip" style="background:' + s[2] + '" title="' + esc(s[1]) + '">' +
          sec[s[0]] + ' ' + esc(s[1].toLowerCase()) + '</span>'; }).join('');
  }
  var BTN = BUTTON_ICONS;
  function btn(kind, attrs, label, title) {
    return '<button class="act-btn ' + kind + '" ' + attrs + ' title="' + esc(title) + '">' +
        BTN[kind] + label + '</button>';
  }
  var DEEP_TITLE = "Read the failed jobs' logs, and triage each with the tree and the records";
  var SYNC_TITLE = 'Read only the jobs that failed since the last triage';
  var AGAIN_TITLE = 'Triage every failed job again, with the library as it is now: the logs ' +
      'read before are not downloaded again';
  function show(t) {
    var tr = row(t), name = t.page ? '<a href="' + esc(t.page) + '">' + esc(t.run || t.arg) +
        '</a>' : esc(t.run || t.arg);
    var details = '<a href="task/' + t.number + '" class="btn ghost sm">Details' +
        UI.next + '</a>';
    var head = statuses(t.statuses) + sections(t.sections || {});
    var middle = head, act = '';
    tr.className = t.state === 'done' || t.state === 'looked' ? '' : 'live';
    if (t.state === 'looking') {
      middle = '<span class="spin"></span>Reading the run from pulpito, and comparing its ' +
          'failures with main and the records';
    } else if (t.state === 'looked') {
      act = btn('deep', 'data-deep="' + t.number + '"', 'Deep triage', DEEP_TITLE);
    } else if (t.state === 'done') {
      // Until every job of the run has finished, more may fail: sync them, as often as
      // wanted; only those that failed since are read.
      act = t.finished ?
          '<span class="done-pill">' + BTN.done + 'Deep triage done</span><br>' +
          btn('again', 'data-deep="' + t.number + '" data-full="1"', 'Triage again',
              AGAIN_TITLE) :
          btn('sync', 'data-deep="' + t.number + '"', 'Sync new failures', SYNC_TITLE) +
          '<span class="hint">' + (t.fresh === 0 ? 'nothing new failed' : t.fresh ?
          t.fresh + ' new read' : 'the run is still running') + '</span>';
    } else if (t.state === 'failed') {
      middle = head + '<span class="fail-badge" title="' + esc(t.error || '') + '">' +
          (ICONS[t.failure] || ICONS.stopped) + esc(t.failure_words || 'The triage stopped') +
          '</span>';
      act = (t.statuses ? btn('retry', 'data-deep="' + t.number + '"', 'Retry', 'Triage it again') +
             '<br>' + details :
             btn('retry', 'data-again="' + esc(t.arg) + '"', 'Retry', 'Look at the run again'));
    } else {
      var part = t.total ? Math.round(100 * t.done / t.total) : 0;
      middle = head + '<span class="spin"></span>' +
          esc(t.state === 'waiting' ? 'Waiting for a turn' : 'Deep triage: ' +
              (t.steps[t.step] || '')) +
          '<span class="mini"><span style="width:' + part + '%"></span></span>' +
          (t.total ? t.done + '/' + t.total + ' jobs ' : '') + chips(t.counts);
      act = details;
    }
    tr.innerHTML = '<td>' + name + '</td><td>' + middle + '</td><td class="act">' + act + '</td>';
  }
  function poll() {
    fetch('tasks.json').then(function (r) { return r.json(); }).then(function (tasks) {
      var busy = false;
      tasks.forEach(function (t) {
        show(t);
        if (['waiting', 'running', 'looking'].indexOf(t.state) >= 0) busy = true;
      });
      setTimeout(poll, busy ? 2000 : 10000);
    }).catch(function () { setTimeout(poll, 5000); });
  }
  function start(run) {
    fetch('triage?run=' + encodeURIComponent(run),
          {method: 'POST', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.json(); })
      .then(function (t) { show(t); });
  }
  document.getElementById('triageform').addEventListener('submit', function (e) {
    e.preventDefault();
    var box = document.getElementById('run'), run = box.value.trim();
    if (run) { start(run); box.value = ''; }
  });
  body.addEventListener('click', function (e) {
    var b = e.target.closest('[data-again],[data-deeprun],[data-deep]');
    if (!b) return;
    if (b.tagName === 'BUTTON') b.disabled = true;
    if (b.dataset.again) start(b.dataset.again);
    if (b.dataset.deeprun) {
      fetch('deep?run=' + encodeURIComponent(b.dataset.deeprun) +
            (b.dataset.full ? '&again=1' : ''), {method: 'POST'})
        .then(function (r) { return r.json(); })
        .then(function (t) { show(t); setTimeout(poll, 1000); });
    } else if (b.dataset.deep) {
      fetch('deep/' + b.dataset.deep + (b.dataset.full ? '?again=1' : ''), {method: 'POST'})
        .then(function (r) { return r.json(); })
        .then(function (t) { show(t); setTimeout(poll, 1000); });
    }
  });
  poll();
})();
"""


# The panel of the changes people made on the runs' pages, committed on a branch of
# their own (proposal.py), with the button that pushes them and opens a pull request.
PROPOSAL = """
(function () {
  var box = document.getElementById('proposal');
  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; });
  }
  function links(t) {
    return esc(t).replace(/https:\\/\\/[^\\s<]+/g, function (u) {
      return '<a href="' + u + '">' + u + '</a>'; });
  }
  function show(p) {
    var n = (p.commits || []).length;
    if (!n && !p.said) { box.innerHTML = ''; return; }
    box.innerHTML = '<div class="proposal">' + (n ?
        '<div class="phead"><span class="pcount">' + n + '</span><div><b>' +
        (n === 1 ? 'change' : 'changes') + ' from triage, not pushed yet</b><br>' +
        '<span class="muted">committed on <code>' + esc(p.branch) + '</code></span></div>' +
        '<button class="btn blue pushbtn" id="push" type="button">' + UI.push +
        '<span class="lbl">Push and open a PR</span></button></div>' +
        '<ul class="plist">' + p.commits.slice(0, 3).map(function (c) {
          return '<li><code>' + esc(c[0]) + '</code> ' + esc(c[1]) + '</li>'; }).join('') +
        '</ul><a href="changes">See every change and its diff &rarr;</a>' : '') +
        (p.said ? '<div class="psaid' + (/Could not/.test(p.said) ? ' warn' : '') + '">' +
         links(p.said) + '</div>' : '') + '</div>';
    var push = document.getElementById('push');
    if (push) push.addEventListener('click', function () {
      if (!confirm('Push ' + n + ' ' + (n === 1 ? 'change' : 'changes') + ' as ' + p.branch +
                   ' and open a pull request?')) return;
      push.disabled = true; push.classList.add('busy');
      push.querySelector('.lbl').textContent = 'Pushing...';
      fetch('push', {method: 'POST'}).then(function (r) { return r.json(); }).then(show);
    });
  }
  function poll() {
    fetch('proposal.json').then(function (r) { return r.json(); }).then(show)
      .catch(function () {});
  }
  poll(); setInterval(poll, 15000);
})();
"""


LOGO = ('<svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true">'
        '<rect x="3" y="17" width="5" height="10" rx="1.5" fill="#4cc2ff"/>'
        '<rect x="10" y="11" width="5" height="16" rx="1.5" fill="#7ee0a1"/>'
        '<rect x="17" y="6" width="5" height="21" rx="1.5" fill="#ffb454"/>'
        '<circle cx="23" cy="12" r="6" fill="none" stroke="#fff" stroke-width="2.5"/>'
        '<path d="M27.5 16.5l3 3" stroke="#fff" stroke-width="3" stroke-linecap="round"/></svg>')
# The tabs of every page: (key, title, address from the site's top). Changes, the
# marks people committed (proposal.py), is shown only where serve.py serves the site.
TABS = [('overview', 'Overview', 'index.html'), ('runs', 'Runs', 'index.html#runs'),
        ('known', 'Known problems', 'index.html#known'), ('changes', 'Changes', 'changes')]
SHELL = """
(function () {
  // The motion of every page: numbers count up, what is below the fold rises in as it
  // is scrolled to, and a button goes back to the top.
  var still = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!still) document.querySelectorAll('.kpi .num, .sc-main .big').forEach(function (el) {
    var to = parseInt(el.textContent.replace(/,/g, ''), 10);
    if (!(to > 1) || String(to) !== el.textContent.trim().replace(/,/g, '')) return;
    var t0 = null, text = el.textContent;
    function step(t) {
      t0 = t0 || t;
      var f = Math.min(1, (t - t0) / 700);
      el.textContent = f < 1 ? Math.round(to * (1 - Math.pow(1 - f, 3))) : text;
      if (f < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  });
  if (!still && 'IntersectionObserver' in window) {
    var seen = new IntersectionObserver(function (es) {
      es.forEach(function (e) {
        if (e.isIntersecting) { e.target.classList.add('in'); seen.unobserve(e.target); }
      });
    }, {rootMargin: '0px 0px -40px 0px'});
    document.querySelectorAll('main h2, main table, details.sec, .suite-sum, .tbl')
      .forEach(function (el) {
        if (el.getBoundingClientRect().top > innerHeight) {
          el.classList.add('reveal'); seen.observe(el);
        }
      });
  }
  var top = document.createElement('button');
  top.id = 'totop'; top.type = 'button'; top.title = 'Back to the top';
  top.innerHTML = '<svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" ' +
      'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 13V3M4 7l4-4 4 4"/></svg>';
  top.addEventListener('click', function () { scrollTo({top: 0, behavior: still ? 'auto' : 'smooth'}); });
  document.body.appendChild(top);
  function scrolled() {
    top.classList.toggle('on', scrollY > 400);
    document.body.classList.toggle('scrolled', scrollY > 4);
  }
  addEventListener('scroll', scrolled, {passive: true}); scrolled();
})();
(function () {
  var tab = document.getElementById('tab-changes');
  if (!tab || location.protocol === 'file:') return;
  fetch(tab.getAttribute('href').replace(/changes$/, 'proposal.json'))
    .then(function (r) { if (!r.ok) throw r; return r.json(); }).then(function (p) {
      tab.style.display = '';
      var n = (p.commits || []).length;
      if (n) tab.insertAdjacentHTML('beforeend', '<span class="count">' + n + '</span>');
    }).catch(function () {});
})();
"""


def shell(root='', active=None):
    """The bar at the top of every page, with its tabs; root is the way from the page
    to the site's top: '' for a page there, '../' for a run's, '/' for serve's own."""
    tabs = ''.join(
        f'<a href="{_e(root + where)}" id="tab-{key}" class="{"on" if key == active else ""}"'
        + (' style="display:none"' if key == 'changes' else '') + f'>{_e(title)}</a>'
        for key, title, where in TABS)
    return (f'<div class="topbar"><a class="brand" href="{_e(root)}index.html">{LOGO}'
            f'qa_triage</a><nav class="tabs">{tabs}</nav></div>')


def _page(title, heading, body, note, script='', scripts=(), root='', active=None):
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{_e(title)}</title><style>{STYLE}</style></head><body>'
            f'<header>{shell(root, active)}<div class="titlebar">{heading}</div></header>'
            f'<main>{body}<footer>{_e(note)}</footer></main><script>{SHELL}</script>'
            + ''.join(f'<script src="{_e(src)}"></script>' for src in scripts)
            + (f'<script>{script}</script>' if script else '') + '</body></html>\n')


def _bar(kinds):
    total = count(kinds) or 1
    return '<div class="bar">' + ''.join(
        f'<span style="width:{100 * sum(map(len, kinds[k].values())) / total:.2f}%;'
        f'background:{KIND_COLOURS[k]}"></span>' for k in db.KINDS if k in kinds) + '</div>'


def _legend(kinds):
    return '<div class="legend">' + ''.join(
        f'<span><span class="dot" style="background:{KIND_COLOURS[k]}"></span>'
        f'{k} {sum(map(len, kinds[k].values()))}</span>' for k in db.KINDS if k in kinds) + \
        '</div>'


def _ago(day, today=None):
    """(how long ago day, an ISO date, was, in words; its class by age)."""
    if not day:
        return '', 'age-old'
    try:
        then = datetime.date.fromisoformat(day[:10])
    except ValueError:
        return '', 'age-old'
    days = ((today or datetime.date.today()) - then).days
    words = ('today' if days <= 0 else 'yesterday' if days == 1 else f'{days} days ago'
             if days < 60 else f'{days // 30} months ago' if days < 730 else
             f'{days // 365} years ago')
    return words, 'age-new' if days < 30 else 'age-mid' if days < 120 else 'age-old'


def _seen(day):
    """When a record was last seen: the day, and how long ago."""
    words, age = _ago(day)
    return (f'<span class="seen {age}">{KP_ICONS["clock"]}<span>last seen {_e(day or "never")}'
            + (f'<span class="seen-at">{_e(words)}</span>' if words else '') + '</span></span>')


def _ring(part, whole, size=44):
    """A ring of part of whole, in green."""
    r = size / 2 - 4
    length = 2 * 3.14159 * r
    done = length * part / (whole or 1)
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" aria-hidden="true">'
            f'<circle cx="{size / 2}" cy="{size / 2}" r="{r}" fill="none" stroke="#eaeef2" '
            f'stroke-width="6"/><circle cx="{size / 2}" cy="{size / 2}" r="{r}" fill="none" '
            f'stroke="#2da44e" stroke-width="6" stroke-linecap="round" '
            f'stroke-dasharray="{done:.1f} {length:.1f}" '
            f'transform="rotate(-90 {size / 2} {size / 2})"/></svg>')


def _kpi(colour, icon, number, label, extra='', title='', small=False):
    return (f'<div class="kpi" style="--k:{colour}"' +
            (f' title="{_e(title)}"' if title else '') +
            f'><span class="ic">{KP_ICONS[icon]}</span><div><div class="num'
            f'{" small" if small else ""}">{number}</div><div class="lbl">{_e(label)}'
            + (f'<span class="pct">{_e(extra)}</span>' if extra else '') + '</div></div></div>')


def _chips(kinds):
    return '<div class="kchips">' + ''.join(
        f'<span class="kchip" style="--k:{KIND_COLOURS[k]}"><i></i>'
        f'{k} {sum(map(len, kinds[k].values()))}</span>' for k in db.KINDS if k in kinds) + \
        '</div>'


def _card(name, kinds):
    records = _records(kinds)
    branches = Counter()
    for kind in kinds.values():
        for where, found in kind.items():
            branches[where] += len(found)
    top = ''.join(f'<span class="area">{_e(where)}<b>{n}</b></span>'
                  for where, n in branches.most_common(3))
    fixed = sum(1 for p in records if p.fixes)
    seen = max((last_seen(p) for p in records), default='')
    most = max(kinds, key=lambda k: sum(map(len, kinds[k].values())))
    return (f'<a class="card suite" href="{page_of(name)}" style="--k:{KIND_COLOURS[most]}">'
            f'<div class="sc-head"><span class="sc-badge">{_e(name[:1])}</span>'
            f'<h2>{_e(name)}</h2><span class="sc-go">&rarr;</span></div>'
            f'<div class="sc-main"><div><span class="big">{len(records)}</span> '
            f'<span class="muted">{"record" if len(records) == 1 else "records"}</span></div>'
            f'<div class="ring"><div><b>{fixed}</b>with a fix</div>{_ring(fixed, len(records))}'
            f'</div></div>{_bar(kinds)}{_chips(kinds)}'
            f'<div class="sc-foot"><div class="areas">{top}</div>{_seen(seen)}</div></a>')


def _svg16(paths, size=18):
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
            'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
            f'stroke-linejoin="round" aria-hidden="true">{paths}</svg>')


# The icons of the known problems' tiles, boxes and cards.
KP_ICONS = {
    'records': _svg16('<path d="M4 4h16v16H4z"/><path d="M8 9h8M8 13h8M8 17h5"/>', 22),
    'suites': _svg16('<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" '
                     'width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" '
                     'rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>', 22),
    'product': _svg16('<path d="M8 6a4 4 0 0 1 8 0v1H8z"/><rect x="6" y="7" width="12" '
                      'height="12" rx="6"/><path d="M12 11v8M3 12h3M18 12h3M4 18l2.5-1.5'
                      'M20 18l-2.5-1.5M4 7l2.5 1.5M20 7l-2.5 1.5"/>', 22),
    'test': _svg16('<path d="M9 3h6M10 3v6L4.5 18.5A2 2 0 0 0 6.2 21h11.6a2 2 0 0 0 1.7-2.5'
                   'L14 9V3"/><path d="M7 15h10"/>', 22),
    'infra': _svg16('<rect x="3" y="4" width="18" height="6" rx="1.5"/><rect x="3" y="14" '
                    'width="18" height="6" rx="1.5"/><path d="M7 7h.01M7 17h.01"/>', 22),
    'fix': _svg16('<path d="M20 6L9 17l-5-5"/>', 22),
    'search': _svg16('<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>'),
    'clock': _svg16('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>', 14),
}
KIND_WORDS = {'product': 'Product: a bug in Ceph', 'test': 'Test: a bug in the test itself',
              'infra': 'Infra: the lab or its machines'}


# An icon for each kind of failure that stops a triage (serve.FAILURES), in SVG.
_SVG = ('<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="{colour}" '
        'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">{paths}</svg>')
FAILURE_ICONS = {
    'network': _SVG.format(colour='#bf8700', paths=(
        '<path d="M2 8.8a15 15 0 0 1 20 0"/><path d="M5 12.5a10 10 0 0 1 14 0"/>'
        '<path d="M8.5 16a5 5 0 0 1 7 0"/><circle cx="12" cy="19.5" r="1"/>'
        '<line x1="3" y1="3" x2="21" y2="21" stroke="#cf222e"/>')),
    'missing': _SVG.format(colour='#57606a', paths=(
        '<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16" y2="16"/>'
        '<line x1="8.5" y1="8.5" x2="13.5" y2="13.5"/><line x1="13.5" y1="8.5" '
        'x2="8.5" y2="13.5"/>')),
    'several': _SVG.format(colour='#0969da', paths=(
        '<rect x="3" y="4" width="18" height="4" rx="1"/><rect x="3" y="10" width="18" '
        'height="4" rx="1"/><rect x="3" y="16" width="18" height="4" rx="1"/>')),
    'stopped': _SVG.format(colour='#cf222e', paths=(
        '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>'
        '<line x1="12" y1="9" x2="12" y2="13"/><circle cx="12" cy="17" r=".6"/>')),
}

# The passed jobs' green, named first: a colour, which secret scanners take for a password
# when it is written as the value of 'pass'.
GREEN = '#1a7f37'
STATUS_COLOURS = {'pass': GREEN, 'fail': '#cf222e', 'dead': '#6e7781',
                  'running': '#0969da', 'queued': '#bf8700', 'waiting': '#bf8700'}


def _statuses_cell(statuses):
    """A run's jobs by status, in a row of the table of runs: a bar and a line."""
    if not statuses:
        return ''
    bar = ''.join(f'<span title="{_e(k)} {n}" style="flex:{n};background:'
                  f'{STATUS_COLOURS.get(k, "#8c959f")}"></span>' for k, n in statuses.items())
    return (f'<span class="sbar-mini">{bar}</span><span class="muted">'
            f'{sum(statuses.values())} jobs: ' +
            ', '.join(f'{n} {_e(k)}' for k, n in statuses.items()) + '</span><br>')


AGAIN = ('Triage every failed job again, with the library as it is now: the logs read '
         'before are not downloaded again')
SYNC = 'Read only the jobs that failed since the last triage'
DEEP = "Read the failed jobs' logs, and triage each with the tree and the records"


def _icon(paths):
    return ('<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" '
            'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            f'{paths}</svg>')


# The icons of the home page's buttons to triage a run, and of its mark once done.
BUTTON_ICONS = {
    'deep': _icon('<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5L14 14M5 7h4M7 5v4"/>'),
    'sync': _icon('<path d="M13.5 6A5.5 5.5 0 0 0 3.2 4.5M2.5 10a5.5 5.5 0 0 0 10.3 1.5"/>'
                  '<path d="M3 1.8v2.9h2.9M13 14.2v-2.9h-2.9"/>'),
    'again': _icon('<path d="M2.5 8a5.5 5.5 0 1 0 1.7-4"/><path d="M2.2 1.8v3h3"/>'),
    'retry': _icon('<path d="M2.5 8a5.5 5.5 0 1 0 1.7-4"/><path d="M2.2 1.8v3h3"/>'),
    'done': _icon('<path d="M3 8.5l3 3 7-7"/>'),
}


# The icons of the other buttons, every page's.
UI_ICONS = {
    'search': _icon('<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5L14 14"/>'),
    'play': _icon('<path d="M4.5 2.8v10.4L13 8z"/>'),
    'push': _icon('<path d="M8 13V3M4 7l4-4 4 4M3 14h10"/>'),
    'log': _icon('<path d="M3 2.5h10v11H3zM5.5 6h5M5.5 8.5h5M5.5 11h3"/>'),
    'back': _icon('<path d="M13 8H3M7 4L3 8l4 4"/>'),
    'next': _icon('<path d="M3 8h10M9 4l4 4-4 4"/>'),
    'plus': _icon('<path d="M8 3v10M3 8h10"/>'),
    'save': _icon('<path d="M3 8.5l3 3 7-7"/>'),
    'close': _icon('<path d="M4 4l8 8M12 4l-8 8"/>'),
    'trash': _icon('<path d="M2.5 4h11M6 4V2.5h4V4M4 4l.7 9.5h6.6L12 4M6.5 6.5v4.5M9.5 6.5v4.5"/>'),
    'expand': _icon('<path d="M4 6l4 4 4-4"/>'),
    'collapse': _icon('<path d="M4 10l4-4 4 4"/>'),
    'again': BUTTON_ICONS['again'],
}


def _button(kind, run, label, title, full=False):
    """A button of the home page's table of runs, to triage run deeply."""
    return (f'<button class="act-btn {kind}" data-deeprun="{_e(run)}"' +
            (' data-full="1"' if full else '') + f' title="{_e(title)}">'
            f'{BUTTON_ICONS[kind]}{_e(label)}</button>')


def _triaged(runs, always=False, local=False):
    """The table of the runs looked at or triaged, for the home page: [(run, page,
    counts, statuses, deep)]. With always, the table even with no run, for the runs
    being triaged to join; with local, a button to triage deeply a run only looked
    at."""
    from .runpage import SECTIONS
    if not runs and not always:
        return ''
    rows = []
    for run, page, counts, statuses, deep in runs:
        chips = ''.join(f'<span class="chip" style="background:{colour}" title="{_e(title)}">'
                        f'{counts[key]} {_e(title.lower())}</span>'
                        for key, title, colour, _ in SECTIONS if counts.get(key))
        running = any((statuses or {}).get(s) for s in ('running', 'queued', 'waiting'))
        done = deep is True and not running
        if not local:
            state = ('<span class="done-pill">' + BUTTON_ICONS['done'] + 'Deep triage done</span>'
                     if done else '<span class="muted">Quick look</span>' if not deep else
                     '<span class="muted">Still running</span>')
        elif done:
            state = ('<span class="done-pill">' + BUTTON_ICONS['done'] + 'Deep triage done</span>'
                     '<br>' + _button('again', run, 'Triage again', AGAIN, full=True))
        elif deep:
            state = _button('sync', run, 'Sync new failures', SYNC)
        else:
            state = _button('deep', run, 'Deep triage', DEEP)
        rows.append(f'<tr data-run="{_e(run)}"><td><a href="{_e(page)}">{_e(run)}</a></td>'
                    f'<td>{_statuses_cell(statuses)}{chips}</td><td class="act">{state}</td></tr>')
    return (f'<h2 id="runs">Runs triaged (<span id="runs-count">{len(runs)}</span>)</h2>'
            f'<table class="runs"><thead><tr><th>Run</th><th>Its failures</th><th>Triage</th></tr></thead>'
            f'<tbody id="runs-body">{"".join(rows)}</tbody></table>')


def home(grouped, order, note, triage=None, runs=()):
    """The home page: a box to search every record, a box to triage a run (triage:
    None for none, 'local' where qa_triage serve triages it, or the URL of the GitHub
    Actions workflow that does), the runs triaged, and a card for each suite."""
    records = [p for name in order for p in _records(grouped[name])]
    totals = Counter(p.kind for p in records)
    search = ('<form id="searchform" class="bar-form" role="search"><span class="searchbox">'
              + KP_ICONS['search'] +
              '<input id="search" type="search" placeholder="Search every record: a tracker '
              'or PR number, words of a title or its notes, a daemon, a tree path, a job...">'
              '</span><button class="btn blue lg search" type="submit">' + UI_ICONS['search'] +
              'Search</button></form>')
    scripts = SEARCH
    boxes = ''
    if triage:
        action = 'triage' if triage == 'local' else triage
        boxes += (f'<form id="triageform" class="bar-form" action="{_e(action)}" method="get"'
                  + (' target="_blank"' if triage != 'local' else '') + '>'
                  '<input id="run" name="run" type="text" required placeholder="Triage a run: '
                  'a QA tracker issue, a pulpito run or branch URL, or a run\'s name">'
                  '<button class="btn green lg triage" type="submit">' + UI_ICONS['play'] +
                  'Triage run</button></form>'
                  '<div id="triage-note">' +
                  ('It is looked at first from pulpito alone, in seconds: its jobs, and its '
                   'failures compared with main and the records. Deep triage reads the '
                   'failed jobs\' logs.' if triage == 'local' else
                   'GitHub Actions triages it, by the tree and the records, with no AI.') +
                  '</div>')
        from .runpage import SECTIONS
        sections = json.dumps([[key, title, colour] for key, title, colour, _ in SECTIONS])
        scripts += (f'var SECTIONS = {sections}; var ICONS = {json.dumps(FAILURE_ICONS)};'
                    f'var BUTTON_ICONS = {json.dumps(BUTTON_ICONS)};'
                    f'var UI = {json.dumps(UI_ICONS)};' +
                    TRIAGE_LOCAL if triage == 'local'
                    else TRIAGE_ACTIONS)
    if triage == 'local':
        boxes = '<div id="proposal"></div>' + boxes
        scripts += f'var UI = {json.dumps(UI_ICONS)};' + PROPOSAL
    body = (f'<div class="boxes">{boxes}</div>' +
            _triaged(runs, always=triage == 'local', local=triage == 'local') +
            '<h2 id="known">Known problems</h2>' + search + '<div id="results"></div>'
            '<div id="overview"><div class="kpis">' +
            _kpi('#0b1f3a', 'records', len(records), 'records') +
            _kpi('#0969da', 'suites', len(order), 'suites') +
            ''.join(_kpi(KIND_COLOURS[k], k, totals[k], k,
                         f'{100 * totals[k] / (len(records) or 1):.0f}%', KIND_WORDS[k])
                    for k in db.KINDS) +
            _kpi('#1a7f37', 'fix', sum(1 for p in records if p.fixes), 'with a fix') +
            '</div><div class="cards">' +
            ''.join(_card(name, grouped[name]) for name in order) + '</div></div>')
    heading = ('<h1>Known problems and runs</h1><p>The records of the library, by the '
               'suite whose runs they were seen in. Choose a suite to see its records, '
               'search them all' + (', or triage a run' if triage else '') + '.</p>')
    return _page('qa_triage: known problems', heading, body, note, scripts,
                 scripts=[RECORDS_JS], active='overview')


def _file_of(problem):
    """A record's file under problems/: <suite>/<file>, or <file> of a record not
    kept in a suite's folder."""
    parent = os.path.basename(os.path.dirname(problem.source))
    name = os.path.basename(problem.source)
    return name if parent in ('problems', '') else f'{parent}/{name}'


def _row(problem, home_suite, source):
    record = f'<a class="rec" href="{_e(problem.tracker)}">{_e(problem.label)}</a>'
    if problem.source and source:
        record += (f'<br><a class="yaml" href="{_e(source)}/'
                   f'{_e(_file_of(problem))}">yaml</a>')
    title = _e(problem.title)
    if problem.notes.strip():
        title = f'<details><summary>{title}</summary><pre>{_e(problem.notes.strip())}</pre></details>'
    daemon = problem.facts.get('daemon_type')
    fixes = ''.join(
        f'<a class="fix" href="{_e(fix.pr)}">{_e(fix.branch)}</a>' +
        (f'<code class="ver">{_e(fix.fixed_in)}</code>' if fix.fixed_in else '<br>')
        for fix in problem.fixes)
    others = ', '.join(f'{_e(name)} {n}' for name, n in sorted(suites(problem).items())
                       if name != home_suite)
    jobs = f'<span class="jobs">{len(problem.examples)}</span>' + (
        f'<span class="also">also {others}</span>' if others else '')
    trees = ''.join(f'<code class="tree">{_e(t)}</code>' for t in problem.trees)
    daemon = f'<span class="daemon">{_e(_pattern(daemon))}</span>' if daemon else ''
    words, age = _ago(last_seen(problem))
    seen = (f'<span class="{age}">{_e(last_seen(problem))}</span>'
            + (f'<span class="seen-at muted">{_e(words)}</span>' if words else ''))
    return (f'<tr id="r-{_e(problem.id)}"><td class="nowrap">{record}</td><td>{title}</td>'
            f'<td>{trees}</td><td>{daemon}</td>'
            f'<td class="nowrap">{fixes}</td><td class="n">{jobs}</td>'
            f'<td class="nowrap">{seen}</td></tr>')


HEADER = ('<thead><tr><th>Record</th><th>Title (click for notes)</th><th>In the tree</th>'
          '<th>Daemon</th><th>Fixed by</th><th>Jobs</th><th>Last seen</th></tr></thead>')


def suite_page(name, kinds, note, source=SOURCE):
    """A suite's page: its records by kind and place in the tree."""
    sections, toc = [], []
    for kind in db.KINDS:
        branches = kinds.get(kind)
        if not branches:
            continue
        anchor = f'{kind}'
        colour = KIND_COLOURS[kind]
        n = sum(map(len, branches.values()))
        toc.append([f'<a class="kname" href="#{anchor}">{_e(kind)} <b>{n}</b></a>'])
        sections.append(f'<h2 class="kind" id="{anchor}" style="--k:{colour};color:{colour}">'
                        f'{_e(KIND_TITLES[kind])}<span class="n">{n}</span></h2>')
        for where in sorted(branches, key=lambda b: (b == NO_TREE, -len(branches[b]), b)):
            found = branches[where]
            tag = f'{kind}-{page_of(where)[:-5]}'
            toc[-1].append(f'<a class="area" href="#{tag}">{_e(where)}<b>{len(found)}</b></a>')
            sections.append(f'<section class="branch" style="--k:{colour}"><h3 id="{tag}">'
                            f'{_e(kind)} / {_e(where)} ({len(found)})</h3><div class="tbl">'
                            f'<table>{HEADER}<tbody>' +
                            ''.join(_row(p, name, source) for p in found) +
                            '</tbody></table></div></section>')
    records = _records(kinds)
    fixed = sum(1 for p in records if p.fixes)
    seen = max((last_seen(p) for p in records), default='')
    words, _ = _ago(seen)
    summary = ('<div class="suite-sum">' +
               _kpi('#0b1f3a', 'records', len(records), 'records') +
               ''.join(_kpi(KIND_COLOURS[k], k, sum(map(len, kinds[k].values())), k,
                            f'{100 * sum(map(len, kinds[k].values())) / (len(records) or 1):.0f}%',
                            KIND_WORDS[k]) for k in db.KINDS if k in kinds) +
               _kpi('#1a7f37', 'fix', fixed, 'with a fix') +
               _kpi('#6e7781', 'clock', _e(seen or 'never'), 'last seen' +
                    (f', {words}' if words else ''), small=True) + '</div>')
    body = (summary + f'{_bar(kinds)}<nav class="toc">'
            + ''.join(f'<div class="krow" style="--k:{KIND_COLOURS[k]}">{" ".join(line)}</div>'
                      for k, line in zip([k for k in db.KINDS if kinds.get(k)], toc)) +
            '</nav><div class="filterbox">' + KP_ICONS['search'] +
            '<input id="filter" type="search" placeholder="Filter: words of a title, '
            'issue, daemon, tree path, PR..."></div>' + ''.join(sections))
    heading = (f'<h1><a href="index.html#known">Known problems</a> / {_e(name)}</h1>'
               f'<p>{count(kinds)} {"record" if count(kinds) == 1 else "records"} whose '
               f'example jobs ran mostly in {_e(name)} runs. '
               f'<a href="index.html">Search every record</a></p>')
    return _page(f'{name}: qa_triage known problems', heading, body, note, FILTER,
                 active='known')


RECORDS_JS = 'records.js'


def search_data(problems):
    """What the home page's search looks in, for each record: as a list for
    RECORDS, with the page and row each one is listed on."""
    data = []
    for problem in problems:
        daemon = problem.facts.get('daemon_type')
        item = {
            'id': problem.id, 'label': problem.label, 'link': problem.tracker,
            'title': problem.title, 'notes': problem.notes.strip(),
            'suite': suite(problem), 'kind': problem.kind, 'tree': list(problem.trees),
            'daemon': _pattern(daemon) if daemon else '', 'last': last_seen(problem),
            'page': f'{page_of(suite(problem))}#r-{problem.id}'}
        # The rest of what the search looks in, which the page shows nowhere.
        item['more'] = [problem.id, *problem.examples, *problem.also,
                        *(fix.pr for fix in problem.fixes),
                        *(fix.fixed_in for fix in problem.fixes)]
        data.append(item)
    return sorted(data, key=lambda item: item['id'])


def records_js(problems):
    text = json.dumps(search_data(problems), ensure_ascii=False, separators=(',', ':'))
    return 'var RECORDS = ' + text.replace('</', '<\\/') + ';\n'


def write(problems, out, source=SOURCE, when=None, triage=None, runs=()):
    """Write the site into out: index.html, a page for each suite, records.js, which
    the home page searches, and in runs/ a page for each run triaged (runs: the
    (run, the entries of its results.json, {status: how many jobs} or None, whether its
    logs were read) for each). triage is as home takes it.
    Its files, the home page first."""
    from . import runpage
    when = when or datetime.datetime.now(datetime.timezone.utc)
    note = (f'Made by qa_triage index from {len(problems)} problem records, '
            f'{when:%Y-%m-%d %H:%M} UTC. A record is listed under the suite most of its '
            'example jobs ran. "Jobs" counts its example jobs, and "Last seen" is the day '
            'of the newest.')
    run_pages = {}
    for run, results, statuses, deep in runs:
        name = f'runs/{runpage.page_name(run)}'
        run_pages[name] = (run, runpage.render(results, problems, note, statuses, run,
                                               editable=triage == 'local'),
                           runpage.summary(results), statuses, deep)
    listed = runpage.listing([(run, page, counts, statuses, deep)
                              for page, (run, _, counts, statuses, deep) in run_pages.items()])
    grouped, order = group(problems)
    pages = {'index.html': home(grouped, order, note, triage, listed)}
    pages.update({page_of(name): suite_page(name, grouped[name], note, source)
                  for name in order})
    pages[RECORDS_JS] = records_js(problems)
    pages.update({name: text for name, (_, text, *_) in run_pages.items()})
    for name, text in pages.items():
        path = os.path.join(out, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.new', 'w') as f:
            f.write(text)
        os.replace(path + '.new', path)
    return [os.path.join(out, name) for name in pages]
