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
header{background:#24292f;color:#fff;padding:14px 32px}
header a{color:#fff}header h1{margin:0;font-size:20px}header p{margin:2px 0 0;color:#d1d9e0}
main{max-width:1500px;margin:0 auto;padding:24px 32px}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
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
input.search{width:100%;padding:10px 14px;font-size:16px;border:1px solid var(--line);border-radius:6px;margin-bottom:16px}
#results p.count{color:var(--muted);margin:0 0 8px}
.snippet{color:var(--muted);font-size:12px;margin-top:2px}
mark{background:#fff8c5;padding:0 1px}
tr:target td{background:#fff8c5}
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
      return '<tr><td class="nowrap"><a href="' + esc(r.page) + '">' + esc(r.label) +
          '</a><br><a class="muted" href="' + esc(r.link) + '">tracker</a></td><td>' +
          mark(r.title, words) + more + '</td><td class="nowrap"><a href="' +
          esc(r.page.split('#')[0]) + '">' + esc(r.suite) + '</a> / ' + esc(r.kind) +
          '</td><td><code>' + mark(r.tree.join(' '), words) + '</code></td><td>' +
          esc(r.daemon) + '</td><td class="nowrap">' + esc(r.last) + '</td></tr>';
    });
    out.innerHTML = '<p class="count">' + found.length + ' of ' + RECORDS.length +
        ' records' + (found.length > 300 ? ', the first 300 shown' : '') + '</p>' +
        (rows.length ? '<table><thead><tr><th>Record</th><th>Title</th><th>Suite</th>' +
         '<th>In the tree</th><th>Daemon</th><th>Last seen</th></tr></thead><tbody>' +
         rows.join('') + '</tbody></table>' : '');
  }
  RECORDS.forEach(function (r) {
    r.text = [r.label, r.title, r.notes, r.suite, r.kind, r.daemon].concat(r.tree, r.more)
        .join(' ').toLowerCase();
  });
  box.addEventListener('input', run);
  var q = new URLSearchParams(location.search).get('q');
  if (q) { box.value = q; run(); }
  box.focus();
})();
"""


def _page(title, heading, body, note, script='', scripts=()):
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{_e(title)}</title><style>{STYLE}</style></head><body>'
            f'<header>{heading}</header><main>{body}<footer>{_e(note)}</footer></main>'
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


def _card(name, kinds):
    records = _records(kinds)
    branches = Counter()
    for kind in kinds.values():
        for where, found in kind.items():
            branches[where] += len(found)
    top = ''.join(f'<li>{_e(where)} {n}</li>' for where, n in branches.most_common(3))
    fixed = sum(1 for p in records if p.fixes)
    seen = max((last_seen(p) for p in records), default='')
    return (f'<a class="card" href="{page_of(name)}"><h2>{_e(name)}</h2>'
            f'<div><span class="big">{len(records)}</span> '
            f'<span class="muted">{"record" if len(records) == 1 else "records"}, '
            f'{fixed} with a fix</span></div>'
            f'{_bar(kinds)}{_legend(kinds)}'
            f'<div class="muted">last seen {_e(seen or "never")}</div><ul>{top}</ul></a>')


def home(grouped, order, note):
    """The home page: a card for each suite."""
    records = [p for name in order for p in _records(grouped[name])]
    totals = Counter(p.kind for p in records)
    body = ('<input id="search" class="search" type="search" placeholder="Search every '
            'record: a tracker or PR number, words of a title or its notes, a daemon, a '
            'tree path, a job...">'
            '<div id="results"></div><div id="overview"><div class="totals">' +
            f'<div><div class="big">{len(records)}</div><div class="muted">records</div></div>'
            f'<div><div class="big">{len(order)}</div><div class="muted">suites</div></div>' +
            ''.join(f'<div><div class="big" style="color:{KIND_COLOURS[k]}">{totals[k]}</div>'
                    f'<div class="muted">{k}</div></div>' for k in db.KINDS) +
            '</div><div class="cards">' +
            ''.join(_card(name, grouped[name]) for name in order) + '</div></div>')
    heading = ('<h1>qa_triage: known problems</h1><p>The records of the library, by the '
               'suite whose runs they were seen in. Choose a suite to see its records, '
               'or search them all.</p>')
    return _page('qa_triage: known problems', heading, body, note, SEARCH,
                 scripts=[RECORDS_JS])


def _row(problem, home_suite, source):
    record = f'<a href="{_e(problem.tracker)}">{_e(problem.label)}</a>'
    if problem.source and source:
        record += (f'<br><a class="muted" href="{_e(source)}/'
                   f'{_e(os.path.basename(problem.source))}">yaml</a>')
    title = _e(problem.title)
    if problem.notes.strip():
        title = f'<details><summary>{title}</summary><pre>{_e(problem.notes.strip())}</pre></details>'
    daemon = problem.facts.get('daemon_type')
    fixes = '<br>'.join(
        f'<a href="{_e(fix.pr)}">{_e(fix.branch)}</a>' +
        (f' <code>{_e(fix.fixed_in)}</code>' if fix.fixed_in else '') for fix in problem.fixes)
    others = ', '.join(f'{_e(name)} {n}' for name, n in sorted(suites(problem).items())
                       if name != home_suite)
    jobs = f'{len(problem.examples)}' + (f'<br><span class="muted">also {others}</span>'
                                         if others else '')
    return (f'<tr id="r-{_e(problem.id)}"><td class="nowrap">{record}</td><td>{title}</td>'
            f'<td><code>{"<br>".join(_e(t) for t in problem.trees)}</code></td>'
            f'<td>{_e(_pattern(daemon)) if daemon else ""}</td><td>{fixes}</td>'
            f'<td class="n">{jobs}</td><td class="nowrap">{_e(last_seen(problem))}</td></tr>')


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
        toc.append([f'<a href="#{anchor}" style="color:{KIND_COLOURS[kind]}"><b>{kind}</b> '
                    f'{sum(map(len, branches.values()))}</a>:'])
        sections.append(f'<h2 class="kind" id="{anchor}" style="color:{KIND_COLOURS[kind]}">'
                        f'{_e(KIND_TITLES[kind])} ({sum(map(len, branches.values()))})</h2>')
        for where in sorted(branches, key=lambda b: (b == NO_TREE, -len(branches[b]), b)):
            found = branches[where]
            tag = f'{kind}-{page_of(where)[:-5]}'
            toc[-1].append(f'<a href="#{tag}">{_e(where)} {len(found)}</a>')
            sections.append(f'<section class="branch"><h3 id="{tag}">{_e(kind)} / {_e(where)} '
                            f'({len(found)})</h3><table>{HEADER}<tbody>' +
                            ''.join(_row(p, name, source) for p in found) +
                            '</tbody></table></section>')
    body = (f'<p><a href="index.html">&larr; All suites</a> &middot; '
            f'<a href="index.html">Search every record</a></p>'
            f'{_bar(kinds)}{_legend(kinds)}<nav class="toc">'
            + ''.join(f'<div>{" ".join(line)}</div>' for line in toc) + '</nav>'
            '<input id="filter" type="search" placeholder="Filter: words of a title, '
            'issue, daemon, tree path, PR...">' + ''.join(sections))
    heading = (f'<h1><a href="index.html">qa_triage</a> / {_e(name)}</h1>'
               f'<p>{count(kinds)} {"record" if count(kinds) == 1 else "records"} whose '
               f'example jobs ran mostly in {_e(name)} runs.</p>')
    return _page(f'{name}: qa_triage known problems', heading, body, note, FILTER)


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


def write(problems, out, source=SOURCE, when=None):
    """Write the site into out: index.html, a page for each suite, and records.js,
    which the home page searches. Its files, the home page first."""
    when = when or datetime.datetime.now(datetime.timezone.utc)
    note = (f'Made by qa_triage index from {len(problems)} problem records, '
            f'{when:%Y-%m-%d %H:%M} UTC. A record is listed under the suite most of its '
            'example jobs ran. "Jobs" counts its example jobs, and "Last seen" is the day '
            'of the newest.')
    grouped, order = group(problems)
    pages = {'index.html': home(grouped, order, note)}
    pages.update({page_of(name): suite_page(name, grouped[name], note, source)
                  for name in order})
    pages[RECORDS_JS] = records_js(problems)
    os.makedirs(out, exist_ok=True)
    for name, text in pages.items():
        path = os.path.join(out, name)
        with open(path + '.new', 'w') as f:
            f.write(text)
        os.replace(path + '.new', path)
    return [os.path.join(out, name) for name in pages]
